"""Telegram alert bot: watches websites, TCP ports and CSV values, and messages you when something changes.

    python alertbot.py config.toml            run forever
    python alertbot.py config.toml --once     run all checks once and exit (good for cron)

Needs TELEGRAM_TOKEN and TELEGRAM_CHAT_ID in the environment (or in a .env file next to the config).
Only the Python standard library is used.
"""
import argparse
import csv
import json
import os
import socket
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

API_BASE = os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org")


def log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def load_env(path):
    """Minimal .env reader: KEY=value lines, optional quotes. Real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


# --- Telegram ------------------------------------------------------------------

class Telegram:
    def __init__(self, token, chat_id):
        self.base = f"{API_BASE}/bot{token}"
        self.chat_id = str(chat_id)

    def call(self, method, timeout=15, **params):
        data = urllib.parse.urlencode(params).encode()
        with urllib.request.urlopen(f"{self.base}/{method}", data=data, timeout=timeout) as resp:
            return json.load(resp)

    def send(self, text):
        for attempt in range(3):
            try:
                self.call("sendMessage", chat_id=self.chat_id, text=text, disable_web_page_preview="true")
                return True
            except (urllib.error.URLError, OSError) as exc:
                log(f"telegram send failed ({exc}), retry {attempt + 1}/3")
                time.sleep(2 ** attempt)
        return False


# --- checks --------------------------------------------------------------------
# Each check returns (ok: bool, detail: str).

def check_http(c):
    req = urllib.request.Request(c["url"], headers={"User-Agent": "alertbot/1.0"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=c.get("timeout", 10)) as resp:
            status, body = resp.status, resp.read(200_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status, body = exc.code, ""
    except (urllib.error.URLError, OSError) as exc:
        return False, f"no response ({getattr(exc, 'reason', exc)})"
    ms = int((time.monotonic() - started) * 1000)
    if status != c.get("expect_status", 200):
        return False, f"HTTP {status}"
    if c.get("contains") and c["contains"] not in body:
        return False, f"HTTP {status} but text {c['contains']!r} not found"
    return True, f"HTTP {status} in {ms} ms"


def check_tcp(c):
    try:
        with socket.create_connection((c["host"], c["port"]), timeout=c.get("timeout", 5)):
            return True, f"port {c['port']} open"
    except OSError as exc:
        return False, f"port {c['port']} closed ({exc.strerror or exc})"


def read_csv_values(c):
    with open(c["path"], newline="", encoding="utf-8-sig") as f:
        return {row[c["key_column"]].strip(): row[c["value_column"]].strip() for row in csv.DictReader(f)}


def csv_changes(old, new):
    lines = []
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        if before is None:
            lines.append(f"+ {key}: {after}")
        elif after is None:
            lines.append(f"- {key} (removed, was {before})")
        else:
            lines.append(f"{key}: {before} -> {after}")
    return lines


CHECKS = {"http": check_http, "tcp": check_tcp}


# --- monitor -------------------------------------------------------------------

class Monitor:
    def __init__(self, config, telegram, state_path):
        self.config = config
        self.tg = telegram
        self.state_path = Path(state_path)
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
        self.fail_threshold = config.get("fail_threshold", 2)
        self.lock = threading.Lock()

    def save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(self.state_path)

    def run_once(self):
        with self.lock:
            for kind, func in CHECKS.items():
                for c in self.config.get(kind, []):
                    self.update_status(f"{kind}:{c['name']}", c["name"], *func(c))
            for c in self.config.get("csv", []):
                self.update_csv(c)
            self.save()

    def update_status(self, key, name, ok, detail):
        s = self.state.setdefault(key, {"up": True, "fails": 0, "since": time.time()})
        s["detail"] = detail
        if ok:
            if not s["up"]:
                minutes = round((time.time() - s["since"]) / 60)
                self.tg.send(f"✅ {name} is back up ({detail}). It was down for about {minutes} min.")
                log(f"RECOVERED {name}: {detail}")
                s["since"] = time.time()
            s["up"], s["fails"] = True, 0
            return
        s["fails"] += 1
        # Alert only after N failures in a row, so one slow response doesn't wake anybody up.
        if s["up"] and s["fails"] >= self.fail_threshold:
            s["up"], s["since"] = False, time.time()
            self.tg.send(f"🔴 {name} is DOWN: {detail}")
            log(f"DOWN {name}: {detail}")

    def update_csv(self, c):
        key = f"csv:{c['name']}"
        try:
            new = read_csv_values(c)
        except (OSError, KeyError, csv.Error) as exc:
            self.update_status(key + ":read", c["name"] + " (file)", False, f"can't read CSV: {exc}")
            return
        self.update_status(key + ":read", c["name"] + " (file)", True, "readable")
        old = self.state.get(key, {}).get("values")
        self.state[key] = {"values": new}
        if old is None:
            return  # first run: just remember the values
        lines = csv_changes(old, new)
        if lines:
            shown = lines[:20] + ([f"... and {len(lines) - 20} more"] if len(lines) > 20 else [])
            self.tg.send(f"📈 {c['name']}: {len(lines)} change(s)\n" + "\n".join(shown))
            log(f"CSV {c['name']}: {len(lines)} change(s)")

    def status_text(self):
        with self.lock:
            rows = []
            for key, s in sorted(self.state.items()):
                if "up" in s and not key.endswith(":read"):
                    rows.append(f"{'✅' if s['up'] else '🔴'} {key.split(':', 1)[1]}: {s.get('detail', '')}")
            return "\n".join(rows) or "No checks have run yet."

    def listen_for_commands(self):
        """Answer /status in the configured chat (long polling). Messages from other chats are ignored."""
        offset = None
        while True:
            try:
                params = {"timeout": 50} | ({"offset": offset} if offset else {})
                for upd in self.tg.call("getUpdates", timeout=60, **params).get("result", []):
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or {}
                    if str(msg.get("chat", {}).get("id")) != self.tg.chat_id:
                        continue
                    if msg.get("text", "").split("@")[0] in ("/status", "/start"):
                        self.tg.send(self.status_text())
            except (urllib.error.URLError, OSError, ValueError) as exc:
                log(f"getUpdates failed: {exc}")
                time.sleep(10)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Telegram alert bot")
    parser.add_argument("config", help="TOML config file")
    parser.add_argument("--once", action="store_true", help="run the checks once and exit")
    parser.add_argument("--state", help="state file (default: alertbot-state.json next to the config)")
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    load_env(config_path.parent / ".env")
    token, chat_id = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        sys.exit("Set TELEGRAM_TOKEN and TELEGRAM_CHAT_ID (environment or .env).")
    config = tomllib.loads(config_path.read_text())
    monitor = Monitor(config, Telegram(token, chat_id), args.state or config_path.parent / "alertbot-state.json")

    if args.once:
        monitor.run_once()
        return
    threading.Thread(target=monitor.listen_for_commands, daemon=True).start()
    interval = config.get("interval", 60)
    log(f"alertbot started, checking every {interval}s")
    while True:
        try:
            monitor.run_once()
        except Exception as exc:  # keep the bot alive; a broken check must not stop the others
            log(f"check round failed: {exc!r}")
        time.sleep(interval)


if __name__ == "__main__":
    main()
