"""Language detection and query normalisation for English, Hindi and Hinglish."""
import re


def detect_response_language(message: str) -> str:
    if re.search(r"[\u0900-\u097F]", message):
        return "hindi"
    hinglish = {
        "mujhe", "mera", "meri", "mere", "aap", "aapka", "aapki",
        "hai", "hain", "kya", "kaise", "ka", "ki", "ke", "chahiye",
        "dikhao", "dikhaiye", "batao", "bataye", "kitna", "kitne",
        "kitni", "mein", "nahi", "nahin", "aur", "yeh", "iska",
        "iski", "karo", "kijiye", "mil"
    }
    words = set(re.findall(r"[a-zA-Z]+", message.lower()))
    return "hinglish" if len(words & hinglish) >= 2 else "english"


def normalize_customer_query(message: str) -> str:
    text = message.lower().strip()
    replacements = {
        "kurtis": "kurti", "कुर्तियां": "kurti", "कुर्ती": "kurti",
        "shirts": "shirt", "dresses": "dress", "hoodies": "hoodie",
        "jackets": "jacket", "trousers": "trouser", "लाल": "red",
        "नीला": "blue", "नीली": "blue", "काला": "black",
        "काली": "black", "गुलाबी": "pink", "सफेद": "white",
        "saw me": "show me"
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return re.sub(r"\s+", " ", text).strip()
