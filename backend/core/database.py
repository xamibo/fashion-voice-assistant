import csv
import os
import uuid
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone

from backend.core import db
from backend.core.config import DATA_DIR

DB_PATH = DATA_DIR / "shop.db"
CSV_PATH = DATA_DIR / "products.csv"


def database_url():
    """DATABASE_URL (PostgreSQL in production), or the SQLite file data/shop.db."""
    url = os.getenv("DATABASE_URL", "").strip()
    if url.startswith("postgres://"):           # Heroku/Render style -> SQLAlchemy name
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url or f"sqlite:///{Path(DB_PATH).as_posix()}"


def get_connection():
    url = database_url()
    if url.startswith("sqlite"):
        Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    return db.Connection(db.engine_for(url))


def initialize_database():
    """Create or upgrade the database, then load the sample catalogue if it is empty.

    - New database (SQLite or PostgreSQL): tables are created from backend/core/schema.py
      and marked as being at the latest Alembic migration.
    - Database already managed by Alembic: pending migrations run (alembic upgrade head).
    - SQLite database from before phase 6 (no Alembic version yet): the earlier in-place
      upgrades bring it to the phase 5 schema, it is stamped as migration 0001, then
      the newer migrations run.
    """
    from backend.core import migrate, schema
    with get_connection() as conn:
        tables = migrate.existing_tables(conn)
        dialect = conn.dialect
    if "alembic_version" in tables:
        migrate.upgrade()
    elif tables & set(schema.BASELINE):
        if dialect != "sqlite":
            raise RuntimeError("This PostgreSQL database has shop tables but no Alembic version; "
                               "run 'alembic stamp head' only if you are sure it matches the schema.")
        _upgrade_legacy_sqlite()
        migrate.stamp("0001")
        migrate.upgrade()
    else:
        migrate.create_fresh()
    with get_connection() as conn:
        _load_catalogue(conn)


def _upgrade_legacy_sqlite():
    """Bring a SQLite database made by an earlier version up to the phase 5 schema."""
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT DEFAULT '',
            color TEXT DEFAULT '',
            size TEXT DEFAULT '',
            price REAL NOT NULL DEFAULT 0,
            stock INTEGER NOT NULL DEFAULT 0,
            description TEXT DEFAULT '',
            image_url TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('user','assistant')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_conversations_session
            ON conversations(session_id, id);

        CREATE TABLE IF NOT EXISTS cart_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            product_id INTEGER NOT NULL REFERENCES products(id),
            quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
            size TEXT NOT NULL DEFAULT '',
            UNIQUE(session_id, product_id, size)
        );

        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT UNIQUE NOT NULL,
            session_id TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            phone TEXT NOT NULL,
            address TEXT NOT NULL,
            total REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'Received',
            created_at TEXT NOT NULL,
            payment_method TEXT NOT NULL DEFAULT '',
            payment_status TEXT NOT NULL DEFAULT '',
            payment_expires_at TEXT NOT NULL DEFAULT '',
            stock_held INTEGER NOT NULL DEFAULT 1,
            notify_opt_in INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            event TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT '',
            recipient TEXT NOT NULL DEFAULT '',
            body TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            provider_id TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(order_id, event)
        );

        CREATE TABLE IF NOT EXISTS whatsapp_contacts (
            phone TEXT PRIMARY KEY,
            profile_name TEXT NOT NULL DEFAULT '',
            last_inbound_at TEXT NOT NULL DEFAULT '',
            opted_out INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS whatsapp_inbound (
            message_sid TEXT PRIMARY KEY,
            phone TEXT NOT NULL,
            received_at TEXT NOT NULL
        );

        -- Phase 5: one row per conversation turn (and per cart add), for analytics and review.
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'turn' CHECK(kind IN ('turn','cart_add')),
            session_id TEXT NOT NULL,
            channel TEXT NOT NULL DEFAULT 'web',
            language TEXT NOT NULL DEFAULT '',
            mode TEXT NOT NULL DEFAULT '',
            topic TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT '',
            reply TEXT NOT NULL DEFAULT '',
            tools TEXT NOT NULL DEFAULT '[]',
            product_ids TEXT NOT NULL DEFAULT '[]',
            unmatched_search TEXT NOT NULL DEFAULT '',
            cart_changed INTEGER NOT NULL DEFAULT 0,
            response_ms INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_events_time ON events(created_at);
        CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, id);

        CREATE TABLE IF NOT EXISTS conversation_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
            note TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS wishlist_items (
            session_id TEXT NOT NULL,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            PRIMARY KEY(session_id, product_id)
        );

        CREATE TABLE IF NOT EXISTS back_in_stock_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            phone TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting',
            channel TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            notified_at TEXT NOT NULL DEFAULT '',
            UNIQUE(product_id, phone, status)
        );

        CREATE TABLE IF NOT EXISTS low_stock_alerts (
            product_id INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
            stock INTEGER NOT NULL,
            alerted_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            gateway TEXT NOT NULL,
            gateway_order_id TEXT NOT NULL UNIQUE,
            gateway_payment_id TEXT NOT NULL DEFAULT '',
            amount_paise INTEGER NOT NULL,
            currency TEXT NOT NULL DEFAULT 'INR',
            status TEXT NOT NULL DEFAULT 'created',
            failure_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS payment_events (
            event_id TEXT PRIMARY KEY,
            event TEXT NOT NULL,
            received_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            product_id INTEGER,
            product_name TEXT NOT NULL,
            unit_price REAL NOT NULL,
            quantity INTEGER NOT NULL,
            size TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS offers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            discount_type TEXT NOT NULL DEFAULT 'percentage',
            discount_value REAL NOT NULL DEFAULT 0,
            coupon_code TEXT DEFAULT '',
            applicable_categories TEXT DEFAULT '',
            starts_at TEXT DEFAULT '',
            ends_at TEXT DEFAULT '',
            terms TEXT DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS call_consents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL UNIQUE,
            consent_status TEXT NOT NULL DEFAULT 'unknown',
            consent_scope TEXT NOT NULL DEFAULT '',
            consent_source TEXT DEFAULT '',
            consent_recorded_at TEXT DEFAULT '',
            opted_out_at TEXT DEFAULT ''
        );
        """)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(products)")}
        if "image_url" not in columns:
            conn.execute("ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT ''")
        _load_catalogue(conn)      # before the cart upgrade, so cart rows keep their products
        # Only rows whose product still exists are copied.
        # Phase 1: cart lines and order lines record the chosen size. The cart's
        # unique key changes, which SQLite can only do by rebuilding the table.
        cart_columns = {row["name"] for row in conn.execute("PRAGMA table_info(cart_items)")}
        if "size" not in cart_columns:
            conn.executescript("""
                ALTER TABLE cart_items RENAME TO cart_items_old;
                CREATE TABLE cart_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    product_id INTEGER NOT NULL REFERENCES products(id),
                    quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity > 0),
                    size TEXT NOT NULL DEFAULT '',
                    UNIQUE(session_id, product_id, size)
                );
                INSERT INTO cart_items(session_id, product_id, quantity, size)
                    SELECT session_id, product_id, quantity, '' FROM cart_items_old
                    WHERE product_id IN (SELECT id FROM products);
                DROP TABLE cart_items_old;
            """)
        order_item_columns = {row["name"] for row in conn.execute("PRAGMA table_info(order_items)")}
        if "size" not in order_item_columns:
            conn.execute("ALTER TABLE order_items ADD COLUMN size TEXT NOT NULL DEFAULT ''")

        # Phase 2: payment fields on orders. Older orders were demo orders with
        # no payment; their stock is still held unless they were cancelled.
        order_columns = {row["name"] for row in conn.execute("PRAGMA table_info(orders)")}
        for column in ("payment_method", "payment_status", "payment_expires_at"):
            if column not in order_columns:
                conn.execute(f"ALTER TABLE orders ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        if "stock_held" not in order_columns:
            conn.execute("ALTER TABLE orders ADD COLUMN stock_held INTEGER NOT NULL DEFAULT 1")
            conn.execute("UPDATE orders SET stock_held=0 WHERE status='Cancelled'")
        # Phase 4: customers must opt in to order updates; older orders never did.
        if "notify_opt_in" not in order_columns:
            conn.execute("ALTER TABLE orders ADD COLUMN notify_opt_in INTEGER NOT NULL DEFAULT 0")

        conn.commit()
    finally:
        conn.close()


def _load_catalogue(conn):
    """Seed an empty catalogue from data/products.csv; fill missing image paths otherwise."""
    count = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    if count == 0 and CSV_PATH.exists():
        with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                conn.execute("""
                    INSERT INTO products
                    (name, category, color, size, price, stock, description, image_url)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    row.get("name", ""), row.get("category", ""),
                    row.get("color", ""), row.get("size", ""),
                    float(row.get("price") or 0), int(row.get("stock") or 0),
                    row.get("description", ""), row.get("image_url", "")
                ))
    elif CSV_PATH.exists():
        # Upgrade existing installations: fill only empty image paths from
        # the bundled catalogue, preserving any image URL set by the owner.
        with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                image_url = (row.get("image_url") or "").strip()
                name = (row.get("name") or "").strip()
                if image_url and name:
                    conn.execute("""
                        UPDATE products SET image_url=?
                        WHERE lower(trim(name))=lower(trim(?))
                          AND (image_url IS NULL OR trim(image_url)='')
                    """, (image_url, name))


def all_products(available_only=False):
    sql = "SELECT * FROM products"
    if available_only:
        sql += " WHERE stock > 0"
    sql += " ORDER BY name"
    with get_connection() as conn:
        return [dict(row) for row in conn.execute(sql).fetchall()]


def get_product(product_id):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone()
        return dict(row) if row else None


def search_products(query: str, limit: int = 6):
    products = all_products(available_only=True)
    q = (query or "").lower()
    replacements = {
        "kurtis": "kurti", "कुर्ती": "kurti", "कुर्तियां": "kurti",
        "shirts": "shirt", "jeans": "jeans", "लाल": "red",
        "नीला": "blue", "काला": "black", "गुलाबी": "pink",
        "सफेद": "white", "saw me": "show me",
    }
    for old, new in replacements.items():
        q = q.replace(old, new)

    tokens = [t for t in re.findall(r"[\w-]+", q) if len(t) > 2]
    ignored = {
        "show", "the", "for", "under", "available", "please", "want",
        "need", "some", "what", "have", "mujhe", "chahiye", "dikhao",
        "hai", "hain", "me", "you", "can", "get", "find"
    }
    tokens = [t for t in tokens if t not in ignored]
    if not tokens:
        return products[:limit]

    ranked = []
    for product in products:
        haystack = " ".join(str(product.get(k) or "") for k in
                            ("name", "category", "color", "size", "description")).lower()
        score = sum(2 if token in str(product.get("category","")).lower()
                    else 1 for token in tokens if token in haystack)
        if score:
            ranked.append((score, product))
    ranked.sort(key=lambda x: (-x[0], x[1]["price"]))
    return [p for _, p in ranked[:limit]]


def save_message(session_id, role, content):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO conversations(session_id, role, content, created_at) VALUES(?,?,?,?)",
            (session_id, role, content, datetime.now(timezone.utc).isoformat())
        )
        # Keep the most recent 40 messages per browser session.
        conn.execute("""
            DELETE FROM conversations
            WHERE session_id=? AND id NOT IN
              (SELECT id FROM conversations WHERE session_id=? ORDER BY id DESC LIMIT 40)
        """, (session_id, session_id))
        conn.commit()


def get_history(session_id, limit=10):
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT role, content FROM conversations WHERE session_id=? ORDER BY id DESC LIMIT ?",
            (session_id, limit)
        ).fetchall()
    return [dict(row) for row in reversed(rows)]


def cart_contents(session_id):
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT p.id AS product_id, p.name, p.color, c.size,
                   p.size AS available_sizes, p.price, p.stock, p.image_url,
                   c.quantity, (p.price*c.quantity) AS subtotal
            FROM cart_items c JOIN products p ON p.id=c.product_id
            WHERE c.session_id=? ORDER BY p.name, c.size
        """, (session_id,)).fetchall()
    items = [dict(row) for row in rows]
    return {"items": items, "total": round(sum(i["subtotal"] for i in items), 2)}


def product_sizes(product):
    """The sizes listed on a product, e.g. "S,M,L" -> ["S", "M", "L"]."""
    return [s.strip() for s in str(product["size"] or "").split(",") if s.strip()]


def resolve_size(product, size):
    """Validate a requested size against the product; return its canonical spelling.

    Products without listed sizes take no size. Products with sizes require one,
    so an order never leaves the shop guessing which size to pack.
    """
    sizes = product_sizes(product)
    size = str(size or "").strip()
    if not sizes:
        return ""
    if not size:
        raise ValueError(f"Please choose a size: {', '.join(sizes)}.")
    match = next((s for s in sizes if s.casefold() == size.casefold()), None)
    if not match:
        raise ValueError(f"Size {size} is not available. Available sizes: {', '.join(sizes)}.")
    return match


def add_to_cart(session_id, product_id, quantity=1, size=""):
    if quantity < 1 or quantity > 20:
        raise ValueError("Quantity must be between 1 and 20.")
    with get_connection() as conn:
        conn.begin_write()
        product = conn.execute("SELECT stock, size FROM products WHERE id=?", (product_id,)).fetchone()
        if not product:
            raise ValueError("Product not found.")
        size = resolve_size(product, size)
        # Stock is tracked per product, so all sizes in the cart share it.
        in_cart = conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM cart_items WHERE session_id=? AND product_id=?",
            (session_id, product_id)
        ).fetchone()[0]
        if in_cart + quantity > product["stock"]:
            raise ValueError(f"Only {product['stock']} unit(s) are currently in stock.")
        conn.execute("""
            INSERT INTO cart_items(session_id, product_id, quantity, size) VALUES(?,?,?,?)
            ON CONFLICT(session_id, product_id, size)
            DO UPDATE SET quantity=cart_items.quantity+excluded.quantity
        """, (session_id, product_id, quantity, size))
        conn.commit()
    return cart_contents(session_id)


def remove_from_cart(session_id, product_id, size=None):
    """Remove one size of a product, or every size when size is None."""
    with get_connection() as conn:
        if size is None:
            conn.execute("DELETE FROM cart_items WHERE session_id=? AND product_id=?",
                         (session_id, product_id))
        else:
            conn.execute("DELETE FROM cart_items WHERE session_id=? AND product_id=? AND size=?",
                         (session_id, product_id, size))
        conn.commit()
    return cart_contents(session_id)


PENDING_PAYMENT = "Pending payment"
PAYMENT_FAILED = "Payment failed"
ADMIN_ORDER_STATUSES = ("Received", "Confirmed", "Packed", "Shipped", "Delivered", "Cancelled")
# Orders that count as sales (excludes cancelled and unpaid online orders).
NOT_SALES = ("Cancelled", PENDING_PAYMENT, PAYMENT_FAILED)


def _now_iso(offset_minutes=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=offset_minutes)).isoformat()


def phone_matches(given, stored):
    """Compare phone numbers by their last 10 digits (ignores +91, spaces, dashes)."""
    given = re.sub(r"\D", "", str(given or ""))[-10:]
    stored = re.sub(r"\D", "", str(stored or ""))[-10:]
    return len(given) >= 7 and given == stored


def create_order(session_id, customer_name, phone, address, payment_method="cod", hold_minutes=15,
                 notify_opt_in=False, customer_id=None):
    """Turn the session's cart into an order and take its stock.

    payment_method "cod": order is Received; customer pays on delivery.
    payment_method "online": order is Pending payment; its stock is held until
    the payment is confirmed or hold_minutes pass (see release_unpaid_order).
    """
    if payment_method not in {"cod", "online"}:
        raise ValueError("Choose online payment or cash on delivery.")
    online = payment_method == "online"
    status = PENDING_PAYMENT if online else "Received"
    payment_status = "pending" if online else "cod"
    expires_at = _now_iso(hold_minutes) if online else ""
    with get_connection() as conn:
        # Serialize checkout transactions to prevent two sessions overselling
        # the same final units between stock validation and stock deduction.
        conn.begin_write()
        items = conn.execute("""
            SELECT p.id, p.name, p.price, p.stock, c.quantity, c.size
            FROM cart_items c JOIN products p ON p.id=c.product_id
            WHERE c.session_id=?
        """, (session_id,)).fetchall()
        if not items:
            raise ValueError("Your cart is empty.")
        # Different sizes of one product draw on the same stock.
        needed = {}
        for item in items:
            needed[item["id"]] = needed.get(item["id"], 0) + item["quantity"]
        for item in items:
            if needed[item["id"]] > item["stock"]:
                raise ValueError(f"Not enough stock for {item['name']}.")
        total = round(sum(i["price"] * i["quantity"] for i in items), 2)
        order_number = "FS-" + uuid.uuid4().hex[:8].upper()
        cur = conn.execute("""
            INSERT INTO orders(order_number, session_id, customer_name, phone, address, total,
                               status, created_at, payment_method, payment_status,
                               payment_expires_at, stock_held, notify_opt_in, customer_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?)
        """, (order_number, session_id, customer_name, phone, address, total, status,
              _now_iso(), payment_method, payment_status, expires_at, int(bool(notify_opt_in)), customer_id))
        order_id = cur.lastrowid
        for item in items:
            conn.execute("""
                INSERT INTO order_items(order_id, product_id, product_name, unit_price, quantity, size)
                VALUES(?,?,?,?,?,?)
            """, (order_id, item["id"], item["name"], item["price"], item["quantity"], item["size"]))
            conn.execute("UPDATE products SET stock=stock-? WHERE id=?",
                         (item["quantity"], item["id"]))
        conn.execute("DELETE FROM cart_items WHERE session_id=?", (session_id,))
        conn.commit()
    return {"order_id": order_id, "order_number": order_number, "total": total, "status": status,
            "payment_method": payment_method, "payment_status": payment_status,
            "payment_expires_at": expires_at}


def _release_stock(conn, order_id, restore_cart_session=None):
    """Give an order's stock back exactly once. Returns True if stock was released.

    The stock_held flag is flipped first; only the call that flips it restores
    stock, so a cancel, an expiry and a duplicate webhook can never all do it.
    """
    if not conn.execute("UPDATE orders SET stock_held=0 WHERE id=? AND stock_held=1",
                        (order_id,)).rowcount:
        return False
    items = conn.execute("SELECT product_id, quantity, size FROM order_items WHERE order_id=?",
                         (order_id,)).fetchall()
    for item in items:
        if item["product_id"] is None:
            continue
        conn.execute("UPDATE products SET stock=stock+? WHERE id=?", (item["quantity"], item["product_id"]))
        if restore_cart_session:
            # Put unpaid items back in the cart so the customer can try again.
            conn.execute("""
                INSERT INTO cart_items(session_id, product_id, quantity, size)
                SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM products WHERE id=?)
                ON CONFLICT(session_id, product_id, size)
                DO UPDATE SET quantity=cart_items.quantity+excluded.quantity
            """, (restore_cart_session, item["product_id"], item["quantity"], item["size"],
                  item["product_id"]))
    return True


def _take_stock_again(conn, order_id, session_id):
    """For a payment that arrives after its order expired: hold the stock again if possible."""
    items = conn.execute("""
        SELECT oi.product_id, oi.quantity, oi.size, p.stock FROM order_items oi
        LEFT JOIN products p ON p.id=oi.product_id WHERE oi.order_id=?
    """, (order_id,)).fetchall()
    if any(i["stock"] is None or i["stock"] < i["quantity"] for i in items):
        return False
    for i in items:
        conn.execute("UPDATE products SET stock=stock-? WHERE id=?", (i["quantity"], i["product_id"]))
        # These items were put back in the cart on expiry; take them out again.
        line = (session_id, i["product_id"], i["size"])
        conn.execute("DELETE FROM cart_items WHERE session_id=? AND product_id=? AND size=? AND quantity<=?",
                     line + (i["quantity"],))
        conn.execute("UPDATE cart_items SET quantity=quantity-? WHERE session_id=? AND product_id=? AND size=?",
                     (i["quantity"],) + line)
    conn.execute("UPDATE orders SET stock_held=1 WHERE id=?", (order_id,))
    return True


# ------------------------------- PAYMENTS -----------------------------------

def attach_gateway_order(order_id, gateway, gateway_order_id, amount_paise, currency="INR"):
    now = _now_iso()
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO payments(order_id, gateway, gateway_order_id, amount_paise, currency,
                                 status, created_at, updated_at)
            VALUES(?,?,?,?,?,'created',?,?)
        """, (order_id, gateway, gateway_order_id, amount_paise, currency, now, now))
        conn.commit()


def get_payment(gateway_order_id):
    """The payment row joined with its order's key fields, or None."""
    with get_connection() as conn:
        row = conn.execute("""
            SELECT p.*, o.order_number, o.session_id, o.status AS order_status, o.total,
                   o.customer_name, o.phone, o.payment_expires_at
            FROM payments p JOIN orders o ON o.id=p.order_id WHERE p.gateway_order_id=?
        """, (gateway_order_id,)).fetchone()
    return dict(row) if row else None


def latest_payment_for_order(order_number):
    with get_connection() as conn:
        row = conn.execute("""
            SELECT p.gateway_order_id FROM payments p JOIN orders o ON o.id=p.order_id
            WHERE o.order_number=? ORDER BY p.id DESC LIMIT 1
        """, (order_number,)).fetchone()
    return get_payment(row["gateway_order_id"]) if row else None


def mark_order_paid(gateway_order_id, gateway_payment_id):
    """Record a confirmed payment. Safe to call more than once for the same payment.

    Returns {"outcome": ..., "order_number": ...}; outcome is one of
    confirmed, already_paid, refund_due (paid but the order can't be filled)
    or unknown_order.
    """
    with get_connection() as conn:
        conn.begin_write()
        row = conn.execute("""
            SELECT p.id AS payment_id, p.status AS payment_row_status, o.id AS order_id,
                   o.order_number, o.status, o.session_id
            FROM payments p JOIN orders o ON o.id=p.order_id WHERE p.gateway_order_id=?
        """, (gateway_order_id,)).fetchone()
        if not row:
            return {"outcome": "unknown_order", "order_number": None}
        if row["payment_row_status"] in {"paid", "refund_due"}:
            return {"outcome": "already_paid", "order_number": row["order_number"]}

        can_fill = row["status"] == PENDING_PAYMENT or (
            row["status"] == PAYMENT_FAILED and _take_stock_again(conn, row["order_id"], row["session_id"]))
        if can_fill:
            outcome, payment_status = "confirmed", "paid"
            conn.execute("""UPDATE orders SET status='Confirmed', payment_status='paid',
                            payment_expires_at='' WHERE id=?""", (row["order_id"],))
        else:
            # Paid for an order that was cancelled, or expired and sold out:
            # the shop must refund it from the Razorpay dashboard.
            outcome, payment_status = "refund_due", "refund_due"
            conn.execute("UPDATE orders SET payment_status='refund_due' WHERE id=?", (row["order_id"],))
        conn.execute("""UPDATE payments SET status=?, gateway_payment_id=?, failure_reason='',
                        updated_at=? WHERE id=?""",
                     (payment_status, gateway_payment_id, _now_iso(), row["payment_id"]))
        conn.commit()
    return {"outcome": outcome, "order_number": row["order_number"]}


def record_failed_attempt(gateway_order_id, gateway_payment_id, reason):
    """A single failed attempt. The order stays pending: the customer can retry until it expires."""
    with get_connection() as conn:
        conn.execute("""UPDATE payments SET gateway_payment_id=?, failure_reason=?, updated_at=?
                        WHERE gateway_order_id=? AND status='created'""",
                     (gateway_payment_id, str(reason or "")[:300], _now_iso(), gateway_order_id))
        conn.commit()


def release_unpaid_order(order_id, reason="Payment not completed"):
    """Mark a pending online order as Payment failed, release its stock and restore the cart.

    Returns True if the order was released (False if it was no longer pending).
    """
    with get_connection() as conn:
        conn.begin_write()
        order = conn.execute("SELECT status, session_id FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order or order["status"] != PENDING_PAYMENT:
            return False
        conn.execute("""UPDATE orders SET status=?, payment_status='failed', payment_expires_at=''
                        WHERE id=?""", (PAYMENT_FAILED, order_id))
        conn.execute("""UPDATE payments SET status='failed', failure_reason=?, updated_at=?
                        WHERE order_id=? AND status='created'""",
                     (str(reason)[:300], _now_iso(), order_id))
        _release_stock(conn, order_id, restore_cart_session=order["session_id"])
        conn.commit()
    return True


def expired_unpaid_orders(now_iso=None):
    """Pending online orders whose payment window has passed."""
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT o.id AS order_id, o.order_number,
                   (SELECT gateway_order_id FROM payments p WHERE p.order_id=o.id
                    ORDER BY p.id DESC LIMIT 1) AS gateway_order_id
            FROM orders o
            WHERE o.status=? AND o.payment_expires_at != '' AND o.payment_expires_at <= ?
        """, (PENDING_PAYMENT, now_iso or _now_iso())).fetchall()
    return [dict(r) for r in rows]


def record_webhook_event(event_id, event):
    """Remember a processed webhook. Returns False if it was already recorded."""
    with get_connection() as conn:
        cur = conn.execute("INSERT INTO payment_events(event_id, event, received_at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                           (event_id, event, _now_iso()))
        conn.commit()
    return cur.rowcount == 1


def webhook_event_seen(event_id):
    with get_connection() as conn:
        return conn.execute("SELECT 1 FROM payment_events WHERE event_id=?", (event_id,)).fetchone() is not None


def low_stock_threshold():
    """Stock level at or below which a product needs restocking (env LOW_STOCK_THRESHOLD, default 5)."""
    try:
        return max(0, int(os.getenv("LOW_STOCK_THRESHOLD", "5")))
    except ValueError:
        return 5


def admin_summary():
    with get_connection() as conn:
        products = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
        revenue = conn.execute(
            f"SELECT COALESCE(SUM(total),0) FROM orders WHERE status NOT IN ({','.join('?' * len(NOT_SALES))})",
            NOT_SALES
        ).fetchone()[0]
        low_stock = conn.execute(
            "SELECT COUNT(*) FROM products WHERE stock <= ?", (low_stock_threshold(),)
        ).fetchone()[0]
        recent = [dict(r) for r in conn.execute(
            "SELECT order_number, customer_name, total, status, payment_status, created_at FROM orders ORDER BY id DESC LIMIT 20"
        ).fetchall()]
    return {"product_count": products, "order_count": orders,
            "revenue": round(revenue,2), "low_stock_count": low_stock,
            "recent_orders": recent}


def admin_orders():
    with get_connection() as conn:
        orders = [dict(r) for r in conn.execute("""
            SELECT o.*, (SELECT gateway_payment_id FROM payments p WHERE p.order_id=o.id
                         ORDER BY p.id DESC LIMIT 1) AS gateway_payment_id
            FROM orders o ORDER BY o.id DESC
        """)]
        lines = {}
        for item in conn.execute("SELECT order_id, product_name, size, quantity FROM order_items ORDER BY id"):
            size = f" ({item['size']})" if item["size"] else ""
            lines.setdefault(item["order_id"], []).append(f"{item['product_name']}{size} x{item['quantity']}")
    for order in orders:
        order["items"] = ", ".join(lines.get(order["id"], [])) or None
    return orders


def get_order(order_number):
    """One order with its line items, or None."""
    with get_connection() as conn:
        order = conn.execute(
            "SELECT * FROM orders WHERE order_number=?", (str(order_number).strip().upper(),)
        ).fetchone()
        if not order:
            return None
        items = conn.execute(
            "SELECT product_name, size, quantity, unit_price FROM order_items WHERE order_id=?",
            (order["id"],)
        ).fetchall()
    return {**dict(order), "items": [dict(i) for i in items]}


def get_order_for_customer(order_number, phone):
    """Order status for a customer, only if the phone matches the one used at checkout."""
    order = get_order(order_number)
    if not order or not phone_matches(phone, order["phone"]):
        return None
    return {
        "order_number": order["order_number"], "status": order["status"],
        "payment_method": order["payment_method"], "payment_status": order["payment_status"],
        "total": order["total"],
        "items": [{"name": i["product_name"], "size": i["size"], "quantity": i["quantity"]}
                  for i in order["items"]],
    }


def update_order_status(order_number, status):
    """Admin status change. Cancelling releases stock exactly once."""
    if status not in ADMIN_ORDER_STATUSES:
        raise ValueError("Invalid order status.")
    with get_connection() as conn:
        conn.begin_write()
        order = conn.execute(
            "SELECT id, status, payment_method, payment_status FROM orders WHERE order_number=?",
            (order_number,)
        ).fetchone()
        if not order:
            raise ValueError("Order not found.")
        current = order["status"]
        if current == PAYMENT_FAILED:
            raise ValueError("This order's payment failed; it cannot be changed.")
        # A cancelled order is terminal, so its stock can't be restored twice.
        if current == "Cancelled" and status != "Cancelled":
            raise ValueError("A cancelled order cannot be reopened.")
        if current == PENDING_PAYMENT and status != "Cancelled":
            raise ValueError("This order is waiting for online payment; it can only be cancelled.")
        if status == "Cancelled" and current in {"Shipped", "Delivered"}:
            raise ValueError("A shipped or delivered order cannot be cancelled here.")

        payment_status = order["payment_status"]
        if status == "Cancelled" and current != "Cancelled":
            _release_stock(conn, order["id"])
            if payment_status == "paid":
                payment_status = "refund_due"   # refund from the Razorpay dashboard
            elif payment_status == "pending":
                payment_status = "cancelled"
        if status == "Delivered" and payment_status == "cod":
            payment_status = "paid"             # cash collected on delivery
        conn.execute("UPDATE orders SET status=?, payment_status=? WHERE id=?",
                     (status, payment_status, order["id"]))
        conn.commit()
    return {"order_number": order_number, "status": status, "payment_status": payment_status}


def upsert_product(data, product_id=None):
    required = ["name", "category", "price", "stock"]
    if any(data.get(k) in (None, "") for k in required):
        raise ValueError("Name, category, price and stock are required.")
    image_url = str(data.get("image_url", "")).strip()
    is_web_url = image_url.lower().startswith(("https://", "http://"))
    is_local_product_path = (
        image_url.startswith("/products/")
        and ".." not in Path(image_url).parts
        and not image_url.startswith("//")
    )
    if image_url and not (is_web_url or is_local_product_path):
        raise ValueError("Image must be an http(s) URL or a safe /products/ image path.")
    values = (
        str(data["name"]).strip(), str(data.get("category","")).strip(),
        str(data.get("color","")).strip(), str(data.get("size","")).strip(),
        float(data["price"]), int(data["stock"]),
        str(data.get("description","")).strip(), image_url
    )
    if values[4] < 0 or values[5] < 0:
        raise ValueError("Price and stock cannot be negative.")
    with get_connection() as conn:
        if product_id:
            cur = conn.execute("""
                UPDATE products SET name=?,category=?,color=?,size=?,price=?,stock=?,
                    description=?,image_url=? WHERE id=?
            """, values + (product_id,))
            if not cur.rowcount:
                raise ValueError("Product not found.")
            pid = product_id
        else:
            cur = conn.execute("""
                INSERT INTO products(name,category,color,size,price,stock,description,image_url)
                VALUES(?,?,?,?,?,?,?,?)
            """, values)
            pid = cur.lastrowid
        conn.commit()
    return get_product(pid)


def delete_product(product_id):
    with get_connection() as conn:
        conn.execute("DELETE FROM cart_items WHERE product_id=?", (product_id,))
        cur = conn.execute("DELETE FROM products WHERE id=?", (product_id,))
        conn.commit()
        if not cur.rowcount:
            raise ValueError("Product not found.")


# -------------------------- OFFERS AND CALL CONSENT -------------------------

def active_offers(now_iso=None):
    """Return only active offers whose optional date window includes now."""
    now_iso = now_iso or datetime.now(timezone.utc).isoformat()
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT * FROM offers WHERE active=1
              AND (starts_at='' OR starts_at IS NULL OR starts_at<=?)
              AND (ends_at='' OR ends_at IS NULL OR ends_at>=?)
            ORDER BY id DESC
        """, (now_iso, now_iso)).fetchall()
    return [dict(row) for row in rows]


def all_offers():
    with get_connection() as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM offers ORDER BY id DESC").fetchall()]


def save_offer(data, offer_id=None):
    title = str(data.get("title", "")).strip()
    if not title:
        raise ValueError("Offer title is required.")
    discount_type = str(data.get("discount_type", "percentage")).lower().strip()
    if discount_type not in {"percentage", "fixed"}:
        raise ValueError("discount_type must be percentage or fixed.")
    value = float(data.get("discount_value", 0))
    if value <= 0 or (discount_type == "percentage" and value > 100):
        raise ValueError("Enter a valid discount value.")
    values = (title, str(data.get("description", "")).strip(), discount_type, value,
              str(data.get("coupon_code", "")).strip().upper(),
              str(data.get("applicable_categories", "")).strip(),
              str(data.get("starts_at", "")).strip(), str(data.get("ends_at", "")).strip(),
              str(data.get("terms", "")).strip(), int(bool(data.get("active", True))))
    with get_connection() as conn:
        if offer_id:
            cur = conn.execute("""UPDATE offers SET title=?,description=?,discount_type=?,
                discount_value=?,coupon_code=?,applicable_categories=?,starts_at=?,ends_at=?,
                terms=?,active=? WHERE id=?""", values + (offer_id,))
            if not cur.rowcount:
                raise ValueError("Offer not found.")
        else:
            conn.execute("""INSERT INTO offers(title,description,discount_type,discount_value,
                coupon_code,applicable_categories,starts_at,ends_at,terms,active,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", values + (datetime.now(timezone.utc).isoformat(),))
        conn.commit()
    return next((o for o in all_offers() if o["title"] == title), None)


def delete_offer(offer_id):
    with get_connection() as conn:
        cur = conn.execute("DELETE FROM offers WHERE id=?", (offer_id,))
        conn.commit()
        if not cur.rowcount:
            raise ValueError("Offer not found.")


def record_call_consent(phone, consent, scope="promotional offers", source="admin-recorded"):
    phone = re.sub(r"[\s()-]", "", str(phone or ""))
    if not re.fullmatch(r"\+?[1-9]\d{7,14}", phone):
        raise ValueError("Enter a valid phone number in international format.")
    now = datetime.now(timezone.utc).isoformat()
    status = "opted_in" if consent else "opted_out"
    with get_connection() as conn:
        conn.execute("""INSERT INTO call_consents(phone,consent_status,consent_scope,
            consent_source,consent_recorded_at,opted_out_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(phone) DO UPDATE SET consent_status=excluded.consent_status,
            consent_scope=excluded.consent_scope, consent_source=excluded.consent_source,
            consent_recorded_at=excluded.consent_recorded_at, opted_out_at=excluded.opted_out_at""",
            (phone, status, scope, source, now if consent else "", "" if consent else now))
        conn.commit()
    return {"phone": phone, "consent_status": status, "consent_scope": scope}


def list_call_consents():
    with get_connection() as conn:
        rows = conn.execute("SELECT phone,consent_status,consent_scope,consent_source,consent_recorded_at,opted_out_at FROM call_consents ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


# ---------------------------- NOTIFICATIONS ---------------------------------

def claim_notification(order_id, event):
    """Reserve the (order, event) notification. Returns its id, or None if it was already sent
    or attempted, so the same update never goes out twice."""
    now = _now_iso()
    with get_connection() as conn:
        cur = conn.execute("""INSERT INTO notifications(order_id, event, created_at, updated_at)
                              VALUES(?,?,?,?) ON CONFLICT DO NOTHING""", (order_id, event, now, now))
        conn.commit()
    return cur.lastrowid if cur.rowcount == 1 else None


def finish_notification(notification_id, status, channel="", recipient="", body="", provider_id="", error=""):
    with get_connection() as conn:
        conn.execute("""UPDATE notifications SET status=?, channel=?, recipient=?, body=?, provider_id=?,
                        error=?, updated_at=? WHERE id=?""",
                     (status, channel, recipient, body, provider_id, str(error)[:300], _now_iso(),
                      notification_id))
        conn.commit()


def recent_notifications(limit=30):
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT n.event, n.channel, n.recipient, n.status, n.error, n.updated_at, o.order_number
            FROM notifications n JOIN orders o ON o.id=n.order_id ORDER BY n.id DESC LIMIT ?
        """, (limit,)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------- WHATSAPP -----------------------------------

def record_inbound_message(message_sid, phone):
    """Remember an incoming WhatsApp message. False if Twilio already delivered it (a retry)."""
    with get_connection() as conn:
        cur = conn.execute("INSERT INTO whatsapp_inbound(message_sid, phone, received_at) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                           (message_sid, phone, _now_iso()))
        conn.commit()
    return cur.rowcount == 1


def touch_whatsapp_contact(phone, profile_name=""):
    """Record that the customer just wrote to us (opens WhatsApp's 24-hour reply window)."""
    now = _now_iso()
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO whatsapp_contacts(phone, profile_name, last_inbound_at, updated_at) VALUES(?,?,?,?)
            ON CONFLICT(phone) DO UPDATE SET last_inbound_at=excluded.last_inbound_at,
                profile_name=CASE WHEN excluded.profile_name != '' THEN excluded.profile_name
                                  ELSE whatsapp_contacts.profile_name END,
                updated_at=excluded.updated_at
        """, (phone, str(profile_name or "")[:100], now, now))
        conn.commit()


def whatsapp_contact(phone):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM whatsapp_contacts WHERE phone=?", (phone,)).fetchone()
    return dict(row) if row else None


def set_whatsapp_opt_out(phone, opted_out):
    now = _now_iso()
    with get_connection() as conn:
        conn.execute("""
            INSERT INTO whatsapp_contacts(phone, opted_out, updated_at) VALUES(?,?,?)
            ON CONFLICT(phone) DO UPDATE SET opted_out=excluded.opted_out, updated_at=excluded.updated_at
        """, (phone, int(bool(opted_out)), now))
        conn.commit()
