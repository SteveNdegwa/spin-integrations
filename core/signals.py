from django.db.models.signals import pre_save, post_save
from django.dispatch import receiver

from core.models import APIRequest
from core.services.api_request_service import APIRequestService

TERMINAL_STATUSES = {
    APIRequest.StatusChoices.SUCCESS,
    APIRequest.StatusChoices.FAILED,
    APIRequest.StatusChoices.TIMEOUT,
    APIRequest.StatusChoices.PAYMENT_PENDING,
    APIRequest.StatusChoices.RATE_LIMITED,
}


@receiver(pre_save, sender=APIRequest)
def cache_previous_status(sender, instance: APIRequest, **kwargs):
    if instance.pk:
        previous = APIRequest.objects.filter(pk=instance.pk).values('status').first()
        instance._previous_status = previous['status'] if previous else None

@receiver(post_save, sender=APIRequest)
def notify_system_api_request_terminal_state(sender, instance: APIRequest, **kwargs):
    if getattr(instance, '_previous_status', None) != instance.status and instance.status in TERMINAL_STATUSES:
        APIRequestService.notify_system_on_terminal_state(instance)
