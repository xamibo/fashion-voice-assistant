"""FastAPI application: creates the app, registers the routes and serves the website.

Code layout (see docs/architecture.md):
    core/      config and database
    ai/        Gemini client, agent, retrieval, speech, fallback replies
    services/  shared business logic (catalogue search; later payments, notifications)
    routes/    HTTP endpoints
"""
import asyncio
import logging
import threading

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.ai import speech
from backend.core import db, observability
from backend.core.config import FRONTEND_DIR
from backend.core.database import all_products, database_url, initialize_database
from backend.routes import admin, auth, chat, payments, shop, system, twilio, whatsapp
from backend.services import maintenance, vector_store
from backend.services.payments import expire_unpaid_orders

EXPIRY_CHECK_SECONDS = 60
MAINTENANCE_SECONDS = 24 * 3600

observability.setup_logging()
observability.setup_sentry()
log = logging.getLogger("backend.main")

app = FastAPI(title="Fashion Shop Voice Assistant")
# The shop's own pages are same-origin and need no CORS. Other front-ends must be
# listed in ALLOWED_ORIGINS; cookies are never sent cross-site.
if observability.allowed_origins():
    app.add_middleware(
        CORSMiddleware,
        allow_origins=observability.allowed_origins(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-ID"],
    )
app.add_middleware(observability.RequestMiddleware)


async def release_expired_payments_forever():
    """Every minute, release online orders whose payment window has passed."""
    while True:
        try:
            counts = await asyncio.to_thread(expire_unpaid_orders)
            if counts["released"] or counts["confirmed"]:
                log.info("Payment expiry check: %s", counts)
        except Exception:  # keep the loop alive; the next run retries
            log.exception("Payment expiry check failed")
        await asyncio.sleep(EXPIRY_CHECK_SECONDS)


async def daily_maintenance_forever():
    """Once a day: chat retention, expired sessions and sign-in codes."""
    while True:
        await asyncio.to_thread(maintenance.run_daily)
        await asyncio.sleep(MAINTENANCE_SECONDS)


@app.on_event("startup")
async def startup():
    initialize_database()
    log.info("Database: %s (%d products)", database_url().split("://")[0], len(all_products()))
    speech.load_whisper()
    # Open/sync the search index in the background; keyword search answers meanwhile.
    # The first run downloads the embedding model (~220 MB) and embeds everything.
    threading.Thread(target=vector_store.start, daemon=True, name="search-index").start()
    app.state.expiry_task = asyncio.create_task(release_expired_payments_forever())
    app.state.maintenance_task = asyncio.create_task(daily_maintenance_forever())


@app.on_event("shutdown")
async def shutdown():
    for name in ("expiry_task", "maintenance_task"):
        task = getattr(app.state, name, None)
        if task:
            task.cancel()
    vector_store.shutdown()
    db.dispose_all()


for module in (system, auth, chat, shop, payments, admin, twilio, whatsapp):
    app.include_router(module.router)

# Mount the website last so API routes are matched first.
app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
