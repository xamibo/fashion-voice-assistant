"""Order update messages to customers (WhatsApp, with SMS as a fallback).

Rules:
- Only for orders whose customer opted in (checkbox at web checkout, or ordering on WhatsApp).
- Never to a number that sent STOP on WhatsApp.
- Each (order, event) is sent at most once (database UNIQUE constraint).
- WhatsApp allows free-form messages only within 24 h of the customer's last
  message; after that an approved template is needed (TWILIO_WHATSAPP_TEMPLATE_SID).
  If neither works, SMS is used when TWILIO_SMS_FROM is set; otherwise the
  notification is recorded as skipped with the reason.
- Sending happens in a background thread, so order updates never wait for Twilio.
  Every attempt is recorded in the notifications table (admin dashboard).
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from backend.core import database
from backend.services import twilio_messaging as messaging

log = logging.getLogger(__name__)

WHATSAPP_WINDOW = timedelta(hours=24)
SHOP_NAME = "Fashion Shop"

# Order status -> notification event. Statuses not listed (e.g. Packed) send nothing.
EVENT_FOR_STATUS = {
    "Received": "order_received",
    "Confirmed": "order_confirmed",
    "Shipped": "order_shipped",
    "Delivered": "order_delivered",
    "Cancelled": "order_cancelled",
    database.PAYMENT_FAILED: "payment_failed",
}

run_in_background = True          # tests set this to False to send synchronously
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="notify")


def message_for(event: str, order: dict) -> str:
    number, total = order["order_number"], f"₹{order['total']:.0f}"
    if event == "order_received":
        cod = " Pay cash on delivery." if order.get("payment_method") == "cod" else ""
        return f"{SHOP_NAME}: your order {number} ({total}) is placed.{cod} We'll message you when it ships."
    if event == "order_confirmed":
        paid = "Payment received. " if order.get("payment_status") == "paid" else ""
        return f"{SHOP_NAME}: {paid}Your order {number} ({total}) is confirmed."
    if event == "order_shipped":
        return f"{SHOP_NAME}: your order {number} has shipped. It should reach you in 2 to 4 business days."
    if event == "order_delivered":
        return f"{SHOP_NAME}: your order {number} was delivered. Thank you for shopping with us!"
    if event == "order_cancelled":
        refund = " Your payment will be refunded." if order.get("payment_status") == "refund_due" else ""
        return f"{SHOP_NAME}: your order {number} was cancelled.{refund}"
    if event == "payment_failed":
        return (f"{SHOP_NAME}: we did not receive payment for order {number}, so it was cancelled. "
                f"The items are back in your cart if you want to try again.")
    return f"{SHOP_NAME}: update on your order {number}: {order['status']}."


def _within_whatsapp_window(contact) -> bool:
    if not contact or not contact.get("last_inbound_at"):
        return False
    last = datetime.fromisoformat(contact["last_inbound_at"])
    return datetime.now(timezone.utc) - last < WHATSAPP_WINDOW


def send_to_customer(recipient: str, body: str, template_variables: dict = None):
    """Send one message by the best allowed route. Returns (status, channel, provider_id, error).

    status is sent, skipped (nothing could be sent: not configured, STOP, outside the
    24 h window) or failed (Twilio refused or was unreachable).
    """
    recipient = messaging.to_e164(recipient)
    if not recipient:
        return "skipped", "", "", "Not a valid phone number"
    contact = database.whatsapp_contact(recipient)
    if contact and contact["opted_out"]:
        return "skipped", "", "", "Customer sent STOP on WhatsApp"

    errors = []
    if messaging.whatsapp_configured():
        try:
            if _within_whatsapp_window(contact):
                return "sent", "whatsapp", messaging.send_whatsapp(recipient, body), ""
            if template_variables and messaging.whatsapp_template_sid():
                sid = messaging.send_whatsapp_template(recipient, template_variables)
                return "sent", "whatsapp_template", sid, ""
            errors.append("WhatsApp: outside the 24 h window and no template configured")
        except messaging.MessagingError as exc:
            errors.append(f"WhatsApp: {exc}")
    if messaging.sms_configured():
        try:
            return "sent", "sms", messaging.send_sms(recipient, body), ""
        except messaging.MessagingError as exc:
            errors.append(f"SMS: {exc}")
    if not errors:
        errors.append("No WhatsApp or SMS sender configured")
    sent_nothing = all("configured" in e or "outside" in e for e in errors)
    return ("skipped" if sent_nothing else "failed"), "", "", "; ".join(errors)


def deliver(order_number: str, event: str) -> str:
    """Send one order notification now. Returns the recorded status (or not_opted_in / duplicate)."""
    order = database.get_order(order_number)
    if not order or not order.get("notify_opt_in"):
        return "not_opted_in"
    notification_id = database.claim_notification(order["id"], event)
    if notification_id is None:
        return "duplicate"
    body = message_for(event, order)
    status, channel, provider_id, error = send_to_customer(
        order["phone"], body, {"1": order["order_number"], "2": order["status"]})
    database.finish_notification(notification_id, status, channel, messaging.to_e164(order["phone"]),
                                 body, provider_id, error)
    return status


def submit(function, *args):
    """Run a sending job in the background (or now, in tests)."""
    if run_in_background:
        _executor.submit(_safe_run, function, *args)
    else:
        function(*args)


def _safe_run(function, *args):
    try:
        function(*args)
    except Exception as exc:     # a background failure must never crash anything
        log.warning("Notification failed: %s", repr(exc))
def notify_order_status(order_number: str):
    """Queue the notification for the order's current status (if that status has one)."""
    order = database.get_order(order_number)
    event = EVENT_FOR_STATUS.get(order["status"]) if order else None
    if not event or not order.get("notify_opt_in"):
        return
    submit(deliver, order_number, event)
