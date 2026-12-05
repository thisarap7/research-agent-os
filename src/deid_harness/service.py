"""Loopback-only de-id service for the agent app. Raw records + vault stay in THIS process.
Endpoints (all need `Authorization: Bearer $DEID_SERVICE_TOKEN`):
  GET  /cases           -> {"ids":[record_id,...]}
  GET  /case?id=S001    -> pseudonymised record (gated)
  POST /scrub  {text}   -> {"text": scrubbed}          (for guardrail callbacks)
  POST /gate   {text}   -> {"ok":bool,"problems":[...]} (for the beforeModel hook)
There is deliberately NO rehydrate endpoint: re-identification is an offline CLI (rehydrate.py)
that the agent, its tools and its guardrail callbacks cannot reach.
"""
from __future__ import annotations
import hmac, json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse
from .gate import EgressBlocked, check_payload
from .harness import read_csv
from .ner import combined_detector
from .policy import Policy
from .pseudonymise import prime_vault, pseudonymise, scrub_text
from .vault import Vault


def make_handler(records: dict[str, dict], pol: Policy, vault: Vault, extra, token: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass                      # never log content

        def _auth(self) -> bool:
            ok = hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}")
            if not ok: self._send(401, {"error": "unauthorised"})
            return ok

        def _send(self, code: int, obj: dict):
            b = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            if not self._auth(): return
            u = urlparse(self.path)
            if u.path == "/cases":
                return self._send(200, {"ids": sorted(records)})
            if u.path == "/case":
                rid = (parse_qs(u.query).get("id") or [""])[0]
                if rid not in records: return self._send(404, {"error": "unknown id"})
                rec = pseudonymise(records[rid], pol, vault, extra)
                try: check_payload(rec, vault)
                except EgressBlocked as e: return self._send(422, {"error": str(e)})
                return self._send(200, rec)
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._auth(): return
            try: text = str(self._body().get("text", ""))
            except Exception: return self._send(400, {"error": "bad json"})
            if self.path == "/scrub":
                return self._send(200, {"text": scrub_text(text, vault, _known(records, pol), extra)})
            if self.path == "/gate":
                try: check_payload(text, vault); return self._send(200, {"ok": True, "problems": []})
                except EgressBlocked as e: return self._send(200, {"ok": False, "problems": [str(e)]})
            self._send(404, {"error": "not found"})
    return H


def _known(records, pol):
    """All record identifiers as scrub hints, so names from ANY record never pass through free text."""
    out = []
    for r in records.values():
        out += [(pol.id_kinds.get(c, "ID"), str(r[c])) for c, a in pol.columns.items() if a == "id" and r.get(c)]
    return out


def serve(csv_path: str, policy_path: str, vault_path: str, port: int = 8765, use_ollama: bool = False):
    token = os.environ.get("DEID_SERVICE_TOKEN")
    if not token or len(token) < 24:
        sys.exit("Set DEID_SERVICE_TOKEN (>=24 chars)")
    pol = Policy.load(policy_path)
    records = {r[pol.record_id]: r for r in read_csv(csv_path)}
    vault_ = Vault(vault_path); prime_vault(list(records.values()), pol, vault_)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(records, pol, vault_,
                                                                combined_detector(use_ollama), token))
    srv.serve_forever()


if __name__ == "__main__":
    import argparse
    a = argparse.ArgumentParser()
    a.add_argument("csv"); a.add_argument("policy"); a.add_argument("vault")
    a.add_argument("--port", type=int, default=8765); a.add_argument("--ollama", action="store_true")
    x = a.parse_args(); serve(x.csv, x.policy, x.vault, x.port, x.ollama)
