"""Public historical APIs, with bounded retries and respect for server cooldowns."""

import time
from urllib.parse import urlsplit

import requests
from urllib3.util.retry import Retry


class PublicAPI:
    def __init__(self, database=None):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = "F1-Race-Strategy-AI/0.1"
        self.next_request = {}
        self.db = database
        if self.db is not None:
            self.db.execute("CREATE TABLE IF NOT EXISTS api_cooldowns (host TEXT PRIMARY KEY, until REAL NOT NULL)")
            for host, until in self.db.execute("SELECT host, until FROM api_cooldowns WHERE until > ?", (time.time(),)):
                self.next_request[host] = time.monotonic() + (until - time.time())

    def close(self):
        self.session.close()

    def get(self, url, **params):
        host = urlsplit(url).netloc
        for attempt in range(4):
            wait = self.next_request.get(host, 0) - time.monotonic()
            if wait > 60:
                raise RuntimeError(f"{host}: Retry-After noch {wait:.0f} Sekunden")
            time.sleep(max(0, wait))
            self.next_request[host] = time.monotonic() + 0.4
            try:
                response = self.session.get(url, params=params, timeout=(10, 60))
            except (requests.Timeout, requests.ConnectionError):
                if attempt == 3:
                    raise
                time.sleep(2**attempt)
                continue
            if response.status_code in {429, 500, 502, 503, 504}:
                delay = Retry().get_retry_after(response)
                if delay is None:
                    delay = (15 if response.status_code == 429 else 1) * 2**attempt
                self.next_request[host] = time.monotonic() + delay
                if response.status_code == 429 and self.db is not None:
                    with self.db:
                        self.db.execute("INSERT OR REPLACE INTO api_cooldowns VALUES (?, ?)",
                                        (host, time.time() + delay))
                if attempt < 3 and delay <= 60:
                    continue
            response.raise_for_status()
            return response.json()
