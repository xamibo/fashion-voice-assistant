"""Phase 5 tests: event logging, analytics, conversation review, wishlists, stock alerts.

Gemini and Twilio are replaced by fakes; every test uses its own temporary database.
"""
import json
import os
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")   # per-IP limits would trip across tests; see test_security
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from google.genai import types

from backend.ai import llm
from backend.ai.assistant import handle_turn
from backend.core import database
from backend.main import app
try:
    from support import staff_client
except ImportError:          # run as tests.<module>
    from tests.support import staff_client
from backend.services import analytics, notifications, payments, stock_alerts, whatsapp
from backend.services import twilio_messaging as messaging

CUSTOMER = "+919876543210"
ENV = {
    "GEMINI_API_KEY": "", "COD_ENABLED": "true", "LOW_STOCK_THRESHOLD": "5", "OWNER_ALERT_PHONE": "",
    "TWILIO_ACCOUNT_SID": "AC" + "0" * 32, "TWILIO_AUTH_TOKEN": "test-token", "TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886",
    "TWILIO_SMS_FROM": "", "TWILIO_WHATSAPP_TEMPLATE_SID": "", "PUBLIC_BASE_URL": "", "TWILIO_PUBLIC_BASE_URL": "",
    "RAZORPAY_KEY_ID": "", "RAZORPAY_KEY_SECRET": "",
}


def call(name, **args):
    part = types.Part(function_call=types.FunctionCall(name=name, args=args, id=f"call-{name}"))
    return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))])


def say(text):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]))])


class AnalyticsTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "analytics-test.db"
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
        self.client = TestClient(app)        # no startup: these tests need no background jobs
        self.admin = staff_client()
        self.ids = {p["name"]: p["id"] for p in database.all_products()}

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()

    def events(self, kind="turn"):
        with database.get_connection() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM events WHERE kind=? ORDER BY id", (kind,))]

    def chat(self, message, session="sess-1"):
        response = self.client.post("/chat", json={"message": message, "session_id": session})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def order(self, session, product="Classic Cotton Shirt", qty=1):
        size = (database.get_product(self.ids[product])["size"] or "").split(",")[0].strip()
        database.add_to_cart(session, self.ids[product], qty, size)
        return payments.start_checkout(session, "Asha", "98765 43210", "12 MG Road, Pune", "cod")


class LoggingTests(AnalyticsTestCase):
    def test_every_web_chat_turn_is_logged(self):
        self.chat("show me shirts")
        self.chat("How can I return an item?")
        self.chat("mujhe green saree chahiye")
        turns = self.events()
        self.assertEqual(len(turns), 3)
        first = turns[0]
        self.assertEqual((first["session_id"], first["channel"], first["mode"]), ("sess-1", "web", "fallback"))
        self.assertEqual(first["topic"], "Products")
        self.assertTrue(json.loads(first["product_ids"]))
        self.assertGreaterEqual(first["response_ms"], 0)
        self.assertIn("Shirt", first["reply"])
        self.assertEqual(turns[1]["topic"], "Returns & refunds")
        self.assertEqual(turns[2]["language"], "hinglish")
        self.assertIn("saree", turns[2]["unmatched_search"])       # nothing like it in stock

    def test_agent_turn_records_tools_and_unmatched_search(self):
        script = [call("search_products", query="silk saree", color="green"), say("Sorry, no sarees right now."),
                  call("add_to_cart", product_id=self.ids["Printed Kurti"], size="M"), say("Added.")]
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test"}), \
             patch.object(llm, "generate", side_effect=script):
            handle_turn("green silk saree?", "sess-a", channel="voice")
            handle_turn("ok add the red kurti in M", "sess-a", channel="voice")
        first, second = self.events()
        self.assertEqual((first["mode"], first["channel"]), ("agent", "voice"))
        self.assertEqual(json.loads(first["tools"]), ["search_products"])
        self.assertEqual(first["unmatched_search"], "silk saree green")
        self.assertEqual((second["topic"], second["cart_changed"]), ("Cart", 1))

    def test_gemini_failure_is_recorded(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test"}), \
             patch.object(llm, "generate", side_effect=llm.LLMUnavailable("timeout")):
            handle_turn("show me shirts", "sess-e")
        event = self.events()[0]
        self.assertEqual(event["mode"], "fallback")
        self.assertIn("timeout", event["error"])

    def test_logging_failure_never_breaks_the_reply(self):
        with patch.object(analytics, "log_turn", side_effect=RuntimeError("disk full")):
            reply = self.chat("show me shirts")
        self.assertIn("Shirt", reply["reply"])

    def test_cart_adds_and_whatsapp_turns_are_logged(self):
        r = self.client.post("/api/cart/add", json={"session_id": "sess-c", "product_id": self.ids["Basic T Shirt"],
                                                    "quantity": 1, "size": "M"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.events("cart_add")[0]["session_id"], "sess-c")
        whatsapp.handle_inbound({"From": "whatsapp:" + CUSTOMER, "Body": "do you have hoodies", "MessageSid": "SM1",
                                 "NumMedia": "0"})
        self.assertEqual(self.events()[-1]["channel"], "whatsapp")
        self.assertEqual(self.events()[-1]["session_id"], "wa:" + CUSTOMER)

    def test_topics(self):
        cases = {
            "where is my order FS123": "Order tracking", "do you deliver to Pune?": "Delivery",
            "can I pay by UPI": "Payment", "any discount today": "Offers", "hello": "Greeting",
            "blue jeans in 32": "Products", "what is the meaning of life": "Other",
            "exchange policy kya hai": "Returns & refunds",
        }
        for message, topic in cases.items():
            self.assertEqual(analytics.classify_topic(message), topic, message)
        self.assertEqual(analytics.classify_topic("how long is delivery", ["search_faq"]), "Delivery")
        self.assertEqual(analytics.classify_topic("hi, track it", ["check_order_status"]), "Order tracking")


class SummaryTests(AnalyticsTestCase):
    def test_conversion_sales_questions_and_languages(self):
        # Three web conversations: one browses, one adds to cart, one orders. One WhatsApp chat.
        self.chat("Do you have COD?", "browse")
        self.chat("do you have cod", "carter")
        self.client.post("/api/cart/add", json={"session_id": "carter", "product_id": self.ids["Basic T Shirt"],
                                                "quantity": 1, "size": "M"})
        self.chat("show me shirts", "buyer")
        self.order("buyer", qty=2)                            # ₹1598
        cancelled = self.order("someone-else", "Slim Fit Jeans")
        database.update_order_status(cancelled["order_number"], "Cancelled")
        whatsapp.handle_inbound({"From": "whatsapp:" + CUSTOMER, "Body": "मुझे कुर्ता चाहिए", "MessageSid": "SM9",
                                 "NumMedia": "0"})
        # An old turn outside the 7-day window.
        old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
        with database.get_connection() as conn:
            conn.execute("INSERT INTO events(created_at, session_id, channel, message) VALUES(?,?,?,?)",
                         (old, "old", "web", "ancient question"))
            conn.commit()

        s = analytics.summary(7)
        self.assertEqual(s["totals"]["turns"], 4)
        self.assertEqual(s["totals"]["conversations"], 4)
        web = next(c for c in s["conversion"] if c["channel"] == "web")
        self.assertEqual((web["conversations"], web["with_cart"], web["with_order"]), (3, 2, 1))
        self.assertEqual(web["order_rate"], 33.3)
        self.assertEqual(s["totals"]["orders"], 1)                       # cancelled order is not a sale
        self.assertEqual(s["totals"]["revenue"], 1598)
        self.assertEqual(s["totals"]["orders_after_chat"], 1)
        self.assertEqual(s["top_questions"][0], {"question": "Do you have COD?", "count": 2})
        self.assertEqual({r["language"] for r in s["languages"]}, {"english", "hindi"})
        self.assertEqual(len(s["sales_by_day"]), 7)
        self.assertEqual(s["sales_by_day"][-1]["revenue"], 1598)
        self.assertEqual(s["top_products"][0], {"name": "Classic Cotton Shirt", "quantity": 2, "revenue": 1598})
        self.assertNotIn("ancient question", [q["question"] for q in s["top_questions"]])
        self.assertIn("ancient question", [q["question"] for q in analytics.summary(90)["top_questions"]])

    def test_admin_endpoint_needs_the_token_and_works_when_empty(self):
        self.assertEqual(self.client.get("/api/admin/analytics").status_code, 401)
        s = self.admin.get("/api/admin/analytics?days=30").json()
        self.assertEqual(s["totals"]["turns"], 0)
        self.assertEqual(len(s["sales_by_day"]), 30)
        self.assertEqual(s["assistant"]["avg_response_ms"], 0)


class ReviewTests(AnalyticsTestCase):
    def test_flag_find_and_resolve(self):
        self.chat("show me shirts", "s1")
        self.chat("what is your return policy", "s1")
        self.chat("hello", "s2")
        listed = self.admin.get("/api/admin/conversations").json()["conversations"]
        self.assertEqual({c["session_id"] for c in listed}, {"s1", "s2"})
        detail = self.admin.get("/api/admin/conversations/s1").json()
        self.assertEqual([t["message"] for t in detail["turns"]], ["show me shirts", "what is your return policy"])
        bad = detail["turns"][1]["id"]

        r = self.admin.post("/api/admin/conversations/s1/reviews",
                             json={"event_id": bad, "note": "Should mention the 7-day window"})
        self.assertEqual(r.status_code, 200, r.text)
        # An answer from another conversation can't be flagged here.
        other = self.admin.get("/api/admin/conversations/s2").json()["turns"][0]["id"]
        self.assertEqual(self.admin.post("/api/admin/conversations/s1/reviews",
                                          json={"event_id": other, "note": "x"}).status_code, 400)

        flagged = self.admin.get("/api/admin/conversations?flagged=true").json()["conversations"]
        self.assertEqual([c["session_id"] for c in flagged], ["s1"])
        found = self.admin.get("/api/admin/conversations?q=return").json()["conversations"]
        self.assertEqual([c["session_id"] for c in found], ["s1"])
        reviews = self.admin.get("/api/admin/reviews?status=open").json()["reviews"]
        self.assertEqual(reviews[0]["message"], "what is your return policy")
        self.assertEqual(reviews[0]["note"], "Should mention the 7-day window")

        self.admin.patch(f"/api/admin/reviews/{reviews[0]['id']}", json={"status": "resolved"})
        self.assertEqual(self.admin.get("/api/admin/reviews?status=open").json()["reviews"], [])
        self.assertEqual(len(self.admin.get("/api/admin/reviews").json()["reviews"]), 1)
        self.assertEqual(self.admin.get("/api/admin/conversations/nobody").status_code, 404)
        self.assertEqual(self.client.get("/api/admin/conversations").status_code, 401)


class StockTests(AnalyticsTestCase):
    def test_wishlist(self):
        pid = self.ids["Printed Kurti"]
        for _ in range(2):
            r = self.client.post("/api/wishlist", json={"session_id": "w-1", "product_id": pid})
        self.assertEqual([p["id"] for p in r.json()["products"]], [pid])
        self.assertEqual(self.client.post("/api/wishlist", json={"session_id": "w-1", "product_id": 999}).status_code, 404)
        self.assertEqual(analytics.summary(30)["most_wished"][0]["saves"], 1)
        r = self.client.delete(f"/api/wishlist/w-1/{pid}")
        self.assertEqual(r.json()["products"], [])

    def set_stock(self, name, stock):
        product = database.get_product(self.ids[name])
        r = self.admin.put(f"/api/admin/products/{product['id']}", json={**product, "stock": stock})
        self.assertEqual(r.status_code, 200, r.text)

    def test_back_in_stock_message_is_sent_once(self):
        self.assertEqual(self.client.post("/api/back-in-stock", json={"product_id": self.ids["Denim Jacket"],
                                                                      "phone": "98765 43210"}).status_code, 400)
        self.set_stock("Denim Jacket", 0)
        for _ in range(2):
            r = self.client.post("/api/back-in-stock", json={"product_id": self.ids["Denim Jacket"], "phone": "98765 43210"})
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(analytics.summary(30)["back_in_stock_waiting"][0]["requests"], 1)
        database.touch_whatsapp_contact(CUSTOMER)          # customer wrote recently: WhatsApp is allowed
        self.set_stock("Denim Jacket", 4)
        back = [m for m in self.sent if "back in stock" in m.get("body", "")]
        self.assertEqual(len(back), 1)
        self.assertEqual(back[0]["to"], "whatsapp:" + CUSTOMER)
        self.set_stock("Denim Jacket", 6)
        self.assertEqual(len([m for m in self.sent if "back in stock" in m.get("body", "")]), 1)
        self.assertEqual(analytics.summary(30)["back_in_stock_waiting"], [])

    def test_sold_out_products_are_listed_last_only_when_asked(self):
        self.set_stock("Basic T Shirt", 0)
        names = [p["name"] for p in self.client.get("/api/products?include_sold_out=true").json()["products"]]
        self.assertEqual(names[-1], "Basic T Shirt")
        self.assertNotIn("Basic T Shirt", [p["name"] for p in self.client.get("/api/products").json()["products"]])

    def test_low_stock_alerts_owner_once_and_resets_after_restock(self):
        with patch.dict(os.environ, {"OWNER_ALERT_PHONE": "+91 90000 00001", "TWILIO_SMS_FROM": "+15005550006"}):
            self.order("o1", "Formal Trousers", qty=2)          # 7 -> 5: low
            alerts = {a["name"] for a in stock_alerts.low_stock_alerts()}
            self.assertEqual(alerts, {"Formal Trousers", "Winter Hoodie", "Floral Summer Dress", "Denim Jacket"})
            owner = [m for m in self.sent if m["to"] == "+919000000001"]
            self.assertEqual(len(owner), 1)                      # one message listing all four
            for name in alerts:
                self.assertIn(name, owner[0]["body"])
            self.order("o2", "Formal Trousers", qty=1)          # still low: no new message
            self.assertEqual(len([m for m in self.sent if m["to"] == "+919000000001"]), 1)
            self.set_stock("Formal Trousers", 20)                # restocked: alert cleared
            self.assertNotIn("Formal Trousers", {a["name"] for a in stock_alerts.low_stock_alerts()})
            self.set_stock("Formal Trousers", 2)                 # low again: alerted again
            self.assertEqual(len([m for m in self.sent if m["to"] == "+919000000001"]), 2)
        r = self.admin.get("/api/admin/stock-alerts").json()
        self.assertEqual(r["threshold"], 5)

    def test_without_owner_phone_alerts_are_only_listed(self):
        self.order("o1", "Formal Trousers", qty=2)
        self.assertEqual(self.sent, [])
        self.assertTrue(all(a["status"] == "listed" for a in stock_alerts.low_stock_alerts()))


if __name__ == "__main__":
    unittest.main()
