from datetime import timedelta

import requests
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import APIProvider, APICredential


class APIAuthService:
    @classmethod
    def ensure_authenticated(
        cls,
        *,
        provider: APIProvider,
        credential: APICredential
    ) -> APICredential:
        if provider.auth_type != APIProvider.AuthTypes.OAUTH2:
            return credential

        # Use cached access token if valid
        if credential.access_token and not cls._is_expired(credential):
            return credential

        # Try refresh token if available
        if credential.refresh_token:
            try:
                return cls._refresh_token(provider, credential)
            except ValidationError:
                pass

        # Fallback to full auth
        return cls._full_auth(provider, credential)

    @classmethod
    def _refresh_token(cls, provider: APIProvider, credential: APICredential) -> APICredential:
        if not provider.token_url:
            raise ValidationError(
                f"OAuth2 provider '{provider.slug}' missing token_url configuration."
            )

        payload = {
            **provider.token_request_template,
            "client_id": credential.api_key,
            "client_secret": credential.api_secret,
            "refresh_token": credential.refresh_token,
            "grant_type": "refresh_token",
        }

        response = requests.request(
            method=provider.token_method or "POST",
            url=provider.token_url,
            data=payload,
            timeout=provider.timeout,
        )

        if response.status_code >= 400:
            raise ValidationError("Refresh token failed.")

        cls._update_credential_from_response(provider, credential, response.json())
        return credential

    @classmethod
    def _full_auth(cls, provider: APIProvider, credential: APICredential) -> APICredential:
        if not provider.token_url:
            raise ValidationError(
                f"OAuth2 provider '{provider.slug}' missing token_url configuration."
            )

        payload = {
            **provider.token_request_template,
            "client_id": credential.api_key,
            "client_secret": credential.api_secret,
        }

        response = requests.request(
            method=provider.token_method or "POST",
            url=provider.token_url,
            data=payload,
            timeout=provider.timeout,
        )

        if response.status_code >= 400:
            raise ValidationError("Full auth token request failed.")

        cls._update_credential_from_response(provider, credential, response.json())
        return credential

    @classmethod
    def _update_credential_from_response(cls, provider: APIProvider, credential: APICredential, token_data: dict):
        mapping = provider.token_response_mapping or {}

        credential.access_token = token_data.get(
            mapping.get("access_token", "access_token")
        )

        expires_in = token_data.get(
            mapping.get("expires_in", "expires_in")
        )
        if expires_in:
            credential.expires_at = timezone.now() + timedelta(seconds=int(expires_in))

        if mapping.get("refresh_token") and token_data.get(mapping["refresh_token"]):
            credential.refresh_token = token_data.get(mapping["refresh_token"])

        credential.save(update_fields=["access_token", "refresh_token", "expires_at"])

    @staticmethod
    def _is_expired(credential: APICredential) -> bool:
        return credential.expires_at and credential.expires_at <= timezone.now()
