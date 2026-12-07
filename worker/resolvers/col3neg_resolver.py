#!/usr/bin/env python3
"""
col3neg / Sinhala Teledrama Resolver for CineSubz WhatsApp Bot
Resolves Sinhala teledrama episodes and series to high-speed streams.
"""

import os
import sys
import json
import re
import urllib.request
import urllib.parse
import subprocess

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
_TELEDRAMAS_FILE = os.path.join(_DATA_DIR, "teledramas.json")

def load_teledramas_data():
    if os.path.exists(_TELEDRAMAS_FILE):
        try:
            with open(_TELEDRAMAS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return []

def search_youtube_fast(query):
    """Fast YouTube search by scraping initial search results page."""
    try:
        q = urllib.parse.quote(query)
        req = urllib.request.Request(
            f"https://www.youtube.com/results?search_query={q}",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept-Language": "en-US,en;q=0.9",
            }
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            html = resp.read().decode("utf-8", "replace")

        m = re.search(r"var ytInitialData = ({.*?});</script>", html)
        if m:
            data = json.loads(m.group(1))
            contents = (
                data.get("contents", {})
                .get("twoColumnSearchResultsRenderer", {})
                .get("primaryContents", {})
                .get("sectionListRenderer", {})
                .get("contents", [])
            )
            for section in contents:
                items = section.get("itemSectionRenderer", {}).get("contents", [])
                for item in items:
                    vr = item.get("videoRenderer")
                    if vr:
                        vid_id = vr.get("videoId")
                        title_txt = vr.get("title", {}).get("runs", [{}])[0].get("text", "")
                        thumbs = vr.get("thumbnail", {}).get("thumbnails", [])
                        thumb_url = thumbs[-1]["url"] if thumbs else ""
                        if vid_id:
                            return {"id": vid_id, "title": title_txt, "thumb": thumb_url}

        # Fallback regex if ytInitialData structure varies
        vid_ids = re.findall(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
        if vid_ids:
            return {"id": vid_ids[0], "title": query, "thumb": f"https://i.ytimg.com/vi/{vid_ids[0]}/hqdefault.jpg"}
    except Exception:
        pass
    return None

def search_youtube_ytdlp(query):
    """Fallback search using yt-dlp --dump-json."""
    try:
        cmd = [sys.executable, "-m", "yt_dlp", "--no-update", "--no-warnings", "--dump-json", f"ytsearch1:{query}"]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if res.stdout:
            raw = res.stdout.strip()
            # Extract JSON block
            idx = raw.find("{")
            if idx != -1:
                j_data = json.loads(raw[idx:])
                if j_data.get("id"):
                    return {
                        "id": j_data["id"],
                        "title": j_data.get("title", query),
                        "thumb": j_data.get("thumbnail", "")
                    }
    except Exception:
        pass
    return None

def get_channel_name(url):
    u = url.lower()
    if "derana" in u:
        return "Derana TV"
    if "hiru" in u:
        return "Hiru TV"
    if "sirasa" in u:
        return "Sirasa TV"
    if "swarnavahini" in u:
        return "Swarnavahini"
    if "itn" in u:
        return "ITN Sri Lanka"
    return ""

def resolve_col3neg_episode(url, requested_quality="720p"):
    clean_u = url.strip()
    tele_data = load_teledramas_data()

    show_title = ""
    ep_num = None
    ep_title = ""
    poster = ""
    channel = ""

    # Match in teledramas.json
    for show in tele_data:
        s_url = show.get("url", "")
        for ep in show.get("episodes", []):
            ep_u = ep.get("url", "")
            if (ep_u and ep_u in clean_u) or (clean_u and clean_u in ep_u):
                show_title = show.get("title", "")
                ep_num = ep.get("episode")
                ep_title = ep.get("title") or f"{show_title} Episode {ep_num}"
                poster = show.get("poster") or ""
                channel = get_channel_name(s_url)
                break
        if show_title:
            break

    # If not found in JSON, extract slug from URL
    if not show_title or not ep_num:
        m_slug = re.search(r"watch-(.+?)-episode-(\d+)", clean_u, re.I)
        if m_slug:
            slug_raw = m_slug.group(1).replace("-", " ")
            show_title = slug_raw.title()
            try:
                ep_num = int(m_slug.group(2))
            except Exception:
                ep_num = 1
            ep_title = f"{show_title} Episode {ep_num}"
        else:
            show_title = "Sinhala Teledrama"
            ep_title = "Sinhala Teledrama Episode"

    # Step 1: Scrape episode page for embedded YouTube iframe if available
    yt_vid = None
    try:
        req = urllib.request.Request(
            clean_u,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", "replace")
        m_yt = re.search(r"(?:youtube\.com/embed/|youtu\.be/)([a-zA-Z0-9_-]{11})", html, re.I)
        if m_yt:
            yt_vid = {"id": m_yt.group(1), "title": ep_title, "thumb": f"https://i.ytimg.com/vi/{m_yt.group(1)}/hqdefault.jpg"}
    except Exception:
        pass

    # Step 2: YouTube Search (Primary fast method)
    if not yt_vid and show_title:
        search_query = f"{show_title} Episode {ep_num or ''} {channel}".strip()
        yt_vid = search_youtube_fast(search_query)

    # Step 3: Secondary yt-dlp search if fast HTTP search returned nothing
    if not yt_vid and show_title:
        search_query = f"{show_title} Episode {ep_num or ''} {channel}".strip()
        yt_vid = search_youtube_ytdlp(search_query)

    if yt_vid and yt_vid.get("id"):
        video_id = yt_vid["id"]
        direct_url = f"https://www.youtube.com/watch?v={video_id}"
        resolved_title = yt_vid.get("title") or ep_title
        resolved_poster = poster or yt_vid.get("thumb") or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

        return {
            "success": True,
            "title": resolved_title,
            "show_title": show_title,
            "episode_number": ep_num,
            "poster": resolved_poster,
            "backdrop": resolved_poster,
            "quality": requested_quality or "720p",
            "direct_url": direct_url,
            "is_ytdlp": True,
            "is_telegram": False,
            "is_gdrive": False
        }

    return {
        "success": False,
        "error": f"Could not extract video stream for {ep_title}"
    }

def get_col3neg_series_episodes(series_url):
    clean_u = series_url.strip().rstrip("/")
    tele_data = load_teledramas_data()

    matched_show = None
    for show in tele_data:
        s_u = show.get("url", "").rstrip("/")
        if s_u and (s_u in clean_u or clean_u in s_u):
            matched_show = show
            break

    if matched_show and matched_show.get("episodes"):
        return {
            "success": True,
            "title": matched_show.get("title") or "Teledrama",
            "poster": matched_show.get("poster") or "",
            "backdrop": matched_show.get("backdrop") or matched_show.get("poster") or "",
            "episodes": [
                {
                    "season": 1,
                    "episode": ep.get("episode", idx + 1),
                    "title": ep.get("title") or f"Episode {ep.get('episode', idx + 1)}",
                    "url": ep.get("url") or matched_show.get("url"),
                }
                for idx, ep in enumerate(matched_show.get("episodes", []))
            ]
        }

    return {"success": False, "episodes": [], "error": "No episodes found for this teledrama"}

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python col3neg_resolver.py <url> [--episodes] [quality]")
        sys.exit(1)

    url_arg = sys.argv[1]
    if "--episodes" in sys.argv:
        res = get_col3neg_series_episodes(url_arg)
    else:
        q_arg = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("-") else "720p"
        res = resolve_col3neg_episode(url_arg, q_arg)

    print(json.dumps(res, ensure_ascii=False, indent=2))
