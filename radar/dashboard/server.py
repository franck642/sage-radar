"""Serveur local du tableau de bord (127.0.0.1 uniquement, aucune dépendance externe)."""
from __future__ import annotations

import json
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from radar.config import ConfigError

INDEX = Path(__file__).with_name("index.html")
CSP = ("default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def make_server(api, port: int = 8501, token: str | None = None) -> ThreadingHTTPServer:
    token = token or secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        server_version = "SageRadar"

        def log_message(self, *a):  # silence
            pass

        # --- utilitaires ---
        def _send(self, code, body: bytes, ctype="application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, data):
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"))

        def _host_ok(self) -> bool:                  # protège contre le « DNS rebinding »
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host in ("localhost", "127.0.0.1")

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                raise ValueError("Requête trop volumineuse.")
            raw = self.rfile.read(n) if n else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
            if not isinstance(data, dict):
                raise ValueError("Corps JSON invalide.")
            return data

        def _dispatch(self, method: str):
            if not self._host_ok():
                return self._json(403, {"error": "Hôte refusé."})
            u = urlsplit(self.path)
            path, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
            if method == "GET" and path in ("/", "/index.html"):
                html = INDEX.read_text(encoding="utf-8").replace("__TOKEN__", token)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if not path.startswith("/api/"):
                return self._json(404, {"error": "Introuvable."})
            if method != "GET" and not secrets.compare_digest(self.headers.get("X-Radar-Token", ""), token):
                return self._json(403, {"error": "Jeton invalide : rechargez la page."})
            try:
                return self._json(200, self._route(method, path, q))
            except LookupError as exc:
                return self._json(404, {"error": str(exc)})
            except (ValueError, ConfigError) as exc:
                return self._json(400, {"error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                return self._json(500, {"error": f"Erreur interne : {exc!r}"})

        def _route(self, method, path, q):
            m = re.fullmatch(r"/api/opportunities/(\d+)(?:/(track|notes))?", path)
            if method == "GET":
                if path == "/api/stats": return api.stats()
                if path == "/api/opportunities": return api.opportunities(q)
                if m and not m.group(2):
                    item = api.opportunity(int(m.group(1)))
                    if not item: raise LookupError("Annonce introuvable.")
                    return item
                if path == "/api/notifications": return api.notifications()
                if path == "/api/runs": return api.runs()
                if path == "/api/health": return api.health()
                if path == "/api/profile": return api.get_profile()
            elif method == "POST":
                if m and m.group(2) == "track": return api.track(int(m.group(1)), self._body())
                if m and m.group(2) == "notes":
                    api.add_note(int(m.group(1)), self._body()); return {"ok": True}
                n = re.fullmatch(r"/api/notifications/(\d+)/read", path)
                if n:
                    api.mark_notification(int(n.group(1))); return {"ok": True}
            elif method == "PUT" and path == "/api/profile":
                return api.put_profile(self._body())
            elif method == "DELETE":
                d = re.fullmatch(r"/api/notes/(\d+)", path)
                if d:
                    api.delete_note(int(d.group(1))); return {"ok": True}
            raise LookupError("Route inconnue.")

        def do_GET(self): self._dispatch("GET")
        def do_POST(self): self._dispatch("POST")
        def do_PUT(self): self._dispatch("PUT")
        def do_DELETE(self): self._dispatch("DELETE")

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)   # jamais exposé sur le réseau
    srv.token = token
    return srv
