"""Gemini shopping agent with tool calling.

Gemini reads the conversation and decides which shop tool to call (search
products, add to cart, check an order...). This module runs the tool against
the database, sends the result back, and repeats until Gemini writes the final
reply. Prices, stock, orders and offers therefore always come from the
database, never from the model's memory.

The customer's session id is bound here, in Python. The model never sees or
chooses it, so it cannot read or change another customer's cart.
"""
from backend.ai import llm
from backend.ai.knowledge import retrieve_documents
from backend.core.database import (
    active_offers, add_to_cart, all_products, cart_contents, get_order_for_customer,
    get_product, remove_from_cart,
)
from backend.services.catalog import filter_products, retrieve_catalogue_products, unmet_product_types

MAX_TOOL_ROUNDS = 6
MAX_PRODUCT_CARDS = 6

LANGUAGE_RULES = {
    "hindi": "The customer wrote in Hindi. Reply in Hindi using Devanagari script.",
    "hinglish": "The customer wrote in Hinglish. Reply in natural Hinglish using Roman letters.",
    "english": "Reply in English, unless the customer clearly switches language.",
}

SYSTEM_PROMPT = """You are the shopping assistant of a small Indian clothing shop.
{language_rule}
{channel_rule}

Rules:
- Use the tools for every fact about products, prices, stock, sizes, the cart,
  orders, offers and shop policies. Never invent or guess these.
- Prices are in Indian rupees; write them like ₹999.
- Before adding to the cart, make sure you know the exact product and, if it has
  sizes, the size. If either is unclear, ask the customer a short question.
- Use the recent conversation to resolve short follow-ups such as "that one",
  "its size", "aur dikhao" or "add the M".
- Adding to the cart does not place an order. To order, the customer opens the
  cart and completes checkout, paying online (UPI, card, netbanking) or by cash
  on delivery. Never say an order is placed, paid or confirmed unless
  check_order_status says so. An order in "Pending payment" can be paid with
  the Pay now button in the cart before its payment window ends.
- To check an order you need both the order number and the phone number used at
  checkout. Ask for whichever is missing.
- Only mention offers returned by get_offers. If none match, say so.
- If a tool returns an error, explain it simply and suggest what to do next.
- If you cannot help, say the shop staff can confirm.
- Write plain text only: no markdown, no asterisks, no tables. Keep it short and friendly.
"""

CHANNEL_RULES = {
    "web": "The customer is using the shop website; product cards for the products you find are shown next to your reply, so do not list every detail.",
    "voice": "The customer is speaking on the shop website; your reply is read aloud, so keep it to two or three short sentences.",
    "phone": "The customer is on a phone call; your reply is read aloud, so keep it to two or three short sentences and say prices clearly.",
    "whatsapp": (
        "The customer is chatting on WhatsApp; photos of the products you find are sent after your "
        "reply, so keep the text short. You can place the order with place_order: first ask for the "
        "customer's name, delivery address and payment method (pay online or cash on delivery), then "
        "repeat the items, total, address and payment method and wait for a clear yes. After an "
        "online order, give the payment link exactly as returned and say how many minutes it is valid."
    ),
}

PLACE_ORDER_TOOL = {
    "name": "place_order",
    "description": "Place an order for everything in the customer's cart. Only after the customer "
                   "confirmed the items, total, name, address and payment method. The phone number "
                   "is their WhatsApp number.",
    "parameters_json_schema": {
        "type": "object",
        "properties": {
            "customer_name": {"type": "string"},
            "address": {"type": "string", "description": "Full delivery address."},
            "payment_method": {"type": "string", "enum": ["online", "cod"],
                               "description": "online = UPI/card/netbanking link; cod = cash on delivery."},
        },
        "required": ["customer_name", "address", "payment_method"],
    },
}

TOOL_DECLARATIONS = [
    {
        "name": "search_products",
        "description": "Search the shop's in-stock products. Use for any question about what the shop sells, "
                       "colours, prices or availability. All filters are optional.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What the customer wants, in English, e.g. 'red kurti' or 'winter wear'."},
                "category": {"type": "string", "description": "Exact category, e.g. Kurti, Shirt, Jeans, Dress, Hoodie, Jacket."},
                "color": {"type": "string", "description": "Colour, e.g. Red, Blue, Black."},
                "size": {"type": "string", "description": "Size the product must be available in, e.g. M or 32."},
                "max_price": {"type": "number", "description": "Highest price in rupees."},
            },
        },
    },
    {
        "name": "get_product_details",
        "description": "Full details of one product: sizes, price, stock, colour and description.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"product_id": {"type": "integer"}},
            "required": ["product_id"],
        },
    },
    {
        "name": "add_to_cart",
        "description": "Add a product to the customer's cart. Requires the size when the product has sizes.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "integer"},
                "size": {"type": "string", "description": "One of the product's listed sizes."},
                "quantity": {"type": "integer", "description": "How many, 1 to 20. Default 1."},
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "remove_from_cart",
        "description": "Remove a product from the customer's cart. Give the size to remove only that size.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "integer"},
                "size": {"type": "string"},
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "view_cart",
        "description": "Show what is in the customer's cart and the total.",
        "parameters_json_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "check_order_status",
        "description": "Status of an order. Needs the order number (like FS-AB12CD34) and the phone number used at checkout.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {
                "order_number": {"type": "string"},
                "phone": {"type": "string"},
            },
            "required": ["order_number", "phone"],
        },
    },
    {
        "name": "get_offers",
        "description": "Current active shop offers and coupons. Optionally only those for one category.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"category": {"type": "string"}},
        },
    },
    {
        "name": "search_faq",
        "description": "Search the shop's policies: opening hours, returns, exchange, delivery, payment methods, location.",
        "parameters_json_schema": {
            "type": "object",
            "properties": {"question": {"type": "string"}},
            "required": ["question"],
        },
    },
]


def _product_summary(p):
    return {
        "product_id": p["id"], "name": p["name"], "category": p.get("category") or "",
        "color": p.get("color") or "", "sizes": p.get("size") or "",
        "price": float(p.get("price") or 0), "stock": int(p.get("stock") or 0),
        "description": p.get("description") or "",
    }


def _cart_summary(cart):
    return {
        "items": [{"product_id": i["product_id"], "name": i["name"], "size": i["size"],
                   "quantity": i["quantity"], "subtotal": i["subtotal"]} for i in cart["items"]],
        "total": cart["total"],
    }


def _as_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class ToolRunner:
    """Runs the agent's tools for one customer session and records what happened."""

    def __init__(self, session_id: str, channel: str = "web", customer_phone: str = ""):
        self.session_id = session_id
        self.channel = channel
        self.customer_phone = customer_phone   # verified by WhatsApp; never chosen by the model
        self.products = []          # products to show as cards
        self.cart_changed = False
        self.tools_called = []      # for analytics
        self.unmatched_searches = []    # product searches that found nothing (what to stock)

    def _show(self, products):
        seen = {p["id"] for p in self.products}
        for p in products:
            if p["id"] not in seen and len(self.products) < MAX_PRODUCT_CARDS:
                self.products.append(p)
                seen.add(p["id"])

    def run(self, name, args):
        handler = getattr(self, "tool_" + name, None)
        self.tools_called.append(name)
        if handler is None:
            return {"error": f"Unknown tool {name}."}
        try:
            return handler(**(args or {}))
        except TypeError:
            return {"error": f"Invalid arguments for {name}."}
        except ValueError as exc:   # database validation messages are customer-safe
            return {"error": str(exc)}

    def tool_search_products(self, query="", category="", color="", size="", max_price=None):
        text = " ".join(str(x) for x in (query, color, category) if x).strip()
        candidates = (retrieve_catalogue_products(text, limit=30, category=category or "") if text
                      else all_products(available_only=True))
        found = filter_products(candidates, category=category or "", color=color or "",
                                size=size or "", max_price=float(max_price) if max_price else None)
        found = found[:MAX_PRODUCT_CARDS]
        if not found or unmet_product_types(text, found):
            wanted = " ".join(str(x) for x in (query, color, category, f"size {size}" if size else "",
                                                f"under ₹{max_price}" if max_price else "") if x)
            self.unmatched_searches.append(wanted.strip())
        self._show(found)
        return {"products": [_product_summary(p) for p in found],
                "note": "" if found else "No in-stock product matches."}

    def tool_get_product_details(self, product_id):
        product = get_product(_as_int(product_id))
        if not product:
            return {"error": "Product not found."}
        self._show([product])
        return {"product": _product_summary(product)}

    def tool_add_to_cart(self, product_id, size="", quantity=1):
        product_id = _as_int(product_id)
        cart = add_to_cart(self.session_id, product_id, _as_int(quantity, 1), size or "")
        self.cart_changed = True
        return {"added": True, "cart": _cart_summary(cart)}

    def tool_remove_from_cart(self, product_id, size=None):
        cart = remove_from_cart(self.session_id, _as_int(product_id), size or None)
        self.cart_changed = True
        return {"removed": True, "cart": _cart_summary(cart)}

    def tool_view_cart(self):
        return {"cart": _cart_summary(cart_contents(self.session_id))}

    def tool_check_order_status(self, order_number, phone):
        # The same answer for "no such order" and "wrong phone", so guessing
        # order numbers reveals nothing.
        order = get_order_for_customer(order_number, phone)
        return order or {"error": "No order matches that order number and phone number."}

    def tool_get_offers(self, category=""):
        offers = active_offers()
        if category:
            wanted = category.casefold().rstrip("s")
            offers = [o for o in offers if not o.get("applicable_categories")
                      or wanted in o["applicable_categories"].casefold()]
        keys = ("title", "description", "discount_type", "discount_value", "coupon_code",
                "applicable_categories", "ends_at", "terms")
        return {"offers": [{k: o.get(k) for k in keys} for o in offers],
                "note": "" if offers else "No active offer matches."}

    def tool_place_order(self, customer_name, address, payment_method="online"):
        # Only on WhatsApp, where the phone number is verified. On the website the
        # customer checks out in the cart.
        if self.channel != "whatsapp" or not self.customer_phone:
            return {"error": "Orders are placed from the cart on the website."}
        from backend.services import payments, twilio_messaging   # imported here to keep startup imports light
        if payment_method == "online" and not twilio_messaging.public_base_url():
            # The pay page needs a public address (PUBLIC_BASE_URL) to be opened from WhatsApp.
            return {"error": "Online payment links are not available. Offer cash on delivery."}
        if len(str(customer_name).strip()) < 2 or len(str(address).strip()) < 10:
            return {"error": "Ask the customer for their full name and complete delivery address."}
        order = payments.start_checkout(self.session_id, str(customer_name).strip(), self.customer_phone,
                                        str(address).strip(), payment_method,
                                        notify_opt_in=True, announce=False)
        self.cart_changed = True
        result = {"order_number": order["order_number"], "total": order["total"],
                  "status": order["status"], "payment_method": payment_method}
        if order.get("payment"):
            result["payment_link"] = payments.payment_link(order["order_number"])
            result["pay_within_minutes"] = payments.hold_minutes()
        return result

    def tool_search_faq(self, question):
        docs = retrieve_documents(question, limit=4)
        return {"answers": [d["text"] for d in docs if d["kind"] == "faq"]
                or ["No matching policy found. Shop staff can confirm."]}


def _history_contents(history):
    from google.genai import types
    contents = []
    for turn in history:
        role = "user" if turn["role"] == "user" else "model"
        contents.append(types.Content(role=role, parts=[types.Part(text=turn["content"])]))
    return contents


def run_agent(message: str, session_id: str, history=None, language: str = "english",
              channel: str = "web", customer_phone: str = ""):
    """Answer one customer message. Raises llm.LLMUnavailable if Gemini can't be used.

    Returns {"reply": str, "products": [product dicts], "cart_changed": bool}.
    """
    from google.genai import types

    system = SYSTEM_PROMPT.format(
        language_rule=LANGUAGE_RULES.get(language, LANGUAGE_RULES["english"]),
        channel_rule=CHANNEL_RULES.get(channel, CHANNEL_RULES["web"]),
    )
    contents = _history_contents(history or [])
    contents.append(types.Content(role="user", parts=[types.Part(text=message)]))
    tools = ToolRunner(session_id, channel, customer_phone)
    declarations = TOOL_DECLARATIONS + ([PLACE_ORDER_TOOL] if channel == "whatsapp" else [])

    for _ in range(MAX_TOOL_ROUNDS):
        response = llm.generate(contents, system, declarations)
        calls = response.function_calls or []
        if not calls:
            reply = (response.text or "").strip()
            if not reply:
                reply = "Sorry, I could not prepare a reply. Please try again or ask the shop staff."
            return {"reply": reply, "products": tools.products, "cart_changed": tools.cart_changed,
                    "tools": tools.tools_called, "unmatched_searches": tools.unmatched_searches}

        # Send the model's turn back unchanged: Gemini needs its own function
        # call parts (and their thought signatures) to continue the reasoning.
        contents.append(response.candidates[0].content)
        results = [
            types.Part.from_function_response(name=call.name, response=tools.run(call.name, call.args), id=call.id)
            for call in calls
        ]
        contents.append(types.Content(role="user", parts=results))

    return {
        "reply": "Sorry, that took too many steps. Could you ask again more simply?",
        "products": tools.products, "cart_changed": tools.cart_changed,
        "tools": tools.tools_called, "unmatched_searches": tools.unmatched_searches,
        "error": "too many tool rounds",
    }
