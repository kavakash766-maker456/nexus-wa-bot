import asyncio
import hashlib
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "resolvers"))

import resolver as legacy_resolver
import sinhalasub_resolver as ssub


def search_movies(query: str, limit: int = 4):
    """Search CineSubz/Baiscopes + SinhalaSub and return deduplicated candidate list."""
    results = []
    seen = set()

    # 1. SinhalaSub search
    try:
        ss_hits = ssub.search_sinhalasub(query) or []
        for h in ss_hits:
            title = (h.get("title") or "").strip()
            url = (h.get("url") or "").strip()
            if not title or not url or url in seen:
                continue
            seen.add(url)
            results.append({
                "title": title,
                "url": url,
                "source": "sinhalasub",
                "poster": h.get("poster") or "",
            })
    except Exception as e:
        print(f"[MovieSearch] SinhalaSub note: {e}")

    # 2. Baiscopes search
    try:
        bs_hits = legacy_resolver.search_baiscopes(query) or []
        for h in bs_hits:
            title = (h.get("title") or "").strip()
            url = (h.get("url") or "").strip()
            if not title or not url or url in seen:
                continue
            seen.add(url)
            results.append({
                "title": title,
                "url": url,
                "source": "baiscopes",
                "poster": h.get("poster") or "",
            })
    except Exception as e:
        print(f"[MovieSearch] Baiscopes note: {e}")

    return results[:limit]


def poll_option_hash(option_text: str) -> str:
    return hashlib.sha256(option_text.encode("utf-8")).hexdigest()


def resolve_and_download(candidate: dict, quality: str = "720p", out_dir: str = "/tmp/wa_media"):
    os.makedirs(out_dir, exist_ok=True)
    url = candidate["url"]
    source = candidate.get("source", "")
    resolved = None

    if source == "sinhalasub" or "sinhalasub" in url:
        resolved = ssub.resolve_sinhalasub_movie(url, requested_quality=quality)
    elif source == "baiscopes" or "baiscopes" in url:
        resolved = legacy_resolver.resolve_baiscopes_movie(url, requested_quality=quality)
    else:
        resolved = legacy_resolver.resolve_cinesubz_with_scraper(url, requested_quality=quality)

    if not resolved or not resolved.get("direct_url"):
        raise RuntimeError(f"Could not resolve direct download link for {candidate['title']}")

    dl_url = resolved["direct_url"]
    filename = resolved.get("filename") or f"{candidate['title'][:45].replace(' ', '_')}.mp4"
    dest = os.path.join(out_dir, os.path.basename(filename))

    import requests
    headers = {"User-Agent": "Mozilla/5.0"}
    if resolved.get("referer"):
        headers["Referer"] = resolved["referer"]

    print(f"[MovieDL] Downloading {candidate['title']} -> {dest}")
    with requests.get(dl_url, headers=headers, stream=True, timeout=600) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=4 * 1024 * 1024):
                if chunk:
                    f.write(chunk)

    return {
        "file_path": dest,
        "file_name": os.path.basename(dest),
        "title": resolved.get("title") or candidate["title"],
        "quality": resolved.get("quality") or quality,
    }
