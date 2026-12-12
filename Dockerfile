# Builds a 512 MB-safe MCP server: ffmpeg + the pure-Python tools only, no torch.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MCP_WORKDIR=/data \
    MCP_FONTS_DIR=/app/fonts \
    PORT=8000

# ffmpeg (with libass for Arabic captions) + a font package that ships Noto Sans Arabic
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        fonts-noto-core \
        libgl1 \
        libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && pip install --no-cache-dir --no-deps "auto-editor==23.32.1"

# Belt and braces for Arabic shaping: the exact font the pipeline was tested with, so captions
# never depend on which font package the base image happens to carry.
COPY fonts/ /app/fonts/

COPY server.py .
RUN mkdir -p /data/out

EXPOSE 8000
# Render injects $PORT; the shell form is required so the variable is expanded.
CMD uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000} --timeout-keep-alive 75
