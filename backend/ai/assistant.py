"""Entry point for answering a customer: the Gemini agent, or the fallback."""
import logging
import time

from backend.ai import llm
from backend.ai.agent import run_agent
from backend.ai.fallback import build_reply, is_product_query, product_matches_for_message
from backend.ai.language import detect_response_language
from backend.core.database import get_history, save_message
from backend.services.catalog import unmet_product_types

log = logging.getLogger(__name__)


def answer_message(message: str, session_id: str, channel: str = "web", customer_phone: str = ""):
    """Answer with the Gemini agent; fall back to rule-based replies if it is unavailable.

    customer_phone: a verified number (WhatsApp), which lets the agent place orders.
    Call before persist_turn, so history holds only earlier turns.
    """
    language = detect_response_language(message)
    error = ""
    if llm.is_configured():
        history = get_history(session_id, 8) if session_id and session_id != "guest" else []
        try:
            result = run_agent(message, session_id, history, language=language, channel=channel,
                               customer_phone=customer_phone)
            return {**result, "response_language": language, "mode": "agent"}
        except llm.LLMUnavailable as exc:
            log.warning("Gemini unavailable, using rule-based reply: %s", exc)
            error = f"Gemini unavailable: {exc}"
    products = product_matches_for_message(message, session_id)
    return {
        "reply": build_reply(message, session_id),
        "products": products,
        "cart_changed": False,
        "response_language": language,
        "mode": "fallback",
        "tools": [],
        "unmatched_searches": [message] if is_product_query(message)
                              and (not products or unmet_product_types(message, products)) else [],
        "error": error,
    }


def handle_turn(message: str, session_id: str, channel: str = "web", customer_phone: str = ""):
    """Answer one customer message, save it to the chat history and log it for analytics.

    Every channel (web chat, web voice, phone, WhatsApp) goes through here.
    """
    started = time.perf_counter()
    result = answer_message(message, session_id, channel, customer_phone)
    persist_turn(session_id, message, result["reply"])
    elapsed_ms = (time.perf_counter() - started) * 1000
    try:
        from backend.services import analytics     # lazy: analytics imports the fallback module
        result["event_id"] = analytics.log_turn(session_id, channel, message, result, elapsed_ms)
    except Exception as exc:                        # analytics must never break a reply
        log.warning("Analytics logging failed: %s", repr(exc))
    return result


def persist_turn(session_id, message, reply):
    if session_id and session_id != "guest":
        save_message(session_id, "user", message)
        save_message(session_id, "assistant", reply)
