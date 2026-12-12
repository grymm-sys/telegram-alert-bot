FROM python:3.13-alpine
WORKDIR /app
COPY alertbot.py .
RUN adduser -D -H bot && mkdir /data && chown bot /data
USER bot
# config.toml, .env and the state file live in /data (mounted volume)
CMD ["python", "-u", "alertbot.py", "/data/config.toml"]
