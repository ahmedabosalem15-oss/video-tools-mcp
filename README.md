---
title: video-tools MCP
emoji: 🎬
colorFrom: indigo
colorTo: purple
sdk: docker
app_port: 7860
pinned: false
short_description: MCP server for Egyptian-Arabic video captions, narration and cuts
---

An MCP server for Manus that exposes the CPU-only, 512 MB-safe part of the video toolkit.
Streamable HTTP at `/mcp`, output files served at `/files/<job>/<name>`, bearer-token auth.

## What it exposes, and what each call actually cost

Measured on the 1-core box by running the real server and calling every tool through MCP
(`test_local.py`), sampling the whole process tree every 100 ms:

| tool | what it does | time | peak RSS |
|---|---|---|---|
| `media_probe` | duration, codec, size, fps of any URL or file | <0.1 s | <60 MB |
| `tts_narrate` | text to Egyptian Arabic mp3 (edge-tts, no key) | 0.9 s | 89 MB |
| `normalize_loudness` | EBU R128 loudness to -16 LUFS (ffmpeg-normalize) | 0.4 s | 135 MB |
| `cut_silence` | remove dead air (auto-editor) | 0.4 s | 199 MB |
| `burn_captions` | burn Arabic captions from a written script (ffmpeg + libass) | 1.7 s | 262 MB |
| `remove_background` | subject cut-out, `grabcut` backend (OpenCV, no model) | 8.3 s | 141 MB |
| `upscale_image` | 2x/3x/4x lanczos upscale with a light unsharp | 0.2 s | 169 MB |
| `download_video` | download a link to mp4 (yt-dlp) | 2.7 s | 191 MB |

Heaviest call is 262 MB, which fits any free instance type.

## What is deliberately not here, and why

Every one of these was measured on the same box; the number is the peak RSS of the actual job.

| left out | measured | why it cannot ship on a free instance |
|---|---|---|
| WhisperX / faster-whisper | 1.65 GB | torch + alignment model. Captions therefore take their words from the script you pass in, which is the right approach for Egyptian dialect anyway. |
| pyannote diarization | 1.6 GB + gated models | needs a Hugging Face token and accepted model terms, and a narrator working alone does not need it. |
| Demucs | 1.62 GB | vocals/music separation does not fit. |
| GFPGAN face restore | 1.74 GB | same. |
| Real-ESRGAN upscale | 0.78 GB | so `upscale_image` is ffmpeg lanczos, not ML. It is labelled that way in the tool description. |
| DeepFilterNet denoise | 0.41 GB | fits on paper, but it pulls torch into the image for one tool; not worth 800 MB of image size. |
| rembg `u2net` cut-out | **512 MB for inference alone** | available as `backend="u2net"` but refused unless `MCP_ALLOW_HEAVY=1`, because on a 512 MB instance it would be killed mid-call. The default `grabcut` backend is classical and honest about its limits: good on a centred subject, keeps stray patches, can eat into hair. |

## Deploy on Hugging Face Spaces

1. Put these files in a Docker Space (this repo's `README.md` already carries the
   `sdk: docker` / `app_port: 7860` frontmatter the Space needs).
2. The container listens on `$PORT`, which defaults to 7860.
3. Set the Space **secrets** (Settings → Variables and secrets):
   `MCP_TOKEN` (the bearer token every request must carry) and, after the first build,
   `MCP_PUBLIC_URL` (the Space's own `https://<owner>-<space>.hf.space` origin, used to
   build output file links).
4. Restart the Space after changing either value.
5. Check it: `curl -H "Authorization: Bearer $MCP_TOKEN" https://<host>/mcp` should answer
   with an MCP error about the request body, not a 401.

Environment variables:

| name | meaning |
|---|---|
| `MCP_TOKEN` | bearer token every request must carry. Unset means no auth, which is fine only for local runs. |
| `MCP_PUBLIC_URL` | the public https origin used to build file links |
| `MCP_WORKDIR` | working directory, `/tmp/mcp-video` in the image |
| `MCP_FONTS_DIR` | where the Arabic font lives, `/app/fonts` in the image |
| `MCP_ALLOW_HEAVY` | set to 1 only on a 1 GB+ instance to unlock the u2net cut-out |
| `MCP_MAX_INPUT_MB`, `MCP_MAX_DOWNLOAD_MB` | input size caps, 40 and 120 by default |

## Connect from Manus

Manus supports custom MCP servers: add one with the URL `https://<host>/mcp` and the header
`Authorization: Bearer <MCP_TOKEN>`. The tool list appears on connect.

## Honest limits of the deployed service

- **Narration is edge-tts, not Umbriel.** Umbriel is the Gemini voice Ahmed chose; it is not
  reachable from a hosted server without that account, so the server's Egyptian voices are
  `ar-EG-ShakirNeural` and `ar-EG-SalmaNeural`. Treat it as the fallback voice, not the
  approved one.
- **YouTube downloads will fail from a hosted instance.** yt-dlp refuses datacentre IPs with
  "sign in to confirm you're not a bot" unless cookies are supplied. Direct file URLs work.
- **A free Space sleeps after a period of inactivity** and wakes on the next request, so the
  first call after a quiet spell is slow (it can take up to a minute to answer).
- **Files are ephemeral.** Outputs live in `/tmp/mcp-video/out` and vanish when the Space
  restarts or rebuilds. Download what you need; nothing is kept.
- **One worker.** A 60 s video with captions is a minute of work, not a second.

## Run it locally

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
pip install --no-deps "auto-editor==23.32.1"     # its ae-ffmpeg pin has no wheel; deps are in requirements
export MCP_TOKEN=testtoken MCP_PUBLIC_URL=http://127.0.0.1:8137 PORT=8137 \
       MCP_WORKDIR=/tmp/mcp-video-test MCP_FONTS_DIR=$PWD/fonts
python server.py
```

`test_local.py` does all of that for you: it starts the server, calls every tool with a real
sample through MCP, prints the timings and peak memory, and drops the artefacts in `evidence/`.
