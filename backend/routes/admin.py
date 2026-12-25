"""Admin dashboard API. Every endpoint needs a signed-in staff member; some need the owner."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from backend.core.config import FRONTEND_DIR
from backend.core.database import (
    admin_orders, admin_summary, all_offers, all_products, delete_offer, recent_notifications,
    delete_product, list_call_consents, record_call_consent, save_offer,
    low_stock_threshold, update_order_status, upsert_product,
)
from backend.routes.auth import require_owner, require_staff
from backend.schemas import (
    CallConsentRequest, OfferRequest, OrderStatusRequest, ProductRequest, ReviewRequest,
    ReviewStatusRequest,
)
from backend.services import analytics, notifications, stock_alerts, vector_store

router = APIRouter(tags=["admin"])


@router.get("/admin")
def admin_page():
    return FileResponse(FRONTEND_DIR / "admin.html")


@router.get("/api/admin/summary")
def get_admin_summary(staff: dict = Depends(require_staff)):
    return admin_summary()


@router.get("/api/admin/products")
def get_admin_products(staff: dict = Depends(require_staff)):
    return {"products": all_products()}


@router.post("/api/admin/products")
def admin_create_product(payload: ProductRequest, staff: dict = Depends(require_staff)):
    try:
        product = upsert_product(payload.model_dump())
        vector_store.index_product(product["id"])
        stock_alerts.check_stock()
        return product
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/api/admin/products/{product_id}")
def admin_update_product(product_id: int, payload: ProductRequest,
                          staff: dict = Depends(require_staff)):
    try:
        product = upsert_product(payload.model_dump(), product_id)
        vector_store.index_product(product_id)
        stock_alerts.check_stock()       # restocked: back-in-stock messages; low stock: owner alert
        return product
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/admin/products/{product_id}")
def admin_delete_product(product_id: int, owner: dict = Depends(require_owner)):
    try:
        delete_product(product_id)
        vector_store.remove_product(product_id)
        return {"deleted": True}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/admin/orders")
def get_admin_orders(staff: dict = Depends(require_staff)):
    return {"orders": admin_orders()}


@router.patch("/api/admin/orders/{order_number}")
def admin_update_order(order_number: str, payload: OrderStatusRequest,
                       staff: dict = Depends(require_staff)):
    try:
        result = update_order_status(order_number, payload.status)
        notifications.notify_order_status(order_number)
        stock_alerts.check_stock()       # a cancellation puts stock back
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# -------------------------- OFFERS AND CALL CONSENT -------------------------

@router.get("/api/admin/offers")
def get_admin_offers(staff: dict = Depends(require_staff)):
    return {"offers": all_offers()}


@router.post("/api/admin/offers")
def admin_create_offer(payload: OfferRequest, staff: dict = Depends(require_staff)):
    try:
        offer = save_offer(payload.model_dump())
        vector_store.index_offer(offer["id"])
        return offer
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/api/admin/offers/{offer_id}")
def admin_edit_offer(offer_id: int, payload: OfferRequest,
                     staff: dict = Depends(require_staff)):
    try:
        offer = save_offer(payload.model_dump(), offer_id)
        vector_store.index_offer(offer_id)
        return offer
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/admin/offers/{offer_id}")
def admin_remove_offer(offer_id: int, owner: dict = Depends(require_owner)):
    try:
        delete_offer(offer_id)
        vector_store.remove_offer(offer_id)
        return {"deleted": True}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/admin/notifications")
def get_notifications(staff: dict = Depends(require_staff)):
    return {"notifications": recent_notifications()}


@router.get("/api/admin/search-index")
def get_search_index(staff: dict = Depends(require_staff)):
    return vector_store.status()


@router.post("/api/admin/search-index/rebuild")
def rebuild_search_index(staff: dict = Depends(require_staff)):
    """Sync the index with the FAQ file and database (e.g. after editing data/shop_faq.txt)."""
    try:
        return {"synced": vector_store.rebuild(), "status": vector_store.status()}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/api/admin/call-consents")
def get_call_consents(staff: dict = Depends(require_staff)):
    return {"consents": list_call_consents()}


@router.post("/api/admin/call-consents")
def set_call_consent(payload: CallConsentRequest,
                     owner: dict = Depends(require_owner)):
    try:
        return record_call_consent(payload.phone, payload.consent,
                                   payload.consent_scope, payload.consent_source)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/admin/campaign-preview")
def campaign_preview(payload: OfferRequest, owner: dict = Depends(require_owner)):
    """Preview only. Live outbound dialing is intentionally not implemented/enabled."""
    return {
        "mode": "preview_only",
        "live_dialing_enabled": False,
        "message": "Promotional outbound calls are disabled. Use this preview for testing only; live campaigns require an approved Indian telecom provider, required registrations/numbering, consent checks and provider authorization.",
        "script": f"Hello, this is the Fashion Shop assistant. We have an offer: {payload.title}. {payload.description} Would you like to hear more?"
    }


# ------------------------- ANALYTICS AND REVIEW -----------------------------

@router.get("/api/admin/analytics")
def get_analytics(days: int = 30, staff: dict = Depends(require_staff)):
    return analytics.summary(days)


@router.get("/api/admin/conversations")
def get_conversations(days: int = 30, channel: str = "", flagged: bool = False, q: str = "",
                      staff: dict = Depends(require_staff)):
    return {"conversations": analytics.conversations(days, channel, flagged, q.strip())}


@router.get("/api/admin/conversations/{session_id}")
def get_conversation(session_id: str, staff: dict = Depends(require_staff)):
    found = analytics.conversation(session_id)
    if not found["turns"]:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return found


@router.post("/api/admin/conversations/{session_id}/reviews")
def flag_conversation(session_id: str, payload: ReviewRequest,
                      staff: dict = Depends(require_staff)):
    try:
        return {"review_id": analytics.flag(session_id, payload.note, payload.event_id)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/admin/reviews")
def get_reviews(status: str = "", staff: dict = Depends(require_staff)):
    return {"reviews": analytics.reviews(status)}


@router.patch("/api/admin/reviews/{review_id}")
def update_review(review_id: int, payload: ReviewStatusRequest,
                  staff: dict = Depends(require_staff)):
    try:
        analytics.set_review_status(review_id, payload.status)
        return {"updated": True}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/admin/stock-alerts")
def get_stock_alerts(staff: dict = Depends(require_staff)):
    return {"alerts": stock_alerts.low_stock_alerts(), "threshold": low_stock_threshold(),
            "owner_alerts_enabled": bool(stock_alerts.owner_phone())}
