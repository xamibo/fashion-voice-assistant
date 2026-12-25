"""Phase 2 tests: checkout, Razorpay payments, stock holds, expiry, refunds, tracking.

Razorpay's network calls are replaced with fakes; signatures are computed with
real HMAC-SHA256 exactly as Razorpay does, using test secrets.
"""
import hashlib
import hmac
import json
import os
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")   # per-IP limits would trip across tests; see test_security
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core import database
from backend.main import app
from backend.services import payments
from backend.services import razorpay_gateway as gateway

KEY_SECRET = "test_key_secret"
WEBHOOK_SECRET = "test_webhook_secret"
TEST_ENV = {"RAZORPAY_KEY_ID": "rzp_test_ABC123", "RAZORPAY_KEY_SECRET": KEY_SECRET,
            "RAZORPAY_WEBHOOK_SECRET": WEBHOOK_SECRET, "COD_ENABLED": "true",
            "PAYMENT_HOLD_MINUTES": "15"}
FAR_FUTURE = "2999-01-01T00:00:00+00:00"


def sign(message: str, secret: str) -> str:
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def webhook_body(event, gateway_order_id, payment_id="pay_TEST1", **entity):
    return json.dumps({"event": event, "payload": {"payment": {"entity": {
        "id": payment_id, "order_id": gateway_order_id, "status": "captured", **entity}}}}).encode()


class PaymentTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "payments-test.db"
        database.initialize_database()
        self.env = patch.dict(os.environ, TEST_ENV)
        self.env.start()
        self.gateway_orders = 0

        def fake_create_order(amount_paise, receipt, notes=None):
            self.gateway_orders += 1
            return {"id": f"order_TEST{self.gateway_orders}", "amount": amount_paise, "status": "created"}
        self.create_patch = patch.object(gateway, "create_order", side_effect=fake_create_order)
        self.create_patch.start()
        self.hoodie = self.product_id("Winter Hoodie")   # stock 5, price 1499

    def tearDown(self):
        self.create_patch.stop()
        self.env.stop()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()

    def product_id(self, name):
        return next(p["id"] for p in database.all_products() if p["name"] == name)

    def stock(self, product_id=None):
        return database.get_product(product_id or self.hoodie)["stock"]

    def online_order(self, session="s1", quantity=2):
        database.add_to_cart(session, self.hoodie, quantity, "M")
        return payments.start_checkout(session, "Asha", "+91 98765 43210", "12 MG Road", "online")

    def pay(self, order, payment_id="pay_TEST1"):
        gid = order["payment"]["razorpay_order_id"]
        return payments.confirm_from_checkout(order["order_number"], gid, payment_id,
                                              sign(f"{gid}|{payment_id}", KEY_SECRET))


class CheckoutTests(PaymentTestCase):
    def test_cash_on_delivery_order(self):
        database.add_to_cart("s1", self.hoodie, 1, "L")
        order = payments.start_checkout("s1", "Asha", "9876543210", "12 MG Road", "cod")
        self.assertEqual((order["status"], order["payment_status"]), ("Received", "cod"))
        self.assertNotIn("payment", order)
        self.assertEqual(self.stock(), 4)
        self.assertFalse(database.cart_contents("s1")["items"])

    def test_online_order_holds_stock_and_returns_safe_checkout_options(self):
        order = self.online_order()
        self.assertEqual((order["status"], order["payment_status"]), ("Pending payment", "pending"))
        self.assertEqual(self.stock(), 3)
        options = order["payment"]
        self.assertEqual(options["amount"], 2 * 1499 * 100)
        self.assertEqual(options["key_id"], "rzp_test_ABC123")
        self.assertNotIn(KEY_SECRET, json.dumps(order))
        self.assertNotIn(WEBHOOK_SECRET, json.dumps(order))

    def test_online_unavailable_without_keys(self):
        database.add_to_cart("s1", self.hoodie, 1, "M")
        with patch.dict(os.environ, {"RAZORPAY_KEY_ID": "", "RAZORPAY_KEY_SECRET": ""}):
            with self.assertRaisesRegex(ValueError, "not available"):
                payments.start_checkout("s1", "Asha", "9876543210", "12 MG Road", "online")
        self.assertEqual(self.stock(), 5)

    def test_gateway_failure_restores_stock_and_cart(self):
        database.add_to_cart("s1", self.hoodie, 2, "M")
        with patch.object(gateway, "create_order", side_effect=gateway.PaymentGatewayError("down")):
            with self.assertRaisesRegex(ValueError, "cart is back"):
                payments.start_checkout("s1", "Asha", "9876543210", "12 MG Road", "online")
        self.assertEqual(self.stock(), 5)
        self.assertEqual([(i["size"], i["quantity"]) for i in database.cart_contents("s1")["items"]], [("M", 2)])

    def test_two_customers_cannot_both_buy_the_last_unit(self):
        with database.get_connection() as conn:
            conn.execute("UPDATE products SET stock=1 WHERE id=?", (self.hoodie,))
            conn.commit()
        database.add_to_cart("a", self.hoodie, 1, "M")
        database.add_to_cart("b", self.hoodie, 1, "L")
        results, start = [], threading.Barrier(2)

        def buy(session):
            start.wait()
            try:
                results.append(payments.start_checkout(session, "Buyer", "9876543210", "Addr 1", "cod"))
            except ValueError as exc:
                results.append(exc)
        threads = [threading.Thread(target=buy, args=(s,)) for s in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1)
        self.assertEqual(self.stock(), 0)


class PaymentConfirmationTests(PaymentTestCase):
    def test_verified_payment_confirms_once(self):
        order = self.online_order()
        result = self.pay(order)
        self.assertEqual((result["status"], result["payment_status"]), ("Confirmed", "paid"))
        self.assertEqual(self.pay(order)["outcome"], "already_paid")
        self.assertEqual(self.stock(), 3)     # taken once, never twice

    def test_forged_signature_rejected(self):
        order = self.online_order()
        gid = order["payment"]["razorpay_order_id"]
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            payments.confirm_from_checkout(order["order_number"], gid, "pay_X", sign(f"{gid}|pay_X", "wrong"))
        self.assertEqual(database.get_order(order["order_number"])["status"], "Pending payment")

    def test_signature_for_another_order_rejected(self):
        first, second = self.online_order("s1", 1), self.online_order("s2", 1)
        gid = second["payment"]["razorpay_order_id"]
        with self.assertRaisesRegex(ValueError, "does not belong"):
            payments.confirm_from_checkout(first["order_number"], gid, "pay_X", sign(f"{gid}|pay_X", KEY_SECRET))

    def test_webhook_confirms_and_ignores_duplicates(self):
        order = self.online_order()
        body = webhook_body("payment.captured", order["payment"]["razorpay_order_id"])
        result = payments.handle_webhook(body, sign(body.decode(), WEBHOOK_SECRET), "evt_1")
        self.assertEqual(result["outcome"], "confirmed")
        again = payments.handle_webhook(body, sign(body.decode(), WEBHOOK_SECRET), "evt_1")
        self.assertEqual(again["status"], "duplicate")
        self.assertEqual(database.get_order(order["order_number"])["payment_status"], "paid")

    def test_forged_webhook_rejected(self):
        order = self.online_order()
        body = webhook_body("payment.captured", order["payment"]["razorpay_order_id"])
        with self.assertRaises(PermissionError):
            payments.handle_webhook(body, sign(body.decode(), "attacker-secret"), "evt_2")
        response = TestClient(app).post("/api/payments/webhook", content=body,
                                        headers={"X-Razorpay-Signature": "bad"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(database.get_order(order["order_number"])["status"], "Pending payment")

    def test_failed_attempt_keeps_order_open_for_retry(self):
        order = self.online_order()
        body = webhook_body("payment.failed", order["payment"]["razorpay_order_id"],
                            status="failed", error_description="Card declined")
        payments.handle_webhook(body, sign(body.decode(), WEBHOOK_SECRET), "evt_3")
        self.assertEqual(database.get_order(order["order_number"])["status"], "Pending payment")
        self.assertEqual(self.pay(order, "pay_RETRY")["payment_status"], "paid")


class ExpiryTests(PaymentTestCase):
    def test_unpaid_order_expires_and_restores_stock_and_cart(self):
        order = self.online_order()
        with patch.object(gateway, "fetch_captured_payment", return_value=None):
            counts = payments.expire_unpaid_orders(FAR_FUTURE)
        self.assertEqual(counts["released"], 1)
        saved = database.get_order(order["order_number"])
        self.assertEqual((saved["status"], saved["payment_status"]), ("Payment failed", "failed"))
        self.assertEqual(self.stock(), 5)
        self.assertEqual([(i["size"], i["quantity"]) for i in database.cart_contents("s1")["items"]], [("M", 2)])
        # Running again changes nothing.
        payments.expire_unpaid_orders(FAR_FUTURE)
        self.assertEqual(self.stock(), 5)

    def test_not_expired_before_its_time(self):
        self.online_order()
        self.assertEqual(payments.expire_unpaid_orders()["released"], 0)
        self.assertEqual(self.stock(), 3)

    def test_payment_found_at_expiry_confirms_instead(self):
        order = self.online_order()
        with patch.object(gateway, "fetch_captured_payment", return_value={"id": "pay_LATE"}):
            counts = payments.expire_unpaid_orders(FAR_FUTURE)
        self.assertEqual(counts["confirmed"], 1)
        self.assertEqual(database.get_order(order["order_number"])["status"], "Confirmed")

    def test_razorpay_unreachable_postpones_expiry(self):
        order = self.online_order()
        with patch.object(gateway, "fetch_captured_payment", side_effect=gateway.PaymentGatewayError("down")):
            counts = payments.expire_unpaid_orders(FAR_FUTURE)
        self.assertEqual(counts["skipped"], 1)
        self.assertEqual(database.get_order(order["order_number"])["status"], "Pending payment")

    def test_late_payment_retakes_stock_or_needs_refund(self):
        order = self.online_order()
        with patch.object(gateway, "fetch_captured_payment", return_value=None):
            payments.expire_unpaid_orders(FAR_FUTURE)
        result = self.pay(order)            # stock is still available
        self.assertEqual((result["status"], result["payment_status"]), ("Confirmed", "paid"))
        self.assertEqual(self.stock(), 3)
        self.assertFalse(database.cart_contents("s1")["items"])

        other = self.online_order("s2", 3)
        with patch.object(gateway, "fetch_captured_payment", return_value=None):
            payments.expire_unpaid_orders(FAR_FUTURE)
        database.add_to_cart("s3", self.hoodie, 3, "L")            # someone else buys it
        payments.start_checkout("s3", "Ravi", "9123456780", "Addr 2", "cod")
        late = self.pay(other, "pay_LATE2")
        self.assertEqual((late["status"], late["payment_status"]), ("Payment failed", "refund_due"))
        self.assertEqual(self.stock(), 0)


class AdminAndTrackingTests(PaymentTestCase):
    def test_cancelling_paid_order_marks_refund_due(self):
        order = self.online_order()
        self.pay(order)
        result = database.update_order_status(order["order_number"], "Cancelled")
        self.assertEqual(result["payment_status"], "refund_due")
        self.assertEqual(self.stock(), 5)
        database.update_order_status(order["order_number"], "Cancelled")
        self.assertEqual(self.stock(), 5)

    def test_pending_order_can_only_be_cancelled(self):
        order = self.online_order()
        with self.assertRaisesRegex(ValueError, "waiting for online payment"):
            database.update_order_status(order["order_number"], "Confirmed")
        database.update_order_status(order["order_number"], "Cancelled")
        self.assertEqual(self.stock(), 5)
        self.assertEqual(self.pay(order)["payment_status"], "refund_due")   # paid after cancel

    def test_cod_delivered_marks_paid(self):
        database.add_to_cart("s1", self.hoodie, 1, "M")
        order = payments.start_checkout("s1", "Asha", "9876543210", "12 MG Road", "cod")
        result = database.update_order_status(order["order_number"], "Delivered")
        self.assertEqual(result["payment_status"], "paid")

    def test_revenue_counts_only_real_sales(self):
        self.online_order("s1", 1)                       # pending: not revenue
        paid = self.online_order("s2", 1)
        self.pay(paid)
        self.assertEqual(database.admin_summary()["revenue"], 1499)

    def test_tracking_requires_matching_phone(self):
        order = self.online_order()
        client = TestClient(app)
        url = f"/api/order/{order['order_number']}"
        self.assertEqual(client.get(url).status_code, 404)
        self.assertEqual(client.get(url, params={"phone": "9999999999"}).status_code, 404)
        found = client.get(url, params={"phone": "98765-43210"})
        self.assertEqual(found.status_code, 200)
        self.assertEqual(found.json()["status"], "Pending payment")
        self.assertNotIn("address", found.json())
        self.assertNotIn("phone", found.json())

    def test_retry_options_only_for_same_browser(self):
        order = self.online_order()
        client = TestClient(app)
        url = f"/api/payments/{order['order_number']}/options"
        self.assertEqual(client.get(url, params={"session_id": "other"}).status_code, 404)
        self.assertEqual(client.get(url, params={"session_id": "s1"}).json()["amount"], 2 * 1499 * 100)


class MigrationTests(unittest.TestCase):
    def test_old_orders_get_payment_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_db, old_data = database.DB_PATH, database.DATA_DIR
            database.DATA_DIR, database.DB_PATH = Path(tmp), Path(tmp) / "old.db"
            try:
                conn = sqlite3.connect(database.DB_PATH)
                conn.executescript("""
                    CREATE TABLE orders (id INTEGER PRIMARY KEY AUTOINCREMENT, order_number TEXT UNIQUE NOT NULL,
                        session_id TEXT NOT NULL, customer_name TEXT NOT NULL, phone TEXT NOT NULL,
                        address TEXT NOT NULL, total REAL NOT NULL, status TEXT NOT NULL DEFAULT 'Received',
                        created_at TEXT NOT NULL);
                    INSERT INTO orders VALUES (1,'FS-OLD1','s','A','1234567890','addr',10,'Received','2026-01-01');
                    INSERT INTO orders VALUES (2,'FS-OLD2','s','A','1234567890','addr',10,'Cancelled','2026-01-01');
                """)
                conn.close()
                database.initialize_database()
                with database.get_connection() as conn:
                    rows = conn.execute("SELECT order_number, stock_held, payment_status FROM orders").fetchall()
                self.assertEqual([tuple(r) for r in rows], [("FS-OLD1", 1, ""), ("FS-OLD2", 0, "")])
            finally:
                database.DB_PATH, database.DATA_DIR = old_db, old_data


if __name__ == "__main__":
    unittest.main()
