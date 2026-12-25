"""Sign-in for staff (username + password) and customers (phone + one-time code),
customer accounts, and the dependencies that protect the admin API."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from backend.services import auth

router = APIRouter(tags=["auth"])
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _set_cookie(response: Response, name: str, token: str, max_age: int):
    response.set_cookie(name, token, max_age=max_age, httponly=True, samesite="lax",
                        secure=auth.cookie_secure(), path="/")


def _session(request: Request, kind: str, cookie: str):
    session = auth.session_for(kind, request.cookies.get(cookie, ""))
    if session and request.method not in SAFE_METHODS and not auth.csrf_ok(
            session, request.headers.get("X-CSRF-Token", "")):
        raise HTTPException(status_code=403, detail="Security check failed. Reload the page and try again.")
    return session


# ------------------------------ dependencies --------------------------------

def require_staff(request: Request) -> dict:
    session = _session(request, "staff", auth.STAFF_COOKIE)
    staff = auth.get_staff(session["subject_id"]) if session else None
    if not staff or not staff["active"]:
        raise HTTPException(status_code=401, detail="Please sign in.")
    return staff


def require_owner(staff: dict = Depends(require_staff)) -> dict:
    if staff["role"] != "owner":
        raise HTTPException(status_code=403, detail="Only the shop owner can do this.")
    return staff


def optional_customer(request: Request) -> Optional[dict]:
    session = _session(request, "customer", auth.CUSTOMER_COOKIE)
    return auth.get_customer(session["subject_id"]) if session else None


def require_customer(customer: Optional[dict] = Depends(optional_customer)) -> dict:
    if not customer:
        raise HTTPException(status_code=401, detail="Please sign in.")
    return customer


def _auth_error(exc: auth.AuthError):
    return HTTPException(status_code=400, detail=str(exc))


# ---------------------------------- staff -----------------------------------

class StaffLogin(BaseModel):
    username: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=1, max_length=200)


class OwnerSetup(StaffLogin):
    setup_token: str = Field(min_length=1, max_length=200)


class StaffCreate(StaffLogin):
    role: str = "staff"


class StaffUpdate(BaseModel):
    role: Optional[str] = None
    active: Optional[bool] = None
    password: Optional[str] = Field(default=None, max_length=200)


@router.get("/api/auth/staff/status")
def staff_status(request: Request):
    """Signed-in staff member (with CSRF token), or whether first-time set-up is needed."""
    session = auth.session_for("staff", request.cookies.get(auth.STAFF_COOKIE, ""))
    staff = auth.get_staff(session["subject_id"]) if session else None
    if staff and staff["active"]:
        return {"signed_in": True, "staff": staff, "csrf_token": session["csrf_token"]}
    return {"signed_in": False, "setup_needed": auth.staff_count() == 0}


@router.post("/api/auth/staff/setup")
def staff_setup(payload: OwnerSetup, response: Response):
    try:
        staff = auth.create_first_owner(payload.setup_token, payload.username, payload.password)
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc
    return _staff_signed_in(staff, response)


@router.post("/api/auth/staff/login")
def staff_login(payload: StaffLogin, response: Response):
    try:
        staff = auth.staff_sign_in(payload.username, payload.password)
    except auth.AuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return _staff_signed_in(staff, response)


def _staff_signed_in(staff, response):
    auth.mark_signed_in(staff["id"])
    staff = auth.get_staff(staff["id"])
    token, csrf = auth.create_session("staff", staff["id"])
    _set_cookie(response, auth.STAFF_COOKIE, token, auth.STAFF_SESSION_HOURS * 3600)
    return {"signed_in": True, "staff": staff, "csrf_token": csrf}


@router.post("/api/auth/staff/logout")
def staff_logout(request: Request, response: Response, staff: dict = Depends(require_staff)):
    auth.end_session(request.cookies.get(auth.STAFF_COOKIE, ""))
    response.delete_cookie(auth.STAFF_COOKIE, path="/")
    return {"signed_in": False}


@router.get("/api/admin/staff")
def get_staff_accounts(owner: dict = Depends(require_owner)):
    return {"staff": auth.list_staff()}


@router.post("/api/admin/staff")
def add_staff_account(payload: StaffCreate, owner: dict = Depends(require_owner)):
    try:
        return auth.create_staff(payload.username, payload.password, payload.role)
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc


@router.patch("/api/admin/staff/{staff_id}")
def change_staff_account(staff_id: int, payload: StaffUpdate, owner: dict = Depends(require_owner)):
    try:
        return auth.update_staff(staff_id, owner["id"], role=payload.role,
                                 active=None if payload.active is None else int(payload.active),
                                 password=payload.password)
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc


# --------------------------------- customers --------------------------------

class CodeRequest(BaseModel):
    phone: str = Field(min_length=8, max_length=20)


class CodeCheck(CodeRequest):
    code: str = Field(min_length=4, max_length=10)


class NameUpdate(BaseModel):
    name: str = Field(max_length=80)


class AddressCreate(BaseModel):
    label: str = Field(default="", max_length=40)
    address: str = Field(min_length=10, max_length=500)


@router.get("/api/auth/customer/status")
def customer_status(request: Request):
    session = auth.session_for("customer", request.cookies.get(auth.CUSTOMER_COOKIE, ""))
    customer = auth.get_customer(session["subject_id"]) if session else None
    if customer:
        return {"signed_in": True, "customer": customer, "csrf_token": session["csrf_token"]}
    return {"signed_in": False, "available": auth.sign_in_available()}


@router.post("/api/auth/customer/request-code")
def customer_request_code(payload: CodeRequest):
    try:
        return auth.request_code(payload.phone)
    except auth.AuthError as exc:
        raise HTTPException(status_code=429 if "Too many" in str(exc) else 400, detail=str(exc)) from exc


@router.post("/api/auth/customer/verify")
def customer_verify(payload: CodeCheck, response: Response):
    try:
        customer = auth.verify_code(payload.phone, payload.code)
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc
    token, csrf = auth.create_session("customer", customer["id"])
    _set_cookie(response, auth.CUSTOMER_COOKIE, token, auth.CUSTOMER_SESSION_DAYS * 86400)
    return {"signed_in": True, "customer": customer, "csrf_token": csrf}


@router.post("/api/auth/customer/logout")
def customer_logout(request: Request, response: Response, customer: dict = Depends(require_customer)):
    auth.end_session(request.cookies.get(auth.CUSTOMER_COOKIE, ""))
    response.delete_cookie(auth.CUSTOMER_COOKIE, path="/")
    return {"signed_in": False}


@router.get("/api/account")
def account(customer: dict = Depends(require_customer)):
    return {"customer": customer, "orders": auth.customer_orders(customer["id"]),
            "addresses": auth.addresses(customer["id"])}


@router.patch("/api/account")
def account_name(payload: NameUpdate, customer: dict = Depends(require_customer)):
    return {"customer": auth.update_customer_name(customer["id"], payload.name)}


@router.post("/api/account/addresses")
def account_add_address(payload: AddressCreate, customer: dict = Depends(require_customer)):
    try:
        return {"addresses": auth.add_address(customer["id"], payload.label, payload.address)}
    except auth.AuthError as exc:
        raise _auth_error(exc) from exc


@router.delete("/api/account/addresses/{address_id}")
def account_delete_address(address_id: int, customer: dict = Depends(require_customer)):
    return {"addresses": auth.delete_address(customer["id"], address_id)}
