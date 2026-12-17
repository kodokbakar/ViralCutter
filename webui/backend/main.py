import hmac
import ipaddress
import os
import urllib.parse
from contextlib import asynccontextmanager
from typing import Tuple
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from viralcutter_mcp.security import is_loopback_host, is_proxied_request
from webui.backend.api.v1 import (
    broll,
    gdrive,
    jobs,
    library,
    preview,
    subtitles,
    system,
    upload,
)
from webui.backend.config import FRONTEND_DIST_DIR, ensure_directories


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_directories()
    yield


app = FastAPI(
    title="ViralCutter API",
    version="1.0.0",
    description="FastAPI Backend for ViralCutter Video Generation Engine",
    lifespan=lifespan,
)


class _NonMCPCORSMiddleware:
    """Apply CORSMiddleware to WebUI/API routes while excluding /mcp."""

    def __init__(self, app):
        self.app = app
        self.cors_app = CORSMiddleware(
            app=app,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            path = scope.get("path", "")
            if path == "/mcp" or path.startswith("/mcp/"):
                await self.app(scope, receive, send)
                return
        await self.cors_app(scope, receive, send)


def _api_auth_policy(request: Request) -> Tuple[bool, str]:
    token = (
        os.environ.get("VIRALCUTTER_API_TOKEN", "").strip()
        or os.environ.get("VIRALCUTTER_MCP_TOKEN", "").strip()
    )
    tunnel_active = os.environ.get("VIRALCUTTER_TUNNEL_ACTIVE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    bind_host = os.environ.get("VIRALCUTTER_BIND_HOST", "").strip()
    non_loopback_bind = bool(bind_host) and not is_loopback_host(bind_host)

    headers = dict(request.headers.items())
    proxied = is_proxied_request(headers)

    client_host = request.client.host if request.client else ""
    remote_client = False
    if not client_host:
        remote_client = True
    else:
        try:
            remote_client = not ipaddress.ip_address(client_host.split("%", 1)[0]).is_loopback
        except ValueError:
            remote_client = False

    must_auth = bool(token) or tunnel_active or non_loopback_bind or proxied or remote_client
    return must_auth, token


@app.middleware("http")
async def api_v1_auth_middleware(request: Request, call_next):
    if request.url.path.startswith("/api/v1/") and request.method != "OPTIONS":
        must_auth, token = _api_auth_policy(request)
        if must_auth:
            if not token:
                return JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": "Unauthorized: API token required"},
                )
            auth_hdr = request.headers.get("authorization", "").strip()
            provided = ""
            if auth_hdr:
                parts = auth_hdr.split(None, 1)
                if len(parts) == 2 and parts[0].lower() == "bearer":
                    provided = parts[1].strip()
            if not provided:
                provided = request.headers.get("x-viralcutter-token", "").strip()
            if not provided:
                provided = request.query_params.get("token", "").strip()

            if not provided or not hmac.compare_digest(provided, token):
                return JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    content={"detail": "Unauthorized: invalid or missing Bearer token"},
                )

    return await call_next(request)


# CORS configuration (excludes /mcp)
app.add_middleware(_NonMCPCORSMiddleware)

# API Routers
app.include_router(jobs.router, prefix="/api/v1/jobs", tags=["jobs"])
app.include_router(upload.router, prefix="/api/v1/upload", tags=["upload"])
app.include_router(preview.router, prefix="/api/v1/preview", tags=["preview"])
app.include_router(library.router, prefix="/api/v1/library", tags=["library"])
app.include_router(subtitles.router, prefix="/api/v1/subtitles", tags=["subtitles"])
app.include_router(gdrive.router, prefix="/api/v1/gdrive", tags=["gdrive"])
app.include_router(system.router, prefix="/api/v1/system", tags=["system"])
app.include_router(broll.router, prefix="/api/v1/broll", tags=["broll"])


@app.get("/api/v1/health", tags=["system"])
async def health_check():
    """Health check endpoint."""
    return {"status": "ok"}


# MCP Streamable HTTP endpoint (mounted before SPA catch-all)
from viralcutter_mcp.transports.http import create_mcp_router

app.include_router(create_mcp_router(), tags=["mcp"])


# Serve static frontend SPA if built
if FRONTEND_DIST_DIR.exists() and (FRONTEND_DIST_DIR / "index.html").exists():
    if (FRONTEND_DIST_DIR / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST_DIR / "assets")), name="assets")

    @app.get("/")
    async def root_handler(request: Request):
        accept = request.headers.get("accept", "")
        # If client explicitly wants HTML (e.g. web browser navigation)
        if "text/html" in accept:
            if "application/json" in accept and accept.find("application/json") < accept.find("text/html"):
                return JSONResponse({
                    "name": "ViralCutter API",
                    "version": "1.0.0",
                    "status": "running",
                    "note": "Frontend dist ready. Use browser to visit UI or API endpoints at /api/v1/*",
                })
            return FileResponse(FRONTEND_DIST_DIR / "index.html")
        return JSONResponse({
            "name": "ViralCutter API",
            "version": "1.0.0",
            "status": "running",
            "note": "Frontend dist ready. Use browser to visit UI or API endpoints at /api/v1/*",
        })

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        decoded = urllib.parse.unquote(full_path).lstrip("/")
        base_dir = FRONTEND_DIST_DIR.resolve()
        target = (FRONTEND_DIST_DIR / decoded).resolve()
        try:
            if not target.is_relative_to(base_dir):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
        except (ValueError, AttributeError):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

        if target.is_file():
            return FileResponse(target)
        return FileResponse(FRONTEND_DIST_DIR / "index.html")
else:
    @app.get("/")
    async def root_fallback():
        return JSONResponse({
            "name": "ViralCutter API",
            "version": "1.0.0",
            "status": "running",
            "note": "Frontend dist not built yet. Use API endpoints at /api/v1/*",
        })


if __name__ == "__main__":
    import uvicorn
    from webui.backend.config import HOST, PORT
    uvicorn.run("webui.backend.main:app", host=HOST, port=PORT, reload=True)
