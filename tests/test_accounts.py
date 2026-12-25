"""Phase 6 tests: staff accounts, roles, CSRF, customer sign-in codes, order history, addresses.

Twilio is replaced by a fake; every test uses its own temporary database.
"""
import os
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")   # per-IP limits would trip across tests; see test_security
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core import database
from backend.main import app
from backend.services import auth, notifications
from backend.services import twilio_messaging as messaging

try:
    from support import TEST_PASSWORD, staff_client
except ImportError:          # run as tests.<module>
    from tests.support import TEST_PASSWORD, staff_client

PHONE = "+919876543210"
ENV = {
    "ADMIN_TOKEN": "setup-secret-0123456789", "APP_ENV": "development", "DEV_LOGIN_CODES": "false", "COD_ENABLED": "true",
    "TWILIO_ACCOUNT_SID": "AC" + "0" * 32, "TWILIO_AUTH_TOKEN": "test-token", "TWILIO_SMS_FROM": "+15005550006",
    "TWILIO_WHATSAPP_FROM": "", "TWILIO_WHATSAPP_TEMPLATE_SID": "", "TWILIO_VERIFY_SERVICE_SID": "",
    "GEMINI_API_KEY": "", "RAZORPAY_KEY_ID": "", "RAZORPAY_KEY_SECRET": "", "COOKIE_SECURE": "",
}


class AccountTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "accounts-test.db"
        database.initialize_database()
        self.sent = []
        self.patches = [
            patch.dict(os.environ, ENV),
            patch("backend.services.vector_store.get_vector_store", return_value=None),
            patch("backend.services.vector_store.start", lambda *a, **k: None),
            patch.object(notifications, "run_in_background", False),
            patch.object(messaging, "_create", side_effect=lambda **kw: self.sent.append(kw) or f"SM{len(self.sent)}"),
        ]
        for p in self.patches:
            p.start()
        self.client = TestClient(app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()

    def last_code(self):
        return re.search(r"\b(\d{6})\b", self.sent[-1]["body"]).group(1)

    def customer_client(self, phone=PHONE):
        client = TestClient(app)
        self.assertEqual(client.post("/api/auth/customer/request-code", json={"phone": phone}).status_code, 200)
        r = client.post("/api/auth/customer/verify", json={"phone": phone, "code": self.last_code()})
        self.assertEqual(r.status_code, 200, r.text)
        client.headers["X-CSRF-Token"] = r.json()["csrf_token"]
        return client

    def place_order(self, client, session="shop-1", phone=PHONE):
        product = next(p for p in database.all_products() if p["stock"] > 2)
        size = (product["size"] or "M").split(",")[0].strip()
        database.add_to_cart(session, product["id"], 1, size)
        r = client.post("/api/checkout", json={"session_id": session, "customer_name": "Asha",
                                               "phone": phone, "address": "12 MG Road, Pune 411001",
                                               "payment_method": "cod"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()


class PasswordTests(unittest.TestCase):
    def test_hash_and_verify(self):
        stored = auth.hash_password("a long passphrase")
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertNotIn("a long passphrase", stored)
        self.assertTrue(auth.verify_password("a long passphrase", stored))
        self.assertFalse(auth.verify_password("a long passphrasE", stored))
        self.assertNotEqual(stored, auth.hash_password("a long passphrase"))     # random salt
        self.assertFalse(auth.verify_password("x", "garbage"))


class StaffTests(AccountTestCase):
    def test_admin_api_needs_sign_in(self):
        self.assertEqual(self.client.get("/api/admin/orders").status_code, 401)
        self.assertEqual(self.client.get("/api/admin/orders", headers={"X-Admin-Token": "setup-secret-0123456789"}).status_code, 401)

    def test_first_owner_setup(self):
        self.assertTrue(self.client.get("/api/auth/staff/status").json()["setup_needed"])
        bad = self.client.post("/api/auth/staff/setup", json={"setup_token": "wrong", "username": "owner",
                                                              "password": TEST_PASSWORD})
        self.assertEqual(bad.status_code, 400)
        with patch.dict(os.environ, {"ADMIN_TOKEN": "replace-this-with-a-long-random-secret"}):
            placeholder = self.client.post("/api/auth/staff/setup", json={
                "setup_token": "replace-this-with-a-long-random-secret", "username": "owner", "password": TEST_PASSWORD})
        self.assertIn("long random value", placeholder.json()["detail"])
        short = self.client.post("/api/auth/staff/setup", json={"setup_token": "setup-secret-0123456789", "username": "owner",
                                                                "password": "short"})
        self.assertIn("at least", short.json()["detail"])
        r = self.client.post("/api/auth/staff/setup", json={"setup_token": "setup-secret-0123456789", "username": "Owner",
                                                            "password": TEST_PASSWORD})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["staff"]["role"], "owner")
        self.assertEqual(r.json()["staff"]["username"], "owner")
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)
        # Set-up works only once.
        again = TestClient(app).post("/api/auth/staff/setup", json={"setup_token": "setup-secret-0123456789",
                                                                    "username": "other", "password": TEST_PASSWORD})
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self.client.get("/api/admin/orders").status_code, 200)

    def test_login_logout_and_csrf(self):
        auth.create_staff("asha", TEST_PASSWORD, "staff")
        wrong = self.client.post("/api/auth/staff/login", json={"username": "asha", "password": "nope-nope-nope"})
        unknown = self.client.post("/api/auth/staff/login", json={"username": "ghost", "password": TEST_PASSWORD})
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.json(), unknown.json())         # same message: usernames aren't revealed
        r = self.client.post("/api/auth/staff/login", json={"username": "asha", "password": TEST_PASSWORD})
        csrf = r.json()["csrf_token"]
        self.assertEqual(self.client.get("/api/admin/orders").status_code, 200)
        # Changes need the CSRF header.
        self.assertEqual(self.client.post("/api/admin/search-index/rebuild").status_code, 403)
        self.assertEqual(self.client.post("/api/admin/search-index/rebuild",
                                          headers={"X-CSRF-Token": "forged"}).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/staff/logout", headers={"X-CSRF-Token": csrf}).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/orders").status_code, 401)
        with database.get_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0], 0)

    def test_sessions_stored_hashed_and_expire(self):
        client = staff_client("staff", "ravi")
        token = client.cookies.get(auth.STAFF_COOKIE)
        with database.get_connection() as conn:
            stored = conn.execute("SELECT token_hash FROM auth_sessions").fetchone()[0]
            self.assertNotEqual(stored, token)
            conn.execute("UPDATE auth_sessions SET expires_at=?",
                         ((datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),))
        self.assertEqual(client.get("/api/admin/orders").status_code, 401)
        self.assertEqual(auth.delete_expired()["sessions"], 1)

    def test_staff_role_limits(self):
        staff = staff_client("staff", "ravi")
        product = database.all_products()[0]
        self.assertEqual(staff.put(f"/api/admin/products/{product['id']}", json=product).status_code, 200)
        self.assertEqual(staff.delete(f"/api/admin/products/{product['id']}").status_code, 403)
        self.assertEqual(staff.get("/api/admin/staff").status_code, 403)
        owner = staff_client("owner", "meera")
        self.assertEqual(owner.delete(f"/api/admin/products/{product['id']}").status_code, 200)

    def test_owner_manages_staff(self):
        owner = staff_client("owner", "meera")
        r = owner.post("/api/admin/staff", json={"username": "ravi", "password": TEST_PASSWORD, "role": "staff"})
        self.assertEqual(r.status_code, 200)
        ravi = TestClient(app)
        ravi.post("/api/auth/staff/login", json={"username": "ravi", "password": TEST_PASSWORD})
        self.assertEqual(ravi.get("/api/admin/orders").status_code, 200)
        # Deactivating signs ravi out everywhere and blocks new sign-ins.
        self.assertEqual(owner.patch(f"/api/admin/staff/{r.json()['id']}", json={"active": False}).status_code, 200)
        self.assertEqual(ravi.get("/api/admin/orders").status_code, 401)
        again = ravi.post("/api/auth/staff/login", json={"username": "ravi", "password": TEST_PASSWORD})
        self.assertEqual(again.status_code, 401)
        # The last owner can't be removed.
        me = owner.get("/api/auth/staff/status").json()["staff"]["id"]
        self.assertEqual(owner.patch(f"/api/admin/staff/{me}", json={"role": "staff"}).status_code, 400)
        listed = owner.get("/api/admin/staff").json()["staff"]
        self.assertFalse(any("password" in k for s in listed for k in s))


class CustomerTests(AccountTestCase):
    def test_code_sign_in_and_account(self):
        client = TestClient(app)
        r = client.post("/api/auth/customer/request-code", json={"phone": "98765 43210"})
        self.assertEqual(r.json(), {"sent": True, "channel": "sms"})
        self.assertEqual(self.sent[-1]["to"], PHONE)
        code = self.last_code()
        with database.get_connection() as conn:
            self.assertNotIn(code, conn.execute("SELECT code_hash FROM login_codes").fetchone()[0])
        bad = client.post("/api/auth/customer/verify", json={"phone": PHONE, "code": "000000" if code != "000000" else "111111"})
        self.assertEqual(bad.status_code, 400)
        ok = client.post("/api/auth/customer/verify", json={"phone": PHONE, "code": code})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["customer"]["phone"], PHONE)
        # A code works once.
        reuse = TestClient(app).post("/api/auth/customer/verify", json={"phone": PHONE, "code": code})
        self.assertEqual(reuse.status_code, 400)
        self.assertEqual(client.get("/api/account").json()["orders"], [])

    def test_code_limits(self):
        client = TestClient(app)
        for _ in range(auth.CODES_PER_WINDOW):
            self.assertEqual(client.post("/api/auth/customer/request-code", json={"phone": PHONE}).status_code, 200)
        self.assertEqual(client.post("/api/auth/customer/request-code", json={"phone": PHONE}).status_code, 429)
        code = self.last_code()
        wrong = "123456" if code != "123456" else "654321"
        for _ in range(auth.CODE_MAX_ATTEMPTS):
            client.post("/api/auth/customer/verify", json={"phone": PHONE, "code": wrong})
        r = client.post("/api/auth/customer/verify", json={"phone": PHONE, "code": code})
        self.assertIn("Too many", r.json()["detail"])           # even the right code is refused now

    def test_expired_code(self):
        client = TestClient(app)
        client.post("/api/auth/customer/request-code", json={"phone": PHONE})
        with database.get_connection() as conn:
            conn.execute("UPDATE login_codes SET expires_at=?",
                         ((datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),))
        r = client.post("/api/auth/customer/verify", json={"phone": PHONE, "code": self.last_code()})
        self.assertIn("expired", r.json()["detail"])

    def test_dev_codes_only_outside_production(self):
        with patch.dict(os.environ, {"TWILIO_SMS_FROM": "", "TWILIO_AUTH_TOKEN": "", "DEV_LOGIN_CODES": "true"}):
            with self.assertLogs("backend.services.auth", "WARNING") as logs:
                r = TestClient(app).post("/api/auth/customer/request-code", json={"phone": PHONE})
            self.assertEqual(r.status_code, 200)
            self.assertNotIn(PHONE, " ".join(logs.output))        # phone is masked in logs
            with patch.dict(os.environ, {"APP_ENV": "production"}):
                r = TestClient(app).post("/api/auth/customer/request-code", json={"phone": "+919800000001"})
                self.assertEqual(r.status_code, 400)

    def test_orders_link_to_account(self):
        guest = TestClient(app)
        old = self.place_order(guest, session="guest-1")                     # placed before signing in
        other = self.place_order(guest, session="guest-2", phone="+919811111111")
        client = self.customer_client()
        orders = client.get("/api/account").json()["orders"]
        self.assertEqual([o["order_number"] for o in orders], [old["order_number"]])   # verified phone claims it
        new = self.place_order(client, session="shop-2")
        orders = client.get("/api/account").json()["orders"]
        self.assertEqual([o["order_number"] for o in orders], [new["order_number"], old["order_number"]])
        self.assertTrue(orders[0]["items"])
        self.assertNotIn(other["order_number"], [o["order_number"] for o in orders])

    def test_addresses_and_name(self):
        client = self.customer_client()
        self.assertEqual(client.post("/api/account/addresses", json={"label": "Home", "address": "short"}).status_code, 422)
        saved = client.post("/api/account/addresses", json={"label": "Home",
                                                            "address": "12 MG Road, Pune 411001"}).json()["addresses"]
        self.assertEqual(saved[0]["label"], "Home")
        # Another customer can't delete it.
        intruder = self.customer_client("+919822222222")
        intruder.delete(f"/api/account/addresses/{saved[0]['id']}")
        self.assertEqual(len(client.get("/api/account").json()["addresses"]), 1)
        self.assertEqual(client.patch("/api/account", json={"name": "Asha"}).json()["customer"]["name"], "Asha")
        self.assertEqual(client.delete(f"/api/account/addresses/{saved[0]['id']}").json()["addresses"], [])
        self.assertEqual(client.post("/api/account/addresses", json={"address": "12 MG Road, Pune"},
                                     headers={"X-CSRF-Token": ""}).status_code, 403)

    def test_account_needs_sign_in(self):
        self.assertEqual(self.client.get("/api/account").status_code, 401)


if __name__ == "__main__":
    unittest.main()
