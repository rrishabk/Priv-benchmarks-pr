"""Export a self-contained static bundle of the benchmark dashboard (works over file:// or static hosting)."""

import argparse
import json
from pathlib import Path
import shutil

from dashboard.build_data import build_dashboard_payload


DASHBOARD_DIR = Path(__file__).resolve().parent
REPO_ROOT = DASHBOARD_DIR.parent


def export_static_dashboard(out_dir: Path, runs_dir: Path | None = None) -> Path:
    """Write index.html, styles.css, app.js, data.json, and data.js into out_dir."""
    resolved_runs = runs_dir or (REPO_ROOT / "runs")
    payload = build_dashboard_payload(REPO_ROOT, runs_dir=resolved_runs)

    out_dir.mkdir(parents=True, exist_ok=True)
    for asset in ("index.html", "styles.css", "app.js"):
        shutil.copyfile(DASHBOARD_DIR / asset, out_dir / asset)

    (out_dir / "data.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    (out_dir / "data.js").write_text(
        f"window.__BENCHMARK_DATA__ = {json.dumps(payload)};\n",
        encoding="utf-8",
    )
    return out_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a static self-contained dashboard bundle.")
    parser.add_argument("out_pos", nargs="?", type=Path, help="Optional positional output directory")
    parser.add_argument("--out", type=Path, default=None, help="Output directory (default: dist/dashboard)")
    parser.add_argument("--runs-dir", type=Path, default=REPO_ROOT / "runs")
    args = parser.parse_args()
    out_dir = args.out or args.out_pos or (REPO_ROOT / "dist" / "dashboard")
    dest = export_static_dashboard(out_dir, runs_dir=args.runs_dir)
    print(f"Exported static dashboard to {dest}")
    print(f"Open {dest / 'index.html'} directly in any browser or deploy {dest} to static hosting.")


if __name__ == "__main__":
    main()
