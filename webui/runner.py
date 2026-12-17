"""ViralCutter CLI Runner.

Provides CLI entrypoint for launching ViralCutter FastAPI + React SPA or legacy Gradio UI.
Handles Colab environment configuration, cloudflared auto-tunneling, and graceful process shutdown.
"""

import argparse
import atexit
import json
import os
import secrets
import signal
import sys
from pathlib import Path
from typing import List, Optional

# Ensure project root and webui dir are in sys.path when invoked directly as a script
project_root = Path(__file__).resolve().parent.parent
webui_dir = Path(__file__).resolve().parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))
if str(webui_dir) not in sys.path:
    sys.path.insert(0, str(webui_dir))

from viralcutter_mcp.security import is_loopback_host
from webui.tunnel import CloudflaredTunnel


def build_cli_parser() -> argparse.ArgumentParser:
    """Build and return command-line argument parser for ViralCutter runner."""
    parser = argparse.ArgumentParser(description="ViralCutter WebUI Runner")
    parser.add_argument(
        "--colab",
        action="store_true",
        help="Run in Google Colab / headless mode (host 0.0.0.0, port 7860, default cloudflare tunnel)",
    )
    parser.add_argument(
        "--tunnel",
        choices=["cloudflare", "gradio", "ngrok", "both", "none"],
        default=None,
        help="Tunnel type for Colab/remote access (default: cloudflare in colab, none otherwise)",
    )
    parser.add_argument(
        "--legacy-gradio",
        action="store_true",
        help="Launch legacy Gradio interface as fallback if specified",
    )
    parser.add_argument(
        "--ngrok-token",
        type=str,
        default=None,
        help="Ngrok authtoken for tunnel access",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Host address to bind to (default: 0.0.0.0 in colab, otherwise VIRALCUTTER_HOST / 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Port to bind to (default: 7860)",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable uvicorn auto-reload (development only)",
    )
    return parser


# Alias for compatibility
create_parser = build_cli_parser


def ensure_frontend_built():
    """Ensure static SPA frontend dist exists; attempt auto-build with npm if available."""
    import shutil
    import subprocess
    from webui.backend.config import FRONTEND_DIST_DIR

    dist_index = FRONTEND_DIST_DIR / "index.html"
    if not dist_index.exists():
        npm_bin = shutil.which("npm")
        frontend_dir = Path(__file__).resolve().parent / "frontend"
        if npm_bin and (frontend_dir / "package.json").exists():
            print("[INFO] Frontend dist not found. Building SPA assets via npm...")
            try:
                subprocess.run([npm_bin, "run", "build"], cwd=str(frontend_dir), check=True)
                print("[INFO] Frontend SPA assets built successfully.")
            except Exception as e:
                print(f"[WARN] Failed to auto-build frontend SPA: {e}")
        else:
            print("[WARN] Frontend dist not built and npm not found. Run 'npm run build' inside webui/frontend.")


def launch_modern_webui(args, host: str = "127.0.0.1", port: int = 7860, tunnel_type: str = "none"):
    """Launch the modern FastAPI + React SPA WebUI with optional Cloudflare auto-tunneling."""
    import uvicorn
    from webui.backend.config import ensure_directories

    if tunnel_type == "gradio":
        print("[WARN] Gradio tunneling (--tunnel gradio) only applies to legacy Gradio interface (--legacy-gradio).")
        tunnel_type = "none"
    elif tunnel_type == "both":
        print("[WARN] Gradio tunneling only applies to legacy Gradio interface (--legacy-gradio); using Cloudflare tunnel only.")
        tunnel_type = "cloudflare"

    ensure_directories()
    ensure_frontend_built()

    tunnel: Optional[CloudflaredTunnel] = None
    use_cloudflare = tunnel_type in ["cloudflare", "both"]
    use_ngrok = tunnel_type == "ngrok"
    ngrok_tunnel = None
    active_public_url: Optional[str] = None
    had_orig_mcp_token = "VIRALCUTTER_MCP_TOKEN" in os.environ
    orig_mcp_token = os.environ.get("VIRALCUTTER_MCP_TOKEN")
    had_orig_allowed_origins = "VIRALCUTTER_MCP_ALLOWED_ORIGINS" in os.environ
    orig_allowed_origins = os.environ.get("VIRALCUTTER_MCP_ALLOWED_ORIGINS")
    had_orig_tunnel_active = "VIRALCUTTER_TUNNEL_ACTIVE" in os.environ
    orig_tunnel_active = os.environ.get("VIRALCUTTER_TUNNEL_ACTIVE")
    had_orig_bind_host = "VIRALCUTTER_BIND_HOST" in os.environ
    orig_bind_host = os.environ.get("VIRALCUTTER_BIND_HOST")

    def _print_mcp_banner(tunnel_url: str, generated_token: Optional[str]) -> None:
        mcp_url = f"{tunnel_url.rstrip('/')}/mcp"
        token_display = generated_token if generated_token else "<YOUR_VIRALCUTTER_MCP_TOKEN>"
        snippet = json.dumps(
            {
                "mcpServers": {
                    "viralcutter-remote": {
                        "url": mcp_url,
                        "headers": {
                            "Authorization": f"Bearer {token_display}",
                        },
                    }
                }
            },
            indent=2,
        )
        print("🔌 MCP STREAMABLE HTTP ENDPOINT ACTIVE:")
        print(f"🔗 MCP URL: {mcp_url}")
        if generated_token:
            print(f"🔑 Auto-generated VIRALCUTTER_MCP_TOKEN: {generated_token}")
            print("🔒 Note: Same Bearer token also protects /api/v1/* while tunnel/public mode is active.")
            print("⚠️  Security: Clear notebook cell outputs before saving or sharing .ipynb files.")
        else:
            print("🔑 Auth: Using existing VIRALCUTTER_MCP_TOKEN from environment (protects /mcp and /api/v1/*)")
        print("📋 Antigravity mcp_config.json snippet:")
        print(snippet)
        print("=" * 76 + "\n")

    if use_cloudflare:
        print("Starting high-speed Cloudflare Tunnel for FastAPI + React SPA...")
        tunnel = CloudflaredTunnel(port=port, host="127.0.0.1")
        public_url = tunnel.start(timeout=25.0)
        if public_url:
            active_public_url = public_url
            print("\n" + "=" * 76)
            print("🚀 HIGH-SPEED CLOUDFLARE TUNNEL ACTIVE (FastAPI + React SPA):")
            print(f"🔗 Public URL: {public_url}")
            print("=" * 76)
        else:
            print("[WARN] Cloudflare tunnel could not be established; accessing locally/on network.")

    elif use_ngrok:
        print("Starting low-latency Ngrok Tunnel (Region AP)...")
        from webui.tunnel import start_ngrok_tunnel
        token = getattr(args, "ngrok_token", None) or os.environ.get("NGROK_AUTHTOKEN")
        ngrok_tunnel, ngrok_url = start_ngrok_tunnel(port=port, token=token)
        if ngrok_url:
            active_public_url = ngrok_url
            print("\n" + "=" * 76)
            print("🚀 HIGH-SPEED NGROK TUNNEL ACTIVE (FastAPI + React SPA):")
            print(f"🔗 Public URL: {ngrok_url}")
            print("=" * 76)
        else:
            print("[WARN] Ngrok tunnel could not be established; accessing locally/on network.")

    os.environ["VIRALCUTTER_BIND_HOST"] = host
    if active_public_url:
        os.environ["VIRALCUTTER_TUNNEL_ACTIVE"] = "1"
        existing_origins = [
            item.strip()
            for item in os.environ.get("VIRALCUTTER_MCP_ALLOWED_ORIGINS", "").split(",")
            if item.strip()
        ]
        if active_public_url not in existing_origins:
            existing_origins.append(active_public_url)
            os.environ["VIRALCUTTER_MCP_ALLOWED_ORIGINS"] = ",".join(existing_origins)

    needs_token = bool(active_public_url) or (not is_loopback_host(host))
    if needs_token:
        existing_token = (os.environ.get("VIRALCUTTER_MCP_TOKEN") or "").strip()
        generated_token: Optional[str] = None
        if not existing_token:
            generated_token = secrets.token_urlsafe(24)
            os.environ["VIRALCUTTER_MCP_TOKEN"] = generated_token
        if active_public_url:
            _print_mcp_banner(active_public_url, generated_token)
        elif generated_token:
            print(
                f"🔑 Non-loopback host '{host}' active: auto-generated VIRALCUTTER_MCP_TOKEN "
                f"protecting /mcp and /api/v1/*: {generated_token}"
            )

    def cleanup():
        nonlocal tunnel, ngrok_tunnel
        if tunnel:
            tunnel.stop()
            tunnel = None
        if ngrok_tunnel:
            from webui.tunnel import stop_ngrok_tunnel
            stop_ngrok_tunnel()
            ngrok_tunnel = None
        if had_orig_mcp_token and orig_mcp_token is not None:
            os.environ["VIRALCUTTER_MCP_TOKEN"] = orig_mcp_token
        else:
            os.environ.pop("VIRALCUTTER_MCP_TOKEN", None)
        if had_orig_allowed_origins and orig_allowed_origins is not None:
            os.environ["VIRALCUTTER_MCP_ALLOWED_ORIGINS"] = orig_allowed_origins
        else:
            os.environ.pop("VIRALCUTTER_MCP_ALLOWED_ORIGINS", None)
        if had_orig_tunnel_active and orig_tunnel_active is not None:
            os.environ["VIRALCUTTER_TUNNEL_ACTIVE"] = orig_tunnel_active
        else:
            os.environ.pop("VIRALCUTTER_TUNNEL_ACTIVE", None)
        if had_orig_bind_host and orig_bind_host is not None:
            os.environ["VIRALCUTTER_BIND_HOST"] = orig_bind_host
        else:
            os.environ.pop("VIRALCUTTER_BIND_HOST", None)
    atexit.register(cleanup)

    def _sig_handler(signum, frame):
        cleanup()
        sys.exit(0)

    prev_sigint = None
    prev_sigterm = None
    try:
        prev_sigint = signal.signal(signal.SIGINT, _sig_handler)
        prev_sigterm = signal.signal(signal.SIGTERM, _sig_handler)
    except (ValueError, AttributeError):
        pass

    print(f"Starting ViralCutter FastAPI + React SPA on http://{host}:{port}...")
    try:
        uvicorn.run(
            "webui.backend.main:app",
            host=host,
            port=port,
            reload=getattr(args, "reload", False),
        )
    finally:
        cleanup()
        try:
            atexit.unregister(cleanup)
        except Exception:
            pass
        try:
            if prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)
            if prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)
        except (ValueError, AttributeError):
            pass


def main(argv: Optional[List[str]] = None) -> int:
    """Main CLI runner entrypoint."""
    parser = build_cli_parser()
    args = parser.parse_args(argv)

    if args.colab:
        host = args.host or "0.0.0.0"
        port = args.port or 7860
        tunnel_type = args.tunnel if args.tunnel is not None else "cloudflare"
        # Auto-detect Colab drive mount if VIRALCUTTER_OUTPUT_DIR not set
        colab_drive_virals = Path("/content/drive/MyDrive/ViralCutter/VIRALS")
        if colab_drive_virals.exists() and "VIRALCUTTER_OUTPUT_DIR" not in os.environ:
            os.environ["VIRALCUTTER_OUTPUT_DIR"] = str(colab_drive_virals)
    else:
        host = args.host or os.environ.get("VIRALCUTTER_HOST", "127.0.0.1")
        port = args.port or int(os.environ.get("VIRALCUTTER_PORT", 7860))
        tunnel_type = args.tunnel if args.tunnel is not None else "none"

    if not args.legacy_gradio:
        if tunnel_type == "gradio":
            print("[WARN] Gradio tunneling (--tunnel gradio) only applies to legacy Gradio interface (--legacy-gradio).")
            tunnel_type = "none"
        elif tunnel_type == "both":
            print("[WARN] Gradio tunneling only applies to legacy Gradio interface (--legacy-gradio); using Cloudflare tunnel only.")
            tunnel_type = "cloudflare"

    if args.legacy_gradio:
        if str(webui_dir) not in sys.path:
            sys.path.insert(0, str(webui_dir))
        from webui.app import launch_legacy_gradio
        launch_legacy_gradio(args, host=host, port=port, tunnel_type=tunnel_type)
    else:
        launch_modern_webui(args, host=host, port=port, tunnel_type=tunnel_type)

    return 0


if __name__ == "__main__":
    sys.exit(main())
