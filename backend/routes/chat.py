"""Customer conversation endpoints: text chat and web voice."""
import logging
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from backend.ai import speech
from backend.ai.assistant import handle_turn
from backend.core.config import MAX_AUDIO_BYTES
from backend.schemas import ChatRequest

log = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])


@router.post("/chat")
def chat(payload: ChatRequest):
    message = payload.message.strip()
    session_id = payload.session_id or "guest"
    result = handle_turn(message, session_id, channel="web")
    return {
        "reply": result["reply"],
        "response_language": result["response_language"],
        "products": result["products"],
        "cart_updated": result["cart_changed"],
        "mode": result["mode"],
    }


@router.post("/phone/message")
def phone_message(payload: ChatRequest):
    # Text adapter for a future PBX/SIP connector; not itself a phone network.
    return chat(payload)


@router.post("/voice")
async def voice(
    file: UploadFile = File(...),
    session_id: str = Form("guest")
):
    if not speech.is_ready():
        raise HTTPException(status_code=503, detail="Whisper is not ready. Restart the server.")
    suffix = Path(file.filename or "recording.webm").suffix.lower()
    if suffix not in {".webm", ".wav", ".mp3", ".m4a", ".mp4", ".ogg"}:
        suffix = ".webm"
    temp_path = None
    try:
        content = await file.read(MAX_AUDIO_BYTES + 1)
        if not content:
            raise HTTPException(status_code=400, detail="Audio is empty. Please record again.")
        if len(content) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Audio is too large. Record a shorter message.")
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp:
            temp.write(content)
            temp_path = temp.name

        transcript, info = speech.transcribe(temp_path)
        if not transcript:
            raise HTTPException(status_code=400, detail="No speech detected. Please try again.")
        result = handle_turn(transcript, session_id, channel="voice")
        return {
            "transcript": transcript,
            "detected_language": getattr(info, "language", None),
            "language_probability": getattr(info, "language_probability", None),
            "response_language": result["response_language"],
            "reply": result["reply"],
            "products": result["products"],
            "cart_updated": result["cart_changed"],
            "mode": result["mode"],
        }
    except HTTPException:
        raise
    except Exception as exc:
        log.warning("Voice processing error: %s", repr(exc))
        raise HTTPException(status_code=500, detail="Audio processing failed. Please record again.") from exc
    finally:
        if temp_path and Path(temp_path).exists():
            Path(temp_path).unlink(missing_ok=True)
        await file.close()
