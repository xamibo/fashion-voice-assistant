"""Stock alerts: low stock for the owner, wishlists and back-in-stock messages for customers.

- Low stock: when a product drops to LOW_STOCK_THRESHOLD or below it is listed in
  the admin dashboard, and the owner gets one message (OWNER_ALERT_PHONE, optional).
  When it is restocked above the threshold the alert resets.
- Wishlist: customers save products (per browser session).
- Back in stock: a customer leaves a phone number on a sold-out product; when its
  stock goes above 0 they get one message (WhatsApp in the 24 h window, else SMS).

check_stock() runs after anything that changes stock (checkout, cancellation,
payment expiry, admin product edits). Messages are sent in the background.
"""
import logging
import os
from datetime import datetime, timezone

from backend.core import database
from backend.core.database import get_connection
from backend.services import notifications
from backend.services import twilio_messaging as messaging

log = logging.getLogger(__name__)

SHOP_NAME = notifications.SHOP_NAME


def _now():
    return datetime.now(timezone.utc).isoformat()


def owner_phone():
    return messaging.to_e164(os.getenv("OWNER_ALERT_PHONE", ""))


# ------------------------------- WISHLIST -----------------------------------

def wishlist(session_id):
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT p.* FROM wishlist_items w JOIN products p ON p.id=w.product_id
            WHERE w.session_id=? ORDER BY w.created_at DESC
        """, (session_id,)).fetchall()
    return [dict(r) for r in rows]


def save_to_wishlist(session_id, product_id):
    if not database.get_product(product_id):
        raise ValueError("Product not found.")
    with get_connection() as conn:
        conn.execute("INSERT INTO wishlist_items(session_id, product_id, created_at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                     (session_id, product_id, _now()))
        conn.commit()
    return wishlist(session_id)


def remove_from_wishlist(session_id, product_id):
    with get_connection() as conn:
        conn.execute("DELETE FROM wishlist_items WHERE session_id=? AND product_id=?", (session_id, product_id))
        conn.commit()
    return wishlist(session_id)


# ----------------------------- BACK IN STOCK --------------------------------

def request_back_in_stock(product_id, phone):
    product = database.get_product(product_id)
    if not product:
        raise ValueError("Product not found.")
    if product["stock"] > 0:
        raise ValueError(f"{product['name']} is in stock now, so you can order it straight away.")
    number = messaging.to_e164(phone)
    if not number:
        raise ValueError("Please enter a valid phone number.")
    with get_connection() as conn:
        conn.execute("""INSERT INTO back_in_stock_requests(product_id, phone, created_at)
                        VALUES(?,?,?) ON CONFLICT DO NOTHING""", (product_id, number, _now()))
        conn.commit()
    return {"product": product["name"], "registered": True}


def _send_back_in_stock(request_id, product_id, phone):
    product = database.get_product(product_id)
    if not product:
        return
    body = (f"{SHOP_NAME}: good news! {product['name']} is back in stock (₹{product['price']:.0f}). "
            f"Order soon, stock is limited.")
    status, channel, _sid, error = notifications.send_to_customer(phone, body)
    with get_connection() as conn:
        conn.execute("UPDATE back_in_stock_requests SET status=?, channel=?, error=?, notified_at=? WHERE id=?",
                     ("notified" if status == "sent" else status, channel, error[:300], _now(), request_id))
        conn.commit()


def _claim_back_in_stock_requests():
    """Requests whose product is in stock again; each is claimed once (status 'sending')."""
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT b.id, b.product_id, b.phone FROM back_in_stock_requests b
            JOIN products p ON p.id=b.product_id WHERE b.status='waiting' AND p.stock > 0
        """).fetchall()
        claimed = []
        for r in rows:
            cur = conn.execute("UPDATE back_in_stock_requests SET status='sending' WHERE id=? AND status='waiting'",
                               (r["id"],))
            if cur.rowcount:
                claimed.append(dict(r))
        conn.commit()
    return claimed


# ------------------------------- LOW STOCK ----------------------------------

def _send_owner_alert(products):
    """One message listing every product that just became low (not one message each)."""
    listed = ", ".join(f"{p['name']} ({p['stock']} left)" for p in products[:10])
    more = f" and {len(products) - 10} more" if len(products) > 10 else ""
    body = f"{SHOP_NAME} stock alert: {listed}{more}. Restock soon."
    status, channel, _sid, error = notifications.send_to_customer(owner_phone(), body)
    with get_connection() as conn:
        conn.executemany("UPDATE low_stock_alerts SET status=?, error=? WHERE product_id=?",
                         [(f"{status} {channel}".strip(), error[:300], p["id"]) for p in products])
        conn.commit()


def _update_low_stock_alerts():
    """New low-stock products get an alert row (returned); restocked ones are cleared."""
    threshold = database.low_stock_threshold()
    with get_connection() as conn:
        conn.execute("""DELETE FROM low_stock_alerts WHERE product_id IN
                        (SELECT id FROM products WHERE stock > ?)""", (threshold,))
        new = [dict(r) for r in conn.execute("""
            SELECT id, name, stock FROM products
            WHERE stock <= ? AND id NOT IN (SELECT product_id FROM low_stock_alerts)
        """, (threshold,))]
        for p in new:
            conn.execute("INSERT INTO low_stock_alerts(product_id, stock, alerted_at, status) VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                         (p["id"], p["stock"], _now(), "listed" if not owner_phone() else "sending"))
        conn.commit()
    return new


def check_stock():
    """Run after stock changes. Never raises (it must not break the request that changed stock)."""
    try:
        newly_low = _update_low_stock_alerts()
        if newly_low and owner_phone():
            notifications.submit(_send_owner_alert, newly_low)
        for r in _claim_back_in_stock_requests():
            notifications.submit(_send_back_in_stock, r["id"], r["product_id"], r["phone"])
    except Exception as exc:
        log.warning("Stock alert check failed: %s", repr(exc))
def low_stock_alerts():
    with get_connection() as conn:
        return [dict(r) for r in conn.execute("""
            SELECT a.product_id, p.name, p.stock, a.alerted_at, a.status, a.error
            FROM low_stock_alerts a JOIN products p ON p.id=a.product_id ORDER BY p.stock, p.name
        """)]
