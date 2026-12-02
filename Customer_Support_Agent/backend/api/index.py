"""Vercel ASGI entrypoint forwarding to the Tollgate FastAPI app."""

from tollgate.main import app

__all__ = ["app"]
