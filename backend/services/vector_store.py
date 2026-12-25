"""Persistent vector index of FAQ chunks, products and offers (ChromaDB).

- Stored on disk in data/vector_store/, so a restart does not recompute embeddings.
- Each document keeps a hash of its text; syncing embeds only new or changed
  documents and deletes ones that no longer exist.
- Admin edits re-index just the changed product or offer (index_product, ...).
- Only meaning is indexed. Price, stock and offer dates are checked against the
  database at search time, so results are never stale.
- If ChromaDB or the embedding model is unavailable, get_vector_store() returns
  None and retrieval falls back to keyword matching (backend/ai/knowledge.py).

To use another vector database (e.g. Qdrant), write a class with the same
methods as ChromaVectorStore and create it in start().
"""
import logging
import hashlib
import threading

from backend.ai.knowledge import load_faq
from backend.core import database
from backend.core.config import DATA_DIR

log = logging.getLogger(__name__)

COLLECTION = "shop_knowledge"
INDEX_DIR = DATA_DIR / "vector_store"
KINDS = ("faq", "product", "offer")


# ------------------------------ documents -----------------------------------

def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def product_document(p: dict) -> dict:
    # No price or stock: they change often and are read from the database at search time.
    text = (f"{p['name']}. Category: {p.get('category') or ''}. Colour: {p.get('color') or ''}. "
            f"Sizes: {p.get('size') or ''}. {p.get('description') or ''}").strip()
    return {"id": f"product:{p['id']}", "kind": "product", "text": text,
            "meta": {"ref_id": int(p["id"]), "category": str(p.get("category") or "").casefold()}}


def offer_document(o: dict) -> dict:
    amount = f"{o['discount_value']:g}% off" if o.get("discount_type") == "percentage" \
        else f"₹{o['discount_value']:g} off"
    text = (f"Offer: {o['title']}. {o.get('description') or ''} Discount: {amount}. "
            f"Coupon: {o.get('coupon_code') or 'none'}. Applies to: {o.get('applicable_categories') or 'all products'}. "
            f"Terms: {o.get('terms') or ''}").strip()
    return {"id": f"offer:{o['id']}", "kind": "offer", "text": text,
            "meta": {"ref_id": int(o["id"]), "category": ""}}


def faq_document(chunk: str) -> dict:
    # FAQ chunks have no database id; the id comes from the text, so an edited
    # chunk becomes a new document and the old one is deleted on sync.
    return {"id": f"faq:{_text_hash(chunk)}", "kind": "faq", "text": chunk,
            "meta": {"ref_id": 0, "category": ""}}


def all_documents() -> list:
    return ([faq_document(c) for c in load_faq()]
            + [product_document(p) for p in database.all_products()]
            + [offer_document(o) for o in database.all_offers()])


# ------------------------------ the store -----------------------------------

class ChromaVectorStore:
    backend = "chroma"

    def __init__(self, path, embedder):
        import chromadb
        from chromadb.config import Settings

        self.path = path
        self.embedder = embedder
        self._write_lock = threading.Lock()
        self._client = chromadb.PersistentClient(path=str(path),
                                                 settings=Settings(anonymized_telemetry=False))
        self._collection = self._open_collection()

    def _open_collection(self):
        def create():
            return self._client.get_or_create_collection(
                COLLECTION, configuration={"hnsw": {"space": "cosine"}},
                embedding_function=None, metadata={"embedding_model": self.embedder.name})
        collection = create()
        if (collection.metadata or {}).get("embedding_model") != self.embedder.name:
            # Vectors from different models can't be compared: start again.
            log.info("Embedding model changed; rebuilding the search index.")
            self._client.delete_collection(COLLECTION)
            collection = create()
        return collection

    def count(self, kind=None) -> int:
        if kind is None:
            return self._collection.count()
        return len(self._collection.get(where={"kind": kind}, include=[])["ids"])

    def ids(self) -> set:
        return set(self._collection.get(include=[])["ids"])

    def upsert(self, documents) -> int:
        """Embed and store documents whose text changed. Returns how many were embedded."""
        if not documents:
            return 0
        with self._write_lock:
            stored = self._collection.get(ids=[d["id"] for d in documents], include=["metadatas"])
            stored_hash = {i: (m or {}).get("hash") for i, m in zip(stored["ids"], stored["metadatas"])}
            changed = [d for d in documents if stored_hash.get(d["id"]) != _text_hash(d["text"])]
            if changed:
                vectors = self.embedder.embed_documents([d["text"] for d in changed])
                self._collection.upsert(
                    ids=[d["id"] for d in changed], embeddings=vectors,
                    documents=[d["text"] for d in changed],
                    metadatas=[{"kind": d["kind"], "hash": _text_hash(d["text"]), **d["meta"]} for d in changed])
            return len(changed)

    def delete(self, ids) -> int:
        ids = list(ids)
        if ids:
            with self._write_lock:
                self._collection.delete(ids=ids)
        return len(ids)

    def search(self, query: str, kinds, limit: int, category: str = "") -> list:
        """Nearest documents of the given kinds, best first, with cosine similarity scores."""
        limit = min(int(limit), self.count())
        if limit <= 0 or not kinds:
            return []
        where = {"kind": kinds[0]} if len(kinds) == 1 else {"kind": {"$in": list(kinds)}}
        if category:
            where = {"$and": [where, {"category": category.casefold()}]}
        result = self._collection.query(
            query_embeddings=[self.embedder.embed_query(query)], n_results=limit, where=where,
            include=["documents", "metadatas", "distances"])
        return [{"id": i, "kind": m["kind"], "ref_id": m.get("ref_id"), "text": doc,
                 "score": 1.0 - float(dist)}
                for i, doc, m, dist in zip(result["ids"][0], result["documents"][0],
                                           result["metadatas"][0], result["distances"][0])]

    def close(self):
        try:
            self._client.close()
        except Exception:
            pass


def sync(store) -> dict:
    """Make the index match the FAQ file and the database. Embeds only what changed."""
    documents = all_documents()
    embedded = store.upsert(documents)
    deleted = store.delete(store.ids() - {d["id"] for d in documents})
    return {"embedded": embedded, "deleted": deleted, "total": store.count()}


# ------------------------- app-wide store and status ------------------------

_store = None
_status = {"state": "not_started", "backend": "chroma", "embedding_model": "", "documents": 0,
           "last_sync": {}, "error": ""}
_changed_while_building = False
_state_lock = threading.Lock()


def get_vector_store():
    """The ready store, or None (then callers use keyword matching)."""
    return _store if _status["state"] == "ready" else None


def status() -> dict:
    result = dict(_status)
    if _store is not None and _status["state"] == "ready":
        result["documents"] = _store.count()
    return result


def start(path=INDEX_DIR, embedder=None):
    """Open (or build) the index and sync it. Runs in a background thread at startup."""
    global _store, _changed_while_building
    _status.update(state="building", error="")
    try:
        if embedder is None:
            from backend.ai.embeddings import FastEmbedModel
            embedder = FastEmbedModel()
        store = ChromaVectorStore(path, embedder)
        _status["embedding_model"] = embedder.name
        _status["last_sync"] = sync(store)
        with _state_lock:
            _store = store
            _status["state"] = "ready"
            rerun, _changed_while_building = _changed_while_building, False
        if rerun:   # an admin edit happened during the first build
            _status["last_sync"] = sync(store)
        log.info("Search index ready: %s", _status["last_sync"])
    except Exception as exc:
        _status.update(state="unavailable", error=f"{type(exc).__name__}: {exc}")
        log.warning("Vector search unavailable; using keyword fallback: %s", _status["error"])
def shutdown():
    global _store
    with _state_lock:
        if _store is not None:
            _store.close()
        _store = None
        _status.update(state="not_started", documents=0, last_sync={}, error="")


def rebuild() -> dict:
    """Admin "re-index": sync everything now (e.g. after editing data/shop_faq.txt)."""
    store = get_vector_store()
    if store is None:
        raise RuntimeError(f"Search index is {_status['state']}. {_status['error']}".strip())
    _status["last_sync"] = sync(store)
    return _status["last_sync"]


# ---------------------- re-index hooks for admin edits ----------------------

def _apply(update):
    """Run an index update if the store is ready; never break the admin request."""
    global _changed_while_building
    with _state_lock:
        if _status["state"] == "building":
            _changed_while_building = True
            return
    store = get_vector_store()
    if store is None:
        return
    try:
        update(store)
    except Exception as exc:
        log.warning("Search index update failed (run a re-index later): %s", repr(exc))
def index_product(product_id: int):
    def update(store):
        product = database.get_product(product_id)
        if product:
            store.upsert([product_document(product)])
        else:
            store.delete([f"product:{product_id}"])
    _apply(update)


def remove_product(product_id: int):
    _apply(lambda store: store.delete([f"product:{product_id}"]))


def index_offer(offer_id: int):
    def update(store):
        offer = next((o for o in database.all_offers() if o["id"] == offer_id), None)
        if offer:
            store.upsert([offer_document(offer)])
        else:
            store.delete([f"offer:{offer_id}"])
    _apply(update)


def remove_offer(offer_id: int):
    _apply(lambda store: store.delete([f"offer:{offer_id}"]))
