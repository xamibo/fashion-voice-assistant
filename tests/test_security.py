"""Phase 6 tests: security headers, request ids, rate limits, log redaction,
health/readiness, production cookies and the retention job."""
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core import database, observability
from backend.main import app
from backend.services import auth, maintenance

try:
    from support import TEST_PASSWORD
except ImportError:          # run as tests.<module>
    from tests.support import TEST_PASSWORD


class SecurityTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "security-test.db"
        database.initialize_database()
        self.patches = [
            patch.dict(os.environ, {"RATE_LIMIT_ENABLED": "true", "APP_ENV": "development", "COOKIE_SECURE": ""}),
            patch("backend.services.vector_store.get_vector_store", return_value=None),
            patch("backend.services.vector_store.start", lambda *a, **k: None),
        ]
        for p in self.patches:
            p.start()
        observability.limiter.reset()
        self.client = TestClient(app)

    def tearDown(self):
        observability.limiter.reset()
        for p in reversed(self.patches):
            p.stop()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()


class HeaderTests(SecurityTestCase):
    def test_security_headers_on_pages_and_api(self):
        for path in ("/", "/api/products"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")
            self.assertEqual(r.headers["x-frame-options"], "DENY")
            csp = r.headers["content-security-policy"]
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertIn("https://checkout.razorpay.com", csp)
            self.assertNotIn("'unsafe-eval'", csp)
        self.assertEqual(self.client.get("/api/products").headers["cache-control"], "no-store")
        self.assertNotIn("strict-transport-security", self.client.get("/").headers)   # plain http
        https = TestClient(app, base_url="https://shop.example")
        self.assertIn("max-age", https.get("/").headers["strict-transport-security"])

    def test_request_id(self):
        r = self.client.get("/api/products")
        self.assertRegex(r.headers["x-request-id"], r"^[0-9a-f]{16}$")
        r = self.client.get("/api/products", headers={"X-Request-ID": "trace-abc12345"})
        self.assertEqual(r.headers["x-request-id"], "trace-abc12345")
        r = self.client.get("/api/products", headers={"X-Request-ID": "bad id\nwith newline"})
        self.assertNotIn("bad", r.headers["x-request-id"])

    def test_no_cors_by_default(self):
        r = self.client.get("/api/products", headers={"Origin": "https://evil.example"})
        self.assertNotIn("access-control-allow-origin", r.headers)

    def test_unhandled_errors_hide_details(self):
        with patch("backend.routes.shop.all_products", side_effect=RuntimeError("db password=hunter2")):
            client = TestClient(app, raise_server_exceptions=False)
            with self.assertLogs("backend.http", "ERROR"):
                r = client.get("/api/products")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("hunter2", r.text)
        self.assertIn("request_id", r.json())


class RateLimitTests(SecurityTestCase):
    def test_staff_login_is_limited(self):
        auth.create_staff("meera", TEST_PASSWORD, "owner")
        codes = [self.client.post("/api/auth/staff/login", json={"username": "meera", "password": "wrong-password"}).status_code
                 for _ in range(10)]
        self.assertEqual(set(codes), {401})
        r = self.client.post("/api/auth/staff/login", json={"username": "meera", "password": TEST_PASSWORD})
        self.assertEqual(r.status_code, 429)          # even the right password must wait
        self.assertIn("retry-after", r.headers)
        self.assertEqual(self.client.get("/api/products").status_code, 200)   # other routes unaffected

    def test_limits_can_be_switched_off(self):
        with patch.dict(os.environ, {"RATE_LIMIT_ENABLED": "false"}):
            for _ in range(12):
                self.assertNotEqual(self.client.post("/api/auth/staff/login",
                                                     json={"username": "x", "password": "y"}).status_code, 429)


class RedactionTests(unittest.TestCase):
    def test_secrets_are_redacted(self):
        text = observability.redact(
            "key=AIzaSyA1234567890abcdefghijklmnop secret: abc123 token=xyz "
            "rzp_live_ABCdef123 postgresql+psycopg://shop:s3cret@db:5432/fashion password=hunter2")
        for secret in ("AIzaSyA1234567890", "abc123", "xyz", "ABCdef123", "s3cret", "hunter2"):
            self.assertNotIn(secret, text)
        self.assertIn("rzp_live_", text)
        self.assertIn("@db:5432", text)

    def test_json_log_lines(self):
        formatter = observability.JsonFormatter()
        record = logging.LogRecord("backend.test", logging.WARNING, __file__, 1, "Gemini failed: key=%s",
                                   ("AIzaSyA1234567890abcdefghijklmnop",), None)
        record.request_id = "abc12345"
        entry = json.loads(formatter.format(record))
        self.assertEqual(entry["level"], "warning")
        self.assertEqual(entry["request_id"], "abc12345")
        self.assertNotIn("AIza", entry["message"])


class HealthTests(SecurityTestCase):
    def test_ready(self):
        r = self.client.get("/ready")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["revision"], "0002")
        with database.get_connection() as conn:
            conn.execute("UPDATE alembic_version SET version_num='0001'")
        self.assertEqual(self.client.get("/ready").status_code, 503)

    def test_health_details_hidden_in_production(self):
        self.assertIn("gemini_configured", self.client.get("/health").json())
        with patch.dict(os.environ, {"APP_ENV": "production"}):
            self.assertEqual(self.client.get("/health").json(), {"status": "ok"})

    def test_production_cookies_are_secure(self):
        auth.create_staff("meera", TEST_PASSWORD, "owner")
        with patch.dict(os.environ, {"APP_ENV": "production"}):
            r = self.client.post("/api/auth/staff/login", json={"username": "meera", "password": TEST_PASSWORD})
        self.assertIn("secure", r.headers["set-cookie"].lower())
        r = self.client.post("/api/auth/staff/login", json={"username": "meera", "password": TEST_PASSWORD})
        self.assertNotIn("secure", r.headers["set-cookie"].lower())    # local http still works


class RetentionTests(SecurityTestCase):
    def test_old_chat_text_is_removed_but_stats_kept(self):
        old = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
        new = datetime.now(timezone.utc).isoformat()
        with database.get_connection() as conn:
            for session, when in (("old", old), ("new", new), ("flagged", old)):
                conn.execute("INSERT INTO conversations(session_id, role, content, created_at) VALUES(?,?,?,?)",
                             (session, "user", "my phone is 98765 43210", when))
                conn.execute("""INSERT INTO events(created_at, kind, session_id, message, reply, topic)
                                VALUES(?,?,?,?,?,?)""", (when, "turn", session, "my address is ...", "ok", "orders"))
            conn.execute("""INSERT INTO conversation_reviews(session_id, note, status, created_at, updated_at)
                            VALUES('flagged','check','open',?,?)""", (new, new))
        with patch.dict(os.environ, {"CHAT_RETENTION_DAYS": "90"}):
            result = maintenance.apply_retention()
        self.assertEqual(result["conversations"], 1)
        self.assertEqual(result["events_redacted"], 1)
        with database.get_connection() as conn:
            self.assertEqual(sorted(r[0] for r in conn.execute("SELECT session_id FROM conversations")), ["flagged", "new"])
            rows = {r["session_id"]: dict(r) for r in conn.execute("SELECT session_id, message, topic FROM events")}
        self.assertEqual(rows["old"]["message"], "")
        self.assertEqual(rows["old"]["topic"], "orders")          # analytics still counts it
        self.assertNotEqual(rows["flagged"]["message"], "")        # kept while under review
        with patch.dict(os.environ, {"CHAT_RETENTION_DAYS": "0"}):
            self.assertEqual(maintenance.apply_retention()["conversations"], 0)
        self.assertIsNotNone(maintenance.run_daily())


if __name__ == "__main__":
    unittest.main()
