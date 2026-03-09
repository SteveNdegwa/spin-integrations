from typing import Tuple

from core.models import APIRequest, Payment


class APIPaymentService:
    @classmethod
    def check_payment_status(cls, api_request: APIRequest) -> Tuple[bool, str]:
        last_payment = Payment.objects.filter(api_request=api_request).order_by('date_created').last()
        payment_initiated = bool(last_payment)
        status = last_payment.status if last_payment else None
        return payment_initiated, status


    @classmethod
    def initiate_payment(cls, api_request: APIRequest) -> None:
        pass

