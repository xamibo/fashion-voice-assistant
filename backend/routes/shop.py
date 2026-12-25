"""Public shop API: products, offers, recommendations, cart, checkout, order tracking."""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from backend.core.database import (
    active_offers, add_to_cart, all_products, cart_contents, get_order_for_customer,
    get_product, remove_from_cart,
)
from backend.routes.auth import optional_customer
from backend.schemas import BackInStockRequest, CartAddRequest, CheckoutRequest, WishlistRequest
from backend.services import analytics, stock_alerts
from backend.services.catalog import filter_products, retrieve_catalogue_products
from backend.services.payments import start_checkout

log = logging.getLogger(__name__)

router = APIRouter(tags=["shop"])


@router.get("/api/products")
def api_products(q: str = "", category: str = "", color: str = "",
                 size: str = "", min_price: Optional[float] = None,
                 max_price: Optional[float] = None, limit: int = 100, include_sold_out: bool = False):
    limit = max(1, min(limit, 100))
    products = retrieve_catalogue_products(q, 100) if q else all_products(available_only=True)
    matched = filter_products(products, category, color, size, min_price, max_price)
    if include_sold_out and not q:
        # Sold-out products are listed last so customers can ask to be told when they're back.
        sold_out = [p for p in all_products() if p["stock"] <= 0]
        matched += filter_products(sold_out, category, color, size, min_price, max_price)
    return {"products": matched[:limit]}


@router.get("/api/offers")
def api_offers():
    return {"offers": active_offers()}


@router.get("/api/recommendations/{product_id}")
def recommendations(product_id: int):
    product = get_product(product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found.")
    candidates = [p for p in all_products(available_only=True) if p["id"] != product_id]
    same_category = [p for p in candidates if p["category"].lower() == (product["category"] or "").lower()]
    same_color = [p for p in candidates if p["color"].lower() == (product["color"] or "").lower()]
    ordered = same_category + [p for p in same_color if p not in same_category]
    ordered += [p for p in candidates if p not in ordered]
    return {"recommendations": ordered[:4]}


@router.get("/api/cart/{session_id}")
def get_cart(session_id: str):
    return cart_contents(session_id)


@router.post("/api/cart/add")
def cart_add(payload: CartAddRequest):
    try:
        cart = add_to_cart(payload.session_id, payload.product_id, payload.quantity, payload.size)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        analytics.log_cart_add(payload.session_id)
    except Exception as exc:        # analytics must never break the cart
        log.warning("Analytics logging failed: %s", repr(exc))
    return cart


@router.delete("/api/cart/{session_id}/{product_id}")
def cart_remove(session_id: str, product_id: int, size: Optional[str] = None):
    return remove_from_cart(session_id, product_id, size)


@router.get("/api/wishlist/{session_id}")
def get_wishlist(session_id: str):
    return {"products": stock_alerts.wishlist(session_id)}


@router.post("/api/wishlist")
def wishlist_add(payload: WishlistRequest):
    try:
        return {"products": stock_alerts.save_to_wishlist(payload.session_id, payload.product_id)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/api/wishlist/{session_id}/{product_id}")
def wishlist_remove(session_id: str, product_id: int):
    return {"products": stock_alerts.remove_from_wishlist(session_id, product_id)}


@router.post("/api/back-in-stock")
def back_in_stock(payload: BackInStockRequest):
    """'Tell me when it's back': one message when the product is restocked."""
    try:
        return stock_alerts.request_back_in_stock(payload.product_id, payload.phone)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/checkout")
def checkout(payload: CheckoutRequest, customer: Optional[dict] = Depends(optional_customer)):
    # A signed-in customer's order is saved to their account (order history).
    try:
        return start_checkout(
            payload.session_id, payload.customer_name.strip(),
            payload.phone.strip(), payload.address.strip(), payload.payment_method,
            notify_opt_in=payload.whatsapp_updates,
            customer_id=customer["id"] if customer else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/order/{order_number}")
def order_status(order_number: str, phone: str = ""):
    # The checkout phone number is required, and a wrong phone gets the same
    # answer as a missing order, so guessing order numbers reveals nothing.
    # The response never includes the address or phone.
    order = get_order_for_customer(order_number, phone)
    if not order:
        raise HTTPException(status_code=404, detail="No order matches that order number and phone number.")
    return order
