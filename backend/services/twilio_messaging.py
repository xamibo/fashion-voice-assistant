"""Twilio messaging: send WhatsApp/SMS, download media, check webhook signatures.

Settings are read from .env at call time:
    TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN   account credentials
    TWILIO_WHATSAPP_FROM                    e.g. whatsapp:+14155238886 (sandbox) or your number
    TWILIO_SMS_FROM                         optional SMS sender for the fallback
    TWILIO_WHATSAPP_TEMPLATE_SID            optional approved template (HX...) for updates sent
                                            more than 24 h after the customer's last message
    PUBLIC_BASE_URL                         public https address of this server
"""
import os
import re

import requests

DEFAULT_COUNTRY_CODE = "91"
MAX_WHATSAPP_CHARS = 1500     # Twilio's limit is 1600; leave room


class MessagingError(Exception):
    """Twilio refused or could not be reached."""


def _env(name):
    return os.getenv(name, "").strip()


def public_base_url() -> str:
    # TWILIO_PUBLIC_BASE_URL is the older name of this setting.
    return (_env("PUBLIC_BASE_URL") or _env("TWILIO_PUBLIC_BASE_URL")).rstrip("/")


def is_configured() -> bool:
    return bool(_env("TWILIO_ACCOUNT_SID") and _env("TWILIO_AUTH_TOKEN"))


def whatsapp_configured() -> bool:
    return is_configured() and bool(_env("TWILIO_WHATSAPP_FROM"))


def sms_configured() -> bool:
    return is_configured() and bool(_env("TWILIO_SMS_FROM"))


def whatsapp_template_sid() -> str:
    return _env("TWILIO_WHATSAPP_TEMPLATE_SID")


def to_e164(phone) -> str:
    """'+91 98765-43210', '09876543210', '9876543210' -> '+919876543210'. '' if not a phone number."""
    raw = str(phone or "").strip()
    if raw.lower().startswith("whatsapp:"):
        raw = raw[9:]
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        result = "+" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        result = "+" + DEFAULT_COUNTRY_CODE + digits[1:]
    elif len(digits) == 10:
        result = "+" + DEFAULT_COUNTRY_CODE + digits
    else:
        result = "+" + digits
    return result if re.fullmatch(r"\+[1-9]\d{7,14}", result) else ""


def absolute_url(path_or_url: str) -> str:
    """Media must be public for WhatsApp: '/products/x.jpg' -> 'https://host/products/x.jpg'."""
    value = str(path_or_url or "").strip()
    if value.lower().startswith(("https://", "http://")):
        return value
    if value.startswith("/") and public_base_url():
        return public_base_url() + value
    return ""


def split_message(text: str, limit: int = MAX_WHATSAPP_CHARS) -> list:
    """Split a long reply at paragraph or line breaks so each part fits one message."""
    text = (text or "").strip()
    parts = []
    while len(text) > limit:
        cut = max(text.rfind("\n", 0, limit), text.rfind(". ", 0, limit) + 1)
        cut = cut if cut > limit // 3 else limit
        parts.append(text[:cut].strip())
        text = text[cut:].strip()
    return parts + ([text] if text else [])


def _client():
    if not is_configured():
        raise MessagingError("Twilio credentials are not set in .env.")
    from twilio.rest import Client
    return Client(_env("TWILIO_ACCOUNT_SID"), _env("TWILIO_AUTH_TOKEN"))


def _create(**kwargs) -> str:
    from twilio.base.exceptions import TwilioException
    try:
        return _client().messages.create(**kwargs).sid
    except TwilioException as exc:
        raise MessagingError(f"Twilio error: {exc}") from exc
    except requests.RequestException as exc:
        raise MessagingError(f"Could not reach Twilio: {type(exc).__name__}") from exc


def send_whatsapp(to: str, body: str = "", media_url: str = "") -> str:
    """Free-form WhatsApp message. Allowed only within 24 h of the customer's last message."""
    if not whatsapp_configured():
        raise MessagingError("TWILIO_WHATSAPP_FROM is not set.")
    kwargs = {"from_": _env("TWILIO_WHATSAPP_FROM"), "to": "whatsapp:" + to_e164(to), "body": body}
    if media_url:
        kwargs["media_url"] = [media_url]
    return _create(**kwargs)


def send_whatsapp_template(to: str, variables: dict) -> str:
    """Approved template message (any time, e.g. a shipping update days later)."""
    import json
    if not (whatsapp_configured() and whatsapp_template_sid()):
        raise MessagingError("No WhatsApp template is configured.")
    return _create(from_=_env("TWILIO_WHATSAPP_FROM"), to="whatsapp:" + to_e164(to),
                   content_sid=whatsapp_template_sid(), content_variables=json.dumps(variables))


def send_sms(to: str, body: str) -> str:
    if not sms_configured():
        raise MessagingError("TWILIO_SMS_FROM is not set.")
    return _create(from_=_env("TWILIO_SMS_FROM"), to=to_e164(to), body=body)


def download_media(url: str, max_bytes: int = 20 * 1024 * 1024) -> bytes:
    """Fetch a media file a customer sent (Twilio media URLs need the account credentials)."""
    try:
        response = requests.get(url, auth=(_env("TWILIO_ACCOUNT_SID"), _env("TWILIO_AUTH_TOKEN")),
                                timeout=30)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise MessagingError(f"Could not download media: {type(exc).__name__}") from exc
    if len(response.content) > max_bytes:
        raise MessagingError("Media file is too large.")
    return response.content


def webhook_url(request) -> str:
    """The URL Twilio signed. Behind a tunnel or proxy the server sees http://127.0.0.1...,
    so when PUBLIC_BASE_URL is set the public address is rebuilt from it."""
    base = public_base_url()
    if not base:
        return str(request.url)
    query = f"?{request.url.query}" if request.url.query else ""
    return base + request.url.path + query


def signature_is_valid(url: str, params: dict, signature: str) -> bool:
    """True if the X-Twilio-Signature matches. Without TWILIO_AUTH_TOKEN, checks are skipped
    (local testing only: set the token before exposing the server)."""
    token = _env("TWILIO_AUTH_TOKEN")
    if not token:
        return True
    from twilio.request_validator import RequestValidator
    return RequestValidator(token).validate(url, params, signature or "")


# ------------------------------ TWILIO VERIFY -------------------------------
# Sign-in codes: with TWILIO_VERIFY_SERVICE_SID set, Twilio creates, sends (SMS) and
# checks the code, with its own fraud and rate protection.

def _verify():
    return _client().verify.v2.services(_env("TWILIO_VERIFY_SERVICE_SID"))


def verify_start(phone: str, channel: str = "sms"):
    from twilio.base.exceptions import TwilioException
    try:
        _verify().verifications.create(to=to_e164(phone), channel=channel)
    except (TwilioException, requests.RequestException) as exc:
        raise MessagingError(f"Twilio Verify error: {type(exc).__name__}") from exc


def verify_check(phone: str, code: str) -> bool:
    from twilio.base.exceptions import TwilioException
    try:
        result = _verify().verification_checks.create(to=to_e164(phone), code=code)
    except (TwilioException, requests.RequestException):
        return False          # expired or already-used verifications raise a 404
    return result.status == "approved"
