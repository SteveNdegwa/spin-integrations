import base64
import hashlib
import json
import logging
import time
from typing import Any

import requests
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import System, APIProvider, APIEndpoint, APIRequest, APICredential, APIRequestEvent
from core.services.api_auth_service import APIAuthService
from core.services.webhook_signature_service import WebhookSignatureService

logger = logging.getLogger(__name__)


class APIRequestService:
    @classmethod
    def get_api_request(cls, api_request_id: str) -> APIRequest:
        return (
            APIRequest.objects
            .select_for_update()
            .select_related("endpoint", "endpoint__provider", "system")
            .get(id=api_request_id)
        )

    @classmethod
    def create_request(
        cls,
        *,
        system: System,
        provider_slug: str,
        endpoint_slug: str,
        params: dict | None = None,
        data: dict | None = None,
        headers: dict | None = None,
        idempotency_key: str,
        external_reference: str | None = None,
    ) -> dict:
        provider = APIProvider.objects.filter(slug=provider_slug, is_active=True).first()
        if not provider:
            raise ValidationError("Invalid or inactive API provider.")

        endpoint = APIEndpoint.objects.filter(provider=provider, slug=endpoint_slug, is_active=True).first()
        if not endpoint:
            raise ValidationError("Invalid or inactive API endpoint.")

        existing = APIRequest.objects.filter(
            system=system,
            endpoint=endpoint,
            idempotency_key=idempotency_key,
        ).first()
        if existing:
            return {"request_id": existing.id, "duplicate": True}

        api_request = APIRequest.objects.create(
            system=system,
            endpoint=endpoint,
            request_url=cls._build_url(provider, endpoint),
            request_method=endpoint.method,
            request_headers=headers or {},
            request_body=cls._build_body(endpoint, data),
            request_params=cls._build_params(endpoint, params),
            idempotency_key=idempotency_key,
            external_reference=external_reference,
            status=APIRequest.StatusChoices.PENDING,
        )

        APIRequestEvent.objects.create(
            api_request=api_request,
            action=APIRequestEvent.ActionChoices.REQUEST_CREATED
        )

        from core.tasks import queue_api_request
        queue_api_request.delay(api_request.id)

        return {"request_id": api_request.id}

    @classmethod
    def execute_api_request(cls, api_request_id: str) -> APIRequest:
        api_request = cls.get_api_request(api_request_id)

        APIRequestEvent.objects.create(
            api_request=api_request,
            action=APIRequestEvent.ActionChoices.REQUEST_DEQUEUED,
        )

        if api_request.status != APIRequest.StatusChoices.QUEUED:
            raise ValidationError(f"Request cannot be executed in status '{api_request.status}'.")

        api_request.status = APIRequest.StatusChoices.IN_PROGRESS
        api_request.save(update_fields=["status"])

        provider = api_request.endpoint.provider
        credential = cls._resolve_credential(api_request.system, provider)

        credential = APIAuthService.ensure_authenticated(
            provider=provider,
            credential=credential,
        )
        api_request.credential = credential
        api_request.save(update_fields=["credential"])

        headers = cls._build_headers(
            endpoint=api_request.endpoint,
            credential=credential,
            request_data=api_request.request_body,
            additional_headers=api_request.request_headers,
        )
        api_request.final_request_headers = headers
        api_request.save(update_fields=["final_request_headers"])

        start = time.monotonic()

        try:
            response = cls._make_request_with_retry(
                api_request=api_request,
                provider=provider,
                method=api_request.request_method,
                url=api_request.request_url,
                headers=headers,
                params=api_request.request_params,
                json=api_request.request_body,
                timeout=provider.timeout,
            )

            duration = int((time.monotonic() - start) * 1000)

            api_request.status_code = response.status_code
            api_request.response_headers = dict(response.headers)
            api_request.duration_ms = duration

            if response.headers.get("Content-Type", "").startswith("application/json"):
                api_request.response_body = response.json()
            else:
                api_request.response_body = {"raw": response.text}

            if response.status_code in api_request.endpoint.success_status_codes:
                api_request.status = APIRequest.StatusChoices.SUCCESS
                APIRequestEvent.objects.create(
                    api_request=api_request,
                    action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT_SUCCEEDED,
                )
            else:
                api_request.status = APIRequest.StatusChoices.FAILED
                api_request.error_message = response.text
                APIRequestEvent.objects.create(
                    api_request=api_request,
                    action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT_FAILED,
                )

        except requests.Timeout:
            api_request.status = APIRequest.StatusChoices.TIMEOUT
            APIRequestEvent.objects.create(
                api_request=api_request,
                action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT_TIMEOUT,
            )

        except Exception as exc:
            api_request.status = APIRequest.StatusChoices.FAILED
            api_request.error_message = str(exc)
            APIRequestEvent.objects.create(
                api_request=api_request,
                action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT_FAILED,
                message=str(exc),
            )

        api_request.save()
        return api_request

    @classmethod
    def retry_api_request(cls, api_request_id: str) -> None:
        api_request = cls.get_api_request(api_request_id)

        if api_request.status not in [
            APIRequest.StatusChoices.FAILED,
            APIRequest.StatusChoices.TIMEOUT,
        ]:
            raise ValidationError(f"Only requests with status FAILED or TIMEOUT can be retried.")

        APIRequestEvent.objects.create(
            api_request=api_request,
            action=APIRequestEvent.ActionChoices.REQUEST_RETRIED,
        )

        from core.tasks import queue_api_request
        queue_api_request.delay(api_request.id)

    @classmethod
    def notify_system_on_terminal_state(cls, api_request: APIRequest) -> None:
        system = api_request.system
        if not system or not system.webhook_url:
            return

        response_data = api_request.response_body or {}
        if api_request.status == APIRequest.StatusChoices.SUCCESS:
            response_data = cls._map_response(api_request.endpoint, response_data)

        payload = {
            "request_id": api_request.id,
            "status": api_request.status,
            "status_code": api_request.status_code,
            "response_body": response_data,
            "error_message": api_request.error_message,
            "duration_ms": api_request.duration_ms,
        }

        if api_request.status == APIRequest.StatusChoices.PAYMENT_PENDING:
            payload["payment_required"] = float(api_request.endpoint.payment_amount or 0)

        try:
            headers = {"Content-Type": "application/json"}
            if system.webhook_secret:
                payload_bytes = json.dumps(
                    payload,
                    separators=(",", ":"),
                    sort_keys=True
                ).encode()

                signature_headers = WebhookSignatureService.sign(
                    payload=payload_bytes,
                    secret=system.webhook_secret
                )
                headers.update(signature_headers)

                requests.post(
                    url=system.webhook_url,
                    data=payload_bytes,
                    headers=headers,
                    timeout=5,
                )
            else:
                requests.post(
                    url=system.webhook_url,
                    json=payload,
                    headers=headers,
                    timeout=5,
                )
        except Exception as e:
            logger.error(
                f"Failed to notify system {system.id} of API request {api_request.id} completion: {e}"
            )

    @classmethod
    def _resolve_credential(cls, system: System, provider: APIProvider) -> APICredential:
        credential = APICredential.objects.filter(
            provider=provider,
            system=system,
            is_active=True,
        ).first()

        if not credential:
            credential = APICredential.objects.filter(
                provider=provider,
                system__isnull=True,
                is_active=True,
            ).first()

        if not credential:
            raise ValidationError("No active credential found.")

        return credential

    @classmethod
    def _build_url(cls, provider: APIProvider, endpoint: APIEndpoint) -> str:
        return f"{provider.base_url.rstrip('/')}/{endpoint.path.lstrip('/')}"

    @classmethod
    def _build_body(cls, endpoint: APIEndpoint, data: dict | None) -> dict | None:
        if endpoint.method in {"GET", "DELETE"}:
            return None
        body = {**endpoint.request_body_template}
        if data:
            body.update(data)
        return body or None

    @classmethod
    def _build_params(cls, endpoint: APIEndpoint, params: dict | None) -> dict:
        merged = {**endpoint.default_params, **endpoint.request_params_template}
        if params:
            merged.update(params)
        return merged

    @classmethod
    def _build_headers(
            cls,
            *,
            endpoint: APIEndpoint,
            credential: APICredential,
            request_data: dict | None,
            additional_headers: dict | None,
    ) -> dict:
        headers = {**endpoint.default_headers, **(additional_headers or {})}

        provider = endpoint.provider

        if not endpoint.requires_auth:
            return headers

        if provider.auth_type == APIProvider.AuthTypes.API_KEY:
            headers["X-API-Key"] = credential.api_key

        elif provider.auth_type in [APIProvider.AuthTypes.BEARER, APIProvider.AuthTypes.OAUTH2]:
            headers["Authorization"] = f"Bearer {credential.access_token}"

        elif provider.auth_type == APIProvider.AuthTypes.BASIC:
            token = base64.b64encode(
                f"{credential.api_key}:{credential.api_secret}".encode()
            ).decode()
            headers["Authorization"] = f"Basic {token}"

        elif provider.auth_type == APIProvider.AuthTypes.METROPOL:
            json_str = json.dumps(request_data or {})
            timestamp = timezone.now().strftime("%Y%m%d%H%M%S%f")
            raw = f"{credential.api_secret}{json_str}{credential.api_key}{timestamp}"
            hash_value = hashlib.sha256(raw.encode()).hexdigest()
            headers.update({
                "X-METROPOL-REST-API-KEY": credential.api_key,
                "X-METROPOL-REST-API-HASH": hash_value,
                "X-METROPOL-REST-API-TIMESTAMP": timestamp,
                "Content-Type": "application/json",
            })

        headers.update(credential.extra_headers or {})
        return headers

    @classmethod
    def _make_request_with_retry(
            cls,
            *,
            api_request: APIRequest,
            provider: APIProvider,
            **request_kwargs,
    ):
        retries = max(1, provider.retry_count)
        last_exc = None

        for attempt in range(1, retries + 1):
            APIRequestEvent.objects.create(
                api_request=api_request,
                action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT,
                message=f"Attempt {attempt} of {retries}",
            )

            try:
                response = requests.request(**request_kwargs)

                APIRequestEvent.objects.create(
                    api_request=api_request,
                    action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT_SUCCEEDED,
                    message=f"Attempt {attempt} succeeded",
                )

                return response

            except requests.Timeout as exc:
                last_exc = exc
                APIRequestEvent.objects.create(
                    api_request=api_request,
                    action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT_TIMEOUT,
                    message=f"Attempt {attempt} timed out",
                )
                if attempt < retries:
                    time.sleep(2 ** (attempt - 1))

            except Exception as exc:
                last_exc = exc
                APIRequestEvent.objects.create(
                    api_request=api_request,
                    action=APIRequestEvent.ActionChoices.REQUEST_ATTEMPT_FAILED,
                    message=f"Attempt {attempt} failed: {str(exc)}",
                )
                if attempt < retries:
                    time.sleep(2 ** (attempt - 1))

        raise last_exc

    @classmethod
    def _map_response(cls, endpoint: APIEndpoint, response_data: Any) -> dict:
        if not endpoint.response_mapping:
            return response_data
        mapped = {}
        for internal_key, api_path in endpoint.response_mapping.items():
            value = response_data
            for key in api_path.split('.'):
                if isinstance(value, dict):
                    value = value.get(key)
                else:
                    value = None
                    break
            mapped[internal_key] = value
        return mapped
