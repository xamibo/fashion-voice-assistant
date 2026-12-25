"""Online payment endpoints (Razorpay)."""
from fastapi import APIRouter, HTTPException, Request

from backend.schemas import VerifyPaymentRequest
from backend.services import payments

router = APIRouter(tags=["payments"])


@router.get("/api/payments/config")
def payment_config():
    """Which payment methods the storefront should offer."""
    return payments.payment_config()


@router.get("/api/payments/{order_number}/options")
def checkout_options(order_number: str, session_id: str):
    """Razorpay Checkout options to retry payment for a pending order from the same browser."""
    try:
        return payments.checkout_options_for(order_number, session_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/payments/{order_number}/link-options")
def link_checkout_options(order_number: str, token: str):
    """Razorpay Checkout options for the pay page opened from a WhatsApp payment link."""
    try:
        return payments.checkout_options_for_token(order_number, token)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/api/payments/verify")
def verify_payment(payload: VerifyPaymentRequest):
    """Called by the browser after Razorpay Checkout reports success."""
    try:
        return payments.confirm_from_checkout(
            payload.order_number, payload.razorpay_order_id,
            payload.razorpay_payment_id, payload.razorpay_signature)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/payments/webhook")
async def razorpay_webhook(request: Request):
    """Razorpay calls this for payment.captured, order.paid and payment.failed.

    The signature is checked on the raw body, before the JSON is parsed.
    """
    raw_body = await request.body()
    try:
        return payments.handle_webhook(
            raw_body,
            request.headers.get("X-Razorpay-Signature", ""),
            request.headers.get("X-Razorpay-Event-Id", ""),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
