"""Checkout and payment flow: ties orders in the database to Razorpay.

Online payment, step by step:
1. start_checkout: the order is created as "Pending payment" and its stock is
   held for PAYMENT_HOLD_MINUTES. A Razorpay order is created for the total.
2. The customer pays in Razorpay Checkout (browser).
3. confirm_from_checkout (browser callback) and/or handle_webhook (Razorpay's
   server-to-server call) verify the signature and mark the order paid.
   Either one is enough; both together are safe.
4. expire_unpaid_orders runs every minute: pending orders past their window
   are checked with Razorpay once more, then released (stock and cart restored).
"""
import logging
import hashlib
import hmac
import json
import os
from urllib.parse import urlencode

from backend.core import database
from backend.services import notifications
from backend.services import razorpay_gateway as gateway
from backend.services import stock_alerts
from backend.services import twilio_messaging

log = logging.getLogger(__name__)

SHOP_NAME = "Fashion Shop"


def hold_minutes() -> int:
    try:
        return max(5, min(int(os.getenv("PAYMENT_HOLD_MINUTES", "15")), 60))
    except ValueError:
        return 15


def cod_enabled() -> bool:
    return os.getenv("COD_ENABLED", "true").strip().lower() in {"1", "true", "yes"}


def payment_config() -> dict:
    """What the storefront may offer."""
    return {"online_enabled": gateway.is_configured(), "cod_enabled": cod_enabled(),
            "test_mode": gateway.is_test_mode(), "hold_minutes": hold_minutes(),
            "order_updates_available": twilio_messaging.whatsapp_configured()
                                       or twilio_messaging.sms_configured()}


def _checkout_options(payment: dict) -> dict:
    """Values the browser passes to Razorpay Checkout. Contains no secrets."""
    return {
        "key_id": gateway.key_id(),
        "razorpay_order_id": payment["gateway_order_id"],
        "amount": payment["amount_paise"],
        "currency": payment["currency"],
        "name": SHOP_NAME,
        "description": f"Order {payment['order_number']}",
        "prefill": {"name": payment["customer_name"], "contact": payment["phone"]},
        "expires_at": payment["payment_expires_at"],
    }


def start_checkout(session_id, customer_name, phone, address, payment_method,
                   notify_opt_in=False, announce=True, customer_id=None):
    """Create the order; for online payment also create the Razorpay order.

    notify_opt_in: the customer agreed to order updates on WhatsApp/SMS.
    announce: send the "order placed" update for cash on delivery (the WhatsApp
    agent already tells the customer itself, so it passes False).
    Raises ValueError with a customer-safe message.
    """
    if payment_method == "online" and not gateway.is_configured():
        raise ValueError("Online payment is not available right now. Please choose cash on delivery.")
    if payment_method == "cod" and not cod_enabled():
        raise ValueError("Cash on delivery is not available. Please pay online.")

    order = database.create_order(session_id, customer_name, phone, address,
                                  payment_method=payment_method, hold_minutes=hold_minutes(),
                                  notify_opt_in=notify_opt_in, customer_id=customer_id)
    stock_alerts.check_stock()
    result = {k: order[k] for k in ("order_number", "total", "status", "payment_method",
                                    "payment_status", "payment_expires_at")}
    if payment_method == "cod":
        if announce:
            notifications.notify_order_status(order["order_number"])
        return result

    amount_paise = int(round(order["total"] * 100))
    try:
        razorpay_order = gateway.create_order(amount_paise, order["order_number"],
                                              {"order_number": order["order_number"]})
    except gateway.PaymentGatewayError as exc:
        log.warning("Razorpay order creation failed: %s", exc)
        database.release_unpaid_order(order["order_id"], "Could not create the Razorpay order")
        raise ValueError("Could not start the online payment. Your cart is back; please try again.") from exc

    database.attach_gateway_order(order["order_id"], "razorpay", razorpay_order["id"], amount_paise)
    result["payment"] = _checkout_options(database.get_payment(razorpay_order["id"]))
    return result


def checkout_options_for(order_number, session_id):
    """Reopen Razorpay Checkout for a pending order ("Pay now" button)."""
    payment = database.latest_payment_for_order(order_number)
    if not payment or payment["session_id"] != session_id:
        raise LookupError("Order not found.")
    if payment["order_status"] != database.PENDING_PAYMENT:
        raise ValueError(f"This order is no longer waiting for payment (status: {payment['order_status']}).")
    return _checkout_options(payment)


def _payment_link_secret() -> bytes:
    # A dedicated secret if set; otherwise one derived from the Razorpay key secret,
    # which never leaves the server either.
    secret = os.getenv("PAYMENT_LINK_SECRET", "").strip() or \
        hmac.new(os.getenv("RAZORPAY_KEY_SECRET", "").encode(), b"payment-link", hashlib.sha256).hexdigest()
    return secret.encode()


def payment_link_token(order_number: str) -> str:
    return hmac.new(_payment_link_secret(), order_number.encode(), hashlib.sha256).hexdigest()[:32]


def payment_link(order_number: str) -> str:
    """A link to this server's pay page for one order (used on WhatsApp). '' without PUBLIC_BASE_URL."""
    base = twilio_messaging.public_base_url()
    if not base:
        return ""
    return f"{base}/pay.html?" + urlencode({"order": order_number, "token": payment_link_token(order_number)})


def checkout_options_for_token(order_number, token):
    """Razorpay Checkout options for the pay page; the signed token replaces the browser session."""
    if not gateway.is_configured() or not hmac.compare_digest(payment_link_token(order_number), str(token or "")):
        raise LookupError("This payment link is not valid.")
    payment = database.latest_payment_for_order(order_number)
    if not payment:
        raise LookupError("This payment link is not valid.")
    if payment["order_status"] != database.PENDING_PAYMENT:
        raise ValueError(f"This order is no longer waiting for payment (status: {payment['order_status']}).")
    return {**_checkout_options(payment), "order_number": order_number, "total": payment["total"]}


def _after_payment(outcome: dict):
    """Tell the customer when a payment confirmed their order."""
    if outcome.get("outcome") == "confirmed":
        notifications.notify_order_status(outcome["order_number"])


def _public_result(outcome: dict) -> dict:
    order = database.get_order(outcome["order_number"]) if outcome.get("order_number") else None
    return {"outcome": outcome["outcome"], "order_number": outcome.get("order_number"),
            "status": order["status"] if order else None,
            "payment_status": order["payment_status"] if order else None}


def confirm_from_checkout(order_number, gateway_order_id, gateway_payment_id, signature):
    """Browser callback after Razorpay Checkout succeeds. Raises ValueError if it can't be trusted."""
    if not gateway.verify_payment_signature(gateway_order_id, gateway_payment_id, signature):
        raise ValueError("Payment could not be verified.")
    payment = database.get_payment(gateway_order_id)
    if not payment or payment["order_number"] != order_number:
        raise ValueError("Payment does not belong to this order.")
    outcome = database.mark_order_paid(gateway_order_id, gateway_payment_id)
    _after_payment(outcome)
    return _public_result(outcome)


def handle_webhook(raw_body: bytes, signature: str, event_id: str = ""):
    """Razorpay server-to-server notification. Raises PermissionError on a bad signature."""
    if not gateway.verify_webhook_signature(raw_body, signature):
        raise PermissionError("Invalid webhook signature.")
    if event_id and database.webhook_event_seen(event_id):
        return {"status": "duplicate"}
    data = json.loads(raw_body)
    event = data.get("event", "")
    entity = data.get("payload", {}).get("payment", {}).get("entity", {})
    result = {"status": "ignored", "event": event}
    if event in {"payment.captured", "order.paid"} and entity.get("order_id"):
        outcome = database.mark_order_paid(entity["order_id"], entity.get("id", ""))
        _after_payment(outcome)
        result = {"status": "processed", "event": event, **outcome}
    elif event == "payment.failed" and entity.get("order_id"):
        database.record_failed_attempt(entity["order_id"], entity.get("id", ""),
                                       entity.get("error_description") or "Payment failed")
        result = {"status": "processed", "event": event}
    # Recorded after processing: if processing crashed, Razorpay's retry runs it again.
    if event_id:
        database.record_webhook_event(event_id, event)
    return result


def expire_unpaid_orders(now_iso=None):
    """Release pending online orders whose payment window has passed.

    Asks Razorpay first, so a payment whose webhook never arrived (common when
    developing without a public URL) still confirms the order.
    """
    counts = {"confirmed": 0, "released": 0, "skipped": 0}
    for order in database.expired_unpaid_orders(now_iso):
        if order["gateway_order_id"] and gateway.is_configured():
            try:
                captured = gateway.fetch_captured_payment(order["gateway_order_id"])
            except gateway.PaymentGatewayError as exc:
                log.warning("Could not check payment before expiry; will retry: %s", exc)
                counts["skipped"] += 1
                continue
            if captured:
                _after_payment(database.mark_order_paid(order["gateway_order_id"], captured["id"]))
                counts["confirmed"] += 1
                continue
        if database.release_unpaid_order(order["order_id"], "Payment window expired"):
            counts["released"] += 1
            stock_alerts.check_stock()
            notifications.notify_order_status(order["order_number"])
    return counts
