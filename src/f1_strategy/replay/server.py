"""Loopback HTTP preview and a compact replay JSON interface."""

import json
from dataclasses import asdict
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import parse_qs, urlsplit

from filelock import FileLock

from f1_strategy.processing.race_data import RaceData
from .race import ReplayRace

ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}


def _encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
                      default=lambda value: value.isoformat()).encode()


def handler_for(replay, predictor=None):
    assets = files("f1_strategy.frontend").joinpath("replay")
    static = {path: (assets.joinpath(filename).read_bytes(), content_type + "; charset=utf-8")
              for path, (filename, content_type) in ASSETS.items()}
    meta = _encode(dict(**replay.metadata(), forecast_available=predictor is not None))

    @lru_cache(maxsize=24)
    def position_payload(block):
        return _encode(replay.positions_at_block(block))

    class ReplayHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            if self.server.server_port == 80:
                allowed.update(("127.0.0.1", "localhost"))
            if self.headers.get("Host") not in allowed:
                self.send_payload(_encode({"error": "Nur lokaler Zugriff ist vorgesehen."}), status=403)
                return
            try:
                url = urlsplit(self.path)
                query = parse_qs(url.query, max_num_fields=4)
                if url.path in static:
                    self.send_payload(*static[url.path])
                elif url.path == "/api/meta":
                    self.send_payload(meta)
                elif url.path == "/api/positions":
                    self.send_payload(position_payload(int(query["block"][0])))
                elif url.path == "/api/state":
                    self.send_payload(_encode(replay.display_at(int(query["t_ms"][0]))))
                elif url.path in ("/api/model-state", "/api/forecast"):
                    if url.path == "/api/forecast" and predictor is None:
                        raise ValueError("Für dieses Replay wurde kein Rundenzeitmodell geladen.")
                    state = replay.model_state_at(int(query["t_ms"][0]), int(query["driver"][0]))
                    result = {"state": asdict(state)}
                    if url.path == "/api/forecast":
                        result["prediction"] = asdict(predictor.predict(state))
                    self.send_payload(_encode(result))
                else:
                    self.send_payload(_encode({"error": "Unbekannter Pfad."}), status=404)
            except ImportError:
                self.send_payload(_encode({"error": "Modellfunktionen benötigen python -m pip install -e '.[ml]'."}),
                                  status=503)
            except (KeyError, ValueError, IndexError) as exc:
                self.send_payload(_encode({"error": str(exc)}), status=400)
            except (BrokenPipeError, ConnectionResetError):
                return

        def send_payload(self, payload, content_type="application/json; charset=utf-8", status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt, *args):
            # Frame and state polling should not flood the terminal.
            if not self.path.startswith("/api/"):
                super().log_message(fmt, *args)

    return ReplayHandler


def serve(root, season, round_number, port, model_path=None):
    if not 0 <= port <= 65535:
        raise ValueError("Ungültiger lokaler Port.")
    with FileLock(root / ".sync.lock", timeout=0):
        replay = ReplayRace(RaceData(root), season, round_number)
    predictor = None
    if model_path:
        try:
            from f1_strategy.models.lap_prediction import LapPredictor
        except ModuleNotFoundError as exc:
            raise ValueError("Modellvorschau benötigt python -m pip install -e '.[ml]'.") from exc
        predictor = LapPredictor(model_path)
    with ThreadingHTTPServer(("127.0.0.1", port), handler_for(replay, predictor)) as server:
        print(f"Race Replay · http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
