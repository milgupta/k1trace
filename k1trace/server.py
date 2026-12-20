"""Local review screen. Standard library only: `python3 -m k1trace serve`."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qs, unquote, urlparse

from .evaluate import CASES_DIR, load_case, load_cases, mutation_test, run
from .model import ClientContext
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


ROOT = Path(__file__).resolve().parent.parent
UPLOADS = ROOT / "uploads"
SAMPLES = ROOT / "samples"
MAX_PDF = 20 * 1024 * 1024


def upload_payload(upload_id: str, home: str = "") -> Dict[str, Any]:
    """Plan and check a PDF Claude has already read. No model call happens here,
    so changing the home state re-plans instantly and costs nothing."""
    from .reader_ai import packet_from_extraction

    blob = json.loads((UPLOADS / f"{upload_id}.json").read_text(encoding="utf-8"))
    data = blob["data"]
    packet = packet_from_extraction(data, upload_id, blob.get("second"))
    rules = load_rules()
    home = (home or data.get("owner_state") or "").upper()
    states = {s.state for s in packet.supplements} | {n.state for n in packet.ptet_notices}
    payload: Dict[str, Any] = {
        "name": upload_id, "title": blob.get("filename", "Uploaded K-1"), "why": "",
        "upload": True, "pdf_url": f"/uploads/{upload_id}.pdf", "ai": blob["info"],
        "home_from_form": data.get("owner_state"),
        "context": {"resident_state": home},
        "packet": {"entity": packet.entity_name, "ein": packet.ein, "type": packet.entity_type,
                   "year": packet.tax_year, "partner": packet.partner_name, "pages": packet.pages},
        "expected": None,
        "rules": {st: rules[st] for st in sorted(states | {home}) if st in rules},
        "known_states": sorted(k for k in rules if not k.startswith("_")),
    }
    if not home:
        payload["planned"] = payload["naive"] = {"router": "none", "plan": None, "entries": [], "flags": []}
        return payload
    ctx = ClientContext(home)
    sample = blob.get("sample")
    if sample and (CASES_DIR / sample / "case.json").exists():
        # A bundled sample has a hand-worked answer, so the screen can mark the
        # model's reading right or wrong. The answer is never shown to the model.
        case = load_case(CASES_DIR / sample)
        payload["title"] = case.title
        if home == case.ctx.resident_state:
            ctx = case.ctx
            payload["expected"] = case.expected
    payload["planned"] = _draft_json(populate(packet, ctx, rules=rules))
    payload["naive"] = _draft_json(populate_naive(packet, ctx, rules=rules))
    return payload


def read_upload(pdf: bytes, filename: str, sample: str = "") -> str:
    """Save a PDF, have Claude read it, store the result. Returns its id."""
    import hashlib
    from .reader_ai import read_twice

    if not pdf.startswith(b"%PDF"):
        raise ValueError("That file is not a PDF.")
    upload_id = hashlib.sha256(pdf).hexdigest()[:16]
    UPLOADS.mkdir(exist_ok=True)
    result = UPLOADS / f"{upload_id}.json"
    if not result.exists():  # the same file is never sent to the model twice
        (UPLOADS / f"{upload_id}.pdf").write_bytes(pdf)
        data, second, info = read_twice(pdf)
        result.write_text(json.dumps({"filename": filename, "sample": sample, "data": data,
                                      "second": second, "info": info}, indent=1), encoding="utf-8")
    return upload_id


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
            elif path == "/api/samples":
                self._json([{"name": p.stem, "title": load_case(CASES_DIR / p.stem).title}
                            for p in sorted(SAMPLES.glob("*.pdf")) if (CASES_DIR / p.stem).exists()])
            elif path.startswith("/api/upload/"):
                upload_id = path.rsplit("/", 1)[1]
                if not upload_id.isalnum() or not (UPLOADS / f"{upload_id}.json").exists():
                    self._json({"error": "no such upload"}, 404)
                else:
                    home = parse_qs(urlparse(self.path).query).get("home", [""])[0][:2]
                    self._json(upload_payload(upload_id, home))
            elif path.startswith("/uploads/") or path.startswith("/samples/"):
                folder = UPLOADS if path.startswith("/uploads/") else SAMPLES
                name = path.rsplit("/", 1)[1]
                target = folder / name
                if not name.replace("_", "").replace(".", "").isalnum() or not name.endswith(".pdf") or not target.exists():
                    self._json({"error": "not found"}, 404)
                else:
                    self._send(target.read_bytes(), "application/pdf")
            elif path == "/api/eval":
                self._json({"eval": run(), "mutations": mutation_test()})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as exc:  # surface the error to the page, keep serving
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def do_POST(self) -> None:  # noqa: N802
        from .reader_ai import ReaderError
        path = unquote(self.path.split("?")[0])
        try:
            if path == "/api/upload":
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > MAX_PDF:
                    self._json({"error": "Send one PDF under 20 MB."}, 400)
                    return
                pdf = self.rfile.read(length)
                filename = unquote(self.headers.get("X-Filename", "Uploaded K-1"))[:120]
                self._json({"id": read_upload(pdf, filename)})
            elif path.startswith("/api/sample/"):
                name = path.rsplit("/", 1)[1]
                target = SAMPLES / f"{name}.pdf"
                if not name.replace("_", "").isalnum() or not target.exists():
                    self._json({"error": "no such sample"}, 404)
                else:
                    self._json({"id": read_upload(target.read_bytes(), target.name, sample=name)})
            else:
                self._json({"error": "not found"}, 404)
        except ReaderError as exc:
            self._json({"error": str(exc)}, 502)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:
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
