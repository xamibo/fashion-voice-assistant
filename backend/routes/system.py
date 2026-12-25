"""Health and readiness checks.

/health  liveness: the process answers. In development (and for signed-in staff in
         production) it also reports which integrations are configured.
/ready   readiness: the database answers and its schema is at the latest migration.
         Returns 503 otherwise, so a load balancer holds traffic back.
"""
import logging
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from backend.ai import llm, speech
from backend.core.database import active_offers, all_products, get_connection
from backend.services import auth, twilio_messaging, vector_store

router = APIRouter(tags=["system"])
log = logging.getLogger(__name__)


def _show_details(request: Request) -> bool:
    if not auth.production():
        return True
    session = auth.session_for("staff", request.cookies.get(auth.STAFF_COOKIE, ""))
    return bool(session)


@router.get("/health")
def health(request: Request):
    if not _show_details(request):
        return {"status": "ok"}
    return {
        "status": "ok",
        "whisper_ready": speech.is_ready(),
        "llm_provider": "gemini",
        "gemini_model": llm.GEMINI_MODEL,
        "gemini_configured": llm.is_configured(),
        "product_count": len(all_products()),
        "phone_webhook_configured": bool(os.getenv("TWILIO_ACCOUNT_SID") and os.getenv("TWILIO_AUTH_TOKEN")),
        "whatsapp_configured": twilio_messaging.whatsapp_configured(),
        "sms_configured": twilio_messaging.sms_configured(),
        "public_base_url_set": bool(twilio_messaging.public_base_url()),
        "customer_sign_in_available": auth.sign_in_available(),
        "rag_enabled": True,
        "search_index": vector_store.status(),
        "active_offer_count": len(active_offers()),
        "outbound_calls_enabled": False
    }


@router.get("/ready")
def ready():
    from backend.core import migrate
    try:
        with get_connection() as conn:          # pooled: cheap to call every few seconds
            revision = conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        head = migrate.head_revision()
    except Exception as exc:
        log.warning("Readiness check failed: %s", type(exc).__name__)
        return JSONResponse({"status": "unavailable", "database": "unreachable"}, status_code=503)
    if revision != head:
        return JSONResponse({"status": "unavailable", "database": "migration pending",
                             "revision": revision, "expected": head}, status_code=503)
    return {"status": "ready", "database": "ok", "revision": revision}
