"""FastAPI entry point.

- REST tools under /api/v1 (OpenAPI at /openapi.json, docs at /docs)
- MCP streamable-HTTP server at /mcp
"""
from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from . import __version__
from .api import router, service, registry
from .config import load_settings
from .mcp_tools import mcp

settings = load_settings()
mcp_app = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # a mounted sub-app's lifespan never runs on its own; drive the MCP
    # session manager explicitly so /mcp accepts requests
    async with mcp.session_manager.run():
        yield


app = FastAPI(
    title="SQL Optimizer Service",
    version=__version__,
    description="SQL performance-optimization tool backend for AI agent platforms. "
                "REST + MCP dual protocol; credentials never leave the server.",
    lifespan=lifespan,
)

app.include_router(router)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "version": __version__,
        "datasources": len(registry.list()),
        "allow_explain_analyze": settings.allow_explain_analyze,
    }


# MCP mounted last so /api/v1, /docs, /openapi.json keep priority.
app.mount("/", mcp_app)  # MCP endpoint: /mcp
