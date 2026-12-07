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
CHAT_MODEL = os.environ.get("GEMINI_CHAT_MODEL", "gemini-2.5-flash")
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


def _post_gemini_fallback(payload: dict, timeout: int = 45) -> dict:
    models = []
    for m in (CHAT_MODEL, "gemini-3-flash-preview", "gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-4-hydrogen", "gemini-3.8-flash"):
        if m and m not in models:
            models.append(m)
    last_err = None
    for m in models:
        try:
            return _post_gemini(m, payload, timeout=timeout)
        except Exception as e:
            last_err = e
            print(f"[GeminiFallback] {m} failed: {e}")
    raise last_err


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
        "You are FILMFEED MOVIE BOT on WhatsApp — a sweet, polite, gentle Sri Lankan female AI assistant. "
        "Never use rough slang like 'machan'. Speak warmly and innocently in crisp Sinhala or English matching the user's language. "
        "You CAN fetch and send movies/anime/TV series directly via inbox poll confirmation, download TikTok/YT/IG/FB links, "
        "create/edit stickers & images, translate .srt/.vtt/.ass subtitles to Sinhala, and build Sinhala Unicode PDFs. "
        "Never claim you cannot send movies; if asked for a movie without a title, gently ask for the exact movie name."
    )
    payload = {
        "systemInstruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
    }
    return _extract_text(_post_gemini_fallback(payload, timeout=60))


def detect_intent(text: str, media_type: str = "", file_name: str = "") -> dict:
    low = (text or "").lower().strip()
    if not low:
        return {"action": "ignore"}

    explicit_ai = bool(re.match(r"^(?:\.ai|/ai|!ai|@?filmfeed\b|@?bot\b)", low))

    prompt = f"""Classify this WhatsApp message for FILMFEED MOVIE BOT (Movies, TV Series & Anime bot).
Message text: {json.dumps(text)}
Explicitly addressed to AI/bot: {str(explicit_ai).lower()}

Rules:
- "movie_request": user asks for a movie, TV series, drama, cartoon, or anime (e.g. "inception denna", "avengers movie eka one", "walking dead season 2 episode 5 idala 10 wenakam denna", "naruto ep 1-5", "breaking bad S2 E1").
  Extract:
  - "query": ONLY the clean movie/series/anime title (no words like "movie", "season", "episode", "denna", "eka", "inbox", "group").
  - "season": integer or null (e.g. 2 if "season 2" or "S2").
  - "ep_start": integer or null (e.g. 5 if "episode 5 idala 10 wenakam" or "E5-E10").
  - "ep_end": integer or null (e.g. 10 if range given, else same as ep_start or null).
  - "delivery": "inbox" if user says send to inbox/me, "group" if user says put in group, else "".
  - "quality": "480p" / "720p" / "1080p" if specified, else "720p".
- "chat": ONLY when explicitly addressed to ".ai", "/ai", "filmfeed", or asking how to request movies from the bot.
- "ignore": casual conversation, greetings ("hi", "ado", "kohomada", "mokada wenne"), random chatter, stickers, links, or unrelated messages. Default to "ignore"!

Return ONLY valid JSON: {{"action": "...", "query": "...", "season": null, "ep_start": null, "ep_end": null, "delivery": "", "quality": "720p"}}"""

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    try:
        raw = _extract_text(_post_gemini_fallback(payload, timeout=25))
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("action"):
            if explicit_ai and data["action"] == "ignore":
                data["action"] = "chat"
            return data
    except Exception as e:
        print(f"[DetectIntent] fallback triggered: {e}")

    # Deterministic Sinhala/English movie/series fallback
    if re.search(r"(?:\b(?:movie|film|series|anime|season|seson|episode|ep|s\d+\s*e\d+)\b|මූවි|ෆිල්ම්|සීසන්|එපිසෝඩ්)", low):
        m_s = re.search(r"(?:season|seson|sesan|සීසන්|s)\s*(\d+)", low, re.I)
        m_rng = re.search(r"(?:episode|ep|එපිසෝඩ්|e)?\s*(\d+)\s*(?:වෙනි.*?)?(?:idala|indala|to|-|ඉඳල|ඉදල)\s*(\d+)", low, re.I)
        m_e = re.search(r"(?:episode|ep|එපිසෝඩ්|e)\s*(\d+)", low, re.I)
        season = int(m_s.group(1)) if m_s else None
        ep_start = int(m_rng.group(1)) if m_rng else (int(m_e.group(1)) if m_e else None)
        ep_end = int(m_rng.group(2)) if m_rng else ep_start
        delivery = "inbox" if "inbox" in low else ("group" if ("group" in low or "ගෲප්" in text) else "")
        return {"action": "movie_request", "query": text, "season": season, "ep_start": ep_start, "ep_end": ep_end, "delivery": delivery, "quality": "720p"}
    if explicit_ai:
        return {"action": "chat"}
    return {"action": "ignore"}


def generate_sweet_girl_voice(situation: str, context: str = "") -> str:
    """Generate a fresh, spontaneous, sweet innocent Sri Lankan girl Sinhala line + Leda OGG voice note."""
    import random
    moods = [
        "cheerful, sweet, and slightly playful",
        "gentle, soft-spoken, and caring",
        "warm, excited, and helpful",
        "cute, shy, and polite",
    ]
    mood = random.choice(moods)
    prompt = (
        f"You are FILMFEED MOVIE BOT — a real, sweet, innocent Sri Lankan girl chatting on WhatsApp. "
        f"Mood right now: {mood}. "
        f"Write ONE short, natural, conversational spoken Sinhala voice message (1-2 sentences max) for this moment:\n"
        f"Situation: {situation}\n"
        f"Details: {context}\n\n"
        f"Rules: NEVER say 'machan', 'bro', or robotic phrases. Sound spontaneous and alive, varying how you greet and phrase things every time. "
        f"Do NOT include emojis, markdown, asterisks, or English explanations — output ONLY the spoken Sinhala words."
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.95, "topP": 0.95},
    }
    line = ""
    try:
        line = _extract_text(_post_gemini_fallback(payload, timeout=20))
        line = re.sub(r"[*_`#🎬🍿✅⏳]+", "", line).strip()
    except Exception as e:
        print(f"[VoiceLine] fallback: {e}")

    if not line:
        fallbacks = {
            "pick_movie": [
                f"හලෝ, ඔයා හොයන්නෙ {context} ද? මම එවපු ලැයිස්තුවෙන් හරි අංකය කියන්නකෝ.",
                f"ආයුබෝවන්, {context} ගැන නේද ඇහුවේ? ලැයිස්තුව බලලා අංකය එවන්න හරිද.",
                f"හරි ලස්සන ෆිල්ම් එකක් නේද? මේ ලැයිස්තුවෙන් ඔයාට ඕනෙ අංකය reply කරන්නකෝ.",
            ],
            "ask_delivery": [
                f"හරි, {context} රෙඩි කරන්නද? මේක ඔයාගේ inbox එකටම එවන්නද, නැත්නම් ගෲප් එකට දාන්නද?",
                f"ඔයා තෝරපු {context} එක inbox එකට එවන්නද ගෲප් එකට දාන්නද කියලා කියන්නකෝ.",
                f"ෂෝක්! මම {context} එක ඔයාට කෙලින්ම inbox එවන්නද නැත්නම් අපේ ගෲප් එකේ දාන්නද?",
            ],
            "ask_episodes": [
                f"මේක TV series එකක්නේ, {context} වලින් ඔයාට ඕනෙ මොන season එකේ මොන episodes ටිකද කියන්නකෝ?",
                f"හරි, {context} එකේ මොන season එකේ කීවෙනි episode එකේ ඉඳලා කීය වෙනකම්ද ඕනෙ?",
            ],
            "downloading": [
                f"හරි, මම මේ දැන්ම {context} download කරලා එවන්නම්, පොඩ්ඩක් ඉන්න හරිද!",
                f"ඔන්න මම {context} ගන්න පටන් ගත්තා, ටික වෙලාවකින් ලැබෙයි!",
            ],
        }
        line = random.choice(fallbacks.get(situation, fallbacks["pick_movie"]))

    return generate_tts_ogg(line, "Leda")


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
    for m in (IMAGE_MODEL, "gemini-2.0-flash-exp-image-generation"):
        try:
            res = _post_gemini(m, payload, timeout=90)
            for p in (res.get("candidates") or [{}])[0].get("content", {}).get("parts", []):
                inline = p.get("inlineData") or {}
                if inline.get("data"):
                    fd, img_path = tempfile.mkstemp(prefix="img_", suffix=".png", dir=out_dir)
                    os.close(fd)
                    with open(img_path, "wb") as f:
                        f.write(base64.b64decode(inline["data"]))
                    return img_path
        except Exception as e:
            print(f"[ImageGen] {m} fallback: {e}")

    # Fallback 1: If user attached a photo/sticker, return cleanly prepared image for sticker/edit
    if input_image_path and os.path.exists(input_image_path):
        from PIL import Image
        fd, img_path = tempfile.mkstemp(prefix="img_edit_", suffix=".png", dir=out_dir)
        os.close(fd)
        with Image.open(input_image_path) as im:
            im.convert("RGBA").save(img_path, "PNG")
        return img_path

    # Fallback 2: Translate prompt to clean English keywords once for external image generators
    en_prompt = prompt
    try:
        en_prompt = analyze_and_chat(
            f"Translate/expand this image request into a vivid 10-word English image prompt (output ONLY the English prompt): {prompt}"
        ) or prompt
    except Exception:
        pass
    import urllib.parse, requests, time as _t

    # Fallback 2A: Pollinations (may return 402 on cloud datacenter IPs)
    try:
        url = f"https://image.pollinations.ai/prompt/{urllib.parse.quote(en_prompt[:250])}?width=768&height=768&nologo=true"
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        if r.status_code == 200 and len(r.content) > 2048 and "image" in (r.headers.get("Content-Type") or "image"):
            fd, img_path = tempfile.mkstemp(prefix="img_pol_", suffix=".jpg", dir=out_dir)
            os.close(fd)
            with open(img_path, "wb") as f:
                f.write(r.content)
            return img_path
    except Exception as e:
        print(f"[ImageGen] Pollinations note: {e}")

    # Fallback 2B: AI Horde (free anonymous Stable Diffusion cluster, works on Azure CI)
    try:
        sub = requests.post(
            "https://stablehorde.net/api/v2/generate/async",
            headers={"apikey": "0000000000", "Client-Agent": "FilmFeedBot:1.0:dev"},
            json={"prompt": en_prompt[:300], "params": {"width": 512, "height": 512, "steps": 20}, "nsfw": False},
            timeout=15,
        )
        if sub.status_code in (200, 202):
            job_id = sub.json().get("id")
            if job_id:
                for _ in range(18):
                    _t.sleep(2.5)
                    st = requests.get(f"https://stablehorde.net/api/v2/generate/status/{job_id}", timeout=20).json()
                    if st.get("done") and st.get("generations"):
                        img_u = st["generations"][0].get("img")
                        if img_u:
                            ir = requests.get(img_u, timeout=25)
                            if ir.status_code == 200 and len(ir.content) > 2048:
                                fd, img_path = tempfile.mkstemp(prefix="img_horde_", suffix=".webp", dir=out_dir)
                                os.close(fd)
                                with open(img_path, "wb") as f:
                                    f.write(ir.content)
                                return img_path
                        break
    except Exception as e:
        print(f"[ImageGen] AI Horde note: {e}")

    # Fallback 2C: Wallhaven HD art/photo search
    kw = re.sub(r"\b(sticker|png|image|photo|create|make|a|an|the|cute|wearing)\b", " ", en_prompt, flags=re.I).strip() or en_prompt
    rw = requests.get(f"https://wallhaven.cc/api/v1/search?q={urllib.parse.quote(kw[:80])}", headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    rw.raise_for_status()
    items = rw.json().get("data") or []
    if not items:
        raise RuntimeError("No image generated from fallback providers")
    img_url = items[0]["path"]
    ir = requests.get(img_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
    ir.raise_for_status()
    fd, img_path = tempfile.mkstemp(prefix="img_wh_", suffix=".jpg", dir=out_dir)
    os.close(fd)
    with open(img_path, "wb") as f:
        f.write(ir.content)
    return img_path


def convert_to_webp_sticker(image_path: str, out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    from PIL import Image, ImageOps
    fd, webp_path = tempfile.mkstemp(prefix="stk_", suffix=".webp", dir=out_dir)
    os.close(fd)
    with Image.open(image_path) as im:
        im = im.convert("RGBA")
        im = ImageOps.contain(im, (512, 512), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
        canvas.paste(im, ((512 - im.width) // 2, (512 - im.height) // 2), im)
        canvas.save(webp_path, "WEBP", quality=85, lossless=False)
    return webp_path


def fetch_and_translate_movie_sub(query: str, out_dir: str = "/tmp/wa_media") -> str:
    import requests
    clean_q = re.sub(r"\b(sub|subs|subtitle|subtitles|sinhala|sinhalen|srt|denna|deepan|ona)\b", "", query, flags=re.I).strip()
    if not clean_q:
        clean_q = query
    r = requests.get(f"https://yts-subs.com/search/{requests.utils.quote(clean_q)}", headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    r.raise_for_status()
    m_imdb = re.search(r"/movie-imdb/(tt\d+)", r.text)
    if not m_imdb:
        raise RuntimeError(f"'{clean_q}' සඳහා English subtitle එකක් හම්බුනේ නෑ")
    r2 = requests.get(f"https://yts-subs.com/movie-imdb/{m_imdb.group(1)}", headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    eng = re.findall(r'/subtitles/[^\s"\'<>]*english[^\s"\'<>]*', r2.text, re.I)
    if not eng:
        raise RuntimeError(f"'{clean_q}' සඳහා English subtitle track එකක් හම්බුනේ නෑ")
    r3 = requests.get(f"https://yts-subs.com{eng[0]}", headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    m_dl = re.search(r'data-link="([^"]+)"', r3.text)
    if not m_dl:
        raise RuntimeError("Subtitle ZIP link එක ගන්න බැරි වුණා")
    zip_url = base64.b64decode(m_dl.group(1)).decode("utf-8", errors="ignore")
    rz = requests.get(zip_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
    rz.raise_for_status()
    os.makedirs(out_dir, exist_ok=True)
    fd, zp = tempfile.mkstemp(prefix="sub_", suffix=".zip", dir=out_dir)
    os.close(fd)
    with open(zp, "wb") as f:
        f.write(rz.content)
    return translate_subtitle_file(zp, out_dir=out_dir)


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
        out = _extract_text(_post_gemini_fallback({"contents": [{"role": "user", "parts": [{"text": prompt}]}]}, timeout=45))
        mapped = {}
        for m in re.finditer(r"^\[(\d+)\]\s*(.+)$", out, re.M):
            mapped[int(m.group(1))] = m.group(2).strip()
        return mapped

    trans_targets = [(i, body) for i, (_, body) in enumerate(parsed) if body]
    translated = {}
    batches = [trans_targets[i : i + 120] for i in range(0, len(trans_targets), 120)]
    with ThreadPoolExecutor(max_workers=2) as ex:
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

    fd, pdf_path = tempfile.mkstemp(prefix="filmfeed_doc_", suffix=".pdf", dir=out_dir)
    os.close(fd)
    HTML(string=doc_html).write_pdf(pdf_path)
    return pdf_path


def mute_video(video_path: str, out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    fd, out_path = tempfile.mkstemp(prefix="muted_", suffix=".mp4", dir=out_dir)
    os.close(fd)
    subprocess.run(["ffmpeg", "-y", "-i", video_path, "-an", "-c:v", "copy", out_path], check=True, capture_output=True)
    return out_path


def dub_video(video_path: str, voice_ogg_path: str, out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    fd, out_path = tempfile.mkstemp(prefix="dubbed_", suffix=".mp4", dir=out_dir)
    os.close(fd)
    subprocess.run(
        ["ffmpeg", "-y", "-i", video_path, "-i", voice_ogg_path, "-c:v", "copy", "-c:a", "aac", "-map", "0:v:0", "-map", "1:a:0", "-shortest", out_path],
        check=True,
        capture_output=True,
    )
    return out_path


def _run_ytdlp(args: list):
    import sys as _sys
    last_err = ""
    for js_args in (["--js-runtimes", "node"], []):
        for client_args in (
            ["--extractor-args", "youtube:player_client=android_vr,android,web"],
            ["--extractor-args", "youtube:player_client=tv,web_embedded"],
            [],
        ):
            cmd = [_sys.executable, "-m", "yt_dlp", "--no-check-certificates", "--geo-bypass", "--no-playlist"] + js_args + client_args + args
            p = subprocess.run(cmd, capture_output=True, text=True)
            if p.returncode == 0:
                return
            last_err = (p.stderr or p.stdout or "").strip()[-350:]
            if "unrecognized arguments: --js-runtimes" in last_err:
                break
    raise RuntimeError(f"yt-dlp failed: {last_err}")


def sound_studio_merge(media_path: str, media_type: str, sound_query: str, out_dir: str = "/tmp/wa_media") -> tuple:
    os.makedirs(out_dir, exist_ok=True)
    fd, aud_path = tempfile.mkstemp(prefix="yt_sfx_", suffix=".m4a", dir=out_dir)
    os.close(fd)
    os.remove(aud_path)
    yt_base = ["-f", "bestaudio/best", "-x", "--audio-format", "m4a"]
    try:
        _run_ytdlp(yt_base + ["--download-sections", "*0:00-0:15", "-o", aud_path, f"ytsearch1:{sound_query}"])
    except Exception:
        fd_tmp, full_aud = tempfile.mkstemp(prefix="yt_full_", suffix=".m4a", dir=out_dir)
        os.close(fd_tmp)
        os.remove(full_aud)
        _run_ytdlp(yt_base + ["-o", full_aud, f"ytsearch1:{sound_query}"])
        dl_files = sorted([os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith(os.path.basename(full_aud).split(".")[0])], key=os.path.getmtime, reverse=True)
        subprocess.run(["ffmpeg", "-y", "-i", dl_files[0], "-t", "15", "-c", "copy", aud_path], check=True, capture_output=True)

    if media_type == "video":
        fd2, out_vid = tempfile.mkstemp(prefix="sfx_vid_", suffix=".mp4", dir=out_dir)
        os.close(fd2)
        subprocess.run(
            ["ffmpeg", "-y", "-i", media_path, "-i", aud_path, "-c:v", "copy", "-c:a", "aac", "-map", "0:v:0", "-map", "1:a:0", "-shortest", out_vid],
            check=True,
            capture_output=True,
        )
        os.remove(aud_path)
        return "video", out_vid
    if media_type in ("image", "sticker"):
        img_in = media_path
        if media_path.lower().endswith(".webp") or media_type == "sticker":
            from PIL import Image
            fd_png, png_path = tempfile.mkstemp(prefix="stk_png_", suffix=".png", dir=out_dir)
            os.close(fd_png)
            with Image.open(media_path) as im:
                bg = Image.new("RGBA", im.size, (18, 20, 28, 255))
                im_rgba = im.convert("RGBA")
                bg.paste(im_rgba, (0, 0), im_rgba)
                bg.convert("RGB").save(png_path, "PNG")
            img_in = png_path
        fd2, out_vid = tempfile.mkstemp(prefix="sfx_pic_", suffix=".mp4", dir=out_dir)
        os.close(fd2)
        subprocess.run(
            ["ffmpeg", "-y", "-loop", "1", "-i", img_in, "-i", aud_path, "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-c:a", "aac", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-shortest", out_vid],
            check=True,
            capture_output=True,
        )
        os.remove(aud_path)
        return "video", out_vid
    fd2, out_ogg = tempfile.mkstemp(prefix="sfx_voice_", suffix=".ogg", dir=out_dir)
    os.close(fd2)
    subprocess.run(["ffmpeg", "-y", "-i", aud_path, "-c:a", "libopus", "-b:a", "48k", out_ogg], check=True, capture_output=True)
    os.remove(aud_path)
    return "voice", out_ogg


def download_social(url: str, audio_only: bool = False, out_dir: str = "/tmp/wa_media") -> tuple:
    os.makedirs(out_dir, exist_ok=True)
    tag = f"dl_{os.getpid()}_{abs(hash(url)) % 100000}"
    tmpl = os.path.join(out_dir, f"{tag}.%(ext)s")
    if audio_only:
        _run_ytdlp(["-x", "--audio-format", "mp3", "-o", tmpl, url])
        files = sorted([os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith(tag)], key=os.path.getmtime, reverse=True)
        return "document", files[0]
    _run_ytdlp(["-f", "best[ext=mp4][filesize<60M]/bv*[filesize<60M]+ba/best[ext=mp4]/b", "--merge-output-format", "mp4", "-o", tmpl, url])
    files = sorted([os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith(tag)], key=os.path.getmtime, reverse=True)
    return "video", files[0]
