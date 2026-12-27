# Biblioteca web app: one container, no web server in front (Cloudflare tunnel -> 127.0.0.1:8181).
FROM python:3.12-slim

# poppler: PDF covers, page counts and text; libarchive-tools: bsdtar for CBR/CBZ comics;
# tesseract (English + Portuguese): reads scanned PDFs when importing and for the OCR maintenance job;
# tzdata: local time for the weekly reminder
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils libarchive-tools tesseract-ocr tesseract-ocr-eng tesseract-ocr-por tzdata \
 && rm -rf /var/lib/apt/lists/*

# MALLOC_*: glibc keeps one memory arena per thread and rarely gives memory back; two arenas and a low trim
# threshold keep the idle footprint small after covers or scans. THREADS caps the request thread pool.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 MALLOC_TRIM_THRESHOLD_=131072 THREADS=6 \
    LIBRARY_ROOT=/library DATA_DIR=/data \
    TMPDIR=/data/tmp OMP_THREAD_LIMIT=1
# TMPDIR: scratch files (OCR page images) go to the data disk; the container's /tmp is in memory.
# OMP_THREAD_LIMIT: tesseract on one core, so OCR stays light next to the web app.

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app

# The container runs as the user given in docker-compose (PUID:PGID), so files it writes in the
# library belong to the same owner as the files Resilio Sync writes.
RUN mkdir -p /data /library && chmod 777 /data
EXPOSE 8000
HEALTHCHECK --interval=5m --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status==200 else 1)"
# One worker: background jobs and the SQLite writer live in one process; requests run in its thread pool.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
