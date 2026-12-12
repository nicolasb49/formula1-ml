"""Serve the local command centre and its JSON API."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit

from filelock import Timeout

from .service import Dashboard

ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript"), "/charts.js": ("charts.js", "text/javascript")}


def handler_for(app):
    directory = files("f1_strategy.frontend").joinpath("dashboard")
    static = {route: (directory.joinpath(file).read_bytes(), content) for route, (file, content) in ASSETS.items()}

    class Handler(BaseHTTPRequestHandler):
        def _loopback(self):
            return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}",
                                                f"localhost:{self.server.server_port}")

        def _send(self, payload, kind="application/json", status=200):
            self.send_response(status)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def _json(self, data, status=200):
            self._send(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(),
                       status=status)

        def _process(self, fn):
            try:
                if not self._loopback():
                    self._json({"error": "Nur lokaler Zugriff ist vorgesehen."}, 403)
                    return
                fn()
            except Timeout:
                self._json({"error": "Der Datenbestand wird gerade aktualisiert."}, 409)
            except (KeyError, ValueError, TypeError, IndexError) as exc:
                self._json({"error": str(exc)}, 400)
            except (BrokenPipeError, ConnectionResetError):
                return

        def do_GET(self):
            def get():
                url = urlsplit(self.path)
                if url.path in static:
                    self._send(*static[url.path])
                    return
                if url.path == "/api/catalog":
                    self._json(app.catalog())
                    return
                if url.path == "/api/import":
                    self._json(app.import_status())
                    return
                query = {key: values[0] for key, values in parse_qs(url.query, max_num_fields=12).items()}
                if not url.path.startswith("/api/"):
                    self._json({"error": "Unbekannter Pfad."}, 404)
                    return
                season, number = int(query["season"]), int(query["round"])
                if url.path == "/api/overview":
                    self._json(app.overview(season, number))
                elif url.path == "/api/analytics":
                    self._json(app.analytics(season, number, query["driver"], query.get("comparison"),
                                             int(query["lap"]) if "lap" in query else None))
                elif url.path == "/api/prediction":
                    self._json(app.prediction(season, number, int(query["t_ms"]), query["driver"],
                                              query.get("compound"), int(query["age"]) if "age" in query else None))
                elif url.path == "/api/tyres":
                    self._json(app.tyre_curves(season, number, int(query["t_ms"]), query["driver"]))
                elif url.path == "/api/replay/meta":
                    self._json(app.replay(season, number).metadata())
                elif url.path == "/api/replay/state":
                    self._json(app.replay(season, number).display_at(int(query["t_ms"])))
                elif url.path == "/api/replay/positions":
                    self._json(app.replay(season, number).positions_at_block(int(query["block"])))
                else:
                    self._json({"error": "Unbekannter Pfad."}, 404)
            self._process(get)

        def do_POST(self):
            def post():
                origin = self.headers.get("Origin")
                if origin and origin != f"http://{self.headers.get('Host')}":
                    self._json({"error": "Fremder Ursprung."}, 403)
                    return
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 16384 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Kompakter JSON-Request erwartet.")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("JSON-Objekt erwartet.")
                if self.path == "/api/strategies":
                    self._json(app.strategies(data))
                elif self.path == "/api/import":
                    self._json(app.download(int(data["season"]), int(data["round"])), 202)
                else:
                    self._json({"error": "Unbekannter Pfad."}, 404)
            self._process(post)

        def log_message(self, fmt, *args):
            if not self.path.startswith("/api/"):
                super().log_message(fmt, *args)

    return Handler


def serve(root, port, lap_model=None, tyre_model=None):
    if not 0 <= port <= 65535:
        raise ValueError("Ungültiger lokaler Port.")
    app = Dashboard(root, lap_model, tyre_model)
    with ThreadingHTTPServer(("127.0.0.1", port), handler_for(app)) as server:
        print(f"F1 Strategy · http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
