import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name='spin_integrations.queue_api_request')
def queue_api_request(api_request_id: str) -> dict:
    try:
        from core.services.api_request_service import APIRequestService
        APIRequestService.queue_api_request(api_request_id)
        return {
            "success": True,
            "request_id": api_request_id,
        }
    except Exception as e:
        logger.error(f"Error queuing API request {api_request_id}: {e}")
        return {
            "success": False,
            "request_id": api_request_id,
            "error": str(e),
        }


@shared_task(name='spin_integrations.execute_api_request')
def execute_api_request(api_request_id: str) -> dict:
    try:
        from core.services.api_request_service import APIRequestService
        api_request = APIRequestService.execute_api_request(api_request_id)
        return {
            "success": True,
            "request_id": api_request_id,
            "status": api_request.status,
        }
    except Exception as e:
        logger.error(f"Error executing API request {api_request_id}: {e}")
        return {
            "success": False,
            "request_id": api_request_id,
            "error": str(e),
        }
