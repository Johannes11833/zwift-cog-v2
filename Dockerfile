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

CMD ["python", "-m", "clickbridge"]
