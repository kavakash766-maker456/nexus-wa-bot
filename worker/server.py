import asyncio
import json
import os
import re
from aiohttp import web

import gemini_studio as gs
import movie_bridge as mb

# Per-user pending states
PENDING_MOVIES = {}   # sender_key -> {"candidates": [...], "hash_map": {...}, "requester": chat_jid}
PENDING_PDF_IMGS = {} # chat_jid -> [img_paths]


async def handle_event(request: web.Request) -> web.Response:
    ev = await request.json()
    ev_type = ev.get("event_type", "message")
    chat_jid = ev.get("chat_jid", "")
    sender_jid = ev.get("sender_jid", "")
    is_group = bool(ev.get("is_group", False))
    text = (ev.get("text") or "").strip()
    media_type = ev.get("media_type", "")
    media_path = ev.get("media_path", "")
    mime_type = ev.get("mime_type", "")
    file_name = ev.get("file_name", "")
    target_groups = ev.get("target_groups") or []

    actions = []
    user_key = f"{chat_jid}|{sender_jid}"

    try:
        # 1. POLL VOTE CONFIRMATION FOR MOVIE REQUEST
        if ev_type == "poll_vote":
            selected = ev.get("selected_options") or []
            pending = PENDING_MOVIES.get(chat_jid) or PENDING_MOVIES.get(user_key)
            if pending and selected:
                chosen = None
                for h in selected:
                    if h in pending["hash_map"]:
                        chosen = pending["hash_map"][h]
                        break
                if chosen:
                    PENDING_MOVIES.pop(chat_jid, None)
                    PENDING_MOVIES.pop(user_key, None)
                    actions.extend(await process_movie_delivery(chosen, chat_jid, target_groups))
                    return web.json_response({"actions": actions})
            return web.json_response({"actions": []})

        # 2. NUMERIC / YES CONFIRMATION IN INBOX FOR PENDING MOVIE SEARCH
        pending = PENDING_MOVIES.get(chat_jid)
        if pending and not is_group and text:
            m_num = re.fullmatch(r"([1-5])", text.strip())
            if m_num:
                idx = int(m_num.group(1)) - 1
                if 0 <= idx < len(pending["candidates"]):
                    chosen = pending["candidates"][idx]
                    PENDING_MOVIES.pop(chat_jid, None)
                    actions.extend(await process_movie_delivery(chosen, chat_jid, target_groups))
                    return web.json_response({"actions": actions})
            if text.lower() in ("ow", "yes", "ok", "hari", "eka", "1st", "first"):
                chosen = pending["candidates"][0]
                PENDING_MOVIES.pop(chat_jid, None)
                actions.extend(await process_movie_delivery(chosen, chat_jid, target_groups))
                return web.json_response({"actions": actions})

        # 3. VOICE NOTE INPUT -> TRANSCRIBE / EXTRACT TEXT INTENT
        if media_type == "audio" and media_path and not text:
            text = gs.analyze_and_chat(
                "Transcribe this voice note accurately in Sinhala/English. Output ONLY the spoken words.",
                media_path=media_path,
                mime_type=mime_type or "audio/ogg",
            )
            print(f"[VoiceTranscript] {text}")

        # 4. ZERO-MENU AI INTENT ROUTER (STRICTLY SELECTIVE — NO SPAM)
        intent = await asyncio.to_thread(gs.detect_intent, text, media_type, file_name)
        act = intent.get("action", "ignore")
        print(f"[Intent] chat={chat_jid} group={is_group} action={act} data={intent}")

        if act == "ignore":
            return web.json_response({"actions": []})

        if act == "movie_request":
            query = (intent.get("query") or "").strip()
            if is_group:
                actions.append({"type": "text", "target_jid": chat_jid, "text": "📥 ෆිල්ම් එක ගන්න මගේ inbox එකට නම එවන්නකෝ!"})
                return web.json_response({"actions": actions})
            if not query or query.lower() in ("movie", "film", "මූවි", "ෆිල්ම්"):
                actions.append({"type": "text", "target_jid": chat_jid, "text": "🎬 ඔයාට ඕනෙ මොන ෆිල්ම් එකද? නම එවන්නකෝ — මම හොයලා poll එකක් දාන්නම්!"})
                return web.json_response({"actions": actions})
            cands = await asyncio.to_thread(mb.search_movies, query, 4)
            if not cands:
                actions.append({"type": "text", "target_jid": chat_jid, "text": f"😔 '{query}' වලට ගැළපෙන ෆිල්ම් එකක් හම්බුනේ නෑනේ — නම ටිකක් වෙනස් කරලා බලමුද?"})
                return web.json_response({"actions": actions})

            options = [f"{i+1}. {c['title']}" for i, c in enumerate(cands)]
            options.append("❌ Cancel")
            hash_map = {mb.poll_option_hash(opt): c for opt, c in zip(options, cands)}
            PENDING_MOVIES[chat_jid] = {"candidates": cands, "hash_map": hash_map}

            # Send Poll + Sweet Innocent Female Leda Voice Confirmation!
            actions.append({
                "type": "poll",
                "target_jid": chat_jid,
                "poll_name": f"🎬 '{query}' — ඔයා හොයන්නෙ මේකද?",
                "poll_options": options,
                "session_key": chat_jid,
            })
            try:
                voice_prompt = (
                    f"හලෝ, ඔයා හොයන්නෙ '{cands[0]['title']}' ෆිල්ම් එකද? "
                    "මම දාපු poll එකෙන් හරි, අංක 1, 2 කියලා reply කරලා හරි කියන්නකෝ — කිව්ව ගමන්ම මම ගෲප් එකට දාන්නම් හරිද!"
                )
                ogg = await asyncio.to_thread(gs.generate_tts_ogg, voice_prompt, "Leda")
                actions.append({"type": "voice", "target_jid": chat_jid, "file_path": ogg})
            except Exception as e:
                print(f"[TTS] Note: {e}")

        elif act == "translate_sub":
            if media_type == "document" and media_path and file_name.lower().endswith((".srt", ".vtt", ".ass", ".zip")):
                out_srt = await asyncio.to_thread(gs.translate_subtitle_file, media_path)
                actions.append({
                    "type": "document",
                    "target_jid": chat_jid,
                    "file_path": out_srt,
                    "file_name": os.path.basename(out_srt),
                    "mime_type": "application/x-subrip",
                    "caption": "✅ 100% Exact Timestamps එක්ක සිංහල Subtitle එක translate කළා!",
                })
            else:
                actions.append({"type": "text", "target_jid": chat_jid, "text": "🎬 `.srt`, `.vtt`, `.ass`, හෝ `.zip` subtitle file එකක් මෙතනට දාන්න — exact timestamps එක්කම සිංහලට translate කරලා දෙන්නම්!"})

        elif act == "create_pdf":
            imgs = [media_path] if media_type == "image" and media_path else []
            pdf_path = await asyncio.to_thread(gs.create_unicode_pdf, text, imgs)
            actions.append({
                "type": "document",
                "target_jid": chat_jid,
                "file_path": pdf_path,
                "file_name": "filmfeed_sinhala_doc.pdf",
                "mime_type": "application/pdf",
                "caption": "📄 FILMFEED MOVIE BOT — Sinhala Unicode PDF ready!",
            })

        elif act == "video_mute" and media_type == "video" and media_path:
            out_vid = await asyncio.to_thread(gs.mute_video, media_path)
            actions.append({"type": "video", "target_jid": chat_jid, "file_path": out_vid, "caption": "🔇 Video audio muted!"})

        elif act == "video_dub" and media_type == "video" and media_path:
            script = await asyncio.to_thread(gs.analyze_and_chat, f"Write a short, punchy Sinhala voiceover/rap for this request: {intent.get('dub_prompt') or text}", media_path, mime_type)
            ogg = await asyncio.to_thread(gs.generate_tts_ogg, script, intent.get("voice") or "Leda")
            actions.append({"type": "voice", "target_jid": chat_jid, "file_path": ogg})

        elif act == "sound_studio":
            q = intent.get("sound_query") or text
            mtype, out_file = await asyncio.to_thread(gs.sound_studio_merge, media_path, media_type, q)
            actions.append({"type": mtype, "target_jid": chat_jid, "file_path": out_file, "caption": f"🎵 Sound Studio: {q}"})

        elif act == "social_download" and intent.get("url"):
            mtype, out_file = await asyncio.to_thread(gs.download_social, intent["url"], bool(intent.get("audio_only", False)))
            actions.append({"type": mtype, "target_jid": chat_jid, "file_path": out_file, "file_name": os.path.basename(out_file)})

        elif act == "image_edit":
            img_prompt = intent.get("image_prompt") or text
            out_img = await asyncio.to_thread(gs.generate_or_edit_image, img_prompt, media_path if media_type in ("image", "sticker") else "")
            actions.append({"type": "image", "target_jid": chat_jid, "file_path": out_img, "caption": "🎨 FILMFEED MOVIE BOT — Image Studio"})

        elif act == "voice_reply":
            reply_txt = await asyncio.to_thread(gs.analyze_and_chat, text, media_path, mime_type)
            voice = intent.get("voice") or "Leda"
            ogg = await asyncio.to_thread(gs.generate_tts_ogg, reply_txt, voice)
            actions.append({"type": "voice", "target_jid": chat_jid, "file_path": ogg})

        elif act == "chat":
            reply = await asyncio.to_thread(gs.analyze_and_chat, text, media_path, mime_type)
            if reply:
                actions.append({"type": "text", "target_jid": chat_jid, "text": reply})

    except Exception as e:
        print(f"[Studio] Error: {e}")
        actions.append({"type": "text", "target_jid": chat_jid, "text": f"⚠️ Error: {e}"})

    return web.json_response({"actions": actions})


async def _push_go_action(action: dict):
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1200)) as sess:
        async with sess.post("http://127.0.0.1:8788/send", json=action) as resp:
            if resp.status >= 300:
                body = await resp.text()
                raise RuntimeError(f"WhatsApp send failed ({resp.status}): {body[:300]}")


async def _bg_deliver_movie(chosen: dict, requester_jid: str, target_groups: list):
    dest_jids = target_groups if target_groups else [requester_jid]
    try:
        dl = await asyncio.to_thread(mb.resolve_and_download, chosen, "720p")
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
            f"🍿 _චිත්‍රපටය මේ දැන්ම සමූහය වෙත ලැබෙනු ඇත..._"
        )

        for gjid in dest_jids:
            if dl.get("poster_card_path") and os.path.exists(dl["poster_card_path"]):
                await _push_go_action({
                    "type": "image",
                    "target_jid": gjid,
                    "file_path": dl["poster_card_path"],
                    "caption": detail_card,
                })
            else:
                await _push_go_action({"type": "text", "target_jid": gjid, "text": detail_card})

            await _push_go_action({
                "type": "document",
                "target_jid": gjid,
                "file_path": dl["file_path"],
                "file_name": dl["file_name"],
                "mime_type": "video/mp4",
                "caption": f"🎬 *{dl['title']}* ({dl['quality']})\n📥 *FILMFEED MOVIE BOT*",
            })

        if dest_jids != [requester_jid]:
            await _push_go_action({
                "type": "text",
                "target_jid": requester_jid,
                "text": f"✅ *{dl['title']}* ගෲප් එකට ලස්සනට දැම්මා!",
            })
    except Exception as e:
        print(f"[MovieDeliver] Error: {e}")
        try:
            await _push_go_action({
                "type": "text",
                "target_jid": requester_jid,
                "text": f"😔 *{chosen['title']}* ගෲප් එකට දාන්න බැරි වුණානේ: {e}",
            })
        except Exception as e2:
            print(f"[MovieDeliver] Notify error: {e2}")


async def process_movie_delivery(chosen: dict, requester_jid: str, target_groups: list) -> list:
    asyncio.create_task(_bg_deliver_movie(chosen, requester_jid, target_groups))
    return [{
        "type": "text",
        "target_jid": requester_jid,
        "text": f"⏳ *{chosen['title']}* download වෙනවා... ටික වෙලාවක් ඉන්න හරිද!",
    }]


async def health(request: web.Request) -> web.Response:
    return web.Response(text="OK")


def main():
    app = web.Application(client_max_size=100 * 1024 * 1024)
    app.router.add_get("/health", health)
    app.router.add_post("/handle", handle_event)
    port = int(os.environ.get("WORKER_PORT", "8787"))
    print(f"🧠 Nexus Gemini AI Studio Worker listening on 127.0.0.1:{port}")
    web.run_app(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
