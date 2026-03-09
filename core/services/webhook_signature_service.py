import hmac
import hashlib
import time
from typing import Dict


class WebhookSignatureService:

    SIGNATURE_HEADER = "X-Signature"
    TIMESTAMP_HEADER = "X-Signature-Timestamp"
    SIGNATURE_PREFIX = "sha256="
    DEFAULT_TOLERANCE_SECONDS = 300

    @classmethod
    def sign(
        cls,
        *,
        payload: bytes,
        secret: str,
        timestamp: int | None = None,
    ) -> Dict[str, str]:
        ts = timestamp or int(time.time())

        message = b".".join([
            str(ts).encode(),
            payload,
        ])

        signature = hmac.new(
            key=secret.encode(),
            msg=message,
            digestmod=hashlib.sha256,
        ).hexdigest()

        return {
            cls.SIGNATURE_HEADER: f"{cls.SIGNATURE_PREFIX}{signature}",
            cls.TIMESTAMP_HEADER: str(ts),
        }

    @classmethod
    def verify(
        cls,
        *,
        payload: bytes,
        headers: Dict[str, str],
        secret: str,
        tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
    ) -> bool:
        normalized_headers = {
            k.lower(): v for k, v in headers.items()
        }

        signature = normalized_headers.get(cls.SIGNATURE_HEADER.lower())
        timestamp = normalized_headers.get(cls.TIMESTAMP_HEADER.lower())

        if not signature or not timestamp:
            return False

        if not signature.startswith(cls.SIGNATURE_PREFIX):
            return False

        try:
            timestamp_int = int(timestamp)
        except ValueError:
            return False

        if abs(time.time() - timestamp_int) > tolerance_seconds:
            return False

        message = b".".join([
            timestamp.encode(),
            payload,
        ])

        expected_signature = hmac.new(
            key=secret.encode(),
            msg=message,
            digestmod=hashlib.sha256,
        ).hexdigest()

        return hmac.compare_digest(
            expected_signature,
            signature[len(cls.SIGNATURE_PREFIX):],
        )
