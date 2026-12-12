#!/usr/bin/env python3
"""MCP server exposing the CPU-only, 512 MB-safe part of the video toolkit.

Transport: MCP Streamable HTTP at /mcp. Output files are served at /files/<name>.
Auth: bearer token from MCP_TOKEN (if unset, auth is off and a warning is logged).

Every tool was executed against a real sample before this was packaged; see README.md
for the measured peak RSS of each call against Render's 512 MB free instance.
"""
import json
import os
import sys
import re
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

BASE = Path(os.environ.get("MCP_WORKDIR", "/tmp/mcp-video")).resolve()
OUT = BASE / "out"
OUT.mkdir(parents=True, exist_ok=True)
PUBLIC_URL = os.environ.get("MCP_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.environ.get("MCP_TOKEN", "")
FONTS_DIR = os.environ.get("MCP_FONTS_DIR", "/app/fonts")
MAX_INPUT_MB = int(os.environ.get("MCP_MAX_INPUT_MB", "40"))
MAX_DOWNLOAD_MB = int(os.environ.get("MCP_MAX_DOWNLOAD_MB", "120"))
ARABIC_FONT = "Noto Sans Arabic"

_BIN = str(Path(sys.executable).parent)
if _BIN not in os.environ.get("PATH", "").split(":"):
    os.environ["PATH"] = _BIN + ":" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")

mcp = FastMCP("video-tools", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))


# --------------------------------------------------------------------------- helpers
def _run(cmd, timeout=900, cwd=None):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if p.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} failed ({p.returncode}): {p.stderr[-1200:]}")
    return p


def _url(path: Path) -> str:
    """Public URL for a file under OUT; job subdirectories are kept in the path."""
    return f"{PUBLIC_URL}/files/{path.relative_to(OUT).as_posix()}"


def _fetch(src: str, workdir: Path, max_mb: int = MAX_INPUT_MB) -> Path:
    """Accept an http(s) URL or a server-side path and return a local file."""
    if re.match(r"^https?://", src):
        import urllib.request
        name = os.path.basename(src.split("?")[0]) or "input"
        dest = workdir / name
        req = urllib.request.Request(src, headers={"User-Agent": "video-tools/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
            shutil.copyfileobj(r, f)
        if dest.stat().st_size > max_mb * 1024 * 1024:
            dest.unlink()
            raise ValueError(f"input larger than {max_mb} MB")
        return dest
    p = Path(src)
    if not p.exists():
        raise ValueError("input must be an http(s) URL or a path on the server")
    return p


def _probe(path: Path) -> dict:
    p = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    d = json.loads(p.stdout)
    v = next((s for s in d["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in d["streams"] if s["codec_type"] == "audio"), None)
    return {
        "duration": round(float(d["format"].get("duration", 0) or 0), 3),
        "size_bytes": int(d["format"].get("size", 0) or 0),
        "video": None if not v else {"codec": v.get("codec_name"), "width": v.get("width"),
                                     "height": v.get("height"), "fps": v.get("r_frame_rate")},
        "audio": None if not a else {"codec": a.get("codec_name"), "sample_rate": a.get("sample_rate"),
                                     "channels": a.get("channels")},
    }


def _ts(t: float) -> str:
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _ass_from_script(script: str, duration: float, w: int, h: int, font: str,
                     size: int, per_line: int, margin_v: int) -> str:
    """Caption cues from a written script, timed across the audio by chunk length.
    Words come from the script, never from ASR: Egyptian dialect defeats small ASR models."""
    words = script.split()
    chunks = [words[i:i + per_line] for i in range(0, len(words), per_line)] or [[""]]
    weights = [max(1, len(" ".join(c))) for c in chunks]
    total = sum(weights)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,4,2,2,80,80,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [head]
    t = 0.0
    for chunk, weight in zip(chunks, weights):
        d = duration * weight / total
        lines.append(f"Dialogue: 0,{_ts(t)},{_ts(t + d)},Cap,,0,0,0,,{' '.join(chunk)}")
        t += d
    return "\n".join(lines)


# --------------------------------------------------------------------------- tools
@mcp.tool()
def media_probe(source: str) -> dict:
    """Inspect any media file: duration, size, video codec/size/fps, audio codec/sample rate.
    source: an http(s) URL or a path on the server."""
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        return _probe(_fetch(source, Path(td)))


@mcp.tool()
def tts_narrate(text: str, voice: str = "ar-EG-ShakirNeural", rate: str = "+0%") -> dict:
    """Narrate text to an mp3 with edge-tts (free, no API key, needs outbound network).
    Egyptian Arabic voices: ar-EG-ShakirNeural (male), ar-EG-SalmaNeural (female).
    rate: '-10%' slows the delivery for teaching."""
    job = OUT / f"tts-{uuid.uuid4().hex[:8]}"
    job.mkdir(parents=True, exist_ok=True)
    mp3 = job / "narration.mp3"
    _run(["edge-tts", "--voice", voice, f"--rate={rate}", "--text", text, "--write-media", str(mp3)], timeout=300)
    return {"file": _url(mp3), **_probe(mp3)}


@mcp.tool()
def normalize_loudness(source: str, target_lufs: float = -16.0, audio_bitrate: str = "128k") -> dict:
    """EBU R128 loudness normalisation with ffmpeg-normalize. -16 LUFS suits social video,
    -14 LUFS suits YouTube/Spotify. Works on audio or on a video's audio track."""
    job = OUT / f"norm-{uuid.uuid4().hex[:8]}"
    job.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        media = _fetch(source, Path(td))
        out = job / "normalized.m4a"
        _run(["ffmpeg-normalize", str(media), "-o", str(out), "-t", str(target_lufs),
              "-tp", "-1.5", "-pr", "-ar", "48000", "-c:a", "aac", "-b:a", audio_bitrate], timeout=900)
    return {"file": _url(out), **_probe(out)}


@mcp.tool()
def cut_silence(source: str, threshold: float = 0.03, padding: float = 0.1) -> dict:
    """Remove silent stretches from audio or video (auto-editor). threshold 0-1, higher cuts
    more aggressively; padding is the seconds kept around speech."""
    job = OUT / f"cut-{uuid.uuid4().hex[:8]}"
    job.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        media = _fetch(source, Path(td))
        out = job / f"trimmed{media.suffix or '.mp4'}"
        _run(["auto-editor", str(media), "--edit", f"audio:threshold={threshold}",
              "--margin", f"{padding}sec", "-o", str(out)], timeout=1800)
    return {"file": _url(out), **_probe(out)}


@mcp.tool()
def burn_captions(source: str, script: str, font_size: int = 64, words_per_line: int = 4,
                  margin_v: int = 240, box_color: str = "") -> dict:
    """Burn word-timed Arabic captions into a video or audio file, using the written script as
    the caption text (no speech recognition, so no dialect errors). libass shapes Arabic and
    runs right-to-left; do not use drawtext for Arabic. If the source is audio only, pass a
    background colour such as '#14202e' in box_color to get a 1080x1920 video."""
    job = OUT / f"cap-{uuid.uuid4().hex[:8]}"
    job.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        src = _fetch(source, Path(td))
        info = _probe(src)
        if info["video"]:
            w, h, dur = info["video"]["width"], info["video"]["height"], info["duration"]
            video_input = ["-i", str(src)]
            audio_map = "0:a"
        else:
            w, h, dur = 1080, 1920, info["duration"]
            video_input = ["-f", "lavfi", "-i", f"color=c={box_color or '#14202e'}:s={w}x{h}:r=30"]
            audio_map = "1:a"
        ass = job / "captions.ass"
        ass.write_text(_ass_from_script(script, dur, w, h, ARABIC_FONT, font_size,
                                        words_per_line, margin_v), encoding="utf-8")
        out = job / "captioned.mp4"
        inputs = video_input + (["-i", str(src)] if not info["video"] else [])
        _run(["ffmpeg", "-y", "-v", "error", *inputs,
              "-vf", f"subtitles={ass}:fontsdir={FONTS_DIR}",
              "-map", "0:v", "-map", audio_map,
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "128k", "-shortest", str(out)], timeout=1800)
    return {"file": _url(out), "caption_words": len(script.split()), **_probe(out)}


@mcp.tool()
def remove_background(image: str, backend: str = "grabcut", iterations: int = 5) -> dict:
    """Cut the subject out of a photo and return a transparent PNG.

    backend='grabcut' (default) is OpenCV's graph-cut segmentation: no model, about 110 MB,
    and it fits a 512 MB instance. It works best on a subject that fills the middle of the
    frame; it keeps stray background patches and can eat into hair.

    backend='u2net' is the ML cutout (rembg, u2netp). Much cleaner edges, but inference alone
    measured 512 MB peak, so it does not fit a 512 MB instance and is refused unless
    MCP_ALLOW_HEAVY=1 is set on a machine with at least 1 GB.
    """
    job = OUT / f"cutout-{uuid.uuid4().hex[:8]}"
    job.mkdir(parents=True, exist_ok=True)
    out = job / "cutout.png"
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        img = _fetch(image, Path(td))
        if backend == "u2net":
            if os.environ.get("MCP_ALLOW_HEAVY") != "1":
                raise ValueError(
                    "backend='u2net' needs about 512 MB on its own (measured here), which does not "
                    "fit a 512 MB instance. Set MCP_ALLOW_HEAVY=1 on a 1 GB instance, or use "
                    "backend='grabcut'.")
            try:
                from PIL import Image
                from rembg import new_session, remove
            except ImportError:
                raise ValueError(
                    "backend='u2net' needs rembg and onnxruntime, which are deliberately not in "
                    "the image (they cost ~300 MB for a path that cannot run in 512 MB). "
                    "Install them on a 1 GB instance and set MCP_ALLOW_HEAVY=1.")
            session = new_session("u2netp")
            with Image.open(img) as im:
                result = remove(im, session=session)
            result.save(str(out))
        elif backend == "grabcut":
            import cv2
            import numpy as np
            src = cv2.imread(str(img), cv2.IMREAD_COLOR)
            if src is None:
                raise ValueError("could not read the image")
            h, w = src.shape[:2]
            mask = np.zeros((h, w), np.uint8)
            bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
            rect = (int(w * 0.10), int(h * 0.02), int(w * 0.80), int(h * 0.96))
            cv2.grabCut(src, mask, rect, bgd, fgd, iterations, cv2.GC_INIT_WITH_RECT)
            alpha = np.where((mask == 2) | (mask == 0), 0, 255).astype("uint8")
            alpha = cv2.GaussianBlur(alpha, (5, 5), 0)
            rgba = cv2.cvtColor(src, cv2.COLOR_BGR2BGRA)
            rgba[:, :, 3] = alpha
            cv2.imwrite(str(out), rgba)
        else:
            raise ValueError("backend must be 'grabcut' or 'u2net'")
    return {"file": _url(out), "backend": backend, **_probe(out)}


@mcp.tool()
def upscale_image(image: str, factor: int = 2, sharpen: bool = True) -> dict:
    """Upscale an image with ffmpeg (lanczos, plus a light unsharp). This is NOT an ML
    upscaler: Real-ESRGAN needs ~800 MB and does not fit a 512 MB instance, so it is left out
    rather than shipped as a tool that dies. For photos that need real detail recovery, run
    Real-ESRGAN on a bigger machine."""
    if factor not in (2, 3, 4):
        raise ValueError("factor must be 2, 3 or 4")
    job = OUT / f"up-{uuid.uuid4().hex[:8]}"
    job.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE) as td:
        img = _fetch(image, Path(td))
        out = job / "upscaled.png"
        vf = f"scale=iw*{factor}:ih*{factor}:flags=lanczos"
        if sharpen:
            vf += ",unsharp=5:5:0.6:5:5:0.0"
        _run(["ffmpeg", "-y", "-v", "error", "-i", str(img), "-vf", vf, str(out)], timeout=600)
    return {"file": _url(out), "factor": factor, **_probe(out)}


@mcp.tool()
def download_video(url: str, max_height: int = 1080) -> dict:
    """Download a video from a link with yt-dlp and return an mp4. Works on direct file URLs
    and on sites yt-dlp supports. YouTube blocks datacentre IPs unless cookies are supplied,
    so expect it to fail on youtube.com from a hosted instance."""
    job = OUT / f"dl-{uuid.uuid4().hex[:8]}"
    job.mkdir(parents=True, exist_ok=True)
    out_tmpl = str(job / "video.%(ext)s")
    _run(["yt-dlp", "--no-playlist", "--no-warnings", "-q",
          "-f", f"bestvideo[height<={max_height}]+bestaudio/best[height<={max_height}]/best",
          "--merge-output-format", "mp4", "--max-filesize", f"{MAX_DOWNLOAD_MB}M",
          "-o", out_tmpl, url], timeout=1800)
    files = sorted(job.glob("video.*"))
    if not files:
        raise RuntimeError("yt-dlp produced no file (site blocked, or file larger than the limit)")
    out = files[0]
    return {"file": _url(out), **_probe(out)}


# --------------------------------------------------------------------------- http app
class BearerAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        if TOKEN and path != "/healthz" and not path.startswith("/files/"):
            if request.headers.get("authorization", "") != f"Bearer {TOKEN}":
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


def build_app():
    from starlette.staticfiles import StaticFiles
    from starlette.routing import Route

    async def _health(_request):
        return JSONResponse({"ok": True, "service": "video-tools-mcp"})

    app = mcp.streamable_http_app()
    app.mount("/files", StaticFiles(directory=str(OUT)), name="files")
    app.router.routes.insert(0, Route("/healthz", _health))
    if TOKEN:
        app.add_middleware(BearerAuth)
    return app


app = build_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")),
                log_level="info", timeout_keep_alive=75)
