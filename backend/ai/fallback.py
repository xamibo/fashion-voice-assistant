"""Rule-based replies, used when Gemini is not configured or not reachable."""
import re
from typing import Optional

from backend.ai.knowledge import retrieve_documents
from backend.ai.language import detect_response_language, normalize_customer_query
from backend.core.database import active_offers, all_products, get_history
from backend.services.catalog import retrieve_catalogue_products


def is_catalogue_query(message: str) -> bool:
    text = normalize_customer_query(message)
    return any(p in text for p in (
        "all products", "all items", "product menu", "show menu",
        "what products", "what do you have", "available products",
        "show everything", "show all", "sab products", "saare products",
        "sabhi products", "poora menu", "saara menu"
    ))


PRODUCT_WORDS = (
    # Clothing words only: generic words like "item" or "product" also appear in
    # policy questions ("how do I return an item?").
    "kurti", "shirt", "jeans", "dress",
    "hoodie", "jacket", "trouser", "t-shirt", "t shirt", "anarkali", "saree",
    "lehenga", "red", "blue", "black", "pink", "white", "price", "cost", "stock",
    "size", "colour", "color", "available", "dikhao", "chahiye"
)
PRODUCT_PATTERN = re.compile(r"\b(" + "|".join(re.escape(w) for w in PRODUCT_WORDS) + r")\b")
FOLLOW_UP_PATTERN = re.compile(
    r"\b(that one|this one|its size|their size|what about|more|another|aur|iska|iski|uska|uski|size|colour|color)\b"
)


def is_product_query(message: str) -> bool:
    # Whole words only: "red" must not match inside "ordered".
    return bool(PRODUCT_PATTERN.search(normalize_customer_query(message)))


def format_offers(offers, language="english"):
    if not offers:
        return "No active offers are currently listed."
    lines = []
    for offer in offers:
        amount = f"{offer['discount_value']:g}%" if offer["discount_type"] == "percentage" else f"₹{offer['discount_value']:g}"
        line = f"{offer['title']}: {amount} off. {offer.get('description') or ''}".strip()
        if offer.get("coupon_code"):
            line += f" Coupon: {offer['coupon_code']}."
        if offer.get("applicable_categories"):
            line += f" Applies to: {offer['applicable_categories']}."
        if offer.get("ends_at"):
            line += f" Valid until: {offer['ends_at']}."
        if offer.get("terms"):
            line += f" Terms: {offer['terms']}"
        lines.append(line)
    return "\n".join(lines)


def format_products(products, language):
    if not products:
        return {
            "hindi": "क्षमा कीजिए, इस समय कोई मेल खाता उत्पाद उपलब्ध नहीं है।",
            "hinglish": "Maaf kijiye, abhi koi matching product available nahi hai.",
            "english": "Sorry, no matching product is currently available."
        }[language]
    heading = {
        "hindi": "हमारे पास ये उत्पाद उपलब्ध हैं:",
        "hinglish": "Ye products available hain:",
        "english": "Here are the matching products:"
    }[language]
    lines = [heading]
    for p in products:
        lines.append(
            f"• {p['name']} | {p.get('color') or 'Colour not listed'} | "
            f"Sizes: {p.get('size') or 'Ask shop'} | "
            f"Price: ₹{float(p.get('price') or 0):.0f} | Stock: {p.get('stock', 0)}"
        )
    return "\n".join(lines)


def follow_up_products(message: str, history) -> list:
    """Products for a short follow-up ("its size", "aur dikhao"), using the last product request.

    Used by both the reply text and the product cards, so they always agree.
    """
    if not history or not FOLLOW_UP_PATTERN.search(message.lower()) or is_catalogue_query(message):
        return []
    previous = next((h["content"] for h in reversed(history)
                     if h["role"] == "user" and is_product_query(h["content"])), None)
    if not previous:
        return []
    products = retrieve_catalogue_products(normalize_customer_query(previous + " " + message), limit=6)
    # For attribute follow-ups, fall back to the previous search rather than
    # matching every item that happens to have a size field.
    return products or retrieve_catalogue_products(normalize_customer_query(previous), limit=6)


def build_reply(message: str, session_id: Optional[str] = None) -> str:
    """Rule-based reply used when Gemini is not configured or not reachable."""
    message = message.strip()
    language = detect_response_language(message)
    history = get_history(session_id, 8) if session_id and session_id != "guest" else []
    # Resolve short follow-ups against the last customer product request.
    contextual_products = follow_up_products(message, history)
    if contextual_products:
        if re.search(r"\b(size|sizes|fit)\b", message.lower()):
            return "\n".join(
                f"{p['name']}: available sizes {p.get('size') or 'Please ask shop staff'}."
                for p in contextual_products
            )
        return format_products(contextual_products, language)
    if is_catalogue_query(message):
        products = [p for p in all_products() if int(p.get("stock") or 0) > 0]
        return format_products(products, language) + "\n\nCurrent shop offers:\n" + format_offers(active_offers(), language)

    if is_product_query(message):
        products = retrieve_catalogue_products(normalize_customer_query(message), limit=6)
        return format_products(products, language) + "\n\nRelevant current offers (check applicable terms):\n" + format_offers(active_offers(), language)

    # Without the language model, answer policy questions with the matching FAQ text.
    docs = retrieve_documents(message, offers=active_offers(), limit=4)
    faqs = [doc["text"] for doc in docs if doc["kind"] == "faq"][:2]
    offers = [doc["offer"] for doc in docs if doc["kind"] == "offer"]
    parts = []
    if faqs:
        parts.append("\n\n".join(faqs))
    if offers:
        parts.append("Current offers:\n" + format_offers(offers, language))
    if not parts:
        return {
            "hindi": "क्षमा कीजिए, मैं अभी इसका उत्तर नहीं दे सकता। कृपया दुकान के स्टाफ से पूछें।",
            "hinglish": "Maaf kijiye, abhi main iska jawab nahi de sakta. Shop staff se confirm kar lijiye.",
            "english": "Sorry, I can't answer that right now. The shop staff can help you."
        }[language]
    return "\n\n".join(parts)


def product_matches_for_message(message, session_id=None):
    if is_catalogue_query(message):
        return [p for p in all_products(available_only=True)][:12]
    if is_product_query(message):
        return retrieve_catalogue_products(normalize_customer_query(message), limit=6)
    if session_id and session_id != "guest":
        return follow_up_products(message, get_history(session_id, 8))
    return []
