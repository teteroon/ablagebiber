FROM python:3.12-slim-bookworm

ARG BUILD_VERSION=dev
ARG BUILD_ARCH=amd64
LABEL io.hass.type="app" io.hass.version="${BUILD_VERSION}" io.hass.arch="${BUILD_ARCH}" \
      org.opencontainers.image.title="Ablagebiber" \
      org.opencontainers.image.source="https://github.com/teteroon/ablagebiber" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8099 \
    DATA_DIR=/data \
    APP_VERSION=${BUILD_VERSION} \
    OMP_THREAD_LIMIT=1

# Texterkennung: Tesseract (Deutsch + Englisch), Ghostscript, pngquant für OCRmyPDF
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng ghostscript pngquant \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt
COPY app/ /app/

CMD ["python3", "-m", "ablagebiber"]
