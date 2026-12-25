"""WhatsApp conversations: the same shopping assistant as the website, over Twilio.

Each customer's WhatsApp number is their session (chat history and cart). Runs
in the background after the webhook has answered Twilio, because an agent
reply can take longer than Twilio's 15-second webhook timeout.
"""
import logging
import tempfile
from pathlib import Path

from backend.ai import speech
from backend.ai.assistant import handle_turn
from backend.core import database
from backend.services import twilio_messaging as messaging

log = logging.getLogger(__name__)

STOP_WORDS = {"STOP", "UNSUBSCRIBE", "STOPALL", "CANCEL", "END", "QUIT"}
START_WORDS = {"START", "SUBSCRIBE", "UNSTOP"}
MAX_PRODUCT_PHOTOS = 3
AUDIO_SUFFIXES = {"audio/ogg": ".ogg", "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/amr": ".amr",
                  "audio/aac": ".aac", "audio/wav": ".wav"}


def session_for(phone: str) -> str:
    return "wa:" + phone


def _reply(phone: str, text: str):
    for part in messaging.split_message(text):
        messaging.send_whatsapp(phone, part)


def _product_caption(p: dict) -> str:
    return f"{p['name']} · ₹{float(p['price']):.0f} · Sizes: {p.get('size') or 'ask us'}"


def _transcribe_voice_note(media_url: str, content_type: str) -> str:
    """Download a WhatsApp voice note and turn it into text with Whisper."""
    audio = messaging.download_media(media_url)
    suffix = AUDIO_SUFFIXES.get(content_type.split(";")[0].strip(), ".ogg")
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp:
        temp.write(audio)
        path = temp.name
    try:
        transcript, _info = speech.transcribe(path)
        return transcript
    finally:
        Path(path).unlink(missing_ok=True)


def handle_inbound(form: dict):
    """Process one incoming WhatsApp message (form fields from Twilio's webhook)."""
    phone = messaging.to_e164(form.get("From", ""))
    message_sid = str(form.get("MessageSid", ""))
    if not phone or not message_sid:
        return
    if not database.record_inbound_message(message_sid, phone):
        return                                   # Twilio retried a message we already handled
    database.touch_whatsapp_contact(phone, form.get("ProfileName", ""))
    try:
        _handle(phone, form)
    except messaging.MessagingError as exc:
        log.warning("WhatsApp reply could not be sent: %s", exc)
def _handle(phone: str, form: dict):
    text = str(form.get("Body", "")).strip()
    keyword = text.upper().strip(" .!")

    if keyword in STOP_WORDS:
        database.set_whatsapp_opt_out(phone, True)
        _reply(phone, "You won't get order updates from us on WhatsApp any more. "
                      "Reply START to turn them back on. You can still message us any time.")
        return
    if keyword in START_WORDS:
        database.set_whatsapp_opt_out(phone, False)
        _reply(phone, "Order updates on WhatsApp are on again. How can I help you?")
        return

    media_count = int(form.get("NumMedia", "0") or 0)
    if media_count:
        content_type = str(form.get("MediaContentType0", ""))
        if content_type.startswith("audio/"):
            if not speech.is_ready():
                _reply(phone, "Sorry, I can't listen to voice notes right now. Please type your message.")
                return
            try:
                text = _transcribe_voice_note(str(form.get("MediaUrl0", "")), content_type)
            except Exception as exc:
                log.warning("Voice note failed: %s", repr(exc))
                text = ""
            if not text:
                _reply(phone, "Sorry, I couldn't understand that voice note. Could you type it or try again?")
                return
        elif not text:
            _reply(phone, "Thanks for the photo! I can't search by photo yet. "
                          "Please describe what you're looking for (type, colour, size).")
            return

    if not text:
        return

    session_id = session_for(phone)
    result = handle_turn(text, session_id, channel="whatsapp", customer_phone=phone)
    _reply(phone, result["reply"])

    # Then a photo for each product found (WhatsApp allows one image per message).
    for product in result["products"][:MAX_PRODUCT_PHOTOS]:
        image = messaging.absolute_url(product.get("image_url"))
        if image:
            messaging.send_whatsapp(phone, _product_caption(product), media_url=image)
