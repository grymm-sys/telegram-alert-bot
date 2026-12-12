# Telegram alert bot

A small bot that watches your websites, servers and data files, and sends you a Telegram message when something changes:

- 🔴 a website returns an error, is too slow to answer, or a word that should be on the page disappears
- 🔴 a TCP port stops answering (SSH, a database, a mail server...)
- ✅ it's back up, and how long it was down
- 📈 a value in a CSV changed (prices, stock, exchange rates), with the before and after

Send `/status` to the bot at any time to get the current state of every check.

It's one Python file that uses only the standard library, so there's nothing to install apart from Python 3.11+. It runs in Docker too.

```
🔴 Online shop is DOWN: HTTP 503
✅ Online shop is back up (HTTP 200 in 412 ms). It was down for about 7 min.
📈 Supplier prices: 3 change(s)
A1: 10.00 -> 9.50
- B2 (removed, was 25.50)
+ C3: 7.00
```

## Why it doesn't spam you

- An alert is sent only after **2 failures in a row** (configurable), so a single slow response doesn't wake anybody up.
- While something stays down, you get **one** message, not one per minute. Then one more when it recovers.
- The state is saved to disk, so restarting the bot doesn't resend old alerts.
- `/status` only answers in your own chat. Messages from anyone else are ignored.

## Setup

### 1. Create the bot (2 minutes)

1. In Telegram, open [@BotFather](https://t.me/BotFather), send `/newbot` and follow the steps. It gives you a **token** like `123456789:AA...`.
2. Open your new bot and send it any message (for example `/start`).
3. Find your chat id. Open this in a browser, with your token:
   `https://api.telegram.org/bot<TOKEN>/getUpdates`
   and look for `"chat":{"id": 123456789`.

### 2. Configure

```bash
git clone https://github.com/grymm-sys/telegram-alert-bot.git
cd telegram-alert-bot
mkdir data
cp .env.example data/.env                  # put your token and chat id here
cp config.example.toml data/config.toml    # list what to watch
chmod 600 data/.env
```

`config.toml`:

```toml
interval = 60          # seconds between rounds of checks
fail_threshold = 2     # failures in a row before alerting

[[http]]
name = "Online shop"
url = "https://shop.example.com/"
contains = "Add to cart"   # optional: text that must be on the page

[[tcp]]
name = "Database"
host = "db.example.com"
port = 5432

[[csv]]
name = "Supplier prices"
path = "/data/prices.csv"
key_column = "sku"
value_column = "price"
```

Add as many `[[http]]`, `[[tcp]]` and `[[csv]]` blocks as you need.

### 3. Run

With Docker (recommended):

```bash
docker compose up -d
docker compose logs -f
```

Or directly with Python:

```bash
python alertbot.py data/config.toml           # runs forever
python alertbot.py data/config.toml --once    # one round, for cron
```

The token is read from `data/.env` (or from environment variables) and never goes in the config file or the code.

## Tests

```bash
pip install pytest
pytest -q
```

The tests start a fake Telegram API and a small local website that they turn on and off. They check that:

- a down alert needs 2 failures in a row, isn't repeated, and a recovery message follows
- CSV changes (changed, added and removed rows) are reported once
- after a restart, old alerts aren't sent again and `/status` still knows the state

It also runs on a real Debian 13 server in Docker, watching a live website.

## Ideas for extending it

SSL certificate expiry warnings, checks from several locations, a daily summary, alerts to Discord or Slack, or reading data from Google Sheets instead of a CSV.

## License

MIT
