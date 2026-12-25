"""Product search shared by the website API, the Gemini agent and the fallback replies."""
import re
from typing import Optional

from backend.core.database import all_products, search_products
from backend.ai.knowledge import retrieve_documents


def retrieve_catalogue_products(query: str, limit: int = 6, category: str = ""):
    """In-stock products for a query: semantic matches first, then exact keyword matches."""
    available = all_products(available_only=True)
    if not available:
        return []
    # Retrieve across the FAQ and catalogue, then keep product documents only.
    docs = retrieve_documents(query, products=available, limit=limit + 8, category=category)
    semantic = [doc["product"] for doc in docs if doc["kind"] == "product" and doc["product"]]
    lexical = search_products(query, limit=limit)
    if category:
        lexical = [p for p in lexical if str(p.get("category") or "").casefold() == category.casefold()]
    merged = []
    seen = set()
    for product in semantic + lexical:
        if product["id"] not in seen:
            seen.add(product["id"])
            merged.append(product)
        if len(merged) >= limit:
            break
    return merged


def filter_products(products, category: str = "", color: str = "", size: str = "",
                    min_price: Optional[float] = None, max_price: Optional[float] = None):
    """Keep products matching every filter that is set."""
    def matches(p):
        if category and category.casefold() != str(p.get("category") or "").casefold():
            return False
        if color and color.casefold() not in str(p.get("color") or "").casefold():
            return False
        sizes = [x.strip().casefold() for x in str(p.get("size") or "").split(",")]
        if size and size.casefold() not in sizes:
            return False
        price = float(p.get("price") or 0)
        if min_price is not None and price < min_price:
            return False
        if max_price is not None and price > max_price:
            return False
        return True
    return [p for p in products if matches(p)]



# Clothing types a customer may ask for (English, Hindi and Hinglish words). Used to notice
# when a search returned products, but not the kind of item the customer named
# ("green saree" -> a green shirt): that still counts as unmet demand for analytics.
CLOTHING_TYPES = {
    "saree": ("saree", "sari", "साड़ी", "साडी"), "lehenga": ("lehenga", "लहंगा"),
    "kurti": ("kurti", "kurtis", "कुर्ती"), "kurta": ("kurta", "कुर्ता"),
    "anarkali": ("anarkali",), "shirt": ("shirt", "शर्ट"), "t-shirt": ("t-shirt", "t shirt", "tshirt", "tee"),
    "jeans": ("jeans", "denim jeans", "जींस"), "trousers": ("trouser", "pant", "pants", "पैंट"),
    "dress": ("dress", "frock"), "hoodie": ("hoodie", "hoody"), "jacket": ("jacket", "जैकेट"),
    "sweater": ("sweater", "cardigan", "swetar"), "skirt": ("skirt",), "shorts": ("shorts",),
    "blazer": ("blazer",), "suit": ("suit",), "dupatta": ("dupatta", "chunni"),
    "palazzo": ("palazzo",), "leggings": ("leggings", "legging"), "sherwani": ("sherwani",),
    "shoes": ("shoe", "shoes", "sandal", "sandals", "जूते"), "top": ("top", "tops"),
}


def _mentions(text, words):
    return any(re.search(rf"(?<!\w){re.escape(w)}(e?s)?(?!\w)", text) for w in words)


def unmet_product_types(query: str, products) -> list:
    """Clothing types named in the query that none of the returned products is."""
    text = str(query or "").casefold()
    wanted = [t for t, words in CLOTHING_TYPES.items() if _mentions(text, words)]
    if not wanted:
        return []
    offered = " ".join(f"{p.get('name', '')} {p.get('category', '')}".casefold() for p in products)
    return [t for t in wanted if not _mentions(offered, CLOTHING_TYPES[t])]
