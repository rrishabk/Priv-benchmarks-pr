"""Local HTTP server for the editorial monochrome benchmark dashboard."""

import argparse
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import webbrowser

from dashboard.build_data import build_dashboard_payload


DASHBOARD_DIR = Path(__file__).resolve().parent
REPO_ROOT = DASHBOARD_DIR.parent


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, runs_dir: Path, **kwargs) -> None:
        self.runs_dir = runs_dir
        super().__init__(*args, directory=str(DASHBOARD_DIR), **kwargs)

    def do_GET(self) -> None:
        clean_path = self.path.split("?", 1)[0]
        if clean_path == "/api/data.json":
            payload = build_dashboard_payload(REPO_ROOT, runs_dir=self.runs_dir)
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
            return
        if clean_path == "/data.js":
            payload = build_dashboard_payload(REPO_ROOT, runs_dir=self.runs_dir)
            body = f"window.__BENCHMARK_DATA__ = {json.dumps(payload)};\n".encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, format: str, *args) -> None:
        # Keep console output crisp and uncluttered
        pass


def serve_dashboard(port: int = 8787, runs_dir: Path | None = None, open_browser: bool = False) -> None:
    resolved_runs = runs_dir or (REPO_ROOT / "runs")
    handler = partial(DashboardHandler, runs_dir=resolved_runs)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Serving AI Review Benchmarks dashboard at {url} (reading runs from {resolved_runs})")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard server stopped.")
    finally:
        server.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve the AI Review Benchmarks dashboard locally.")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--runs-dir", type=Path, default=REPO_ROOT / "runs")
    parser.add_argument("--open", action="store_true", help="Open the dashboard URL in your browser")
    args = parser.parse_args()
    serve_dashboard(port=args.port, runs_dir=args.runs_dir, open_browser=args.open)


if __name__ == "__main__":
    main()
