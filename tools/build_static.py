"""Build the hosted demo in docs/, for GitHub Pages.

The live app needs a Python server and, for uploads, an API key. The hosted
copy needs neither: every answer the server would give is written to a JSON
file ahead of time, including Claude's saved readings of the photocopied
samples. Nothing here calls the API.

    python3 tools/build_static.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from k1trace import server  # noqa: E402
from k1trace.evaluate import load_cases, mutation_test, run  # noqa: E402

OUT = ROOT / "docs"


def write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "samples").mkdir(parents=True)
    cases = load_cases()
    listing = [{"name": c.name, "title": c.title} for c in cases]
    write(OUT / "data" / "cases.json", listing)
    write(OUT / "data" / "samples.json", listing)
    write(OUT / "data" / "eval.json", {"eval": run(), "mutations": mutation_test()})
    with tempfile.TemporaryDirectory() as tmp:
        server.UPLOADS = Path(tmp)
        for c in cases:
            write(OUT / "data" / "case" / f"{c.name}.json", server.case_payload(c.name))
            blob = json.loads((ROOT / "samples" / "readings-scans" / f"{c.name}.json").read_text())
            blob.update(sample=c.name, filename=f"{c.name}.pdf")
            (Path(tmp) / f"{c.name}.json").write_text(json.dumps(blob))
            payload = server.upload_payload(c.name)
            payload["pdf_url"] = f"samples/{c.name}.pdf"
            write(OUT / "data" / "upload" / f"{c.name}.json", payload)
            shutil.copy(ROOT / "samples" / "scans" / f"{c.name}.pdf", OUT / "samples" / f"{c.name}.pdf")
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    page = page.replace("<style>", "<script>window.K1_STATIC = true; document.documentElement.classList.add('light');</script>\n<style>", 1)
    (OUT / "index.html").write_text(page, encoding="utf-8")
    (OUT / ".nojekyll").write_text("")
    size = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file()) / 1e6
    print(f"built {OUT.relative_to(ROOT)}/ ({size:.1f} MB, {len(cases)} examples)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
