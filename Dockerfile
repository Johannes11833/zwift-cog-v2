# Alpine keeps the image small for low-end hosts like the Pi Zero 2 W.
# All dependencies ship musllinux wheels for amd64 and arm64 (64-bit OS);
# on a 32-bit OS (armv7) dbus-fast has no wheel and pip would have to build it.
FROM python:3.13-alpine

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY version.txt .
COPY clickbridge ./clickbridge
COPY tests ./tests

# Healthy while the bridge answers on its status page (busybox wget, no extra
# packages). With WEB_PORT=0 there is nothing to ask, so it always passes.
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD port="${WEB_PORT:-8080}"; host="${WEB_HOST:-0.0.0.0}"; \
      [ "$host" = 0.0.0.0 ] && host=127.0.0.1; \
      [ "$port" = 0 ] || wget -q -T 5 -O /dev/null "http://$host:$port/api/status"

CMD ["python", "-m", "clickbridge"]
