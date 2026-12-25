"""Razorpay API client: create payment orders, check payments, verify signatures.

Talks to the Razorpay REST API directly (https://api.razorpay.com/v1). Keys are
read from .env at call time. Use test-mode keys (rzp_test_...) until the shop
is ready to take real money.
"""
import hashlib
import hmac
import os

import requests

API_BASE = "https://api.razorpay.com/v1"
TIMEOUT_SECONDS = 15


class PaymentGatewayError(Exception):
    """Razorpay could not be reached or refused the request."""


def key_id() -> str:
    return os.getenv("RAZORPAY_KEY_ID", "").strip()


def _key_secret() -> str:
    return os.getenv("RAZORPAY_KEY_SECRET", "").strip()


def _webhook_secret() -> str:
    return os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip()


def is_configured() -> bool:
    return bool(key_id() and _key_secret())


def is_test_mode() -> bool:
    return key_id().startswith("rzp_test_")


def _request(method, path, **kwargs):
    if not is_configured():
        raise PaymentGatewayError("Razorpay keys are not set in .env.")
    try:
        response = requests.request(method, API_BASE + path, auth=(key_id(), _key_secret()),
                                    timeout=TIMEOUT_SECONDS, **kwargs)
    except requests.RequestException as exc:
        raise PaymentGatewayError(f"Could not reach Razorpay: {type(exc).__name__}") from exc
    if response.status_code >= 400:
        # Razorpay error bodies describe the problem but never contain the secret.
        raise PaymentGatewayError(f"Razorpay error {response.status_code}: {response.text[:300]}")
    return response.json()


def create_order(amount_paise: int, receipt: str, notes: dict = None) -> dict:
    """Create a Razorpay order. The customer pays against its id in Razorpay Checkout."""
    return _request("POST", "/orders", json={
        "amount": int(amount_paise), "currency": "INR",
        "receipt": receipt[:40], "notes": notes or {},
    })


def fetch_captured_payment(gateway_order_id: str):
    """The captured payment for a Razorpay order, or None if it has not been paid."""
    data = _request("GET", f"/orders/{gateway_order_id}/payments")
    return next((p for p in data.get("items", []) if p.get("status") == "captured"), None)


def _hmac_hex(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify_payment_signature(gateway_order_id: str, gateway_payment_id: str, signature: str) -> bool:
    """Check the signature Razorpay Checkout returns after a successful payment.

    Signature = HMAC-SHA256(order_id + "|" + payment_id, key secret).
    """
    if not (_key_secret() and gateway_order_id and gateway_payment_id and signature):
        return False
    expected = _hmac_hex(_key_secret(), f"{gateway_order_id}|{gateway_payment_id}".encode())
    return hmac.compare_digest(expected, str(signature))


def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    """Check X-Razorpay-Signature = HMAC-SHA256(raw request body, webhook secret)."""
    if not (_webhook_secret() and signature):
        return False
    return hmac.compare_digest(_hmac_hex(_webhook_secret(), raw_body), str(signature))
