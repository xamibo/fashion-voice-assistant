"""Database schema (SQLAlchemy), shared by SQLite and PostgreSQL.

Alembic migrations in migrations/versions are generated from this file:
    0001  the schema as it was after phase 5 (existing SQLite databases are stamped with it)
    0002  phase 6: staff accounts, customer accounts, sign-in codes, orders.customer_id

Timestamps are ISO-8601 UTC strings and flags are 0/1 integers, as in the
original SQLite database, so both databases store identical values.
"""
from sqlalchemy import (
    CheckConstraint, Column, Float, ForeignKey, Index, Integer, MetaData, PrimaryKeyConstraint,
    Table, Text, UniqueConstraint, text,
)

metadata = MetaData()


def _id():
    return Column("id", Integer, primary_key=True, autoincrement=True)


def _text(name, default="", nullable=False, **kw):
    return Column(name, Text, nullable=nullable, server_default=text(f"'{default}'"), **kw)


products = Table(
    "products", metadata, _id(),
    Column("name", Text, nullable=False),
    _text("category", nullable=True), _text("color", nullable=True), _text("size", nullable=True),
    Column("price", Float, nullable=False, server_default=text("0")),
    Column("stock", Integer, nullable=False, server_default=text("0")),
    _text("description", nullable=True), _text("image_url", nullable=True),
)

conversations = Table(
    "conversations", metadata, _id(),
    Column("session_id", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    CheckConstraint("role IN ('user','assistant')", name="ck_conversations_role"),
    Index("idx_conversations_session", "session_id", "id"),
)

cart_items = Table(
    "cart_items", metadata, _id(),
    Column("session_id", Text, nullable=False),
    Column("product_id", Integer, ForeignKey("products.id"), nullable=False),
    Column("quantity", Integer, nullable=False, server_default=text("1")),
    _text("size"),
    CheckConstraint("quantity > 0", name="ck_cart_items_quantity"),
    UniqueConstraint("session_id", "product_id", "size", name="uq_cart_items_line"),
)

orders = Table(
    "orders", metadata, _id(),
    Column("order_number", Text, nullable=False, unique=True),
    Column("session_id", Text, nullable=False),
    Column("customer_name", Text, nullable=False),
    Column("phone", Text, nullable=False),
    Column("address", Text, nullable=False),
    Column("total", Float, nullable=False),
    _text("status", "Received"),
    Column("created_at", Text, nullable=False),
    _text("payment_method"), _text("payment_status"), _text("payment_expires_at"),
    Column("stock_held", Integer, nullable=False, server_default=text("1")),
    Column("notify_opt_in", Integer, nullable=False, server_default=text("0")),
)

notifications = Table(
    "notifications", metadata, _id(),
    Column("order_id", Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
    Column("event", Text, nullable=False),
    _text("channel"), _text("recipient"), _text("body"), _text("status", "pending"),
    _text("provider_id"), _text("error"),
    Column("created_at", Text, nullable=False), Column("updated_at", Text, nullable=False),
    UniqueConstraint("order_id", "event", name="uq_notifications_order_event"),
)

whatsapp_contacts = Table(
    "whatsapp_contacts", metadata,
    Column("phone", Text, primary_key=True),
    _text("profile_name"), _text("last_inbound_at"),
    Column("opted_out", Integer, nullable=False, server_default=text("0")),
    Column("updated_at", Text, nullable=False),
)

whatsapp_inbound = Table(
    "whatsapp_inbound", metadata,
    Column("message_sid", Text, primary_key=True),
    Column("phone", Text, nullable=False),
    Column("received_at", Text, nullable=False),
)

events = Table(
    "events", metadata, _id(),
    Column("created_at", Text, nullable=False),
    _text("kind", "turn"),
    Column("session_id", Text, nullable=False),
    _text("channel", "web"), _text("language"), _text("mode"), _text("topic"),
    _text("message"), _text("reply"), _text("tools", "[]"), _text("product_ids", "[]"),
    _text("unmatched_search"),
    Column("cart_changed", Integer, nullable=False, server_default=text("0")),
    Column("response_ms", Integer, nullable=False, server_default=text("0")),
    _text("error"),
    CheckConstraint("kind IN ('turn','cart_add')", name="ck_events_kind"),
    Index("idx_events_time", "created_at"),
    Index("idx_events_session", "session_id", "id"),
)

conversation_reviews = Table(
    "conversation_reviews", metadata, _id(),
    Column("session_id", Text, nullable=False),
    Column("event_id", Integer, ForeignKey("events.id", ondelete="SET NULL")),
    _text("note"), _text("status", "open"),
    Column("created_at", Text, nullable=False), Column("updated_at", Text, nullable=False),
    CheckConstraint("status IN ('open','resolved')", name="ck_reviews_status"),
)

wishlist_items = Table(
    "wishlist_items", metadata,
    Column("session_id", Text, nullable=False),
    Column("product_id", Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
    Column("created_at", Text, nullable=False),
    PrimaryKeyConstraint("session_id", "product_id", name="pk_wishlist_items"),
)

back_in_stock_requests = Table(
    "back_in_stock_requests", metadata, _id(),
    Column("product_id", Integer, ForeignKey("products.id", ondelete="CASCADE"), nullable=False),
    Column("phone", Text, nullable=False),
    _text("status", "waiting"), _text("channel"), _text("error"),
    Column("created_at", Text, nullable=False), _text("notified_at"),
    UniqueConstraint("product_id", "phone", "status", name="uq_back_in_stock"),
)

low_stock_alerts = Table(
    "low_stock_alerts", metadata,
    Column("product_id", Integer, ForeignKey("products.id", ondelete="CASCADE"), primary_key=True),
    Column("stock", Integer, nullable=False),
    Column("alerted_at", Text, nullable=False),
    _text("status"), _text("error"),
)

payments = Table(
    "payments", metadata, _id(),
    Column("order_id", Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
    Column("gateway", Text, nullable=False),
    Column("gateway_order_id", Text, nullable=False, unique=True),
    _text("gateway_payment_id"),
    Column("amount_paise", Integer, nullable=False),
    _text("currency", "INR"), _text("status", "created"), _text("failure_reason"),
    Column("created_at", Text, nullable=False), Column("updated_at", Text, nullable=False),
)

payment_events = Table(
    "payment_events", metadata,
    Column("event_id", Text, primary_key=True),
    Column("event", Text, nullable=False),
    Column("received_at", Text, nullable=False),
)

order_items = Table(
    "order_items", metadata, _id(),
    Column("order_id", Integer, ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
    Column("product_id", Integer),
    Column("product_name", Text, nullable=False),
    Column("unit_price", Float, nullable=False),
    Column("quantity", Integer, nullable=False),
    _text("size"),
)

offers = Table(
    "offers", metadata, _id(),
    Column("title", Text, nullable=False),
    _text("description"), _text("discount_type", "percentage"),
    Column("discount_value", Float, nullable=False, server_default=text("0")),
    _text("coupon_code", nullable=True), _text("applicable_categories", nullable=True),
    _text("starts_at", nullable=True), _text("ends_at", nullable=True), _text("terms", nullable=True),
    Column("active", Integer, nullable=False, server_default=text("1")),
    Column("created_at", Text, nullable=False),
)

call_consents = Table(
    "call_consents", metadata, _id(),
    Column("phone", Text, nullable=False, unique=True),
    _text("consent_status", "unknown"), _text("consent_scope"),
    _text("consent_source", nullable=True), _text("consent_recorded_at", nullable=True),
    _text("opted_out_at", nullable=True),
)

BASELINE = [t.name for t in metadata.sorted_tables]

# ------------------------------- PHASE 6 ------------------------------------

staff_users = Table(
    "staff_users", metadata, _id(),
    Column("username", Text, nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    _text("role", "staff"),
    Column("active", Integer, nullable=False, server_default=text("1")),
    Column("created_at", Text, nullable=False), _text("last_login_at"),
    CheckConstraint("role IN ('owner','staff')", name="ck_staff_role"),
)

customers = Table(
    "customers", metadata, _id(),
    Column("phone", Text, nullable=False, unique=True),
    _text("name"),
    Column("created_at", Text, nullable=False), _text("last_login_at"),
)

customer_addresses = Table(
    "customer_addresses", metadata, _id(),
    Column("customer_id", Integer, ForeignKey("customers.id", ondelete="CASCADE"), nullable=False),
    _text("label"),
    Column("address", Text, nullable=False),
    Column("created_at", Text, nullable=False),
)

# Signed-in browser sessions for staff and customers. Only a SHA-256 hash of the
# cookie value is stored, so a database leak does not reveal usable sessions.
auth_sessions = Table(
    "auth_sessions", metadata,
    Column("token_hash", Text, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("subject_id", Integer, nullable=False),
    Column("csrf_token", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Column("expires_at", Text, nullable=False),
    CheckConstraint("kind IN ('staff','customer')", name="ck_auth_sessions_kind"),
    Index("idx_auth_sessions_subject", "kind", "subject_id"),
)

# One-time sign-in codes (hashed), with an attempt counter.
login_codes = Table(
    "login_codes", metadata, _id(),
    Column("phone", Text, nullable=False),
    Column("code_hash", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Column("expires_at", Text, nullable=False),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("used", Integer, nullable=False, server_default=text("0")),
    Index("idx_login_codes_phone", "phone", "id"),
)

# orders.customer_id is added by migration 0002 (an ALTER on existing databases).
orders.append_column(Column("customer_id", Integer, ForeignKey("customers.id", ondelete="SET NULL")))

PHASE6 = ["staff_users", "customers", "customer_addresses", "auth_sessions", "login_codes"]

# Tables with an integer "id" key: inserts into them return the new id.
ID_TABLES = {t.name for t in metadata.sorted_tables if "id" in t.c and t.c.id.primary_key}
