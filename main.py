# main.py
from __future__ import annotations
import uvicorn
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse

from database import init_db
from app import refresh_vendor_cache
from line_webhook import router as line_router

def create_app() -> FastAPI:
    app = FastAPI(title="YamaLawyer Auto Intake (AI-powered)")

    @app.on_event("startup")
    async def on_startup():
        init_db()
        refresh_vendor_cache()

    @app.get("/health", response_class=PlainTextResponse)
    async def health():
        return "ok"

    app.include_router(line_router, tags=["line"])
    return app

app = create_app()

if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
