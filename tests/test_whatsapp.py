"""Phase 4 tests: WhatsApp conversations, order notifications, payment links.

Twilio's network calls are replaced with fakes that record what would be sent.
Webhook signatures are computed with Twilio's real RequestValidator.
"""
import hashlib
import hmac
import os
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")   # per-IP limits would trip across tests; see test_security
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from backend.ai import llm
from backend.ai.agent import ToolRunner, run_agent
from backend.core import database
from backend.main import app
try:
    from support import staff_client
except ImportError:          # run as tests.<module>
    from tests.support import staff_client
from backend.services import notifications, payments, whatsapp
from backend.services import razorpay_gateway as gateway
from backend.services import twilio_messaging as messaging

TOKEN = "test_twilio_token"
BASE = "https://shop.example"
CUSTOMER = "+919876543210"
ENV = {
    "TWILIO_ACCOUNT_SID": "AC" + "0" * 32, "TWILIO_AUTH_TOKEN": TOKEN,
    "TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886", "TWILIO_SMS_FROM": "",
    "TWILIO_WHATSAPP_TEMPLATE_SID": "", "PUBLIC_BASE_URL": BASE, "TWILIO_PUBLIC_BASE_URL": "",
    "RAZORPAY_KEY_ID": "rzp_test_ABC", "RAZORPAY_KEY_SECRET": "rzp_secret",
    "RAZORPAY_WEBHOOK_SECRET": "wh_secret", "COD_ENABLED": "true", "PAYMENT_HOLD_MINUTES": "15",
    "PAYMENT_LINK_SECRET": "", "GEMINI_API_KEY": "",
}


class WhatsAppTestCase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "wa-test.db"
        database.initialize_database()
        self.patches = [
            patch.dict(os.environ, ENV),
            patch("backend.services.vector_store.get_vector_store", return_value=None),
            # App startup (TestClient as a context manager) must not open the real search index.
            patch("backend.services.vector_store.start", lambda *a, **k: None),
            patch.object(notifications, "run_in_background", False),
            patch.object(gateway, "create_order",
                         side_effect=lambda amount, receipt, notes=None: {"id": "order_T" + receipt}),
        ]
        for p in self.patches:
            p.start()
        # Record every outgoing message instead of calling Twilio.
        self.sent = []
        self.patches += [
            patch.object(messaging, "_create", side_effect=self._fake_create),
        ]
        self.patches[-1].start()
        self.hoodie = next(p["id"] for p in database.all_products() if p["name"] == "Winter Hoodie")

    def _fake_create(self, **kwargs):
        self.sent.append(kwargs)
        return f"SM{len(self.sent)}"

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()

    # helpers
    def cod_order(self, opt_in=True, session="web1", phone="98765 43210"):
        database.add_to_cart(session, self.hoodie, 1, "M")
        return payments.start_checkout(session, "Asha", phone, "12 MG Road, Pune", "cod",
                                       notify_opt_in=opt_in)

    def notification_rows(self):
        with database.get_connection() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM notifications ORDER BY id")]

    def signed_post(self, client, path, form, token=TOKEN):
        signature = RequestValidator(token).compute_signature(BASE + path, form)
        return client.post(path, data=form, headers={"X-Twilio-Signature": signature})


class MessagingHelperTests(WhatsAppTestCase):
    def test_phone_numbers_are_normalised_to_e164(self):
        self.assertEqual(messaging.to_e164("98765 43210"), CUSTOMER)
        self.assertEqual(messaging.to_e164("098765-43210"), CUSTOMER)
        self.assertEqual(messaging.to_e164("whatsapp:+919876543210"), CUSTOMER)
        self.assertEqual(messaging.to_e164("+1 415 523 8886"), "+14155238886")
        self.assertEqual(messaging.to_e164("12345"), "")
        self.assertEqual(messaging.to_e164(""), "")

    def test_long_replies_are_split_at_line_breaks(self):
        text = "\n".join(f"Line {i} " + "x" * 80 for i in range(40))
        parts = messaging.split_message(text, limit=500)
        self.assertTrue(all(len(p) <= 500 for p in parts))
        self.assertEqual("\n".join(parts).replace("\n", ""), text.replace("\n", ""))
        self.assertTrue(all(p.startswith("Line") for p in parts))

    def test_image_paths_become_public_urls(self):
        self.assertEqual(messaging.absolute_url("/products/a.jpg"), BASE + "/products/a.jpg")
        self.assertEqual(messaging.absolute_url("https://cdn.example/a.jpg"), "https://cdn.example/a.jpg")
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": ""}):
            self.assertEqual(messaging.absolute_url("/products/a.jpg"), "")


class WebhookTests(WhatsAppTestCase):
    def inbound(self, body="", sid="SM_IN_1", **extra):
        return {"From": "whatsapp:" + CUSTOMER, "To": ENV["TWILIO_WHATSAPP_FROM"], "Body": body,
                "MessageSid": sid, "NumMedia": "0", "ProfileName": "Asha", **extra}

    def test_unsigned_or_wrongly_signed_requests_are_rejected(self):
        with TestClient(app) as client:
            self.assertEqual(client.post("/whatsapp/webhook", data=self.inbound("hi")).status_code, 403)
            bad = self.signed_post(client, "/whatsapp/webhook", self.inbound("hi"), token="wrong")
            self.assertEqual(bad.status_code, 403)
            # The phone-call webhook uses the same check (now also behind a tunnel).
            self.assertEqual(client.post("/twilio/voice", data={"CallSid": "CA1"}).status_code, 403)
            ok = self.signed_post(client, "/twilio/voice", {"CallSid": "CA1"})
            self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.sent, [])

    def test_message_is_answered_with_text_and_product_photos(self):
        with TestClient(app) as client:
            response = self.signed_post(client, "/whatsapp/webhook", self.inbound("show me hoodies"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("<Response>", response.text)
        self.assertGreaterEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0]["to"], "whatsapp:" + CUSTOMER)
        self.assertIn("Winter Hoodie", self.sent[0]["body"])
        photos = [m for m in self.sent if m.get("media_url")]
        self.assertTrue(photos)
        self.assertTrue(photos[0]["media_url"][0].startswith(BASE + "/"))
        self.assertLessEqual(len(photos), whatsapp.MAX_PRODUCT_PHOTOS)
        # The conversation is stored under the customer's WhatsApp session.
        self.assertTrue(database.get_history("wa:" + CUSTOMER, 5))
        self.assertIsNotNone(database.whatsapp_contact(CUSTOMER)["last_inbound_at"])

    def test_twilio_retries_are_not_answered_twice(self):
        with TestClient(app) as client:
            self.signed_post(client, "/whatsapp/webhook", self.inbound("hello", sid="SM_DUP"))
            first = len(self.sent)
            self.signed_post(client, "/whatsapp/webhook", self.inbound("hello", sid="SM_DUP"))
        self.assertEqual(len(self.sent), first)

    def test_agent_gets_whatsapp_channel_and_verified_phone(self):
        seen = {}

        def fake_answer(message, session_id, channel="web", customer_phone=""):
            seen.update(message=message, session=session_id, channel=channel, phone=customer_phone)
            return {"reply": "ok", "products": [], "response_language": "english"}
        with patch("backend.ai.assistant.answer_message", side_effect=fake_answer):
            whatsapp.handle_inbound(self.inbound("mera order kahan hai"))
        self.assertEqual(seen, {"message": "mera order kahan hai", "session": "wa:" + CUSTOMER,
                                "channel": "whatsapp", "phone": CUSTOMER})

    def test_voice_note_is_transcribed(self):
        with patch.object(messaging, "download_media", return_value=b"OggS..."), \
             patch.object(whatsapp.speech, "is_ready", return_value=True), \
             patch.object(whatsapp.speech, "transcribe", return_value=("show me hoodies", {})) as tr:
            whatsapp.handle_inbound(self.inbound("", NumMedia="1", MediaUrl0="https://api.twilio.com/m/1",
                                                 MediaContentType0="audio/ogg"))
        tr.assert_called_once()
        self.assertTrue(tr.call_args[0][0].endswith(".ogg"))
        self.assertFalse(Path(tr.call_args[0][0]).exists())   # temp file removed
        self.assertIn("Winter Hoodie", self.sent[0]["body"])

    def test_voice_note_without_whisper_gets_a_clear_reply(self):
        with patch.object(whatsapp.speech, "is_ready", return_value=False):
            whatsapp.handle_inbound(self.inbound("", NumMedia="1", MediaUrl0="u", MediaContentType0="audio/ogg"))
        self.assertIn("type your message", self.sent[0]["body"])

    def test_stop_and_start(self):
        whatsapp.handle_inbound(self.inbound("STOP", sid="SM1"))
        self.assertTrue(database.whatsapp_contact(CUSTOMER)["opted_out"])
        self.assertIn("START", self.sent[-1]["body"])
        order = self.cod_order()
        row = self.notification_rows()[-1]
        self.assertEqual((row["status"], row["event"]), ("skipped", "order_received"))
        self.assertIn("STOP", row["error"])
        self.assertEqual(len(self.sent), 1)          # nothing sent for the order
        whatsapp.handle_inbound(self.inbound("start", sid="SM2"))
        self.assertFalse(database.whatsapp_contact(CUSTOMER)["opted_out"])
        database.update_order_status(order["order_number"], "Shipped")
        notifications.notify_order_status(order["order_number"])
        self.assertIn("has shipped", self.sent[-1]["body"])

    def test_webhook_needs_whatsapp_configured(self):
        with patch.dict(os.environ, {"TWILIO_WHATSAPP_FROM": ""}), TestClient(app) as client:
            response = self.signed_post(client, "/whatsapp/webhook", self.inbound("hi"))
        self.assertEqual(response.status_code, 503)


class NotificationTests(WhatsAppTestCase):
    def open_window(self, phone=CUSTOMER):
        database.touch_whatsapp_contact(phone)

    def test_no_message_without_opt_in(self):
        self.open_window()
        self.cod_order(opt_in=False)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.notification_rows(), [])

    def test_cod_order_inside_24h_window_goes_by_whatsapp(self):
        self.open_window()
        order = self.cod_order()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["to"], "whatsapp:" + CUSTOMER)
        self.assertIn(order["order_number"], self.sent[0]["body"])
        self.assertIn("cash on delivery", self.sent[0]["body"])
        row = self.notification_rows()[0]
        self.assertEqual((row["status"], row["channel"], row["provider_id"]), ("sent", "whatsapp", "SM1"))

    def test_outside_window_uses_template_then_sms_then_skips(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
        self.open_window()
        with database.get_connection() as conn:
            conn.execute("UPDATE whatsapp_contacts SET last_inbound_at=?", (old,))
            conn.commit()
        # No template, no SMS: recorded as skipped with the reason.
        self.cod_order(session="a")
        row = self.notification_rows()[-1]
        self.assertEqual(row["status"], "skipped")
        self.assertIn("24 h", row["error"])
        # Template configured: template message with the order number and status.
        with patch.dict(os.environ, {"TWILIO_WHATSAPP_TEMPLATE_SID": "HX123"}):
            order = self.cod_order(session="b")
        self.assertEqual(self.sent[-1]["content_sid"], "HX123")
        self.assertIn(order["order_number"], self.sent[-1]["content_variables"])
        # SMS fallback.
        with patch.dict(os.environ, {"TWILIO_SMS_FROM": "+15005550006"}):
            self.cod_order(session="c")
        self.assertEqual((self.sent[-1]["to"], self.sent[-1]["from_"]), (CUSTOMER, "+15005550006"))
        self.assertEqual(self.notification_rows()[-1]["channel"], "sms")

    def test_same_update_is_never_sent_twice(self):
        self.open_window()
        order = self.cod_order()
        database.update_order_status(order["order_number"], "Shipped")
        for _ in range(3):
            notifications.notify_order_status(order["order_number"])
        self.assertEqual([m["body"].count("shipped") for m in self.sent], [0, 1])

    def test_twilio_failure_is_recorded_and_does_not_break_the_order(self):
        self.open_window()
        with patch.object(messaging, "_create", side_effect=messaging.MessagingError("Twilio error: 63016")):
            order = self.cod_order()
        self.assertEqual(database.get_order(order["order_number"])["status"], "Received")
        row = self.notification_rows()[0]
        self.assertEqual(row["status"], "failed")
        self.assertIn("63016", row["error"])

    def test_background_send_never_raises(self):
        with patch.object(notifications, "deliver", side_effect=RuntimeError("boom")):
            notifications._safe_run(notifications.deliver, "FS1", "order_shipped")   # prints, does not raise

    def test_admin_status_changes_notify_and_are_listed(self):
        self.open_window()
        order = self.cod_order()
        client = staff_client()
        headers = {}
        for status in ("Packed", "Shipped"):
            r = client.patch(f"/api/admin/orders/{order['order_number']}",
                            json={"status": status}, headers=headers)
            self.assertEqual(r.status_code, 200, r.text)
        listed = client.get("/api/admin/notifications", headers=headers).json()["notifications"]
        self.assertEqual([n["event"] for n in listed], ["order_shipped", "order_received"])  # Packed sends nothing
        self.assertTrue(all(n["order_number"] == order["order_number"] for n in listed))

    def test_online_payment_confirmation_and_expiry_notify(self):
        self.open_window()
        database.add_to_cart("p1", self.hoodie, 1, "M")
        paid = payments.start_checkout("p1", "Asha", CUSTOMER, "12 MG Road, Pune", "online", notify_opt_in=True)
        self.assertEqual(self.sent, [])                          # nothing until it's paid
        gw_order = paid["payment"]["razorpay_order_id"]
        sig = hmac.new(b"rzp_secret", f"{gw_order}|pay_1".encode(), hashlib.sha256).hexdigest()
        payments.confirm_from_checkout(paid["order_number"], gw_order, "pay_1", sig)
        self.assertIn("Payment received", self.sent[-1]["body"])
        self.assertIn("is confirmed", self.sent[-1]["body"])

        database.add_to_cart("p2", self.hoodie, 1, "M")
        unpaid = payments.start_checkout("p2", "Asha", CUSTOMER, "12 MG Road, Pune", "online", notify_opt_in=True)
        with patch.object(gateway, "fetch_captured_payment", return_value=None):
            payments.expire_unpaid_orders("2999-01-01T00:00:00+00:00")
        self.assertIn(unpaid["order_number"], self.sent[-1]["body"])
        self.assertIn("did not receive payment", self.sent[-1]["body"])


class WhatsAppOrderingTests(WhatsAppTestCase):
    def runner(self, channel="whatsapp", phone=CUSTOMER):
        session = "wa:" + CUSTOMER
        database.add_to_cart(session, self.hoodie, 2, "L")
        return ToolRunner(session, channel, phone)

    def test_cod_order_from_whatsapp(self):
        result = self.runner().run("place_order", {"customer_name": "Asha Rao",
                                                   "address": "12 MG Road, Pune 411001",
                                                   "payment_method": "cod"})
        order = database.get_order(result["order_number"])
        self.assertEqual(order["phone"], CUSTOMER)             # the verified number, not model input
        self.assertEqual(order["notify_opt_in"], 1)
        self.assertEqual(order["items"][0]["size"], "L")
        self.assertNotIn("payment_link", result)
        self.assertEqual(database.cart_contents("wa:" + CUSTOMER)["items"], [])

    def test_place_order_is_refused_off_whatsapp(self):
        for runner in (self.runner(channel="web", phone=CUSTOMER), self.runner(phone="")):
            result = runner.run("place_order", {"customer_name": "Asha", "address": "12 MG Road, Pune",
                                                "payment_method": "cod"})
            self.assertIn("error", result)
        self.assertEqual(database.admin_orders(), [])

    def test_incomplete_details_are_refused(self):
        result = self.runner().run("place_order", {"customer_name": "A", "address": "Pune",
                                                   "payment_method": "cod"})
        self.assertIn("full name", result["error"])

    def test_online_order_returns_a_working_payment_link(self):
        result = self.runner().run("place_order", {"customer_name": "Asha Rao",
                                                   "address": "12 MG Road, Pune 411001",
                                                   "payment_method": "online"})
        link = result["payment_link"]
        self.assertTrue(link.startswith(BASE + "/pay.html?order="))
        self.assertEqual(result["pay_within_minutes"], 15)
        token = link.split("token=")[1]
        with TestClient(app) as client:
            path = f"/api/payments/{result['order_number']}/link-options"
            ok = client.get(path, params={"token": token})
            self.assertEqual(ok.status_code, 200, ok.text)
            self.assertNotIn("rzp_secret", ok.text)
            self.assertEqual(ok.json()["razorpay_order_id"], "order_T" + result["order_number"])
            self.assertEqual(client.get(path, params={"token": "0" * 32}).status_code, 404)
            # A token for one order does not open another.
            other = self.runner().run("place_order", {"customer_name": "Asha Rao",
                                                      "address": "12 MG Road, Pune 411001",
                                                      "payment_method": "online"})
            wrong = client.get(f"/api/payments/{other['order_number']}/link-options", params={"token": token})
            self.assertEqual(wrong.status_code, 404)
            # Once cancelled, the link stops working.
            database.update_order_status(result["order_number"], "Cancelled")
            self.assertEqual(client.get(path, params={"token": token}).status_code, 409)

    def test_online_needs_a_public_address(self):
        with patch.dict(os.environ, {"PUBLIC_BASE_URL": ""}):
            result = self.runner().run("place_order", {"customer_name": "Asha Rao",
                                                       "address": "12 MG Road, Pune 411001",
                                                       "payment_method": "online"})
        self.assertIn("cash on delivery", result["error"])
        self.assertEqual(database.admin_orders(), [])

    def test_place_order_tool_is_offered_only_on_whatsapp(self):
        from google.genai import types
        offered = {}

        def fake_generate(contents, system, declarations):
            offered[system.count("WhatsApp") > 0] = [d["name"] for d in declarations]
            return types.GenerateContentResponse(candidates=[types.Candidate(
                content=types.Content(role="model", parts=[types.Part(text="ok")]))])
        with patch.object(llm, "generate", side_effect=fake_generate):
            run_agent("hi", "s-web", channel="web")
            run_agent("hi", "wa:" + CUSTOMER, channel="whatsapp", customer_phone=CUSTOMER)
        self.assertNotIn("place_order", offered[False])
        self.assertIn("place_order", offered[True])


if __name__ == "__main__":
    unittest.main()
