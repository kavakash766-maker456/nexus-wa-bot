import asyncio
import os
import re
from aiohttp import web

import movie_bridge as mb


def _parse_ep_set(ep_str: str) -> list[int]:
    eps = []
    for part in (ep_str or "").split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            if a.strip().isdigit() and b.strip().isdigit():
                s, e = int(a.strip()), int(b.strip())
                if e < s:
                    e = s
                eps.extend(range(s, min(e, s + 20) + 1))
        elif part.isdigit():
            eps.append(int(part))
    return sorted(set(eps))


def _parse_website_command(text: str) -> dict | None:
    if not text:
        return None

    m_title = re.search(r"🍿\s*\*Content:\*\s*(.+)", text)
    display_title = m_title.group(1).strip() if m_title else ""

    # 1. !req <url> | <quality> | <token> | <delivery> | poster:<url>
    m_req = re.search(r"!req\s+([^\n]+)", text)
    if m_req and not re.search(r"!req_season\s+", text):
        parts = [p.strip() for p in m_req.group(1).split("|")]
        url = parts[0] if len(parts) > 0 else ""
        quality = parts[1] if len(parts) > 1 and parts[1] else "720p"
        token = parts[2] if len(parts) > 2 else ""
        delivery = parts[3].lower() if len(parts) > 3 else "group"
        poster = ""
        for p in parts:
            if p.startswith("poster:"):
                poster = p[7:].strip()
        return {
            "kind": "movie",
            "url": url,
            "title": display_title or url.rstrip("/").split("/")[-1].replace("-", " ").title(),
            "quality": quality,
            "token": token,
            "delivery": "inbox" if "inbox" in delivery else "group",
            "poster": poster,
        }

    # 2. !req_season <url> | <S2 or S_ALL> | <quality> | <token> | <ep_range> | <delivery> | poster:<url>
    m_seas = re.search(r"!req_season\s+([^\n]+)", text)
    if m_seas:
        parts = [p.strip() for p in m_seas.group(1).split("|")]
        url = parts[0] if len(parts) > 0 else ""
        season_raw = parts[1] if len(parts) > 1 else "S1"
        season = None
        ms = re.search(r"(\d+)", season_raw)
        if ms:
            season = int(ms.group(1))
        quality = parts[2] if len(parts) > 2 and parts[2] else "720p"
        token = parts[3] if len(parts) > 3 else ""
        ep_str = parts[4] if len(parts) > 4 else "1-5"
        delivery = parts[5].lower() if len(parts) > 5 else "group"
        poster = ""
        for p in parts:
            if p.startswith("poster:"):
                poster = p[7:].strip()
        return {
            "kind": "series",
            "url": url,
            "title": display_title or url.rstrip("/").split("/")[-1].replace("-", " ").title(),
            "season": season,
            "ep_numbers": _parse_ep_set(ep_str),
            "quality": quality,
            "token": token,
            "delivery": "inbox" if "inbox" in delivery else "group",
            "poster": poster,
        }

    # 3. !anime <query> | Season <N> | <quality> | <token> | <ep_range> | <delivery> | poster:<url>
    m_ani = re.search(r"!anime\s+([^\n]+)", text)
    if m_ani:
        parts = [p.strip() for p in m_ani.group(1).split("|")]
        query = parts[0] if len(parts) > 0 else ""
        season_raw = parts[1] if len(parts) > 1 else "Season 1"
        ms = re.search(r"(\d+)", season_raw)
        season = int(ms.group(1)) if ms else 1
        quality = parts[2] if len(parts) > 2 and parts[2] else "720p"
        token = parts[3] if len(parts) > 3 else ""
        ep_str = parts[4] if len(parts) > 4 else "1-5"
        delivery = parts[5].lower() if len(parts) > 5 else "group"
        poster = ""
        for p in parts:
            if p.startswith("poster:"):
                poster = p[7:].strip()
        return {
            "kind": "anime",
            "query": query,
            "title": display_title or query,
            "season": season,
            "ep_numbers": _parse_ep_set(ep_str),
            "quality": quality,
            "token": token,
            "delivery": "inbox" if "inbox" in delivery else "group",
            "poster": poster,
        }

    return None


async def handle_event(request: web.Request) -> web.Response:
    ev = await request.json()
    ev_type = ev.get("event_type", "message")
    chat_jid = ev.get("chat_jid", "")
    text = (ev.get("text") or "").strip()
    target_groups = ev.get("target_groups") or []

    if ev_type != "message" or not text:
        return web.json_response({"actions": []})

    cmd = _parse_website_command(text)
    if not cmd:
        # AI bot disabled per Idris's instruction: only process website !req / !req_season / !anime requests
        return web.json_response({"actions": []})

    print(f"[WebsiteRequest] chat={chat_jid} cmd={cmd}")
    dest_jids = [chat_jid] if (cmd["delivery"] == "inbox" or not target_groups) else list(target_groups)
    asyncio.create_task(_bg_deliver_website_request(cmd, chat_jid, dest_jids))

    return web.json_response({
        "actions": [{
            "type": "text",
            "target_jid": chat_jid,
            "text": (
                f"⏳ *{cmd['title']}* ({cmd['quality']}) request එක accept කළා!\n"
                f"📥 Download වී {'ඔබගේ Inbox එකට' if cmd['delivery'] == 'inbox' else 'FilmFeed ගෲප් වෙත'} ලැබෙනු ඇත..."
            ),
        }]
    })


async def _push_go_action(action: dict):
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1200)) as sess:
        async with sess.post("http://127.0.0.1:8788/send", json=action) as resp:
            if resp.status >= 300:
                body = await resp.text()
                raise RuntimeError(f"WhatsApp send failed ({resp.status}): {body[:300]}")


async def _send_to_all(dest_jids: list, action_builder):
    errors = []
    for gjid in dest_jids:
        act = action_builder(gjid)
        try:
            await _push_go_action(act)
        except Exception as e:
            print(f"[SendAll] Failed for {gjid}: {e}")
            errors.append(f"{gjid}: {e}")
    if len(errors) == len(dest_jids):
        raise RuntimeError("; ".join(errors))


def _safe_rm(path: str):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


async def _bg_deliver_website_request(cmd: dict, requester_jid: str, dest_jids: list):
    cleanup = []
    quality = cmd.get("quality") or "720p"
    token_str = f"\n🔑 *Token:* #{cmd['token']}" if cmd.get("token") else ""

    try:
        if cmd["kind"] == "movie":
            cand = {
                "title": cmd["title"],
                "url": cmd["url"],
                "source": "sinhalasub" if "sinhalasub" in cmd["url"] else ("baiscopes" if "baiscopes" in cmd["url"] else "cinesubz"),
                "poster": cmd.get("poster") or "",
            }
            dl = await asyncio.to_thread(mb.resolve_and_download, cand, quality)
            if dl.get("poster_card_path"):
                cleanup.append(dl["poster_card_path"])
            cleanup.append(dl["file_path"])

            year_line = f"📅 *Year:* {dl['year']}\n" if dl.get("year") else ""
            rating_line = f"⭐ *Rating:* {dl['rating']}/10\n" if dl.get("rating") else ""
            promo_footer = (
                "\n━━━━━━━━━━━━━━━━━━━━\n"
                "🌐 *Request More Movies & TV Series:*\n"
                "👉 https://web-umber-six-e1un7z6257.vercel.app\n"
                "👑 _Ad-Free VIP & 4K Quality Selection Available!_"
            )
            detail_card = (
                f"🎬 *FILMFEED CINEMA RELEASE* 🍿\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🔥 *{dl['title']}*\n"
                f"🌟 *Quality:* {dl['quality']} • *Size:* {dl['size_text']}\n"
                f"{rating_line}{year_line}"
                f"⚡ *Audio / Sub:* Sinhala Subtitles Included"
                f"{token_str}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🍿 _චිත්‍රපටය මේ දැන්ම ලැබෙනු ඇත..._"
                f"{promo_footer}"
            )

            if dl.get("poster_card_path") and os.path.exists(dl["poster_card_path"]):
                await _send_to_all(dest_jids, lambda gjid: {"type": "image", "target_jid": gjid, "file_path": dl["poster_card_path"], "caption": detail_card})
            else:
                await _send_to_all(dest_jids, lambda gjid: {"type": "text", "target_jid": gjid, "text": detail_card})

            await _send_to_all(
                dest_jids,
                lambda gjid: {
                    "type": "document",
                    "target_jid": gjid,
                    "file_path": dl["file_path"],
                    "file_name": dl["file_name"],
                    "mime_type": "video/mp4",
                    "caption": f"🎬 *{dl['title']}* ({dl['quality']})\n📥 *FILMFEED 4K HUB*\n🌐 https://web-umber-six-e1un7z6257.vercel.app",
                },
            )
            if dest_jids != [requester_jid]:
                await _push_go_action({"type": "text", "target_jid": requester_jid, "text": f"✅ *{dl['title']}* ({dl['quality']}) ගෲප් වෙත upload කළා!"})

        else:
            # TV Series or Anime batch from website
            if cmd["kind"] == "anime":
                hits = await asyncio.to_thread(mb.search_movies, cmd["query"], 3)
                anime_hits = [h for h in hits if h.get("source") == "anime"] or hits
                if not anime_hits:
                    raise RuntimeError(f"Anime '{cmd['query']}' හම්බුනේ නෑ")
                cand = anime_hits[0]
                if cmd.get("poster") and not cand.get("poster"):
                    cand["poster"] = cmd["poster"]
            else:
                cand = {
                    "title": cmd["title"],
                    "url": cmd["url"],
                    "source": "sinhalasub" if "sinhalasub" in cmd["url"] else ("baiscopes" if "baiscopes" in cmd["url"] else "cinesubz"),
                    "poster": cmd.get("poster") or "",
                    "is_series": True,
                }

            all_eps = await asyncio.to_thread(mb.get_series_episodes, cand)
            if not all_eps:
                raise RuntimeError(f"Episodes හම්බුනේ නෑ ({cand['title']})")

            season = cmd.get("season")
            ep_nums = set(cmd.get("ep_numbers") or [])
            filtered = [e for e in all_eps if (not season or int(e.get("season") or 1) == season)]
            if ep_nums:
                matched = [e for e in filtered if int(e.get("episode") or 0) in ep_nums]
                if matched:
                    filtered = matched
            filtered = filtered[:20]
            if not filtered:
                raise RuntimeError("ඉල්ලපු Episodes range එක හම්බුනේ නෑ")

            ep_label = f"S{filtered[0]['season']:02d} E{filtered[0]['episode']:02d}" + (f"-E{filtered[-1]['episode']:02d}" if len(filtered) > 1 else "")
            poster_card = await asyncio.to_thread(mb.build_series_poster_card, cand)
            if poster_card:
                cleanup.append(poster_card)

            promo_footer = (
                "\n━━━━━━━━━━━━━━━━━━━━\n"
                "🌐 *Request More Movies & TV Series:*\n"
                "👉 https://web-umber-six-e1un7z6257.vercel.app\n"
                "👑 _Ad-Free VIP & 4K Quality Selection Available!_"
            )
            detail_card = (
                f"🎬 *FILMFEED SERIES RELEASE* 🍿\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📺 *{cand['title']}*\n"
                f"🎞️ *Episodes:* {ep_label} ({len(filtered)} files) • *Quality:* {quality}"
                f"{token_str}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🍿 _Episodes ටික දැන් ලැබෙනු ඇත..._"
                f"{promo_footer}"
            )
            if poster_card and os.path.exists(poster_card):
                await _send_to_all(dest_jids, lambda gjid: {"type": "image", "target_jid": gjid, "file_path": poster_card, "caption": detail_card})
            else:
                await _send_to_all(dest_jids, lambda gjid: {"type": "text", "target_jid": gjid, "text": detail_card})

            failed_eps = []
            for ep in filtered:
                ep_tag = f"S{ep['season']:02d}E{ep['episode']:02d}"
                ep_cand = {
                    "title": f"{cand['title']} - {ep_tag}",
                    "url": ep["url"],
                    "source": ep.get("source") or cand.get("source"),
                    "poster": cand.get("poster") or "",
                    "is_episode": True,
                }
                try:
                    dl = await asyncio.to_thread(mb.resolve_and_download, ep_cand, quality, "Member", "/tmp/wa_media", True)
                    cleanup.append(dl["file_path"])
                    await _send_to_all(
                        dest_jids,
                        lambda gjid, d=dl, e=ep: {
                            "type": "document",
                            "target_jid": gjid,
                            "file_path": d["file_path"],
                            "file_name": d["file_name"],
                            "mime_type": "video/mp4",
                            "caption": f"📺 *{cand['title']}* • S{e['season']:02d}E{e['episode']:02d} ({d['quality']} • {d['size_text']})\n📥 *FILMFEED 4K HUB*\n🌐 https://web-umber-six-e1un7z6257.vercel.app",
                        },
                    )
                    _safe_rm(dl["file_path"])
                except Exception as ep_err:
                    print(f"[WebsiteDeliver] Episode {ep_tag} failed: {ep_err}")
                    failed_eps.append(ep_tag)

            if dest_jids != [requester_jid]:
                msg_done = f"✅ *{cand['title']}* ({ep_label}) ගෲප් වෙත upload කළා!"
                if failed_eps:
                    msg_done += f"\n⚠️ ({', '.join(failed_eps)} link broken නිසා skip කළා)"
                await _push_go_action({"type": "text", "target_jid": requester_jid, "text": msg_done})

    except Exception as e:
        print(f"[WebsiteDeliver] Error: {e}")
        try:
            await _push_go_action({
                "type": "text",
                "target_jid": requester_jid,
                "text": f"❌ *{cmd['title']}* request එක fail වුණා: {e}",
            })
        except Exception as e2:
            print(f"[WebsiteDeliver] Notify error: {e2}")
    finally:
        for p in cleanup:
            _safe_rm(p)


async def health(request: web.Request) -> web.Response:
    return web.Response(text="OK")


def main():
    app = web.Application(client_max_size=100 * 1024 * 1024)
    app.router.add_get("/health", health)
    app.router.add_post("/handle", handle_event)
    port = int(os.environ.get("WORKER_PORT", "8787"))
    print(f"🎬 FILMFEED Website-to-WhatsApp Worker listening on 127.0.0.1:{port}")
    web.run_app(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
