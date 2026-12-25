"""Daily housekeeping: privacy retention and expired sign-in data.

CHAT_RETENTION_DAYS (default 90; 0 keeps everything):
- deletes the assistant's conversation memory (`conversations`) older than that;
- blanks the customer text (message, reply, unmatched search) of older analytics
  events, keeping the counts, topics, timings and tools so the charts still work.
  Sessions with an open review are kept until the review is resolved.
- deletes processed WhatsApp message ids older than 30 days (only used to skip duplicates).
Orders, payments and accounts are business records and are not touched.
"""
import logging
import os
from datetime import datetime, timedelta, timezone

from backend.core.database import get_connection
from backend.services import auth

log = logging.getLogger(__name__)


def retention_days() -> int:
    try:
        return max(0, int(os.getenv("CHAT_RETENTION_DAYS", "90")))
    except ValueError:
        return 90


def apply_retention(now=None):
    now = now or datetime.now(timezone.utc)
    result = {"conversations": 0, "events_redacted": 0, "whatsapp_ids": 0}
    days = retention_days()
    with get_connection() as conn:
        if days:
            cutoff = (now - timedelta(days=days)).isoformat()
            under_review = "SELECT session_id FROM conversation_reviews WHERE status='open'"
            result["conversations"] = conn.execute(
                f"DELETE FROM conversations WHERE created_at < ? AND session_id NOT IN ({under_review})",
                (cutoff,)).rowcount
            result["events_redacted"] = conn.execute(f"""
                UPDATE events SET message='', reply='', unmatched_search=''
                WHERE created_at < ? AND session_id NOT IN ({under_review})
                  AND (message <> '' OR reply <> '' OR unmatched_search <> '')""", (cutoff,)).rowcount
        result["whatsapp_ids"] = conn.execute(
            "DELETE FROM whatsapp_inbound WHERE received_at < ?",
            ((now - timedelta(days=30)).isoformat(),)).rowcount
    return result


def run_daily():
    """Never raises: the next run retries."""
    try:
        result = {**apply_retention(), **auth.delete_expired()}
        log.info("Daily maintenance: %s", result)
        return result
    except Exception:
        log.exception("Daily maintenance failed")
        return None
