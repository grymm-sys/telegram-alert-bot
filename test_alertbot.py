"""Tests against a fake Telegram API and a local website that we switch on and off."""
import json
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

SENT = []          # messages the bot sent to the fake Telegram
SITE_UP = {"value": True}


class FakeTelegram(BaseHTTPRequestHandler):
    def do_POST(self):
        body = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        if self.path.endswith("/sendMessage"):
            SENT.append(body["text"][0])
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True, "result": []}).encode())

    def log_message(self, *args):
        pass


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if SITE_UP["value"] else 503)
        self.end_headers()
        self.wfile.write(b"<h1>Shop is open</h1>")

    def log_message(self, *args):
        pass


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


TG = serve(FakeTelegram)
SITE = serve(Site)
os.environ["TELEGRAM_API_BASE"] = f"http://127.0.0.1:{TG.server_port}"

import alertbot  # noqa: E402  (must be imported after TELEGRAM_API_BASE is set)


@pytest.fixture
def monitor(tmp_path):
    SENT.clear()
    SITE_UP["value"] = True
    csv_path = tmp_path / "prices.csv"
    csv_path.write_text("sku,price\nA1,10.00\nB2,25.50\n")
    config = {
        "fail_threshold": 2,
        "http": [{"name": "Shop", "url": f"http://127.0.0.1:{SITE.server_port}/", "contains": "open"}],
        "tcp": [{"name": "Closed port", "host": "127.0.0.1", "port": 1, "timeout": 1}],
        "csv": [{"name": "Prices", "path": str(csv_path), "key_column": "sku", "value_column": "price"}],
    }
    m = alertbot.Monitor(config, alertbot.Telegram("TEST", "42"), tmp_path / "state.json")
    m.csv_path = csv_path
    return m


def test_down_alert_needs_two_failures_and_recovery_is_reported(monitor):
    monitor.run_once()                       # site up, closed port fails once: no alert yet
    assert SENT == []
    monitor.run_once()                       # port fails twice: alert
    assert SENT == ["🔴 Closed port is DOWN: port 1 closed (Connection refused)"]

    SENT.clear()
    SITE_UP["value"] = False
    monitor.run_once()
    monitor.run_once()
    assert SENT == ["🔴 Shop is DOWN: HTTP 503"]
    monitor.run_once()                       # still down: no repeated alert
    assert len(SENT) == 1

    SITE_UP["value"] = True
    monitor.run_once()
    assert SENT[-1].startswith("✅ Shop is back up (HTTP 200")


def test_csv_changes_are_reported_once(monitor):
    monitor.run_once()                       # first run only stores the values
    SENT.clear()
    monitor.csv_path.write_text("sku,price\nA1,9.50\nC3,7.00\n")
    monitor.run_once()
    csv_msgs = [m for m in SENT if m.startswith("📈")]
    assert csv_msgs == ["📈 Prices: 3 change(s)\nA1: 10.00 -> 9.50\n- B2 (removed, was 25.50)\n+ C3: 7.00"]
    SENT.clear()
    monitor.run_once()
    assert not [m for m in SENT if m.startswith("📈")]


def test_state_survives_restart(monitor, tmp_path):
    monitor.run_once()
    monitor.run_once()                       # port marked down and saved
    again = alertbot.Monitor(monitor.config, monitor.tg, tmp_path / "state.json")
    SENT.clear()
    again.run_once()
    assert SENT == []                        # no duplicate "down" alert after a restart
    assert "🔴 Closed port" in again.status_text()
    assert "✅ Shop" in again.status_text()
