import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import (admin, analytics, auth, dashboard, evidence, exceptions, integrations, investigations, locations, media,
                     transactions)
from app.core.config import get_settings
from app.core.db import get_engine
from app.core.logging import configure_logging
from app.core.ratelimit import limiter

settings = get_settings()
configure_logging(settings.log_level)
log = logging.getLogger("storevision")

app = FastAPI(title="StoreVision API", version="0.4.0", redoc_url=None,
              # Interactive docs load Swagger UI from a public CDN, so they are only served outside production.
              docs_url=None if settings.environment == "production" else "/api/docs",
              openapi_url=None if settings.environment == "production" else "/api/openapi.json",
              description="Self-hosted POS exception reporting and transaction-linked video for multi-site retail.")
app.add_middleware(CORSMiddleware, allow_origins=[], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    ip = request.client.host if request.client else "unknown"
    if request.url.path.startswith("/api/") and not limiter.hit(f"api:{ip}", settings.api_rate_limit_per_minute):
        return JSONResponse({"detail": "rate limit exceeded"}, status_code=429)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "internal server error"}, status_code=500)


@app.get("/api/health", tags=["system"])
def health():
    db_ok = True
    try:
        with get_engine().connect() as c:
            c.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "database": db_ok, "demo_mode": settings.demo_mode,
            "version": app.version}


for r in (auth.router, transactions.router, exceptions.router, integrations.router, locations.router,
          dashboard.router, admin.router, media.router, investigations.router, evidence.router,
          analytics.router):
    app.include_router(r)
