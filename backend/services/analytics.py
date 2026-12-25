"""Conversation analytics and review.

Every conversation turn (web chat, web voice, phone, WhatsApp) is logged as an
`events` row by assistant.handle_turn; cart additions on the website are logged
too, so conversion can be measured. The admin dashboard reads the summaries
below. Logging never breaks a customer reply.
"""
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from backend.ai.language import normalize_customer_query
from backend.core import database
from backend.core.database import NOT_SALES, get_connection

MAX_TEXT = 2000
SHOP_UTC_OFFSET = timedelta(minutes=330)   # India (UTC+5:30): sales are grouped by shop-local day
NO_SESSION = ("", "guest")             # turns without a session can't be followed to a cart or order

# Tool -> topic, most specific first.
TOOL_TOPICS = (
    ("place_order", "Ordering"),
    ("check_order_status", "Order tracking"),
    ("add_to_cart", "Cart"), ("remove_from_cart", "Cart"), ("view_cart", "Cart"),
    ("get_offers", "Offers"),
    ("search_faq", "Policies & FAQ"),
    ("search_products", "Products"), ("get_product_details", "Products"),
)
# Keyword topics (also refine "Policies & FAQ"). Matched on the normalised message.
KEYWORD_TOPICS = (
    ("Returns & refunds", r"\b(return|returns|exchange|refund|wapas|badal)\w*"),
    ("Delivery", r"\b(deliver\w*|shipping|ship|courier|dispatch|kab tak|kab aayega)\b"),
    ("Payment", r"\b(pay|payment|upi|cod|cash|card|emi|netbanking)\b"),
    ("Order tracking", r"\b(track\w*|order status|where is my order|order kahan|mera order)\b"),
    ("Offers", r"\b(offer|offers|discount|coupon|sale|deal)\b"),
    ("Sizes & fit", r"\b(size chart|fit|fitting|measurement)\b"),
    ("Shop info", r"\b(timing|open|address|location|store|contact)\b"),
    ("Greeting", r"^(hi|hello|hey|namaste|namaskar|good (morning|evening))\b"),
)


def _now():
    return datetime.now(timezone.utc)


def _shop_day(iso_timestamp):
    return (datetime.fromisoformat(iso_timestamp) + SHOP_UTC_OFFSET).date().isoformat()


def _since(days):
    return (_now() - timedelta(days=days)).isoformat()


def classify_topic(message: str, tools=(), unmatched=False) -> str:
    text = normalize_customer_query(message or "").lower()
    keyword_topic = next((topic for topic, pattern in KEYWORD_TOPICS if re.search(pattern, text)), "")
    for tool, topic in TOOL_TOPICS:
        if tool in tools:
            if topic == "Policies & FAQ" and keyword_topic and keyword_topic != "Greeting":
                return keyword_topic
            return topic
    if keyword_topic:
        return keyword_topic
    from backend.ai.fallback import is_product_query    # lazy: fallback imports catalogue search
    if unmatched or is_product_query(message):
        return "Products"
    return "Other"


def question_key(message: str) -> str:
    """Group similar wording: 'Do you have COD??' and 'do you have cod' count as one question."""
    text = re.sub(r"[^\w\s₹]", " ", (message or "").lower())
    return re.sub(r"\s+", " ", text).strip()


# ------------------------------- LOGGING ------------------------------------

def log_turn(session_id, channel, message, result, response_ms):
    tools = list(result.get("tools") or [])
    unmatched = [u for u in (result.get("unmatched_searches") or []) if u]
    with get_connection() as conn:
        cur = conn.execute("""
            INSERT INTO events(created_at, kind, session_id, channel, language, mode, topic, message,
                               reply, tools, product_ids, unmatched_search, cart_changed, response_ms, error)
            VALUES(?, 'turn', ?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (_now().isoformat(), session_id or "guest", channel, result.get("response_language", ""),
              result.get("mode", ""), classify_topic(message, tools, bool(unmatched)),
              (message or "")[:MAX_TEXT], (result.get("reply") or "")[:MAX_TEXT], json.dumps(tools),
              json.dumps([p["id"] for p in result.get("products") or []]), "; ".join(unmatched)[:300],
              int(bool(result.get("cart_changed"))), int(response_ms), str(result.get("error") or "")[:300]))
        conn.commit()
    return cur.lastrowid


def log_cart_add(session_id, channel="web"):
    if session_id in NO_SESSION:
        return
    with get_connection() as conn:
        conn.execute("INSERT INTO events(created_at, kind, session_id, channel) VALUES(?, 'cart_add', ?, ?)",
                     (_now().isoformat(), session_id, channel))
        conn.commit()


# ------------------------------- SUMMARY ------------------------------------

def _percentile(values, fraction):
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))]


def _rate(part, whole):
    return round(100 * part / whole, 1) if whole else 0.0


def summary(days=30):
    days = max(1, min(int(days), 365))
    since = _since(days)
    not_sales = ",".join("?" * len(NOT_SALES))
    with get_connection() as conn:
        turns = [dict(r) for r in conn.execute(
            "SELECT * FROM events WHERE kind='turn' AND created_at >= ? ORDER BY id", (since,))]
        cart_sessions = {r[0] for r in conn.execute(
            "SELECT DISTINCT session_id FROM events WHERE created_at >= ? AND (kind='cart_add' OR cart_changed=1)",
            (since,))}
        order_sessions = {r[0] for r in conn.execute(
            f"SELECT DISTINCT session_id FROM orders WHERE created_at >= ? AND status NOT IN ({not_sales})",
            (since, *NOT_SALES))}
        orders_in_period = conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(total),0) FROM orders WHERE created_at >= ? AND status NOT IN ({not_sales})",
            (since, *NOT_SALES)).fetchone()
        daily = {}
        for r in conn.execute(f"SELECT created_at, total FROM orders WHERE created_at >= ? AND status NOT IN ({not_sales})",
                              (since, *NOT_SALES)):
            day = _shop_day(r["created_at"])
            count, revenue = daily.get(day, (0, 0))
            daily[day] = (count + 1, revenue + r["total"])
        top_products = [dict(r) for r in conn.execute(f"""
            SELECT oi.product_name AS name, SUM(oi.quantity) AS quantity,
                   SUM(oi.quantity*oi.unit_price) AS revenue
            FROM order_items oi JOIN orders o ON o.id=oi.order_id
            WHERE o.created_at >= ? AND o.status NOT IN ({not_sales})
            GROUP BY oi.product_name ORDER BY quantity DESC, revenue DESC LIMIT 10
        """, (since, *NOT_SALES))]
        for p in top_products:
            p["revenue"] = round(float(p["revenue"] or 0), 2)
        wished = [dict(r) for r in conn.execute("""
            SELECT p.id, p.name, p.stock, COUNT(*) AS saves,
                   (SELECT COUNT(*) FROM back_in_stock_requests b
                    WHERE b.product_id=p.id AND b.status='waiting') AS waiting_for_stock
            FROM wishlist_items w JOIN products p ON p.id=w.product_id
            GROUP BY p.id ORDER BY saves DESC LIMIT 10
        """)]
        waiting = [dict(r) for r in conn.execute("""
            SELECT p.id, p.name, p.stock, COUNT(*) AS requests FROM back_in_stock_requests b
            JOIN products p ON p.id=b.product_id WHERE b.status='waiting'
            GROUP BY p.id ORDER BY requests DESC LIMIT 10
        """)]
        low_stock = [dict(r) for r in conn.execute(
            "SELECT id, name, category, stock FROM products WHERE stock <= ? ORDER BY stock, name",
            (database.low_stock_threshold(),))]

    # Conversion by channel, over sessions that talked to the assistant.
    cart_sessions |= order_sessions          # every order went through a cart
    channels = {}
    for t in turns:
        if t["session_id"] not in NO_SESSION:
            channels.setdefault(t["channel"], set()).add(t["session_id"])
    conversion = []
    for channel, sessions in sorted(channels.items(), key=lambda kv: -len(kv[1])):
        carts, orders = len(sessions & cart_sessions), len(sessions & order_sessions)
        conversion.append({"channel": channel, "conversations": len(sessions),
                           "with_cart": carts, "with_order": orders,
                           "cart_rate": _rate(carts, len(sessions)), "order_rate": _rate(orders, len(sessions))})
    chat_sessions = set().union(*channels.values()) if channels else set()

    questions = Counter()
    examples = {}
    for t in turns:
        key = question_key(t["message"])
        if key:
            questions[key] += 1
            examples.setdefault(key, t["message"])
    unmatched = Counter()
    for t in turns:
        for search in filter(None, (s.strip().lower() for s in t["unmatched_search"].split(";"))):
            unmatched[search] += 1

    times = [t["response_ms"] for t in turns]
    agent_turns = [t for t in turns if t["mode"] == "agent"]
    start_day = (_now() + SHOP_UTC_OFFSET).date() - timedelta(days=days - 1)
    sales = []
    for i in range(days):
        day = (start_day + timedelta(days=i)).isoformat()
        count, revenue = daily.get(day, (0, 0))
        sales.append({"day": day, "orders": count, "revenue": round(revenue, 2)})

    return {
        "days": days,
        "totals": {
            "turns": len(turns),
            "conversations": len(chat_sessions),
            "orders": orders_in_period[0],
            "revenue": round(orders_in_period[1], 2),
            "orders_after_chat": len(chat_sessions & order_sessions),
            "cart_rate": _rate(len(chat_sessions & cart_sessions), len(chat_sessions)),
            "order_rate": _rate(len(chat_sessions & order_sessions), len(chat_sessions)),
        },
        "assistant": {
            "avg_response_ms": round(sum(times) / len(times)) if times else 0,
            "p95_response_ms": _percentile(times, 0.95),
            "agent_share": _rate(len(agent_turns), len(turns)),
            "fallback_turns": sum(1 for t in turns if t["mode"] == "fallback"),
            "errors": sum(1 for t in turns if t["error"]),
            "unmatched_turns": sum(1 for t in turns if t["unmatched_search"]),
        },
        "topics": [{"topic": k, "count": v} for k, v in Counter(t["topic"] for t in turns).most_common()],
        "top_questions": [{"question": examples[k], "count": v} for k, v in questions.most_common(15)],
        "unmatched_searches": [{"search": k, "count": v} for k, v in unmatched.most_common(15)],
        "languages": [{"language": k or "unknown", "count": v}
                      for k, v in Counter(t["language"] for t in turns).most_common()],
        "channels": [{"channel": k, "turns": v} for k, v in Counter(t["channel"] for t in turns).most_common()],
        "conversion": conversion,
        "sales_by_day": sales,
        "top_products": top_products,
        "most_wished": wished,
        "back_in_stock_waiting": waiting,
        "low_stock": low_stock,
        "low_stock_threshold": database.low_stock_threshold(),
    }


# --------------------------- CONVERSATION REVIEW ----------------------------

def conversations(days=30, channel="", flagged_only=False, search="", limit=50):
    since = _since(max(1, min(int(days), 365)))
    sql = """
        SELECT e.session_id, MAX(e.channel) AS channel, MIN(e.created_at) AS started_at,
               MAX(e.created_at) AS last_at, COUNT(*) AS turns,
               MAX(e.cart_changed) AS cart_changed,
               SUM(CASE WHEN e.unmatched_search != '' THEN 1 ELSE 0 END) AS unmatched,
               SUM(CASE WHEN e.mode = 'fallback' THEN 1 ELSE 0 END) AS fallback_turns,
               (SELECT COUNT(*) FROM conversation_reviews r WHERE r.session_id=e.session_id
                AND r.status='open') AS open_flags,
               (SELECT COUNT(*) FROM orders o WHERE o.session_id=e.session_id) AS orders,
               (SELECT message FROM events l WHERE l.session_id=e.session_id AND l.kind='turn'
                ORDER BY l.id DESC LIMIT 1) AS last_message
        FROM events e WHERE e.kind='turn' AND e.created_at >= ? AND e.session_id != 'guest'
    """
    params = [since]
    if channel:
        sql += " AND e.channel = ?"
        params.append(channel)
    if search:
        sql += " AND (lower(e.message) LIKE ? OR lower(e.reply) LIKE ?)"
        params += [f"%{search.lower()}%"] * 2
    sql += " GROUP BY e.session_id"
    if flagged_only:
        sql += (" HAVING (SELECT COUNT(*) FROM conversation_reviews r2 WHERE r2.session_id=e.session_id"
                " AND r2.status='open') > 0")
    sql += " ORDER BY last_at DESC LIMIT ?"
    params.append(max(1, min(int(limit), 200)))
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(sql, params)]


def conversation(session_id):
    with get_connection() as conn:
        turns = [dict(r) for r in conn.execute("""
            SELECT id, created_at, channel, language, mode, topic, message, reply, tools,
                   unmatched_search, cart_changed, response_ms, error
            FROM events WHERE session_id=? AND kind='turn' ORDER BY id
        """, (session_id,))]
        reviews = [dict(r) for r in conn.execute(
            "SELECT * FROM conversation_reviews WHERE session_id=? ORDER BY id", (session_id,))]
    for t in turns:
        t["tools"] = json.loads(t["tools"] or "[]")
    return {"session_id": session_id, "turns": turns, "reviews": reviews}


def flag(session_id, note, event_id=None):
    note = (note or "").strip()
    if not note:
        raise ValueError("Write a short note saying what was wrong.")
    with get_connection() as conn:
        if event_id is not None:
            owner = conn.execute("SELECT session_id FROM events WHERE id=?", (event_id,)).fetchone()
            if not owner or owner[0] != session_id:
                raise ValueError("That answer is not part of this conversation.")
        elif not conn.execute("SELECT 1 FROM events WHERE session_id=? LIMIT 1", (session_id,)).fetchone():
            raise ValueError("Conversation not found.")
        now = _now().isoformat()
        cur = conn.execute("""INSERT INTO conversation_reviews(session_id, event_id, note, created_at, updated_at)
                              VALUES(?,?,?,?,?)""", (session_id, event_id, note[:1000], now, now))
        conn.commit()
    return cur.lastrowid


def set_review_status(review_id, status):
    if status not in ("open", "resolved"):
        raise ValueError("Status must be open or resolved.")
    with get_connection() as conn:
        cur = conn.execute("UPDATE conversation_reviews SET status=?, updated_at=? WHERE id=?",
                           (status, _now().isoformat(), review_id))
        conn.commit()
    if not cur.rowcount:
        raise ValueError("Review not found.")


def reviews(status=""):
    """Flagged answers with the question and reply (newest first); used for AI answer tests later."""
    sql = """
        SELECT r.id, r.session_id, r.event_id, r.note, r.status, r.created_at, r.updated_at,
               e.message, e.reply, e.channel, e.language, e.mode
        FROM conversation_reviews r LEFT JOIN events e ON e.id=r.event_id
    """
    params = []
    if status:
        sql += " WHERE r.status=?"
        params.append(status)
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(sql + " ORDER BY r.id DESC LIMIT 200", params)]
