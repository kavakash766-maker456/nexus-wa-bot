import hashlib
import os
import re
import sys
import tempfile

import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "resolvers"))

import anime_resolver as anime_res
from cinesubz_scraper import CineSubzScraper
import resolver as legacy_resolver
import sinhalasub_resolver as ssub
import poster_styler


def search_movies(query: str, limit: int = 4):
    """Search CineSubz, Anime, SinhalaSub, and Baiscopes and return deduplicated candidates with metadata."""
    clean_q = re.sub(r"\b(movie|movies|film|films|eka|ekak|denna|deepan|danna|ona|one|mata|please|pls|download|sinhala|subtitles|subtitle|sub)\b", " ", query, flags=re.I)
    clean_q = re.sub(r"[මූවිෆිල්ම්එකදෙන්නඕනෙ]+", " ", clean_q).strip()
    clean_q = re.sub(r"\s+", " ", clean_q).strip()
    if len(clean_q) >= 2:
        query = clean_q

    results = []
    seen = set()

    def _add(item: dict):
        title = (item.get("title") or "").strip()
        url = (item.get("url") or "").strip()
        if not title or not url or url in seen or title.lower() == "movie":
            return
        seen.add(url)
        results.append(item)

    # 1. CineSubz Scraper (Primary)
    try:
        scraper = CineSubzScraper()
        for h in (scraper.search(query) or []):
            _add({
                "title": h.get("title") or "",
                "url": h.get("url") or "",
                "source": "cinesubz",
                "poster": h.get("poster") or "",
                "year": h.get("year") or "",
                "rating": h.get("rating") or "",
                "is_series": bool(h.get("is_series", False)),
            })
    except Exception as e:
        print(f"[MovieSearch] CineSubz note: {e}")

    # 2. Anime Scraper (when query matches anime or CineSubz has few hits)
    try:
        if len(results) < limit or any(k in query.lower() for k in ("anime", "naruto", "one piece", "bleach", "jujutsu", "demon slayer", "attack on titan", "dragon ball", "solo leveling")):
            for h in (anime_res.search_anime(query) or []):
                _add({
                    "title": h.get("title") or "",
                    "url": h.get("url") or h.get("slug") or "",
                    "source": "anime",
                    "poster": h.get("poster") or h.get("coverImage") or "",
                    "year": str(h.get("year") or ""),
                    "rating": h.get("rating") or "",
                    "is_series": True,
                })
    except Exception as e:
        print(f"[MovieSearch] Anime note: {e}")

    # 3. SinhalaSub Scraper
    try:
        for h in (ssub.search_sinhalasub(query) or []):
            _add({
                "title": h.get("title") or "",
                "url": h.get("url") or "",
                "source": "sinhalasub",
                "poster": h.get("poster") or "",
                "year": "",
                "rating": "",
            })
    except Exception as e:
        print(f"[MovieSearch] SinhalaSub note: {e}")

    # 4. Baiscopes Scraper
    try:
        for h in (legacy_resolver.search_baiscopes(query) or []):
            _add({
                "title": h.get("title") or "",
                "url": h.get("url") or "",
                "source": "baiscopes",
                "poster": h.get("poster") or "",
                "year": "",
                "rating": "",
            })
    except Exception as e:
        print(f"[MovieSearch] Baiscopes note: {e}")

    return results[:limit]


def poll_option_hash(option_text: str) -> str:
    return hashlib.sha256(option_text.encode("utf-8")).hexdigest()


def _download_poster(poster_url: str, out_dir: str) -> str:
    if not poster_url:
        return ""
    try:
        r = requests.get(poster_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
        if r.status_code == 200 and len(r.content) > 1024 and "image" in (r.headers.get("Content-Type") or "image"):
            fd, p = tempfile.mkstemp(prefix="poster_", suffix=".jpg", dir=out_dir)
            os.close(fd)
            with open(p, "wb") as f:
                f.write(r.content)
            return p
    except Exception as e:
        print(f"[PosterDL] Note: {e}")
    return ""


def _build_branded_poster(candidate: dict, resolved: dict, requester_name: str, out_dir: str) -> str:
    res_poster = resolved.get("poster") or ""
    if res_poster.startswith("data:"):
        res_poster = ""
    res_backdrop = resolved.get("backdrop") or ""
    if res_backdrop.startswith("data:"):
        res_backdrop = ""
    poster_url = res_poster or candidate.get("poster") or ""
    backdrop_url = res_backdrop or ""
    raw_poster = _download_poster(poster_url, out_dir)
    if not raw_poster:
        return ""
    raw_backdrop = _download_poster(backdrop_url, out_dir) if backdrop_url and backdrop_url != poster_url else ""
    fd, out_card = tempfile.mkstemp(prefix="filmfeed_card_", suffix=".jpg", dir=out_dir)
    os.close(fd)
    ok = poster_styler.create_branded_poster(
        poster_path=raw_poster,
        avatar_path=None,
        requester_name=requester_name or "Member",
        output_path=out_card,
        storyline_text=resolved.get("description") or "",
        backdrop_path=raw_backdrop or None,
        title=resolved.get("title") or candidate.get("title"),
        year=resolved.get("year") or candidate.get("year"),
        rating=candidate.get("rating"),
        quality=resolved.get("quality") or "720p",
    )
    return out_card if ok and os.path.exists(out_card) else raw_poster


def _download_verified_video(dl_url: str, dest: str, referer: str = ""):
    if "t.me/" in dl_url.lower() or "telegram.me/" in dl_url.lower():
        raise RuntimeError(f"Telegram-only link cannot be direct-downloaded: {dl_url}")

    if "drive.google.com" in dl_url or "docs.google.com" in dl_url:
        try:
            import gdown
            out = gdown.download(dl_url, dest, quiet=True, fuzzy=True)
            if out and os.path.exists(out) and os.path.getsize(out) >= 512 * 1024:
                return
        except Exception as e:
            print(f"[MovieDL] gdown note: {e}")

    # Try 8-thread parallel fast_downloader first for R2 / Pixeldrain / CDN speed
    try:
        import fast_downloader
        ok = fast_downloader.fast_download(dl_url, dest, referer=referer or None)
        if ok and os.path.exists(dest) and os.path.getsize(dest) >= 512 * 1024:
            with open(dest, "rb") as f:
                head = f.read(64).lstrip().lower()
            if not (head.startswith(b"<!doctype") or head.startswith(b"<html") or head.startswith(b"{")):
                return
    except Exception as e:
        print(f"[MovieDL] fast_downloader fallback note: {e}")

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    if referer:
        headers["Referer"] = referer

    with requests.get(dl_url, headers=headers, stream=True, timeout=600, allow_redirects=True) as r:
        r.raise_for_status()
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype or "application/json" in ctype:
            raise RuntimeError(f"Download link returned {ctype} instead of video")
        first_chunk = True
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=2 * 1024 * 1024):
                if not chunk:
                    continue
                if first_chunk:
                    first_chunk = False
                    head = chunk[:64].lstrip().lower()
                    if head.startswith(b"<!doctype") or head.startswith(b"<html") or head.startswith(b"{"):
                        raise RuntimeError("Download link returned HTML/JSON body instead of MP4")
                f.write(chunk)

    size_bytes = os.path.getsize(dest) if os.path.exists(dest) else 0
    if size_bytes < 512 * 1024:
        raise RuntimeError(f"Downloaded file too small ({size_bytes} bytes) — broken mirror")


def resolve_and_download(candidate: dict, quality: str = "720p", requester_name: str = "Member", out_dir: str = "/tmp/wa_media"):
    os.makedirs(out_dir, exist_ok=True)
    url = candidate["url"]
    source = candidate.get("source", "")
    resolved = None

    if source == "anime":
        series = anime_res.get_series_episodes(url)
        eps = (series or {}).get("episodes") or []
        if eps:
            ep_res = anime_res.resolve_episode_mp4(eps[0].get("url") or eps[0].get("slug"), quality_pref=quality)
            if ep_res and ep_res.get("direct_url"):
                resolved = {
                    "success": True,
                    "title": f"{candidate['title']} - Ep 1",
                    "poster": candidate.get("poster") or "",
                    "year": candidate.get("year") or "",
                    "quality": ep_res.get("quality") or quality,
                    "direct_url": ep_res["direct_url"],
                    "referer": ep_res.get("referer") or "",
                }
    elif source == "sinhalasub" or "sinhalasub" in url:
        resolved = ssub.resolve_sinhalasub_movie(url, requested_quality=quality)
    elif source == "baiscopes" or "baiscopes" in url:
        resolved = legacy_resolver.resolve_baiscopes_movie(url, requested_quality=quality)
    else:
        resolved = legacy_resolver.resolve_cinesubz_with_scraper(url, requested_quality=quality)
        # Skip Telegram-only links and oversized (>1.25 GB) files for fast reliable WhatsApp upload
        if resolved and resolved.get("is_telegram"):
            resolved = None
        if resolved and resolved.get("direct_url") and quality != "480p":
            stxt = (resolved.get("size_text") or "").upper()
            m_gb = re.search(r"([\d.]+)\s*GB", stxt)
            if m_gb and float(m_gb.group(1)) > 1.25:
                print(f"[MovieBridge] {stxt} > 1.25 GB; switching to 480p for fast WhatsApp upload...")
                fb_480 = legacy_resolver.resolve_cinesubz_with_scraper(url, requested_quality="480p")
                if fb_480 and fb_480.get("direct_url") and not fb_480.get("is_telegram"):
                    resolved = fb_480

    if not resolved or not resolved.get("direct_url"):
        print(f"[MovieBridge] Primary source failed for {candidate['title']}, trying fallback_search_movie...")
        fb = legacy_resolver.fallback_search_movie(candidate["title"], requested_quality=quality)
        if fb and fb.get("direct_url"):
            resolved = fb

    if not resolved or not resolved.get("direct_url"):
        raise RuntimeError(f"Could not find a working direct download link for {candidate['title']}")

    dl_url = resolved["direct_url"]
    clean_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", resolved.get("title") or candidate["title"]).strip("_")[:60]
    filename = resolved.get("filename") or f"{clean_name}.mp4"
    if not filename.lower().endswith((".mp4", ".mkv")):
        filename += ".mp4"
    dest = os.path.join(out_dir, os.path.basename(filename))

    print(f"[MovieDL] Downloading {candidate['title']} -> {dest}")
    _download_verified_video(dl_url, dest, referer=resolved.get("referer") or "")

    actual_bytes = os.path.getsize(dest)
    size_mb = round(actual_bytes / (1024 * 1024))
    size_text = resolved.get("size_text") or (f"{size_mb} MB" if size_mb > 0 else quality)

    poster_card_path = _build_branded_poster(candidate, resolved, requester_name, out_dir)

    return {
        "file_path": dest,
        "file_name": os.path.basename(dest),
        "title": resolved.get("title") or candidate["title"],
        "quality": resolved.get("quality") or quality,
        "size_text": size_text,
        "year": resolved.get("year") or candidate.get("year") or "",
        "rating": candidate.get("rating") or "",
        "description": (resolved.get("description") or "")[:300],
        "poster_card_path": poster_card_path,
        "direct_url": dl_url,
    }
