# Pinned by digest so every build uses the same base image; Dependabot proposes updates
# (.github/dependabot.yml).
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# LibreOffice (Writer + Impress only, not the full suite) for DOCX/PPTX -> PDF conversion.
# Liberation/DejaVu fonts: metric-compatible with common MS fonts and cover Turkish characters.
# Tesseract with Turkish and English: reads screenshots and scans in the leak investigation.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui \
        libreoffice-impress-nogui \
        fonts-liberation \
        fonts-dejavu-core \
        tesseract-ocr \
        tesseract-ocr-tur \
        tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as an unprivileged user. /app/storage and /spool are created here so fresh named
# volumes mounted on them inherit this ownership.
RUN useradd --create-home --uid 1000 appuser \
    && mkdir -p /app/storage /spool \
    && chown -R appuser:appuser /app/storage /spool
USER appuser

EXPOSE 8000

# Apply pending migrations, then start the server.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --no-server-header --no-access-log"]
