"""Twilio Voice webhooks for incoming phone calls."""
import html

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from backend.ai.assistant import handle_turn
from backend.core.config import TWILIO_SPEECH_LANGUAGE
from backend.services import twilio_messaging

router = APIRouter(tags=["phone"])


def twiml_response(xml_body: str):
    return Response(content=f'<?xml version="1.0" encoding="UTF-8"?><Response>{xml_body}</Response>',
                    media_type="application/xml")


def twilio_say(text: str, language: str = "english"):
    safe = html.escape(text)
    # Configure/verify locale support with the telephony provider before production.
    locale = {"hindi": "hi-IN", "hinglish": "en-IN", "english": "en-IN"}.get(language, "en-IN")
    return f'<Say language="{locale}">{safe}</Say>'


async def validate_twilio_request(request: Request, form_data):
    # Uses PUBLIC_BASE_URL when set, so signatures also match behind an HTTPS tunnel.
    if not twilio_messaging.signature_is_valid(twilio_messaging.webhook_url(request), dict(form_data),
                                               request.headers.get("X-Twilio-Signature", "")):
        raise HTTPException(status_code=403, detail="Invalid telephony webhook signature.")


@router.post("/twilio/voice")
async def twilio_voice(request: Request):
    form_data = await request.form()
    await validate_twilio_request(request, form_data)
    gather = (
        '<Gather input="speech" action="/twilio/gather" method="POST" '
        f'language="{html.escape(TWILIO_SPEECH_LANGUAGE)}" speechTimeout="auto">'
        + twilio_say("Welcome to Fashion Shop. You can ask about products, sizes, prices, current offers, orders or shop policies. Please tell me how I can help.")
        + '</Gather>'
        + twilio_say("I did not hear anything. Please call again.")
    )
    return twiml_response(gather)


@router.post("/twilio/gather")
async def twilio_gather(request: Request):
    form_data = await request.form()
    await validate_twilio_request(request, form_data)
    speech = str(form_data.get("SpeechResult", "")).strip()
    call_id = str(form_data.get("CallSid", "phone-call"))
    if not speech:
        next_step = (
            '<Gather input="speech" action="/twilio/gather" method="POST" '
            f'language="{html.escape(TWILIO_SPEECH_LANGUAGE)}" speechTimeout="auto">'
            + twilio_say("Sorry, I could not hear that. Please say it again.")
            + '</Gather>'
        )
        return twiml_response(next_step + twilio_say("Goodbye."))
    phone_session_id = "phone-" + call_id
    result = handle_turn(speech, phone_session_id, channel="phone")
    reply = result["reply"]
    reply_language = result["response_language"]
    # Repeat the listen-and-reply cycle so callers can ask follow-up questions.
    next_step = (
        twilio_say(reply, reply_language)
        + '<Gather input="speech" action="/twilio/gather" method="POST" '
        f'language="{html.escape(TWILIO_SPEECH_LANGUAGE)}" speechTimeout="auto">'
        + twilio_say("What else can I help you with?")
        + '</Gather>'
        + twilio_say("Thank you for calling Fashion Shop. Goodbye.")
    )
    return twiml_response(next_step)
