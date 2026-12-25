"""Request bodies accepted by the API (validated by FastAPI/Pydantic)."""
from typing import Literal, Optional

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    session_id: str = Field(default="guest", min_length=1, max_length=100)


class CartAddRequest(BaseModel):
    session_id: str
    product_id: int
    quantity: int = 1
    size: str = Field(default="", max_length=20)


class WishlistRequest(BaseModel):
    session_id: str = Field(min_length=3, max_length=100)
    product_id: int


class BackInStockRequest(BaseModel):
    product_id: int
    phone: str = Field(min_length=8, max_length=20)


class ReviewRequest(BaseModel):
    note: str = Field(min_length=1, max_length=1000)
    event_id: Optional[int] = None      # the flagged answer; None flags the whole conversation


class ReviewStatusRequest(BaseModel):
    status: Literal["open", "resolved"]


class CheckoutRequest(BaseModel):
    session_id: str
    customer_name: str = Field(min_length=2, max_length=100)
    phone: str = Field(min_length=7, max_length=20)
    address: str = Field(min_length=5, max_length=500)
    payment_method: Literal["online", "cod"] = "cod"
    whatsapp_updates: bool = False   # customer ticked "send me order updates on WhatsApp"


class VerifyPaymentRequest(BaseModel):
    """What Razorpay Checkout returns to the browser after a successful payment."""
    order_number: str = Field(min_length=3, max_length=40)
    razorpay_order_id: str = Field(min_length=3, max_length=100)
    razorpay_payment_id: str = Field(min_length=3, max_length=100)
    razorpay_signature: str = Field(min_length=10, max_length=200)


class ProductRequest(BaseModel):
    name: str
    category: str
    color: str = ""
    size: str = ""
    price: float
    stock: int
    description: str = ""
    image_url: str = ""


class OrderStatusRequest(BaseModel):
    status: str


class OfferRequest(BaseModel):
    title: str = Field(min_length=2, max_length=120)
    description: str = ""
    discount_type: str = "percentage"
    discount_value: float = Field(gt=0)
    coupon_code: str = ""
    applicable_categories: str = ""
    starts_at: str = ""
    ends_at: str = ""
    terms: str = ""
    active: bool = True


class CallConsentRequest(BaseModel):
    phone: str = Field(min_length=8, max_length=20)
    consent: bool
    consent_scope: str = "promotional offers"
    consent_source: str = "admin-recorded"
