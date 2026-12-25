"""Staff and customer accounts: passwords, sign-in codes, sessions.

Staff (shop owner and employees) sign in with a username and password.
Customers sign in with a one-time code sent to their phone.

Security choices:
- Passwords: scrypt (memory-hard, Python standard library) with a random salt per password.
- Sessions: a random 32-byte token in an HttpOnly cookie. The database stores only its
  SHA-256 hash, so a leaked database does not contain usable sessions.
- CSRF: each session has its own random token. Every request that changes something must
  send it back in the X-CSRF-Token header (cookies are also SameSite=Lax).
- Sign-in codes: 6 digits, hashed, valid 10 minutes, at most 5 guesses, at most 3 codes
  per phone per 15 minutes. With Twilio Verify configured, Twilio creates and checks
  the codes instead.
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from backend.core.database import get_connection, phone_matches
from backend.services import twilio_messaging as messaging

log = logging.getLogger(__name__)

STAFF_COOKIE = "fs_staff"
CUSTOMER_COOKIE = "fs_customer"
STAFF_SESSION_HOURS = 12
CUSTOMER_SESSION_DAYS = 30
CODE_MINUTES = 10
CODE_MAX_ATTEMPTS = 5
CODES_PER_WINDOW = 3
CODE_WINDOW_MINUTES = 15
MIN_PASSWORD_LENGTH = 10
ROLES = ("owner", "staff")
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


class AuthError(Exception):
    """A sign-in problem with a message that is safe to show."""


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat()


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def production() -> bool:
    return os.getenv("APP_ENV", "development").strip().lower() == "production"


def cookie_secure() -> bool:
    """Secure cookies (HTTPS only) in production; COOKIE_SECURE overrides."""
    value = os.getenv("COOKIE_SECURE", "").strip().lower()
    return value in {"1", "true", "yes"} if value else production()


# ------------------------------- PASSWORDS ----------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        check = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), dklen=32,
                               n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(check.hex(), digest)
    except (ValueError, TypeError):
        return False


_DUMMY_HASH = None


def _dummy_check(password):
    """Spend the same time on unknown usernames, so timing doesn't reveal which exist."""
    global _DUMMY_HASH
    _DUMMY_HASH = _DUMMY_HASH or hash_password("not-a-real-password")
    verify_password(password, _DUMMY_HASH)


def check_password_rules(password: str):
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise AuthError(f"Use a password of at least {MIN_PASSWORD_LENGTH} characters.")
    if password.lower() in {"password123", "1234567890", "qwertyuiop", "fashionshop"}:
        raise AuthError("That password is too easy to guess.")


# -------------------------------- SESSIONS ----------------------------------

def create_session(kind: str, subject_id: int) -> tuple:
    """Returns (cookie token, csrf token)."""
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    lifetime = timedelta(hours=STAFF_SESSION_HOURS) if kind == "staff" else timedelta(days=CUSTOMER_SESSION_DAYS)
    with get_connection() as conn:
        conn.execute("""INSERT INTO auth_sessions(token_hash, kind, subject_id, csrf_token, created_at, expires_at)
                        VALUES(?,?,?,?,?,?)""",
                     (_sha256(token), kind, subject_id, csrf, _iso(_now()), _iso(_now() + lifetime)))
    return token, csrf


def session_for(kind: str, token: str):
    """The live session for a cookie value, or None."""
    if not token:
        return None
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM auth_sessions WHERE token_hash=? AND kind=?",
                           (_sha256(token), kind)).fetchone()
    if not row or row["expires_at"] <= _iso(_now()):
        return None
    return dict(row)


def end_session(token: str):
    if token:
        with get_connection() as conn:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash=?", (_sha256(token),))


def end_all_sessions(kind: str, subject_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE kind=? AND subject_id=?", (kind, subject_id))


def csrf_ok(session: dict, header_value: str) -> bool:
    return bool(header_value) and hmac.compare_digest(session["csrf_token"], header_value)


# ---------------------------------- STAFF -----------------------------------

def _clean_username(username: str) -> str:
    name = (username or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,40}", name):
        raise AuthError("Usernames are 3-40 characters: letters, numbers, dot, dash or underscore.")
    return name


def staff_count() -> int:
    with get_connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM staff_users").fetchone()[0]


def create_staff(username: str, password: str, role: str = "staff") -> dict:
    if role not in ROLES:
        raise AuthError("Role must be owner or staff.")
    name = _clean_username(username)
    check_password_rules(password)
    with get_connection() as conn:
        if conn.execute("SELECT 1 FROM staff_users WHERE username=?", (name,)).fetchone():
            raise AuthError("That username is taken.")
        cur = conn.execute("INSERT INTO staff_users(username, password_hash, role, created_at) VALUES(?,?,?,?)",
                           (name, hash_password(password), role, _iso(_now())))
    return {"id": cur.lastrowid, "username": name, "role": role, "active": 1}


def create_first_owner(setup_token: str, username: str, password: str) -> dict:
    """One-time set-up: the first owner account, authorised by ADMIN_TOKEN from .env."""
    expected = os.getenv("ADMIN_TOKEN", "")
    if staff_count():
        raise AuthError("The shop already has staff accounts. Sign in instead.")
    if len(expected) < 16 or expected.startswith("replace-this"):
        raise AuthError("Set ADMIN_TOKEN in .env to a long random value (16+ characters) and restart the server.")
    if not hmac.compare_digest(expected, setup_token or ""):
        raise AuthError("The set-up token does not match ADMIN_TOKEN in .env.")
    return create_staff(username, password, "owner")


def staff_sign_in(username: str, password: str) -> dict:
    try:
        name = _clean_username(username)
    except AuthError:
        name = ""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM staff_users WHERE username=?", (name,)).fetchone()
    if not row:
        _dummy_check(password or "")
        raise AuthError("Wrong username or password.")
    if not verify_password(password or "", row["password_hash"]) or not row["active"]:
        raise AuthError("Wrong username or password.")
    return public_staff(dict(row))


def mark_signed_in(staff_id: int):
    with get_connection() as conn:
        conn.execute("UPDATE staff_users SET last_login_at=? WHERE id=?", (_iso(_now()), staff_id))


def public_staff(row: dict) -> dict:
    return {k: row[k] for k in ("id", "username", "role", "active", "created_at", "last_login_at") if k in row}


def get_staff(staff_id: int):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM staff_users WHERE id=?", (staff_id,)).fetchone()
    return public_staff(dict(row)) if row else None


def list_staff():
    with get_connection() as conn:
        return [public_staff(dict(r)) for r in conn.execute("SELECT * FROM staff_users ORDER BY username")]


def update_staff(staff_id: int, acting_id: int, role=None, active=None, password=None) -> dict:
    current = get_staff(staff_id)
    if not current:
        raise AuthError("Staff account not found.")
    if staff_id == acting_id and (active == 0 or (role and role != "owner")):
        raise AuthError("You can't remove your own owner access.")
    if role is not None and role not in ROLES:
        raise AuthError("Role must be owner or staff.")
    with get_connection() as conn:
        if (current["role"] == "owner" and (role == "staff" or active == 0)):
            owners = conn.execute("SELECT COUNT(*) FROM staff_users WHERE role='owner' AND active=1").fetchone()[0]
            if owners <= 1:
                raise AuthError("The shop needs at least one active owner.")
        if role is not None:
            conn.execute("UPDATE staff_users SET role=? WHERE id=?", (role, staff_id))
        if active is not None:
            conn.execute("UPDATE staff_users SET active=? WHERE id=?", (int(bool(active)), staff_id))
        if password is not None:
            check_password_rules(password)
            conn.execute("UPDATE staff_users SET password_hash=? WHERE id=?", (hash_password(password), staff_id))
    if active == 0 or password is not None or role is not None:
        end_all_sessions("staff", staff_id)       # sign out everywhere after an access change
    return get_staff(staff_id)


# --------------------------- CUSTOMER SIGN-IN CODES -------------------------

def _verify_service():
    return os.getenv("TWILIO_VERIFY_SERVICE_SID", "").strip()


def dev_codes_allowed() -> bool:
    """Without Twilio, development prints sign-in codes to the server log. Never in production."""
    return not production() and os.getenv("DEV_LOGIN_CODES", "true").strip().lower() in {"1", "true", "yes"}


def sign_in_available() -> bool:
    return bool((_verify_service() and messaging.is_configured()) or messaging.sms_configured()
                or messaging.whatsapp_configured() or dev_codes_allowed())


def request_code(phone: str) -> dict:
    number = messaging.to_e164(phone)
    if not number:
        raise AuthError("Please enter a valid mobile number.")
    since = _iso(_now() - timedelta(minutes=CODE_WINDOW_MINUTES))
    with get_connection() as conn:
        recent = conn.execute("SELECT COUNT(*) FROM login_codes WHERE phone=? AND created_at >= ?",
                              (number, since)).fetchone()[0]
        if recent >= CODES_PER_WINDOW:
            raise AuthError("Too many codes requested. Please wait 15 minutes and try again.")
        # Recorded for every request (also with Twilio Verify) so the limit above applies.
        code = f"{secrets.randbelow(10 ** 6):06d}"
        conn.execute("""INSERT INTO login_codes(phone, code_hash, created_at, expires_at)
                        VALUES(?,?,?,?)""", (number, _sha256(number + ":" + code), _iso(_now()),
                                             _iso(_now() + timedelta(minutes=CODE_MINUTES))))
    if _verify_service() and messaging.is_configured():
        try:
            messaging.verify_start(number)
        except messaging.MessagingError as exc:
            log.error("Twilio Verify could not send a code: %s", exc)
            raise AuthError("We couldn't send a code right now. Please try again later.") from exc
        return {"sent": True, "channel": "sms"}
    body = f"Your Fashion Shop sign-in code is {code}. It expires in {CODE_MINUTES} minutes. Don't share it."
    from backend.services.notifications import send_to_customer
    status, channel, _sid, error = send_to_customer(number, body)
    if status == "sent":
        return {"sent": True, "channel": channel}
    if dev_codes_allowed():
        log.warning("DEVELOPMENT sign-in code for %s: %s (set up Twilio SMS/Verify for real delivery)",
                    number[:-4] + "XXXX", code)
        return {"sent": True, "channel": "server log (development)"}
    log.error("Sign-in code could not be sent: %s", error)
    raise AuthError("We couldn't send a code right now. Please try again later.")


def verify_code(phone: str, code: str) -> dict:
    number = messaging.to_e164(phone)
    code = re.sub(r"\D", "", code or "")
    if not number or len(code) != 6:
        raise AuthError("Enter the 6-digit code we sent you.")
    with get_connection() as conn:
        row = conn.execute("""SELECT * FROM login_codes WHERE phone=? AND used=0 ORDER BY id DESC LIMIT 1""",
                           (number,)).fetchone()
        if not row or row["expires_at"] <= _iso(_now()):
            raise AuthError("This code has expired. Ask for a new one.")
        if row["attempts"] >= CODE_MAX_ATTEMPTS:
            raise AuthError("Too many wrong tries. Ask for a new code.")
        conn.execute("UPDATE login_codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
    if _verify_service() and messaging.is_configured():
        correct = messaging.verify_check(number, code)
    else:
        correct = hmac.compare_digest(row["code_hash"], _sha256(number + ":" + code))
    if not correct:
        raise AuthError("That code is not right. Please check and try again.")
    with get_connection() as conn:
        conn.execute("UPDATE login_codes SET used=1 WHERE phone=? AND used=0", (number,))
        customer = conn.execute("SELECT * FROM customers WHERE phone=?", (number,)).fetchone()
        if customer:
            customer_id = customer["id"]
            conn.execute("UPDATE customers SET last_login_at=? WHERE id=?", (_iso(_now()), customer_id))
        else:
            customer_id = conn.execute("INSERT INTO customers(phone, created_at, last_login_at) VALUES(?,?,?)",
                                       (number, _iso(_now()), _iso(_now()))).lastrowid
        # The phone is now verified, so earlier guest orders placed with it become theirs.
        for order in conn.execute("SELECT id, phone FROM orders WHERE customer_id IS NULL").fetchall():
            if phone_matches(order["phone"], number):
                conn.execute("UPDATE orders SET customer_id=? WHERE id=?", (customer_id, order["id"]))
    return get_customer(customer_id)


# --------------------------------- CUSTOMERS --------------------------------

def get_customer(customer_id: int):
    with get_connection() as conn:
        row = conn.execute("SELECT id, phone, name, created_at FROM customers WHERE id=?", (customer_id,)).fetchone()
    return dict(row) if row else None


def update_customer_name(customer_id: int, name: str):
    with get_connection() as conn:
        conn.execute("UPDATE customers SET name=? WHERE id=?", ((name or "").strip()[:80], customer_id))
    return get_customer(customer_id)


def customer_orders(customer_id: int):
    with get_connection() as conn:
        orders = [dict(r) for r in conn.execute("""
            SELECT id, order_number, total, status, payment_method, payment_status, created_at
            FROM orders WHERE customer_id=? ORDER BY id DESC LIMIT 50""", (customer_id,))]
        for order in orders:
            order["items"] = [dict(i) for i in conn.execute(
                "SELECT product_name, size, quantity, unit_price FROM order_items WHERE order_id=?", (order["id"],))]
            del order["id"]
    return orders


def addresses(customer_id: int):
    with get_connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, label, address FROM customer_addresses WHERE customer_id=? ORDER BY id", (customer_id,))]


def add_address(customer_id: int, label: str, address: str):
    address = (address or "").strip()
    if len(address) < 10:
        raise AuthError("Please enter the full address.")
    with get_connection() as conn:
        if conn.execute("SELECT COUNT(*) FROM customer_addresses WHERE customer_id=?", (customer_id,)).fetchone()[0] >= 10:
            raise AuthError("You can save up to 10 addresses.")
        conn.execute("INSERT INTO customer_addresses(customer_id, label, address, created_at) VALUES(?,?,?,?)",
                     (customer_id, (label or "").strip()[:40], address[:500], _iso(_now())))
    return addresses(customer_id)


def delete_address(customer_id: int, address_id: int):
    with get_connection() as conn:
        conn.execute("DELETE FROM customer_addresses WHERE id=? AND customer_id=?", (address_id, customer_id))
    return addresses(customer_id)


# --------------------------------- CLEAN-UP ---------------------------------

def delete_expired():
    """Remove expired sessions and old sign-in codes (run daily)."""
    now = _iso(_now())
    with get_connection() as conn:
        sessions = conn.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,)).rowcount
        codes = conn.execute("DELETE FROM login_codes WHERE created_at <= ?",
                             (_iso(_now() - timedelta(days=1)),)).rowcount
    return {"sessions": sessions, "codes": codes}
