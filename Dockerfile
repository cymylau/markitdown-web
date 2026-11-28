# Every version here is pinned; Renovate keeps them current (see renovate.json).

# Browser libraries for the Markdown preview, installed from web/package-lock.json
# (integrity-checked). Only their two browser files are copied into the final image.
FROM node:26.13.1-alpine@sha256:6bd9ab43c0ec0190ca7b2d193906cb8b7edf6e7f4afa43ddeccd6452710bffb5 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM python:3.12.16-slim-trixie@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
LABEL org.opencontainers.image.title="markitdown-web" \
      org.opencontainers.image.licenses="MIT"

# exiftool: image/audio metadata, read locally.
# renovate: suite=trixie depName=libimage-exiftool-perl
ARG EXIFTOOL_VERSION=13.25+dfsg-1
RUN apt-get update \
    && apt-get install -y --no-install-recommends "libimage-exiftool-perl=${EXIFTOOL_VERSION}" \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# requirements.txt pins every package, including dependencies of dependencies, with hashes.
# It is generated from requirements.in; edit that file, not this one.
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --no-deps -r requirements.txt

COPY app.py worker.py preload.py index.html LICENSE ./
COPY --from=web /web/node_modules/marked/lib/marked.umd.js /web/node_modules/dompurify/dist/purify.min.js ./static/

RUN useradd --create-home --uid 1000 app
USER app

# ORT_DISABLE_TELEMETRY: turn off ONNX Runtime's Microsoft telemetry.
# PYTHONDONTWRITEBYTECODE: nothing to write, as the container runs read-only.
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 ORT_DISABLE_TELEMETRY=1 MAX_UPLOAD_MB=50
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')" || exit 1

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
