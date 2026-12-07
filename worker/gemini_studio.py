import base64
import html
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
CHAT_MODEL = os.environ.get("GEMINI_CHAT_MODEL", "gemini-3.8-flash")
PRO_MODEL = os.environ.get("GEMINI_PRO_MODEL", "gemini-4-hydrogen")
TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
IMAGE_MODEL = os.environ.get("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image")

OFFICIAL_VOICES = [
    "Leda", "Aoede", "Puck", "Zephyr", "Kore", "Fenrir", "Charon", "Orus",
    "Autonoe", "Callirrhoe", "Despina", "Enceladus", "Erinome", "Gacrux",
    "Iapetus", "Laomedeia", "Pulcherrima", "Rasalgethi", "Schedar", "Sulafat",
]


def _api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    return key


def _post_gemini(model: str, payload: dict, timeout: int = 120) -> dict:
    url = f"{GEMINI_BASE}/{model}:generateContent?key={_api_key()}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Gemini {model} HTTP {e.code}: {body[:400]}")


def _extract_text(res: dict) -> str:
    cands = res.get("candidates") or []
    if not cands:
        return ""
    parts = cands[0].get("content", {}).get("parts") or []
    return "".join(p.get("text", "") for p in parts if "text" in p).strip()


def analyze_and_chat(text: str, media_path: str = "", mime_type: str = "", system_hint: str = "") -> str:
    parts = []
    if media_path and os.path.exists(media_path):
        with open(media_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        parts.append({"inlineData": {"mimeType": mime_type or "application/octet-stream", "data": b64}})
    if text:
        parts.append({"text": text})
    if not parts:
        parts.append({"text": "Hi"})

    sys_prompt = system_hint or (
        "You are Nexus AI Studio on WhatsApp, built for Sri Lankan users. "
        "Reply naturally in crisp Sinhala or English matching the user's language. "
        "Be warm, concise, and helpful."
    )
    payload = {
        "systemInstruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
    }
    try:
        return _extract_text(_post_gemini(CHAT_MODEL, payload))
    except Exception:
        return _extract_text(_post_gemini("gemini-2.5-flash", payload))


def detect_intent(text: str, media_type: str = "", file_name: str = "") -> dict:
    prompt = f"""Classify the user's WhatsApp message into ONE JSON object (no markdown fences).
Message text: {json.dumps(text)}
Attached media_type: {json.dumps(media_type)}
Attached file_name: {json.dumps(file_name)}

Actions:
- "movie_request": user asks for a movie or TV series (e.g. "inception deepan", "breaking bad S2 E1", "film ekak ona"). Extract "query", optional "quality" ("480p"/"720p"/"1080p").
- "translate_sub": attached .srt/.vtt/.ass/.zip OR user asks to translate subtitles to Sinhala. Extract "query" if movie name given.
- "create_pdf": user asks to convert attached photo(s) or text notes into a PDF.
- "sound_studio": user wants to add meme/YouTube music/sound effect to a photo/sticker/video. Extract "sound_query".
- "video_mute": user wants to mute/remove audio from attached video.
- "video_dub": user wants AI voiceover/dubbing/singing/rap on attached video or audio. Extract "dub_prompt".
- "social_download": message contains TikTok/Instagram/Facebook/YouTube/X/Reddit video link. Extract "url" and "audio_only" (bool).
- "image_edit": user wants to generate a logo/image/poster or edit an attached photo. Extract "image_prompt".
- "voice_reply": user asks for a voice note, singing, or rap (or sent an audio voice note asking a question). Extract "voice" (default "Leda").
- "chat": normal conversation, sticker/photo vision question, weather, news, past papers, etc.

Return ONLY valid JSON: {{"action": "...", "query": "...", "quality": "720p", "url": "...", "audio_only": false, "sound_query": "...", "dub_prompt": "...", "image_prompt": "...", "voice": "Leda"}}"""

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    try:
        raw = _extract_text(_post_gemini(CHAT_MODEL, payload))
        return json.loads(raw)
    except Exception:
        return {"action": "chat"}


def generate_tts_ogg(text: str, voice_name: str = "Leda", out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    if voice_name not in OFFICIAL_VOICES:
        voice_name = "Leda"

    payload = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": voice_name}
                }
            },
        },
    }
    res = _post_gemini(TTS_MODEL, payload, timeout=120)
    cands = res.get("candidates") or []
    audio_b64 = None
    for p in cands[0].get("content", {}).get("parts", []):
        inline = p.get("inlineData") or {}
        if inline.get("data"):
            audio_b64 = inline["data"]
            break
    if not audio_b64:
        raise RuntimeError(f"TTS returned no audio data: {res}")

    pcm_bytes = base64.b64decode(audio_b64)
    fd, ogg_path = tempfile.mkstemp(prefix="tts_", suffix=".ogg", dir=out_dir)
    os.close(fd)

    proc = subprocess.run(
        [
            "ffmpeg", "-y", "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", "pipe:0",
            "-c:a", "libopus", "-b:a", "32k", ogg_path,
        ],
        input=pcm_bytes,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg TTS encode failed: {proc.stderr.decode(errors='ignore')[-300:]}")
    return ogg_path


def generate_or_edit_image(prompt: str, input_image_path: str = "", out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    parts = []
    if input_image_path and os.path.exists(input_image_path):
        with open(input_image_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        parts.append({"inlineData": {"mimeType": "image/jpeg", "data": b64}})
    parts.append({"text": prompt})

    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
    }
    res = _post_gemini(IMAGE_MODEL, payload, timeout=120)
    for p in (res.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
        inline = p.get("inlineData") or {}
        if inline.get("data"):
            fd, img_path = tempfile.mkstemp(prefix="img_", suffix=".png", dir=out_dir)
            os.close(fd)
            with open(img_path, "wb") as f:
                f.write(base64.b64decode(inline["data"]))
            return img_path
    raise RuntimeError("Image model did not return an image.")


def translate_subtitle_file(sub_path: str, out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    raw_text = ""
    base_name = os.path.basename(sub_path)

    if sub_path.lower().endswith(".zip"):
        with zipfile.ZipFile(sub_path, "r") as zf:
            sub_names = [n for n in zf.namelist() if n.lower().endswith((".srt", ".vtt", ".ass"))]
            if not sub_names:
                raise RuntimeError("No .srt/.vtt/.ass file found inside ZIP.")
            base_name = os.path.basename(sub_names[0])
            raw_text = zf.read(sub_names[0]).decode("utf-8", errors="replace")
    else:
        with open(sub_path, "r", encoding="utf-8", errors="replace") as f:
            raw_text = f.read()

    # Parse SRT/VTT cue blocks preserving exact timestamps
    blocks = re.split(r"\r?\n\r?\n+", raw_text.strip())
    parsed = []
    for b in blocks:
        lines = b.splitlines()
        ts_idx = next((i for i, l in enumerate(lines) if "-->" in l), -1)
        if ts_idx >= 0:
            header = "\n".join(lines[: ts_idx + 1])
            body = "\n".join(lines[ts_idx + 1 :]).strip()
            parsed.append((header, body))
        else:
            parsed.append((b, ""))

    def translate_batch(batch_items):
        numbered = "\n".join(f"[{idx}] {txt}" for idx, txt in batch_items)
        prompt = (
            "Translate each numbered subtitle line into natural spoken Sinhala (casual conversational Sinhala). "
            "Keep [index] prefixes exact. Output ONLY the translated [index] lines:\n\n" + numbered
        )
        out = _extract_text(_post_gemini(CHAT_MODEL, {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}))
        mapped = {}
        for m in re.finditer(r"^\[(\d+)\]\s*(.+)$", out, re.M):
            mapped[int(m.group(1))] = m.group(2).strip()
        return mapped

    trans_targets = [(i, body) for i, (_, body) in enumerate(parsed) if body]
    translated = {}
    batches = [trans_targets[i : i + 35] for i in range(0, len(trans_targets), 35)]
    with ThreadPoolExecutor(max_workers=4) as ex:
        for res_map in ex.map(translate_batch, batches):
            translated.update(res_map)

    out_blocks = []
    for i, (header, body) in enumerate(parsed):
        if body:
            out_blocks.append(f"{header}\n{translated.get(i, body)}")
        else:
            out_blocks.append(header)

    out_name = os.path.splitext(base_name)[0] + "_sinhala.srt"
    out_path = os.path.join(out_dir, out_name)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n\n".join(out_blocks) + "\n")
    return out_path


def create_unicode_pdf(text_note: str = "", image_paths: list = None, out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    from weasyprint import HTML

    img_tags = []
    for p in (image_paths or []):
        if os.path.exists(p):
            img_tags.append(f'<div class="page-img"><img src="file://{p}" /></div>')

    safe_text = html.escape(text_note).replace("\n", "<br/>") if text_note else ""
    doc_html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8" />
<style>
  @page {{ size: A4; margin: 18mm; }}
  body {{ font-family: "Noto Sans Sinhala", "Noto Sans", sans-serif; font-size: 13pt; line-height: 1.65; color: #111; }}
  .note {{ white-space: pre-wrap; margin-bottom: 18px; }}
  .page-img {{ text-align: center; page-break-inside: avoid; margin-bottom: 14px; }}
  img {{ max-width: 100%; max-height: 240mm; border-radius: 6px; }}
</style></head><body>
{f'<div class="note">{safe_text}</div>' if safe_text else ''}
{''.join(img_tags)}
</body></html>"""

    fd, pdf_path = tempfile.mkstemp(prefix="nexus_doc_", suffix=".pdf", dir=out_dir)
    os.close(fd)
    HTML(string=doc_html).write_pdf(pdf_path)
    return pdf_path


def mute_video(video_path: str, out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    fd, out_path = tempfile.mkstemp(prefix="muted_", suffix=".mp4", dir=out_dir)
    os.close(fd)
    subprocess.run(["ffmpeg", "-y", "-i", video_path, "-an", "-c:v", "copy", out_path], check=True, capture_output=True)
    return out_path


def sound_studio_merge(media_path: str, media_type: str, sound_query: str, out_dir: str = "/tmp/wa_media") -> tuple:
    os.makedirs(out_dir, exist_ok=True)
    fd, aud_path = tempfile.mkstemp(prefix="yt_sfx_", suffix=".m4a", dir=out_dir)
    os.close(fd)
    os.remove(aud_path)
    subprocess.run(
        ["yt-dlp", "-f", "bestaudio", "-x", "--audio-format", "m4a", "--download-sections", "*0:00-0:15", "-o", aud_path, f"ytsearch1:{sound_query}"],
        check=True,
        capture_output=True,
    )
    if media_type == "video":
        fd2, out_vid = tempfile.mkstemp(prefix="sfx_vid_", suffix=".mp4", dir=out_dir)
        os.close(fd2)
        subprocess.run(
            ["ffmpeg", "-y", "-i", media_path, "-i", aud_path, "-c:v", "copy", "-map", "0:v:0", "-map", "1:a:0", "-shortest", out_vid],
            check=True,
            capture_output=True,
        )
        os.remove(aud_path)
        return "video", out_vid
    if media_type in ("image", "sticker"):
        fd2, out_vid = tempfile.mkstemp(prefix="sfx_pic_", suffix=".mp4", dir=out_dir)
        os.close(fd2)
        subprocess.run(
            ["ffmpeg", "-y", "-loop", "1", "-i", media_path, "-i", aud_path, "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-shortest", out_vid],
            check=True,
            capture_output=True,
        )
        os.remove(aud_path)
        return "video", out_vid
    # Otherwise convert to voice note
    fd2, out_ogg = tempfile.mkstemp(prefix="sfx_voice_", suffix=".ogg", dir=out_dir)
    os.close(fd2)
    subprocess.run(["ffmpeg", "-y", "-i", aud_path, "-c:a", "libopus", "-b:a", "48k", out_ogg], check=True, capture_output=True)
    os.remove(aud_path)
    return "voice", out_ogg


def download_social(url: str, audio_only: bool = False, out_dir: str = "/tmp/wa_media") -> tuple:
    os.makedirs(out_dir, exist_ok=True)
    tmpl = os.path.join(out_dir, "dl_%(id)s.%(ext)s")
    if audio_only:
        subprocess.run(["yt-dlp", "-x", "--audio-format", "mp3", "-o", tmpl, url], check=True, capture_output=True)
        files = sorted([os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith("dl_")], key=os.path.getmtime, reverse=True)
        return "document", files[0]
    subprocess.run(["yt-dlp", "-f", "best[ext=mp4][filesize<60M]/best[ext=mp4]/best", "--merge-output-format", "mp4", "-o", tmpl, url], check=True, capture_output=True)
    files = sorted([os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith("dl_")], key=os.path.getmtime, reverse=True)
    return "video", files[0]
