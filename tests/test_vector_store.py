"""Phase 3 tests: persistent vector index (ChromaDB).

Most tests use a real ChromaDB on disk with a small fake embedder (word
hashing) so they are fast and offline. RealModelTests use the real
multilingual embedding model; they run only with RUN_MODEL_TESTS=1 because the
first run downloads the model (~220 MB).
"""
import hashlib
import math
import os
os.environ.setdefault("RATE_LIMIT_ENABLED", "false")   # per-IP limits would trip across tests; see test_security
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.ai import knowledge
from backend.ai.agent import ToolRunner
from backend.core import database
try:
    from support import staff_client
except ImportError:          # run as tests.<module>
    from tests.support import staff_client
from backend.services import vector_store
from backend.services.catalog import retrieve_catalogue_products


class FakeEmbedder:
    """Bag-of-words hashed into 256 dimensions. Counts how many texts it embedded."""

    def __init__(self, name="fake-bow-v1"):
        self.name = name
        self.embedded = 0

    def _vector(self, text):
        vector = [0.0] * 256
        for word in re.findall(r"\w+", text.lower()):
            word = word[:-1] if len(word) > 3 and word.endswith("s") else word
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 256] += 1.0
        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        return [x / norm for x in vector]

    def embed_documents(self, texts):
        self.embedded += len(texts)
        return [self._vector(t) for t in texts]

    def embed_query(self, text):
        return self._vector(text)


class BrokenEmbedder:
    name = "broken"

    def embed_documents(self, texts):
        raise RuntimeError("model failed to load")

    def embed_query(self, text):
        raise RuntimeError("model failed to load")


class IndexTestCase(unittest.TestCase):
    """Temp database with the sample catalogue and a fresh index folder."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.old_db, self.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(self.temp_dir.name)
        database.DB_PATH = Path(self.temp_dir.name) / "index-test.db"
        database.initialize_database()
        self.index_dir = Path(self.temp_dir.name) / "vector_store"
        self.embedder = FakeEmbedder()
        vector_store.start(self.index_dir, self.embedder)

    def tearDown(self):
        vector_store.shutdown()
        database.DB_PATH, database.DATA_DIR = self.old_db, self.old_data
        self.temp_dir.cleanup()

    def product_id(self, name):
        return next(p["id"] for p in database.all_products() if p["name"] == name)

    def search_names(self, query, limit=3, category=""):
        return [p["name"] for p in retrieve_catalogue_products(query, limit=limit, category=category)]

    def admin(self):
        return staff_client(), {}


class IndexingTests(IndexTestCase):
    def test_first_start_indexes_faq_and_products(self):
        status = vector_store.status()
        self.assertEqual(status["state"], "ready")
        expected = len(knowledge.load_faq()) + len(database.all_products())
        self.assertEqual(status["documents"], expected)
        self.assertEqual(self.embedder.embedded, expected)

    def test_restart_does_not_recompute_embeddings(self):
        vector_store.shutdown()
        fresh = FakeEmbedder()
        vector_store.start(self.index_dir, fresh)
        self.assertEqual(vector_store.status()["state"], "ready")
        self.assertEqual(fresh.embedded, 0)
        self.assertEqual(vector_store.status()["last_sync"]["embedded"], 0)
        self.assertEqual(self.search_names("hoodie", 1), ["Winter Hoodie"])

    def test_changing_embedding_model_rebuilds(self):
        vector_store.shutdown()
        other = FakeEmbedder(name="fake-bow-v2")
        vector_store.start(self.index_dir, other)
        self.assertEqual(other.embedded, vector_store.status()["documents"])

    def test_faq_edit_replaces_only_changed_chunk(self):
        faq = Path(self.temp_dir.name) / "faq.txt"
        chunks = knowledge.load_faq()
        faq.write_text("\n\n".join(chunks), encoding="utf-8")
        with patch.object(knowledge, "FAQ_PATH", faq):
            vector_store.rebuild()                     # same text: nothing to do
            faq.write_text("\n\n".join(chunks[:-1] + ["Gift wrapping\nWe gift wrap any item for free."]),
                           encoding="utf-8")
            synced = vector_store.rebuild()
            self.assertEqual((synced["embedded"], synced["deleted"]), (1, 1))
            docs = knowledge.retrieve_documents("do you gift wrap", limit=1)
        self.assertIn("gift wrap", docs[0]["text"])

    def test_unavailable_index_falls_back_to_keywords(self):
        vector_store.shutdown()
        vector_store.start(Path(self.temp_dir.name) / "broken_index", BrokenEmbedder())
        self.assertEqual(vector_store.status()["state"], "unavailable")
        self.assertIsNone(vector_store.get_vector_store())
        docs = knowledge.retrieve_documents("How can I return an item?", limit=3)
        self.assertTrue(any("return" in d["text"].lower() for d in docs))


class AdminReindexTests(IndexTestCase):
    def test_editing_a_product_changes_results_immediately(self):
        hoodie = database.get_product(self.product_id("Winter Hoodie"))
        before = self.embedder.embedded
        client, headers = self.admin()
        response = client.put(f"/api/admin/products/{hoodie['id']}", headers=headers,
                              json={**hoodie, "description": "Waterproof raincoat for monsoon"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.embedder.embedded - before, 1)      # only that product
        self.assertEqual(self.search_names("waterproof raincoat monsoon", 1), ["Winter Hoodie"])

    def test_new_and_deleted_products(self):
        client, headers = self.admin()
        created = client.post("/api/admin/products", headers=headers, json={
            "name": "Silk Saree", "category": "Saree", "color": "Green", "size": "Free",
            "price": 2499, "stock": 3, "description": "Banarasi silk saree for weddings"}).json()
        self.assertEqual(self.search_names("banarasi silk saree wedding", 1), ["Silk Saree"])
        client.delete(f"/api/admin/products/{created['id']}", headers=headers)
        self.assertNotIn("product:%d" % created["id"], vector_store.get_vector_store().ids())

    def test_offers_indexed_but_only_active_ones_returned(self):
        client, headers = self.admin()
        offer = client.post("/api/admin/offers", headers=headers, json={
            "title": "Monsoon Sale", "description": "Flat discount on jackets", "discount_type": "percentage",
            "discount_value": 25, "coupon_code": "RAIN25", "applicable_categories": "Jacket",
            "active": True}).json()
        docs = knowledge.retrieve_documents("monsoon sale discount coupon", offers=database.active_offers(), limit=3)
        self.assertTrue(any(d["kind"] == "offer" and d["offer"]["coupon_code"] == "RAIN25" for d in docs))
        client.put(f"/api/admin/offers/{offer['id']}", headers=headers,
                   json={**offer, "active": False})
        docs = knowledge.retrieve_documents("monsoon sale discount coupon", offers=database.active_offers(), limit=3)
        self.assertFalse(any(d["kind"] == "offer" for d in docs))

    def test_rebuild_endpoint(self):
        client, headers = self.admin()
        result = client.post("/api/admin/search-index/rebuild", headers=headers).json()
        self.assertEqual(result["synced"]["embedded"], 0)
        self.assertEqual(result["status"]["state"], "ready")
        from fastapi.testclient import TestClient
        from backend.main import app
        self.assertEqual(TestClient(app).post("/api/admin/search-index/rebuild").status_code, 401)


class SearchTests(IndexTestCase):
    def test_out_of_stock_products_are_not_returned(self):
        with database.get_connection() as conn:
            conn.execute("UPDATE products SET stock=0 WHERE name='Winter Hoodie'")
            conn.commit()
        self.assertNotIn("Winter Hoodie", self.search_names("winter hoodie", 6))

    def test_category_filter(self):
        names = self.search_names("blue denim", 6, category="Jeans")
        self.assertTrue(names)
        for name in names:
            self.assertEqual(next(p for p in database.all_products() if p["name"] == name)["category"], "Jeans")

    def test_agent_search_uses_index(self):
        result = ToolRunner("s").run("search_products", {"query": "warm hoodie"})
        self.assertEqual(result["products"][0]["name"], "Winter Hoodie")

    def test_retrieval_with_120_products(self):
        colors = ["Red", "Blue", "Black", "White", "Green", "Yellow"]
        items = [("Kurti", "cotton kurti with block print"), ("Jacket", "denim jacket with metal buttons"),
                 ("Shirt", "formal office shirt"), ("Dress", "flowy summer dress"),
                 ("Hoodie", "fleece hoodie for winter"), ("Saree", "silk saree with zari border"),
                 ("Jeans", "stretch slim jeans"), ("Lehenga", "embroidered bridal lehenga"),
                 ("Trouser", "pleated formal trouser"), ("Kurta", "linen kurta for men"),
                 ("Skirt", "pleated midi skirt"), ("Blazer", "tailored wool blazer"),
                 ("Shorts", "cotton summer shorts"), ("Sweater", "knitted wool sweater"),
                 ("Dupatta", "chiffon dupatta"), ("Nightsuit", "soft cotton nightsuit"),
                 ("Tracksuit", "sports tracksuit"), ("Cardigan", "button cardigan"),
                 ("Coat", "long winter coat"), ("Top", "crop top")]
        with database.get_connection() as conn:
            for category, description in items:
                for color in colors:
                    conn.execute("""INSERT INTO products(name, category, color, size, price, stock, description)
                                    VALUES(?,?,?,?,?,?,?)""",
                                 (f"{color} {category}", category, color, "S,M,L", 999, 5,
                                  f"{color.lower()} {description}"))
            conn.commit()
        synced = vector_store.rebuild()
        self.assertEqual(synced["embedded"], 120)
        self.assertGreaterEqual(vector_store.status()["documents"], 130)
        self.assertEqual(self.search_names("blue denim jacket metal buttons", 1), ["Blue Jacket"])
        self.assertIn("Green Saree", self.search_names("green silk saree zari", 3))
        self.assertIn("Black Coat", self.search_names("black long winter coat", 3))


@unittest.skipUnless(os.getenv("RUN_MODEL_TESTS") == "1", "set RUN_MODEL_TESTS=1 to test the real embedding model")
class RealModelTests(unittest.TestCase):
    """English, Hindi and Hinglish queries against the real multilingual embedding model."""

    @classmethod
    def setUpClass(cls):
        from backend.ai.embeddings import FastEmbedModel
        cls.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.old_db, cls.old_data = database.DB_PATH, database.DATA_DIR
        database.DATA_DIR = Path(cls.temp_dir.name)
        database.DB_PATH = Path(cls.temp_dir.name) / "model-test.db"
        database.initialize_database()
        vector_store.start(Path(cls.temp_dir.name) / "vector_store", FastEmbedModel())

    @classmethod
    def tearDownClass(cls):
        vector_store.shutdown()
        database.DB_PATH, database.DATA_DIR = cls.old_db, cls.old_data
        cls.temp_dir.cleanup()

    def top(self, query, n=3):
        return [p["name"] for p in retrieve_catalogue_products(query, limit=n)]

    def test_ready(self):
        self.assertEqual(vector_store.status()["state"], "ready", vector_store.status()["error"])

    def test_english(self):
        self.assertIn("Winter Hoodie", self.top("something warm for cold weather"))

    def test_hindi(self):
        self.assertIn("Printed Kurti", self.top("लाल कुर्ती दिखाइए"))

    def test_hinglish(self):
        self.assertIn("Slim Fit Jeans", self.top("mujhe blue jeans chahiye"))

    def test_faq_in_hindi(self):
        docs = knowledge.retrieve_documents("सामान वापस कैसे करें?", limit=1)
        self.assertIn("return", docs[0]["text"].lower())


if __name__ == "__main__":
    unittest.main()
