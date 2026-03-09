from django.core.validators import URLValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from base.models import BaseModel, GenericBaseModel


class CurrencyChoices(models.TextChoices):
    KES = 'KES', 'Kenyan Shilling'
    USD = 'USD', 'US Dollar'
    EUR = 'EUR', 'Euro'
    GBP = 'GBP', 'British Pound'
    UGX = 'UGX', 'Ugandan Shilling'
    TZS = 'TZS', 'Tanzanian Shilling'


class System(GenericBaseModel):
    webhook_url = models.URLField(blank=True, null=True, validators=[URLValidator()])
    webhook_signing_enabled = models.BooleanField(default=False)
    webhook_secret = models.CharField(max_length=255, blank=True)

    allowed_ips = models.JSONField(default=list, blank=True)
    api_key = models.CharField(max_length=255, unique=True)

    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ('name',)

    def __str__(self):
        return f"{self.name} - {'Active' if self.is_active else 'Inactive'}"

    def save(self, *args, **kwargs):
        import secrets
        if not self.api_key:
            self.api_key = secrets.token_hex(32)
        super().save(*args, **kwargs)


class APIProvider(GenericBaseModel):
    class AuthTypes(models.TextChoices):
        NONE = 'none', 'No Authentication'
        API_KEY = 'api_key', 'API Key'
        BEARER = 'bearer', 'Bearer Token'
        BASIC = 'basic', 'Basic Auth'
        OAUTH2 = 'oauth2', 'OAuth 2.0'
        METROPOL = 'metropol', 'Metropol Auth'
        CUSTOM = 'custom', 'Custom Headers'

    slug = models.SlugField(unique=True)
    base_url = models.URLField(validators=[URLValidator()])
    auth_type = models.CharField(max_length=20, choices=AuthTypes.choices, default=AuthTypes.NONE)
    token_url = models.URLField(blank=True)
    token_method = models.CharField(max_length=10, default='POST')
    token_request_template = models.JSONField(default=dict, blank=True)
    token_response_mapping = models.JSONField(default=dict, blank=True)
    timeout = models.IntegerField(default=30)
    retry_count = models.IntegerField(default=3)
    rate_limit = models.IntegerField(null=True, blank=True)
    documentation_url = models.URLField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class SystemAPIProvider(BaseModel):
    system = models.ForeignKey(System, on_delete=models.CASCADE)
    provider = models.ForeignKey(APIProvider, on_delete=models.CASCADE)

    retry_count_override = models.IntegerField(null=True, blank=True)
    base_url_override = models.URLField(null=True, blank=True)
    timeout_override = models.IntegerField(null=True, blank=True)
    rate_limit_override = models.IntegerField(null=True, blank=True)

    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ['system', 'provider']
        ordering = ['system', 'provider']

    def __str__(self):
        return f'{self.system.name} - {self.provider.name}'


class APICredential(BaseModel):
    provider = models.ForeignKey(
        APIProvider,
        on_delete=models.CASCADE,
        related_name='credentials'
    )

    system = models.ForeignKey(
        System,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text='Null means provider default credential'
    )

    api_key = models.TextField(blank=True)
    api_secret = models.TextField(blank=True)
    access_token = models.TextField(blank=True)
    refresh_token = models.TextField(blank=True)

    extra_headers = models.JSONField(default=dict, blank=True)
    extra_params = models.JSONField(default=dict, blank=True)

    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['provider', 'system', '-date_created']
        indexes = [
            models.Index(fields=['provider', 'system', 'is_active']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['provider', 'system'],
                condition=models.Q(is_active=True),
                name='unique_active_credential_per_scope'
            )
        ]

    def __str__(self):
        scope = self.system.name if self.system else 'DEFAULT'
        return f'{self.provider.name} - {scope}'


class APIEndpoint(GenericBaseModel):
    class MethodChoices(models.TextChoices):
        GET = 'GET'
        POST = 'POST'
        PUT = 'PUT'
        PATCH = 'PATCH'
        DELETE = 'DELETE'

    provider = models.ForeignKey(APIProvider, on_delete=models.CASCADE, related_name='endpoints')
    slug = models.SlugField()
    path = models.CharField(max_length=500)

    method = models.CharField(max_length=10, choices=MethodChoices.choices)
    default_headers = models.JSONField(default=dict, blank=True)
    default_params = models.JSONField(default=dict, blank=True)

    request_body_template = models.JSONField(default=dict, blank=True)
    request_params_template = models.JSONField(default=dict, blank=True)
    response_mapping = models.JSONField(default=dict, blank=True)

    success_status_codes = models.JSONField(default=list, blank=True)
    cache_duration = models.IntegerField(null=True, blank=True)

    requires_auth = models.BooleanField(default=True)

    requires_payment = models.BooleanField(default=False)
    payment_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text="Fixed amount required if requires payment"
    )
    currency = models.CharField(
        max_length=3,
        choices=CurrencyChoices.choices,
        default=CurrencyChoices.KES,
        verbose_name='Currency'
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ['provider', 'slug']
        ordering = ['provider', 'name']

    def __str__(self):
        return f'{self.provider.name} - {self.name}'


class APIRequest(BaseModel):
    class StatusChoices(models.TextChoices):
        PENDING = 'pending', 'Pending'
        QUEUED = 'queued', 'Queued'
        PAYMENT_PENDING = 'payment_pending', 'Payment Pending'
        IN_PROGRESS = 'in_progress', 'In Progress'
        SUCCESS = 'success', 'Success'
        FAILED = 'failed', 'Failed'
        TIMEOUT = 'timeout', 'Timeout'
        RATE_LIMITED = 'rate_limited', 'Rate Limited'

    system = models.ForeignKey(System, on_delete=models.CASCADE)
    endpoint = models.ForeignKey(APIEndpoint, on_delete=models.CASCADE, related_name='requests')

    idempotency_key = models.CharField(max_length=255)
    external_reference = models.CharField(
        max_length=150,
        blank=True,
        null=True,
        verbose_name=_('External Reference'),
        help_text=_('System-specific identifier for the entity associated with the request.')
    )

    request_url = models.URLField()
    request_method = models.CharField(max_length=10)
    request_headers = models.JSONField(default=dict)
    final_request_headers = models.JSONField(default=dict)
    request_body = models.JSONField(null=True, blank=True)
    request_params = models.JSONField(default=dict)

    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.PENDING
    )

    status_code = models.IntegerField(null=True, blank=True)
    response_body = models.JSONField(null=True, blank=True)
    response_headers = models.JSONField(default=dict)
    error_message = models.TextField(blank=True)
    duration_ms = models.IntegerField(null=True, blank=True)

    class Meta:
        ordering = ['-date_created']
        indexes = [
            models.Index(fields=['status', '-date_created']),
            models.Index(fields=['endpoint', '-date_created']),
        ]

    def __str__(self):
        return f'{self.endpoint} - {self.status}'


class APIRequestEvent(BaseModel):
    class ActionChoices(models.TextChoices):
        REQUEST_CREATED = 'request_created', 'Request Created'
        REQUEST_QUEUED = 'request_queued', 'Request Queued'
        REQUEST_DEQUEUED = 'request_dequeued', 'Request Dequeued'
        REQUEST_ATTEMPT = 'request_attempt', 'Request Attempt'
        REQUEST_ATTEMPT_SUCCEEDED = 'request_attempt_succeeded', 'Request Attempt Succeeded'
        REQUEST_ATTEMPT_FAILED = 'request_attempt_failed', 'Request Attempt Failed'
        REQUEST_ATTEMPT_TIMEOUT = 'request_attempt_timeout', 'Request Attempt Timeout'
        RATE_LIMITED = 'rate_limited', 'Rate Limited'
        REQUEST_RETRIED = 'request_retried', 'Request Retried'

    api_request = models.ForeignKey(
        APIRequest,
        on_delete=models.CASCADE,
        related_name='events'
    )

    action = models.CharField(max_length=50, choices=ActionChoices.choices)
    message = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['date_created']
        indexes = [
            models.Index(fields=['api_request', 'date_created']),
            models.Index(fields=['action']),
        ]

    def __str__(self):
        return f'{self.api_request.id} - {self.action}'


class WebhookEndpoint(GenericBaseModel):
    provider = models.ForeignKey(APIProvider, on_delete=models.CASCADE, related_name='webhooks')
    name = models.CharField(max_length=100)
    slug = models.SlugField(unique=True)

    secret_key = models.CharField(max_length=255, blank=True)
    verify_signature = models.BooleanField(default=False)
    allowed_ips = models.JSONField(default=list, blank=True)

    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ['provider', 'slug']
        ordering = ['provider', 'name']

    def __str__(self):
        return f'{self.provider.name} - {self.name}'


class WebhookLog(BaseModel):
    class StatusChoices(models.TextChoices):
        RECEIVED = 'received'
        PROCESSING = 'processing'
        PROCESSED = 'processed'
        FAILED = 'failed'
        IGNORED = 'ignored'

    webhook = models.ForeignKey(WebhookEndpoint, on_delete=models.CASCADE, related_name='logs')

    headers = models.JSONField(default=dict)
    body = models.JSONField()
    ip_address = models.GenericIPAddressField()

    status = models.CharField(max_length=20, choices=StatusChoices.choices)
    error_message = models.TextField(blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-date_created']
        indexes = [
            models.Index(fields=['webhook', '-date_created']),
            models.Index(fields=['status']),
        ]

    def __str__(self):
        return f'{self.webhook.name} - {self.status}'


class Payment(BaseModel):
    class StatusChoices(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PROCESSING = 'processing', 'Processing'
        SUCCESS = 'success', 'Success'
        FAILED = 'failed', 'Failed'
        REVERSED = 'reversed', 'Reversed'
        REFUNDED = 'refunded', 'Refunded'

    api_request = models.ForeignKey(APIRequest, on_delete=models.CASCADE, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(
        max_length=3,
        choices=CurrencyChoices.choices,
        default=CurrencyChoices.KES,
        verbose_name='Currency'
    )
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.PENDING
    )

