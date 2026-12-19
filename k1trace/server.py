"""Local review screen. Standard library only: `python3 -m k1trace serve`."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import unquote

from .evaluate import CASES_DIR, load_case, load_cases, mutation_test, run
from .model import Draft, to_jsonable
from .plan import load_rules
from .populate import populate, populate_naive

WEB = Path(__file__).resolve().parent.parent / "web" / "index.html"


def _draft_json(draft: Draft) -> Dict[str, Any]:
    return {
        "router": draft.router,
        "plan": to_jsonable(draft.plan) if draft.plan else None,
        "entries": [to_jsonable(e) for e in draft.entries],
        "flags": [to_jsonable(f) for f in draft.flags],
    }


def case_payload(name: str) -> Dict[str, Any]:
    case = load_case(CASES_DIR / name)
    rules = load_rules()
    meta = json.loads((CASES_DIR / name / "case.json").read_text(encoding="utf-8"))
    states = {s.state for s in case.packet.supplements}
    states |= {n.state for n in case.packet.ptet_notices} | {case.ctx.resident_state}
    return {
        "name": name, "title": case.title, "why": meta.get("why", ""),
        "context": meta["context"],
        "packet": {
            "entity": case.packet.entity_name, "ein": case.packet.ein,
            "type": case.packet.entity_type, "year": case.packet.tax_year,
            "partner": case.packet.partner_name, "pages": case.packet.pages,
        },
        "planned": _draft_json(populate(case.packet, case.ctx, rules=rules)),
        "naive": _draft_json(populate_naive(case.packet, case.ctx, rules=rules)),
        "expected": case.expected,
        "rules": {st: rules[st] for st in sorted(states) if st in rules},
    }


class Handler(BaseHTTPRequestHandler):
    def _send(self, body: bytes, ctype: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, status: int = 200) -> None:
        self._send(json.dumps(obj).encode("utf-8"), "application/json", status)

    def do_GET(self) -> None:  # noqa: N802 (name fixed by the base class)
        path = unquote(self.path.split("?")[0])
        try:
            if path in ("/", "/index.html"):
                self._send(WEB.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/cases":
                self._json([{"name": c.name, "title": c.title} for c in load_cases()])
            elif path.startswith("/api/case/"):
                name = path.rsplit("/", 1)[1]
                if not (CASES_DIR / name / "case.json").exists() or "/" in name or ".." in name:
                    self._json({"error": "no such case"}, 404)
                else:
                    self._json(case_payload(name))
            elif path == "/api/eval":
                self._json({"eval": run(), "mutations": mutation_test()})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as exc:  # surface the error to the page, keep serving
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def log_message(self, fmt: str, *args: Any) -> None:
        pass


def serve(port: int = 8766) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"k1trace review screen: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
