import unittest
from unittest.mock import patch

from backend.ai.fallback import build_reply, product_matches_for_message
from backend.core import database
from backend.ai.knowledge import retrieve_documents
import tempfile
from pathlib import Path


class FollowUpRegressionTests(unittest.TestCase):
    def test_follow_up_regex_matches_word_boundaries(self):
        pattern = r"\b(that one|this one|its size|their size|what about|more|another|aur|iska|iski|uska|uski|size|colour|color)\b"
        self.assertRegex("what about its size", pattern)

    def test_size_follow_up_uses_previous_product_request(self):
        history = [{"role": "user", "content": "show me red kurti"}]
        products = [{"id": 3, "name": "Printed Kurti", "size": "S,M,L,XL"}]
        with patch("backend.ai.fallback.get_history", return_value=history):
            with patch("backend.services.catalog.all_products", return_value=products):
                with patch("backend.services.catalog.search_products", return_value=products):
                    reply = build_reply("what about its size", "test-session")
        self.assertIn("Printed Kurti: available sizes S,M,L,XL.", reply)
        self.assertNotIn(r"\n", reply)

    def test_product_follow_up_returns_previous_products_before_turn_saved(self):
        history = [{"role": "user", "content": "show me red kurti"}]
        products = [{"id": 3, "name": "Printed Kurti", "size": "S,M,L,XL"}]
        with patch("backend.ai.fallback.get_history", return_value=history):
            with patch("backend.services.catalog.all_products", return_value=products):
                with patch("backend.services.catalog.search_products", return_value=products):
                    result = product_matches_for_message("what about its size", "test-session")
        self.assertEqual(result, products)


class OrderInventoryRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db = database.DB_PATH
        self.old_data = database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "test-shop.db"
        database.initialize_database()
        with database.get_connection() as conn:
            conn.execute(
                "INSERT INTO products(name, category, price, stock) VALUES(?,?,?,?)",
                ("Regression Test Shirt", "Shirt", 500, 3)
            )
            self.product_id = conn.execute(
                "SELECT id FROM products WHERE name=?", ("Regression Test Shirt",)
            ).fetchone()[0]
            conn.commit()

    def tearDown(self):
        database.DB_PATH = self.old_db
        database.DATA_DIR = self.old_data
        self.temp_dir.cleanup()

    def test_cancel_restores_stock_once_and_cannot_reopen(self):
        database.add_to_cart("session-a", self.product_id, 2)
        order = database.create_order("session-a", "Test User", "1234567890", "Test address")
        self.assertEqual(database.get_product(self.product_id)["stock"], 1)
        database.update_order_status(order["order_number"], "Cancelled")
        self.assertEqual(database.get_product(self.product_id)["stock"], 3)
        with self.assertRaises(ValueError):
            database.update_order_status(order["order_number"], "Confirmed")
        database.update_order_status(order["order_number"], "Cancelled")
        self.assertEqual(database.get_product(self.product_id)["stock"], 3)


class RetrievalRegressionTests(unittest.TestCase):
    def test_faq_retrieval_returns_relevant_context(self):
        docs = retrieve_documents("How can I return an item?", products=[], limit=5)
        self.assertTrue(any("return" in doc["text"].lower() for doc in docs))


class OfferRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.old_db = database.DB_PATH
        self.old_data = database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "offers-test.db"
        database.initialize_database()

    def tearDown(self):
        database.DB_PATH = self.old_db
        database.DATA_DIR = self.old_data
        self.temp_dir.cleanup()

    def test_active_offer_is_available_to_rag(self):
        offer = database.save_offer({
            "title": "Summer Sale", "description": "Discount on selected shirts",
            "discount_type": "percentage", "discount_value": 20,
            "coupon_code": "SUMMER20", "applicable_categories": "Shirts",
            "active": True
        })
        self.assertEqual(offer["title"], "Summer Sale")
        active = database.active_offers()
        self.assertEqual(len(active), 1)
        with patch("backend.services.vector_store.get_vector_store", return_value=None):
            docs = retrieve_documents("current discount offers", products=[], offers=active, limit=5)
        self.assertTrue(any(doc["kind"] == "offer" and "SUMMER20" in doc["text"] for doc in docs))

    def test_opt_out_is_persisted(self):
        result = database.record_call_consent("+919876543210", False, "promotional offers", "verified request")
        self.assertEqual(result["consent_status"], "opted_out")
        self.assertEqual(database.list_call_consents()[0]["consent_status"], "opted_out")


if __name__ == "__main__":
    unittest.main()
