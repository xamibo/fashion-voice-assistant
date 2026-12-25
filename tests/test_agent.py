"""Phase 1 tests: Gemini agent, tool calling, cart sizes and fallback.

Gemini is replaced by scripted responses built from the real SDK types, so the
tests run offline and without an API key.
"""
import os
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")   # per-IP limits would trip across tests; see test_security
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from google.genai import types

from backend.ai import llm
from backend.ai.agent import ToolRunner, run_agent
from backend.ai.fallback import is_product_query
from backend.core import database
from backend.routes.chat import chat
from backend.schemas import ChatRequest


def call(name, **args):
    """A Gemini response that asks to call one tool."""
    part = types.Part(function_call=types.FunctionCall(name=name, args=args, id=f"call-{name}"))
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[part]))])


def say(text):
    """A Gemini response with the final text reply."""
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]))])


def tool_results(contents):
    """The function responses sent back to Gemini in the latest request."""
    return [part.function_response.response for part in contents[-1].parts if part.function_response]


class TempDatabaseTestCase(unittest.TestCase):
    """Fresh database loaded with the sample products from data/products.csv."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "agent-test.db"
        database.initialize_database()
        # Keep retrieval offline and deterministic: no search index -> keyword matching.
        self.no_index = patch("backend.services.vector_store.get_vector_store", return_value=None)
        self.no_index.start()

    def tearDown(self):
        self.no_index.stop()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()

    def product_id(self, name):
        return next(p["id"] for p in database.all_products() if p["name"] == name)


class AgentConversationTests(TempDatabaseTestCase):
    def test_three_turn_conversation_search_sizes_add_to_cart(self):
        kurti = self.product_id("Printed Kurti")
        script = [
            call("search_products", query="red kurti"),
            say("We have the Printed Kurti in red for ₹999."),
            call("get_product_details", product_id=kurti),
            say("It comes in S, M, L and XL."),
            call("add_to_cart", product_id=kurti, size="m"),
            say("Added the Printed Kurti in size M to your cart."),
        ]
        requests = []

        def fake_generate(contents, system, tools):
            requests.append(list(contents))
            return script.pop(0)

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.ai.llm.generate", side_effect=fake_generate):
            first = chat(ChatRequest(message="Show me red kurtis", session_id="s1"))
            second = chat(ChatRequest(message="what sizes does it come in", session_id="s1"))
            third = chat(ChatRequest(message="add the M to my cart", session_id="s1"))

        self.assertEqual(first["mode"], "agent")
        self.assertIn("Printed Kurti", [p["name"] for p in first["products"]])
        # The search result Gemini received came from the database.
        found = tool_results(requests[1])[0]["products"]
        self.assertEqual(found[0]["price"], 999.0)
        # Turn 2 sent the earlier conversation as history.
        history_text = " ".join(part.text or "" for c in requests[2] for part in c.parts)
        self.assertIn("Show me red kurtis", history_text)
        self.assertIn("S, M, L and XL", second["reply"])
        # Turn 3 really changed the cart, with the size spelled as the shop lists it.
        self.assertTrue(third["cart_updated"])
        cart = database.cart_contents("s1")
        self.assertEqual([(i["name"], i["size"], i["quantity"]) for i in cart["items"]],
                         [("Printed Kurti", "M", 1)])

    def test_missing_size_is_reported_back_to_gemini(self):
        kurti = self.product_id("Printed Kurti")
        script = [call("add_to_cart", product_id=kurti), say("Which size would you like?")]
        requests = []

        def fake_generate(contents, system, tools):
            requests.append(list(contents))
            return script.pop(0)

        with patch("backend.ai.llm.generate", side_effect=fake_generate):
            result = run_agent("add the kurti", "s2")
        self.assertIn("choose a size", tool_results(requests[1])[0]["error"])
        self.assertFalse(database.cart_contents("s2")["items"])
        self.assertEqual(result["reply"], "Which size would you like?")

    def test_too_many_tool_rounds_stops_with_apology(self):
        with patch("backend.ai.llm.generate", return_value=call("view_cart")):
            result = run_agent("loop forever", "s3")
        self.assertIn("too many steps", result["reply"])


class FallbackTests(TempDatabaseTestCase):
    def test_no_api_key_uses_rule_based_reply(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), \
                patch("backend.ai.llm.generate") as generate:
            result = chat(ChatRequest(message="show me red kurti", session_id="f1"))
        generate.assert_not_called()
        self.assertEqual(result["mode"], "fallback")
        self.assertIn("Printed Kurti", result["reply"])

    def test_gemini_error_falls_back(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), \
                patch("backend.ai.llm.generate", side_effect=llm.LLMUnavailable("down")):
            result = chat(ChatRequest(message="How can I return an item?", session_id="f2"))
        self.assertEqual(result["mode"], "fallback")
        self.assertIn("7 days", result["reply"])


class ToolTests(TempDatabaseTestCase):
    def test_tools_cannot_choose_another_session(self):
        database.add_to_cart("victim", self.product_id("Winter Hoodie"), 1, "M")
        result = ToolRunner("attacker").run("view_cart", {"session_id": "victim"})
        self.assertIn("error", result)

    def test_unknown_tool_returns_error(self):
        self.assertIn("error", ToolRunner("s").run("delete_database", {}))

    def test_order_status_requires_matching_phone(self):
        database.add_to_cart("buyer", self.product_id("Winter Hoodie"), 1, "L")
        order = database.create_order("buyer", "Asha", "+91 98765 43210", "Test address")
        tools = ToolRunner("someone-else")
        wrong = tools.run("check_order_status", {"order_number": order["order_number"], "phone": "9999999999"})
        missing = tools.run("check_order_status", {"order_number": "FS-NOPE0000", "phone": "9876543210"})
        right = tools.run("check_order_status",
                          {"order_number": order["order_number"].lower(), "phone": "9876543210"})
        self.assertEqual(wrong, missing)          # no hint whether the order exists
        self.assertEqual(right["status"], "Received")
        self.assertEqual(right["items"][0]["size"], "L")

    def test_search_filters_by_size_and_price(self):
        result = ToolRunner("s").run("search_products", {"size": "XL", "max_price": 1000})
        for product in result["products"]:
            self.assertIn("XL", product["sizes"])
            self.assertLessEqual(product["price"], 1000)
        self.assertTrue(result["products"])


class CartSizeTests(TempDatabaseTestCase):
    def test_invalid_size_rejected(self):
        with self.assertRaisesRegex(ValueError, "not available"):
            database.add_to_cart("c1", self.product_id("Printed Kurti"), 1, "XXL")

    def test_sizes_share_product_stock(self):
        hoodie = self.product_id("Winter Hoodie")      # stock 5
        database.add_to_cart("c2", hoodie, 3, "M")
        with self.assertRaisesRegex(ValueError, "in stock"):
            database.add_to_cart("c2", hoodie, 3, "L")
        database.add_to_cart("c2", hoodie, 2, "L")
        self.assertEqual(len(database.cart_contents("c2")["items"]), 2)
        database.remove_from_cart("c2", hoodie, "M")
        self.assertEqual([i["size"] for i in database.cart_contents("c2")["items"]], ["L"])

    def test_old_cart_table_is_migrated(self):
        old_db = Path(self.temp_dir.name) / "old.db"
        conn = sqlite3.connect(old_db)
        conn.executescript("""
            CREATE TABLE cart_items (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL,
                product_id INTEGER NOT NULL, quantity INTEGER NOT NULL DEFAULT 1,
                UNIQUE(session_id, product_id));
            INSERT INTO cart_items(session_id, product_id, quantity) VALUES('old', 1, 2);
        """)
        conn.close()
        database.DB_PATH = old_db
        database.initialize_database()
        with database.get_connection() as conn:
            rows = [dict(r) for r in conn.execute("SELECT session_id, quantity, size FROM cart_items")]
        self.assertEqual(rows, [{"session_id": "old", "quantity": 2, "size": ""}])


class ProductQueryDetectionTests(unittest.TestCase):
    def test_whole_words_only(self):
        self.assertFalse(is_product_query("where is my ordered parcel"))
        self.assertFalse(is_product_query("show me your return policy"))
        self.assertTrue(is_product_query("show me red kurti"))
        self.assertTrue(is_product_query("kurtis dikhao"))


if __name__ == "__main__":
    unittest.main()
