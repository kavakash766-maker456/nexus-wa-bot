import asyncio
import os
import re
from aiohttp import web

import gemini_studio as gs
import movie_bridge as mb

# Per-user conversational state for FILMFEED MOVIE BOT
# stage: "pick_title" | "pick_episodes" | "pick_delivery"
PENDING_SESSIONS = {}


def _parse_episode_spec(text: str):
    low = (text or "").lower().strip()
    m_s = re.search(r"(?:season|seson|sesan|සීසන්|s)\s*(\d+)", low, re.I)
    m_rng = re.search(r"(?:episode|ep|එපිසෝඩ්|e)?\s*(\d+)\s*(?:වෙනි.*?)?(?:idala|indala|to|-|ඉඳල|ඉදල)\s*(\d+)", low, re.I)
    m_e = re.search(r"(?:episode|ep|එපිසෝඩ්|e)\s*(\d+)", low, re.I)
    m_num_only = re.fullmatch(r"(\d+)", low)
    season = int(m_s.group(1)) if m_s else None
    ep_start = None
    ep_end = None
    if m_rng:
        ep_start = int(m_rng.group(1))
        ep_end = int(m_rng.group(2))
    elif m_e:
        ep_start = int(m_e.group(1))
        ep_end = ep_start
    elif m_num_only and not season:
        ep_start = int(m_num_only.group(1))
        ep_end = ep_start
    return season, ep_start, ep_end


async def _voice_action(chat_jid: str, situation: str, context: str) -> dict | None:
    try:
        ogg = await asyncio.to_thread(gs.generate_sweet_girl_voice, situation, context)
        return {"type": "voice", "target_jid": chat_jid, "file_path": ogg}
    except Exception as e:
        print(f"[TTS] Note: {e}")
        return None


async def _advance_after_title(sess: dict, chat_jid: str, target_groups: list) -> list:
    chosen = sess["chosen"]
    is_series = bool(chosen.get("is_series")) or bool(sess.get("season") or sess.get("ep_start"))
    if is_series and not sess.get("episodes_resolved"):
        eps = await asyncio.to_thread(mb.get_series_episodes, chosen)
        if eps:
            sess["all_episodes"] = eps
            sess["episodes_resolved"] = True
            filtered = mb.filter_episodes(eps, sess.get("season"), sess.get("ep_start"), sess.get("ep_end"))
            if sess.get("ep_start") is None:
                seasons = {}
                for e in eps:
                    s_num = int(e.get("season") or 1)
                    seasons[s_num] = seasons.get(s_num, 0) + 1
                s_summary = ", ".join(f"Season {k} ({v} eps)" for k, v in sorted(seasons.items()))
                sess["stage"] = "pick_episodes"
                PENDING_SESSIONS[chat_jid] = sess
                acts = [{
                    "type": "text",
                    "target_jid": chat_jid,
                    "text": (
                        f"📺 *{chosen['title']}*\n"
                        f"Available: {s_summary}\n\n"
                        f"ඔයාට ඕනෙ මොන Season එකේ මොන Episodes ටිකද කියන්නකෝ? "
                        f"(උදා: _Season 2 Episode 5 idala 10 wenakam_ හෝ _S1 E1_)"
                    ),
                }]
                va = await _voice_action(chat_jid, "ask_episodes", chosen["title"])
                if va:
                    acts.append(va)
                return acts
            if not filtered:
                sess["stage"] = "pick_episodes"
                PENDING_SESSIONS[chat_jid] = sess
                return [{
                    "type": "text",
                    "target_jid": chat_jid,
                    "text": f"😔 ඒ Season/Episode numbers හම්බුනේ නෑනේ — මුළු episodes {len(eps)}ක් තියෙනවා. ආයෙ හරි Season/Episode එක කියන්නකෝ!",
                }]
            sess["selected_episodes"] = filtered[:15]

    if not sess.get("delivery"):
        sess["stage"] = "pick_delivery"
        PENDING_SESSIONS[chat_jid] = sess
        label = chosen["title"]
        if sess.get("selected_episodes"):
            eps = sess["selected_episodes"]
            label = f"{chosen['title']} (S{eps[0]['season']:02d} E{eps[0]['episode']:02d}" + (f"-E{eps[-1]['episode']:02d})" if len(eps) > 1 else ")")
        acts = [{
            "type": "text",
            "target_jid": chat_jid,
            "text": (
                f"🍿 *{label}*\n"
                f"කොහෙටද එවන්න ඕනෙ?\n\n"
                f"1️⃣ *Inbox* (ඔයාටම කෙලින්ම)\n"
                f"2️⃣ *Group* (FilmFeed ගෲප් වලට)"
            ),
        }]
        va = await _voice_action(chat_jid, "ask_delivery", label)
        if va:
            acts.append(va)
        return acts

    PENDING_SESSIONS.pop(chat_jid, None)
    return await _start_delivery(sess, chat_jid, target_groups)


async def _start_delivery(sess: dict, chat_jid: str, target_groups: list) -> list:
    chosen = sess["chosen"]
    delivery = sess.get("delivery", "group")
    dest_jids = [chat_jid] if (delivery == "inbox" or not target_groups) else list(target_groups)
    asyncio.create_task(_bg_deliver(sess, chat_jid, dest_jids))

    label = chosen["title"]
    if sess.get("selected_episodes"):
        eps = sess["selected_episodes"]
        label = f"{chosen['title']} ({len(eps)} episode{'s' if len(eps) > 1 else ''})"

    acts = [{"type": "text", "target_jid": chat_jid, "text": f"⏳ *{label}* download වෙනවා... ටික වෙලාවක් ඉන්න හරිද!"}]
    va = await _voice_action(chat_jid, "downloading", label)
    if va:
        acts.append(va)
    return acts


async def handle_event(request: web.Request) -> web.Response:
    ev = await request.json()
    ev_type = ev.get("event_type", "message")
    chat_jid = ev.get("chat_jid", "")
    is_group = bool(ev.get("is_group", False))
    text = (ev.get("text") or "").strip()
    media_type = ev.get("media_type", "")
    media_path = ev.get("media_path", "")
    mime_type = ev.get("mime_type", "")
    target_groups = ev.get("target_groups") or []

    actions = []

    try:
        if ev_type == "poll_vote":
            return web.json_response({"actions": []})

        # Transcribe voice note in inbox if user spoke instead of typing
        if media_type == "audio" and media_path and not text and not is_group:
            text = await asyncio.to_thread(
                gs.analyze_and_chat,
                "Transcribe this voice note accurately in Sinhala/English. Output ONLY the spoken words.",
                media_path,
                mime_type or "audio/ogg",
            )
            print(f"[VoiceTranscript] {text}")

        if not text:
            return web.json_response({"actions": []})

        low = text.lower().strip()

        # 1. CONTINUE ACTIVE CONVERSATIONAL SESSION IN INBOX
        sess = PENDING_SESSIONS.get(chat_jid)
        if sess and not is_group:
            if low in ("cancel", "no", "epa", "නෑ", "එපා"):
                PENDING_SESSIONS.pop(chat_jid, None)
                return web.json_response({"actions": [{"type": "text", "target_jid": chat_jid, "text": "හරි, ඒක cancel කළා!"}]})

            stage = sess.get("stage")

            if stage == "pick_title":
                m_num = re.fullmatch(r"([1-5])", low)
                chosen = None
                if m_num:
                    idx = int(m_num.group(1)) - 1
                    if 0 <= idx < len(sess["candidates"]):
                        chosen = sess["candidates"][idx]
                elif low in ("ow", "yes", "ok", "hari", "eka", "ඔව්", "හරි", "1st", "first"):
                    chosen = sess["candidates"][0]

                if chosen:
                    sess["chosen"] = chosen
                    actions.extend(await _advance_after_title(sess, chat_jid, target_groups))
                    return web.json_response({"actions": actions})

            elif stage == "pick_episodes":
                if low in ("all", "okkoma", "ඔක්කොම"):
                    sess["selected_episodes"] = sess["all_episodes"][:15]
                    actions.extend(await _advance_after_title(sess, chat_jid, target_groups))
                    return web.json_response({"actions": actions})
                season, ep_start, ep_end = _parse_episode_spec(text)
                if ep_start is not None or season is not None:
                    filtered = mb.filter_episodes(sess["all_episodes"], season, ep_start, ep_end)
                    if not filtered:
                        return web.json_response({"actions": [{"type": "text", "target_jid": chat_jid, "text": "😔 ඒ Season/Episode එක හම්බුනේ නෑනේ — ආයෙ බලලා කියන්නකෝ!"}]})
                    sess["season"] = season
                    sess["ep_start"] = ep_start
                    sess["ep_end"] = ep_end
                    sess["selected_episodes"] = filtered[:15]
                    actions.extend(await _advance_after_title(sess, chat_jid, target_groups))
                    return web.json_response({"actions": actions})

            elif stage == "pick_delivery":
                if any(k in low for k in ("1", "inbox", "me", "mata", "මට", "ඉන්බොක්ස්")):
                    sess["delivery"] = "inbox"
                    PENDING_SESSIONS.pop(chat_jid, None)
                    actions.extend(await _start_delivery(sess, chat_jid, target_groups))
                    return web.json_response({"actions": actions})
                if any(k in low for k in ("2", "group", "ගෲප්", "grp")):
                    sess["delivery"] = "group"
                    PENDING_SESSIONS.pop(chat_jid, None)
                    actions.extend(await _start_delivery(sess, chat_jid, target_groups))
                    return web.json_response({"actions": actions})

        # 2. ZERO-SPAM INTENT ROUTING (MOVIES, TV SERIES, ANIME ONLY)
        intent = await asyncio.to_thread(gs.detect_intent, text, media_type, "")
        act = intent.get("action", "ignore")
        print(f"[Intent] chat={chat_jid} group={is_group} action={act} data={intent}")

        if act == "ignore":
            return web.json_response({"actions": []})

        if act == "movie_request":
            query = (intent.get("query") or "").strip()
            if is_group:
                actions.append({"type": "text", "target_jid": chat_jid, "text": "📥 ෆිල්ම් එක හරි TV Series එක හරි ගන්න මගේ inbox එකට නම එවන්නකෝ!"})
                return web.json_response({"actions": actions})

            cands = await asyncio.to_thread(mb.search_movies, query or text, 5)
            if not cands:
                actions.append({"type": "text", "target_jid": chat_jid, "text": f"😔 '{query or text}' වලට ගැළපෙන movie/series එකක් හම්බුනේ නෑනේ — නම හරියටම එවලා බලමුද?"})
                return web.json_response({"actions": actions})

            new_sess = {
                "stage": "pick_title",
                "candidates": cands,
                "season": intent.get("season"),
                "ep_start": intent.get("ep_start"),
                "ep_end": intent.get("ep_end"),
                "delivery": intent.get("delivery") or "",
                "quality": intent.get("quality") or "720p",
            }
            PENDING_SESSIONS[chat_jid] = new_sess

            num_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
            lines = []
            for i, c in enumerate(cands):
                tag = " 📺" if c.get("is_series") else ""
                rat = f" (⭐ {c['rating']})" if c.get("rating") else ""
                lines.append(f"{num_emojis[i]} *{c['title']}*{tag}{rat}")

            list_msg = (
                f"🎬 *FILMFEED MOVIE BOT* 🍿\n"
                f"ඔයා හොයන්නෙ මේකෙන් කෝකද? අංකය (*1*, *2*, ...) reply කරන්නකෝ:\n\n"
                + "\n".join(lines)
                + "\n\n_(නැත්නම් cancel කියලා එවන්න)_"
            )
            actions.append({"type": "text", "target_jid": chat_jid, "text": list_msg})
            va = await _voice_action(chat_jid, "pick_movie", cands[0]["title"])
            if va:
                actions.append(va)

        elif act == "chat":
            reply = await asyncio.to_thread(gs.analyze_and_chat, text, media_path, mime_type)
            if reply:
                actions.append({"type": "text", "target_jid": chat_jid, "text": reply})

    except Exception as e:
        print(f"[Studio] Error: {e}")
        actions.append({"type": "text", "target_jid": chat_jid, "text": f"😔 පොඩි error එකක් ආවානේ: {e}"})

    return web.json_response({"actions": actions})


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


async def _bg_deliver(sess: dict, requester_jid: str, dest_jids: list):
    chosen = sess["chosen"]
    quality = sess.get("quality") or "720p"
    episodes = sess.get("selected_episodes") or []
    cleanup = []

    try:
        if episodes:
            # TV Series / Anime Episode Range Delivery
            ep_range_str = f"S{episodes[0]['season']:02d} E{episodes[0]['episode']:02d}" + (f"-E{episodes[-1]['episode']:02d}" if len(episodes) > 1 else "")
            poster_card = await asyncio.to_thread(mb.build_series_poster_card, chosen)
            if poster_card:
                cleanup.append(poster_card)
            detail_card = (
                f"🎬 *FILMFEED MOVIE BOT • SERIES RELEASE* 🍿\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📺 *{chosen['title']}*\n"
                f"🎞️ *Episodes:* {ep_range_str} ({len(episodes)} files)\n"
                f"⚡ *Audio / Sub:* Sinhala Subtitles Included\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🍿 _Episodes ටික දැන් ලැබෙනු ඇත..._"
            )
            if poster_card and os.path.exists(poster_card):
                await _send_to_all(dest_jids, lambda gjid: {"type": "image", "target_jid": gjid, "file_path": poster_card, "caption": detail_card})
            else:
                await _send_to_all(dest_jids, lambda gjid: {"type": "text", "target_jid": gjid, "text": detail_card})

            sent_count = 0
            for ep in episodes:
                ep_cand = {
                    "title": f"{chosen['title']} - S{ep['season']:02d}E{ep['episode']:02d}",
                    "url": ep["url"],
                    "source": ep.get("source") or chosen.get("source"),
                    "poster": chosen.get("poster") or "",
                    "year": chosen.get("year") or "",
                    "rating": chosen.get("rating") or "",
                    "is_episode": True,
                }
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
                        "caption": f"📺 *{chosen['title']}* • S{e['season']:02d}E{e['episode']:02d} ({d['quality']} • {d['size_text']})\n📥 *FILMFEED MOVIE BOT*",
                    },
                )
                _safe_rm(dl["file_path"])
                sent_count += 1

            if dest_jids != [requester_jid]:
                await _push_go_action({"type": "text", "target_jid": requester_jid, "text": f"✅ *{chosen['title']}* ({ep_range_str}) ගෲප් ඔක්කොටම ලස්සනට දැම්මා!"})
            else:
                await _push_go_action({"type": "text", "target_jid": requester_jid, "text": f"✅ *{chosen['title']}* ({ep_range_str}) ඔක්කොම එව්වා හරිද!"})
        else:
            # Single Movie Delivery
            dl = await asyncio.to_thread(mb.resolve_and_download, chosen, quality)
            if dl.get("poster_card_path"):
                cleanup.append(dl["poster_card_path"])
            cleanup.append(dl["file_path"])

            year_line = f"📅 *Year:* {dl['year']}\n" if dl.get("year") else ""
            rating_line = f"⭐ *Rating:* {dl['rating']}/10\n" if dl.get("rating") else ""
            desc_line = f"\n📝 _{dl['description']}..._\n" if dl.get("description") else ""

            detail_card = (
                f"🎬 *FILMFEED MOVIE BOT • CINEMA RELEASE* 🍿\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"🔥 *{dl['title']}*\n"
                f"🌟 *Quality:* {dl['quality']} • *Size:* {dl['size_text']}\n"
                f"{rating_line}{year_line}"
                f"⚡ *Audio / Sub:* Sinhala Subtitles Included\n"
                f"━━━━━━━━━━━━━━━━━━━━"
                f"{desc_line}\n"
                f"🍿 _චිත්‍රපටය මේ දැන්ම ලැබෙනු ඇත..._"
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
                    "caption": f"🎬 *{dl['title']}* ({dl['quality']})\n📥 *FILMFEED MOVIE BOT*",
                },
            )

            if dest_jids != [requester_jid]:
                await _push_go_action({"type": "text", "target_jid": requester_jid, "text": f"✅ *{dl['title']}* ගෲප් ඔක්කොටම ලස්සනට දැම්මා!"})
            else:
                await _push_go_action({"type": "text", "target_jid": requester_jid, "text": f"✅ *{dl['title']}* ඔන්න ඔයාගේ inbox එකටම එව්වා!"})

    except Exception as e:
        print(f"[MovieDeliver] Error: {e}")
        try:
            await _push_go_action({
                "type": "text",
                "target_jid": requester_jid,
                "text": f"😔 *{chosen['title']}* ගන්න බැරි වුණානේ: {e}",
            })
        except Exception as e2:
            print(f"[MovieDeliver] Notify error: {e2}")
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
    print(f"🎬 FILMFEED MOVIE BOT Worker listening on 127.0.0.1:{port}")
    web.run_app(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
