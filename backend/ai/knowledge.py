"""Retrieval of FAQ chunks, products and offers for a customer question (the "R" in RAG).

Uses the persistent vector index (backend/services/vector_store.py) when it is
ready. While it is building, or if ChromaDB / the embedding model cannot load,
a keyword matcher answers instead so the shop keeps working.
"""
import logging
import re

from backend.core.config import DATA_DIR

log = logging.getLogger(__name__)

FAQ_PATH = DATA_DIR / "shop_faq.txt"

STOPWORDS = {
    "what", "when", "where", "how", "can", "could", "the", "is", "are",
    "do", "does", "my", "your", "you", "me", "for", "and", "with",
    "please", "tell", "about", "want", "know", "mujhe", "kya", "hai",
    "ka", "ki", "ke", "bataye", "batao", "please"
}
SYNONYMS = {
    "return": ["refund", "return", "wapis", "वापस"],
    "exchange": ["exchange", "replace", "badalna"],
    "delivery": ["delivery", "shipping", "courier", "parcel"],
    "payment": ["payment", "pay", "upi", "cash", "card"],
    "timing": ["timing", "hours", "open", "close", "samay"],
    "location": ["address", "location", "shop", "store", "kahan"],
    "offers": ["offer", "offers", "discount", "sale", "coupon", "deal", "promotion", "promo"]
}


def load_faq():
    if not FAQ_PATH.exists():
        return []
    text = FAQ_PATH.read_text(encoding="utf-8")
    return [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]


def _keyword_score(query, text):
    query_words = {w.lower() for w in re.findall(r"\w+", query)
                   if len(w) > 2 and w.lower() not in STOPWORDS}
    expanded = set(query_words)
    for synonyms in SYNONYMS.values():
        if query_words.intersection(synonyms):
            expanded.update(synonyms)
    words = {w.lower() for w in re.findall(r"\w+", text)}
    normalized_words = set(words)
    for word in words:
        if word.endswith("ed") and len(word) > 4:
            normalized_words.add(word[:-2])
        if word.endswith("s") and len(word) > 3:
            normalized_words.add(word[:-1])
    return len(expanded.intersection(normalized_words))


def _vector_search(store, query, products, offers, limit, category):
    """Search the index, keeping only the products/offers the caller passed in.

    Callers pass the in-stock products and the currently active offers, so
    stock, prices and offer dates always come fresh from the database.
    """
    kinds = ["faq"] + (["product"] if products else []) + (["offer"] if offers else [])
    product_by_id = {p["id"]: p for p in products}
    offer_by_id = {o["id"]: o for o in offers}
    # Ask for enough hits that excluded items (out of stock, inactive) can't crowd out the rest.
    excluded = (store.count("product") - len(products) if products else 0) + \
               (store.count("offer") - len(offers) if offers else 0)
    results = []
    for hit in store.search(query, kinds, limit + max(excluded, 0), category=category):
        if hit["kind"] == "faq":
            results.append({"kind": "faq", "text": hit["text"], "product": None, "score": hit["score"]})
        elif hit["kind"] == "product" and hit["ref_id"] in product_by_id:
            results.append({"kind": "product", "text": hit["text"], "product": product_by_id[hit["ref_id"]],
                            "score": hit["score"]})
        elif hit["kind"] == "offer" and hit["ref_id"] in offer_by_id:
            results.append({"kind": "offer", "text": hit["text"], "product": None,
                            "offer": offer_by_id[hit["ref_id"]], "score": hit["score"]})
        if len(results) >= limit:
            break
    return results


def _keyword_search(query, products, offers, limit, category):
    docs = [{"kind": "faq", "text": chunk, "product": None} for chunk in load_faq()]
    for product in products:
        if category and str(product.get("category") or "").casefold() != category.casefold():
            continue
        description = " | ".join(str(product.get(k) or "") for k in
                                 ("name", "category", "color", "size", "description", "price", "stock"))
        docs.append({"kind": "product", "text": description, "product": product})
    for offer in offers:
        description = " | ".join(str(offer.get(k) or "") for k in
            ("title", "description", "discount_type", "discount_value", "coupon_code",
             "applicable_categories", "starts_at", "ends_at", "terms"))
        docs.append({"kind": "offer", "text": description, "product": None, "offer": offer})
    ranked = [(_keyword_score(query, doc["text"]), doc) for doc in docs]
    ranked = [(score, doc) for score, doc in ranked if score > 0]
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [doc for _, doc in ranked[:limit]]


def retrieve_documents(query: str, products=None, offers=None, limit: int = 5, category: str = ""):
    """Most relevant FAQ chunks, plus products/offers from the given candidate lists.

    FAQ chunks are always searched. Products and offers are searched only when
    candidates are passed (e.g. in-stock products, active offers). `category`
    narrows products to one category (a metadata filter in the vector index).
    Each result is {"kind", "text", "product", ["offer"]}.
    """
    if not query.strip():
        return []
    products, offers = products or [], offers or []
    from backend.services.vector_store import get_vector_store   # avoids an import cycle
    store = get_vector_store()
    if store is not None:
        try:
            return _vector_search(store, query, products, offers, limit, category)
        except Exception as exc:
            log.warning("Vector search failed; using keyword fallback: %s", repr(exc))
    return _keyword_search(query, products, offers, limit, category)


def retrieve_faq(query: str, limit: int = 3):
    return [doc["text"] for doc in retrieve_documents(query, limit=limit)
            if doc["kind"] == "faq"]
