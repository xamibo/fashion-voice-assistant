"""WhatsApp webhook (Twilio). Set it in Twilio as: https://YOUR-HOST/whatsapp/webhook (POST)."""
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import Response

from backend.services import twilio_messaging, whatsapp

router = APIRouter(tags=["whatsapp"])

EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


@router.post("/whatsapp/webhook")
async def whatsapp_webhook(request: Request, background_tasks: BackgroundTasks):
    form = dict(await request.form())
    if not twilio_messaging.signature_is_valid(twilio_messaging.webhook_url(request), form,
                                               request.headers.get("X-Twilio-Signature", "")):
        raise HTTPException(status_code=403, detail="Invalid Twilio webhook signature.")
    if not twilio_messaging.whatsapp_configured():
        raise HTTPException(status_code=503, detail="WhatsApp is not configured on this server.")
    # Answer Twilio at once; the reply is sent through the API when it is ready.
    background_tasks.add_task(whatsapp.handle_inbound, form)
    return Response(content=EMPTY_TWIML, media_type="application/xml")
