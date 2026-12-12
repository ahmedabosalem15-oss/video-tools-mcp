# Builds a 512 MB-safe MCP server: ffmpeg + the pure-Python tools only, no torch.
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    MCP_WORKDIR=/tmp/mcp-video \
    MCP_FONTS_DIR=/app/fonts \
    PORT=7860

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
# /tmp is writable for any uid, so the server works whether the platform runs us as root or 1000.
RUN mkdir -p /tmp/mcp-video/out && chmod -R 777 /tmp/mcp-video

EXPOSE 7860
# The platform injects $PORT; the shell form is required so the variable is expanded.
CMD uvicorn server:app --host 0.0.0.0 --port ${PORT:-7860} --timeout-keep-alive 75
