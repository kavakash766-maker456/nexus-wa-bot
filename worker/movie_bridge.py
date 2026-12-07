from difflib import SequenceMatcher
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


def _clean_search_query(query: str) -> str:
    q = re.sub(
        r"\b(movie|movies|film|films|tv\s*series|series|anime|season|seson|sesan|episode|ep|episodes|eka|ekak|eke|denna|deepan|danna|ona|one|mata|inbox|group|ewanna|ewannada|wenakam|idala|idalaa|indala|sinhala|subtitles|subtitle|sub|s\d+\s*e\d+|s\d+)\b",
        " ",
        query or "",
        flags=re.I,
    )
    q = re.sub(r"[මූවිෆිල්ම්එකදෙන්නඕනෙසීසන්එපිසෝඩ්ඉඳලඉදලවෙනකම්ගෲප්ඉන්බොක්ස්]+", " ", q)
    q = re.sub(r"\b\d+\b", " ", q)
    q = re.sub(r"\s+", " ", q).strip()
    return q if len(q) >= 2 else (query or "").strip()


def _score_title(query: str, title: str) -> float:
    q_clean = re.sub(r"[^a-z0-9\s]", " ", query.lower()).strip()
    t_base = re.sub(r"\(\d{4}\).*$", "", title, flags=re.I)
    t_base = re.sub(r"(sinhala subtitles|with sinhala subtitles|tv series|complete|s\d+.*$)", "", t_base, flags=re.I)
    t_clean = re.sub(r"[^a-z0-9\s]", " ", t_base.lower()).strip()
    if not q_clean or not t_clean:
        return 0.0

    q_tokens = [w for w in q_clean.split() if len(w) > 1] or q_clean.split()
    t_tokens = set(t_clean.split())
    if not q_tokens:
        return 0.0

    matched = sum(1 for tok in q_tokens if tok in t_tokens)
    if matched == 0:
        # Substring fallback
        if q_clean in t_clean:
            matched = len(q_tokens)
        else:
            return 0.0

    token_ratio = matched / len(q_tokens)
    seq_ratio = SequenceMatcher(None, q_clean, t_clean).ratio()
    exact_bonus = 1.5 if q_clean == t_clean else (0.7 if t_clean.startswith(q_clean) else 0.0)
    return token_ratio * 3.0 + seq_ratio * 2.0 + exact_bonus


def search_movies(query: str, limit: int = 5):
    """Search CineSubz, SinhalaSub, Baiscopes, and Anime and rank strictly by relevance."""
    clean_q = _clean_search_query(query)
    results = []
    seen = set()

    def _add(item: dict):
        title = (item.get("title") or "").strip()
        url = (item.get("url") or "").strip()
        if not title or not url or url in seen or title.lower() == "movie":
            return
        score = _score_title(clean_q, title)
        if score <= 0.0:
            return
        seen.add(url)
        item["score"] = score
        results.append(item)

    # 1. CineSubz Scraper
    try:
        scraper = CineSubzScraper()
        for h in (scraper.search(clean_q) or []):
            _add({
                "title": h.get("title") or "",
                "url": h.get("url") or "",
                "source": "cinesubz",
                "poster": h.get("poster") or "",
                "year": h.get("year") or "",
                "rating": h.get("rating") or "",
                "is_series": bool(h.get("is_series", False)) or "/tvshows/" in (h.get("url") or ""),
            })
    except Exception as e:
        print(f"[MovieSearch] CineSubz note: {e}")

    # 2. SinhalaSub Scraper
    try:
        for h in (ssub.search_sinhalasub(clean_q) or []):
            _add({
                "title": h.get("title") or "",
                "url": h.get("url") or "",
                "source": "sinhalasub",
                "poster": h.get("poster") or "",
                "year": "",
                "rating": "",
                "is_series": "/tvshows/" in (h.get("url") or ""),
            })
    except Exception as e:
        print(f"[MovieSearch] SinhalaSub note: {e}")

    # 3. Baiscopes Scraper
    try:
        for h in (legacy_resolver.search_baiscopes(clean_q) or []):
            _add({
                "title": h.get("title") or "",
                "url": h.get("url") or "",
                "source": "baiscopes",
                "poster": h.get("poster") or "",
                "year": "",
                "rating": "",
                "is_series": "/tvshows/" in (h.get("url") or "") or "season" in (h.get("title") or "").lower(),
            })
    except Exception as e:
        print(f"[MovieSearch] Baiscopes note: {e}")

    # 4. Anime Scraper
    try:
        for h in (anime_res.search_anime(clean_q) or []):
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

    results.sort(key=lambda x: x.get("score", 0.0), reverse=True)
    return results[:limit]


def get_series_episodes(candidate: dict) -> list:
    """Fetch normalized episode list [{season, episode, title, url, source}] for a TV/Anime series."""
    url = candidate.get("url") or ""
    source = candidate.get("source") or ""
    eps = []

    if source == "anime":
        data = anime_res.get_series_episodes(url) or {}
        for i, ep in enumerate(data.get("episodes") or [], 1):
            eps.append({
                "season": int(ep.get("season") or 1),
                "episode": int(ep.get("episode") or ep.get("number") or i),
                "title": ep.get("title") or f"Episode {i}",
                "url": ep.get("url") or ep.get("slug") or "",
                "source": "anime",
            })
    elif source == "sinhalasub" or "sinhalasub" in url:
        data = ssub.get_sinhalasub_series_episodes(url) or {}
        for i, ep in enumerate(data.get("episodes") or [], 1):
            eps.append({
                "season": int(ep.get("season") or 1),
                "episode": int(ep.get("episode") or i),
                "title": ep.get("title") or f"Episode {i}",
                "url": ep.get("url") or "",
                "source": "sinhalasub",
            })
    else:
        scraper = CineSubzScraper()
        m = scraper.get_movie(url, resolve_downloads=False) or {}
        if m.get("poster") and not str(m.get("poster")).startswith("data:"):
            candidate["poster"] = m["poster"]
        for i, ep in enumerate(m.get("episodes") or [], 1):
            eps.append({
                "season": int(ep.get("season") or 1),
                "episode": int(ep.get("episode") or i),
                "title": ep.get("title") or f"Episode {i}",
                "url": ep.get("url") or "",
                "source": "cinesubz",
            })
    return eps


def filter_episodes(episodes: list, season: int = None, ep_start: int = None, ep_end: int = None) -> list:
    if not episodes:
        return []
    filtered = episodes
    if season:
        s_eps = [e for e in filtered if int(e.get("season") or 1) == int(season)]
        if s_eps:
            filtered = s_eps
    if ep_start is not None:
        end = ep_end if ep_end is not None else ep_start
        if end < ep_start:
            end = ep_start
        r_eps = [e for e in filtered if ep_start <= int(e.get("episode") or 0) <= end]
        return r_eps
    return filtered


def _download_poster(poster_url: str, out_dir: str) -> str:
    if not poster_url or poster_url.startswith("data:"):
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


def build_series_poster_card(candidate: dict, requester_name: str = "Member", out_dir: str = "/tmp/wa_media") -> str:
    os.makedirs(out_dir, exist_ok=True)
    return _build_branded_poster(candidate, {}, requester_name, out_dir)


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
    if ok and os.path.exists(out_card):
        for tmp in (raw_poster, raw_backdrop):
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except Exception:
                    pass
        return out_card
    return raw_poster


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

    try:
        import fast_downloader
        ok = fast_downloader.parallel_download(dl_url, dest, num_threads=8)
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


def resolve_and_download(candidate: dict, quality: str = "720p", requester_name: str = "Member", out_dir: str = "/tmp/wa_media", skip_poster: bool = False):
    os.makedirs(out_dir, exist_ok=True)
    url = candidate["url"]
    source = candidate.get("source", "")
    resolved = None

    if source == "anime":
        ep_res = anime_res.resolve_episode_mp4(url, quality_pref=quality)
        if ep_res and ep_res.get("direct_url"):
            resolved = {
                "success": True,
                "title": candidate["title"],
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

    if (not resolved or not resolved.get("direct_url")) and not candidate.get("is_episode"):
        print(f"[MovieBridge] Primary source failed for {candidate['title']}, trying fallback_search_movie...")
        fb = legacy_resolver.fallback_search_movie(candidate["title"], requested_quality=quality)
        if fb and fb.get("direct_url"):
            resolved = fb

    if not resolved or not resolved.get("direct_url"):
        raise RuntimeError(f"Could not find a working direct download link for {candidate['title']}")

    dl_url = resolved["direct_url"]
    clean_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", resolved.get("title") or candidate["title"]).strip("_")[:65]
    filename = resolved.get("filename") or f"{clean_name}.mp4"
    if not filename.lower().endswith((".mp4", ".mkv")):
        filename += ".mp4"
    dest = os.path.join(out_dir, os.path.basename(filename))

    print(f"[MovieDL] Downloading {candidate['title']} -> {dest}")
    _download_verified_video(dl_url, dest, referer=resolved.get("referer") or "")

    actual_bytes = os.path.getsize(dest)
    size_mb = round(actual_bytes / (1024 * 1024))
    size_text = resolved.get("size_text") or (f"{size_mb} MB" if size_mb > 0 else quality)

    poster_card_path = "" if skip_poster else _build_branded_poster(candidate, resolved, requester_name, out_dir)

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
