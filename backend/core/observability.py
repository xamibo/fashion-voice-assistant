"""Production plumbing: logging, request ids, security headers, rate limits, error reporting.

- Logs: one JSON object per line when LOG_FORMAT=json (the default in production),
  readable text otherwise. Every line written while handling a request carries its id.
- Request ids: taken from X-Request-ID when a proxy sends a sane one, else generated,
  and returned in the X-Request-ID response header (quote it when reporting a problem).
- Security headers on every response, including a Content-Security-Policy that allows
  only this site plus Razorpay Checkout.
- Rate limits per client IP (in memory, per server process). With several servers,
  put a shared limiter (Redis, the host's edge) in front as well.
- Sentry, only when SENTRY_DSN is set and sentry-sdk is installed. Request bodies,
  cookies and headers are not sent.
"""
import contextvars
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

request_id_var = contextvars.ContextVar("request_id", default="-")
log = logging.getLogger("backend.http")

# Values that must never reach a log line, even inside an exception message.
_SECRET_PATTERNS = [
    re.compile(r"(?i)\b(key|secret|token|password|authorization|signature)(\"?\s*[:=]\s*\"?)[^\s\"',;&]+"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),                                  # Google API keys
    re.compile(r"\b(rzp_(?:test|live)_)[0-9A-Za-z]+"),                         # Razorpay key ids
    re.compile(r"(postgres(?:ql)?(?:\+psycopg)?://[^:/\s]+:)[^@\s]+@"),       # database passwords
]


def redact(text: str) -> str:
    text = _SECRET_PATTERNS[0].sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    text = _SECRET_PATTERNS[1].sub("[redacted-google-key]", text)
    text = _SECRET_PATTERNS[2].sub(lambda m: f"{m.group(1)}[redacted]", text)
    return _SECRET_PATTERNS[3].sub(lambda m: f"{m.group(1)}[redacted]@", text)


class _RequestIdFilter(logging.Filter):
    def filter(self, record):
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S") + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "request_id": getattr(record, "request_id", "-"),
            "message": redact(record.getMessage()),
        }
        for key in ("method", "path", "status", "duration_ms", "client"):
            if hasattr(record, key):
                entry[key] = getattr(record, key)
        if record.exc_info:
            entry["error"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def setup_logging():
    production = os.getenv("APP_ENV", "development").lower() == "production"
    fmt = os.getenv("LOG_FORMAT", "json" if production else "text").lower()
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RequestIdFilter())
    handler.setFormatter(JsonFormatter() if fmt == "json" else
                         TextFormatter("%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"))
    root = logging.getLogger()
    for old in [h for h in root.handlers if getattr(h, "_fashion_shop", False)]:
        root.removeHandler(old)
    handler._fashion_shop = True
    root.addHandler(handler)
    root.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    # Our own access log (with request ids) replaces uvicorn's.
    logging.getLogger("uvicorn.access").disabled = True
    for noisy in ("httpx", "httpcore", "urllib3", "twilio.http_client", "chromadb", "alembic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def setup_sentry():
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
    except ImportError:
        logging.getLogger(__name__).warning("SENTRY_DSN is set but sentry-sdk is not installed; skipping.")
        return False

    def scrub(event, _hint):
        request = event.get("request") or {}
        for key in ("data", "cookies", "headers", "query_string"):
            request.pop(key, None)
        return event

    sentry_sdk.init(dsn=dsn, environment=os.getenv("APP_ENV", "development"), send_default_pii=False,
                    traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0") or 0),
                    before_send=scrub)
    return True


# --------------------------------- headers ----------------------------------

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' https://checkout.razorpay.com",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob: https:",          # product photos may be hosted elsewhere
    "media-src 'self' blob:",
    "connect-src 'self' https://*.razorpay.com",
    "frame-src https://api.razorpay.com https://checkout.razorpay.com",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])


def security_headers(path: str, secure: bool) -> dict:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "strict-origin-when-cross-origin",
        "Permissions-Policy": "microphone=(self), camera=(), geolocation=(), payment=(self \"https://checkout.razorpay.com\")",
        "Content-Security-Policy": CSP,
        "Cross-Origin-Opener-Policy": "same-origin-allow-popups",   # Razorpay opens bank pages
    }
    if secure:
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if path.startswith("/api/") or path in {"/admin", "/admin.html"}:
        headers["Cache-Control"] = "no-store"
    return headers


# ------------------------------- rate limits --------------------------------
# (path prefix, method or None, requests, seconds). The first match applies.
RATE_LIMITS = [
    ("/api/auth/staff/login", "POST", 10, 60),
    ("/api/auth/staff/setup", "POST", 5, 60),
    ("/api/auth/customer/request-code", "POST", 5, 60),
    ("/api/auth/customer/verify", "POST", 10, 60),
    ("/api/checkout", "POST", 10, 60),
    ("/api/back-in-stock", "POST", 10, 60),
    ("/api/chat", "POST", 30, 60),
    ("/api/voice", "POST", 15, 60),
    ("/twilio/", None, 240, 60),           # signed by Twilio; generous
    ("/whatsapp/", None, 240, 60),
    ("/api/payments/webhook", None, 240, 60),
    ("/api/", None, 240, 60),
]


class RateLimiter:
    def __init__(self):
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()
        self._last_sweep = time.monotonic()

    def rule_for(self, path, method):
        for prefix, rule_method, limit, window in RATE_LIMITS:
            if path.startswith(prefix) and (rule_method is None or rule_method == method):
                return prefix, limit, window
        return None

    def check(self, client, path, method):
        """Returns seconds to wait (0 when allowed)."""
        if os.getenv("RATE_LIMIT_ENABLED", "true").lower() in {"0", "false", "no"}:
            return 0
        rule = self.rule_for(path, method)
        if not rule:
            return 0
        prefix, limit, window = rule
        now = time.monotonic()
        with self._lock:
            if now - self._last_sweep > 300:          # forget idle clients
                for key in [k for k, q in self._hits.items() if not q or now - q[-1] > 3600]:
                    del self._hits[key]
                self._last_sweep = now
            hits = self._hits[(client, prefix)]
            while hits and now - hits[0] >= window:
                hits.popleft()
            if len(hits) >= limit:
                return max(1, int(window - (now - hits[0])) + 1)
            hits.append(now)
            return 0

    def reset(self):
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()
_VALID_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


class RequestMiddleware(BaseHTTPMiddleware):
    """Request id, rate limit, security headers and one access-log line per request."""

    async def dispatch(self, request, call_next):
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _VALID_ID.match(incoming) else uuid.uuid4().hex[:16]
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        path = request.url.path
        client = request.client.host if request.client else "unknown"
        secure = request.url.scheme == "https"
        try:
            wait = limiter.check(client, path, request.method)
            if wait:
                response = JSONResponse({"detail": "Too many requests. Please wait a moment and try again."},
                                        status_code=429, headers={"Retry-After": str(wait)})
            else:
                try:
                    response = await call_next(request)
                except Exception:
                    log.exception("Unhandled error")
                    response = JSONResponse({"detail": "Something went wrong on our side. Please try again.",
                                             "request_id": request_id}, status_code=500)
            for key, value in security_headers(path, secure).items():
                response.headers.setdefault(key, value)
            response.headers["X-Request-ID"] = request_id
            if path not in {"/health", "/ready"}:
                log.info("%s %s %s", request.method, path, response.status_code, extra={
                    "method": request.method, "path": path, "status": response.status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1), "client": client})
            return response
        finally:
            request_id_var.reset(token)


def allowed_origins():
    """CORS: the site itself needs none. List other front-ends in ALLOWED_ORIGINS (comma-separated)."""
    return [o.strip().rstrip("/") for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]
