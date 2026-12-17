from fastapi import FastAPI
from sqlalchemy import text

from app.api import analyses, auth, gmail, internal
from app.core.config import get_settings
from app.core.database import engine
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging

configure_logging()

app = FastAPI(
    title="Competitive Analysis PoC",
    version="1.0.0",
    description=(
        "FastAPI backend that triggers one reusable n8n workflow to research a company and two competitors, "
        "stores an evidence-backed AI report per customer, and emails it from the customer's own connected Gmail."
    ),
)
register_error_handlers(app)
app.include_router(auth.router)
app.include_router(gmail.router)
app.include_router(analyses.router)
app.include_router(internal.router)


@app.get("/health", tags=["meta"])
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    s = get_settings()
    return {"status": "ok", "database": "ok", "gmail_oauth_configured": s.gmail_configured}
