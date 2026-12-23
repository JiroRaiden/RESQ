FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RESQ_DB_PATH=/data/resq.db

WORKDIR /srv
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

COPY app app

RUN useradd --uid 10001 --no-create-home resq && install -d -o resq -g resq -m 700 /data
USER resq
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

# One worker on purpose: the TMS rate limiter works within one process only.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "20"]
