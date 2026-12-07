import asyncio
import os
import re
import shutil
import tempfile
from aiohttp import web

import gemini_studio as gs
import movie_bridge as mb

# Per-user pending states
PENDING_MOVIES = {}   # sender_key -> {"candidates": [...]}
PENDING_PDF_IMGS = {} # chat_jid -> [copied_img_paths]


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

    try:
        if ev_type == "poll_vote":
            return web.json_response({"actions": []})

        # 1. NUMERIC / YES CONFIRMATION IN INBOX FOR PENDING MOVIE SEARCH (NO POLL NEEDED)
        pending = PENDING_MOVIES.get(chat_jid)
        if pending and not is_group and text:
            low = text.lower().strip()
            if low in ("cancel", "no", "epa", "නෑ", "එපා"):
                PENDING_MOVIES.pop(chat_jid, None)
                actions.append({"type": "text", "target_jid": chat_jid, "text": "හරි, ඒක cancel කළා!"})
                return web.json_response({"actions": actions})
            m_num = re.fullmatch(r"([1-5])", low)
            if m_num:
                idx = int(m_num.group(1)) - 1
                if 0 <= idx < len(pending["candidates"]):
                    chosen = pending["candidates"][idx]
                    PENDING_MOVIES.pop(chat_jid, None)
                    actions.extend(await process_movie_delivery(chosen, chat_jid, target_groups))
                    return web.json_response({"actions": actions})
            if low in ("ow", "yes", "ok", "hari", "eka", "ඔව්", "හරි", "1st", "first"):
                chosen = pending["candidates"][0]
                PENDING_MOVIES.pop(chat_jid, None)
                actions.extend(await process_movie_delivery(chosen, chat_jid, target_groups))
                return web.json_response({"actions": actions})

        # 2. VOICE NOTE INPUT -> TRANSCRIBE SO STUDIO CAN ROUTE OR ANSWER
        if media_type == "audio" and media_path and not text:
            text = await asyncio.to_thread(
                gs.analyze_and_chat,
                "Transcribe this voice note accurately in Sinhala/English. Output ONLY the spoken words.",
                media_path,
                mime_type or "audio/ogg",
            )
            print(f"[VoiceTranscript] {text}")

        # 3. BUFFER ATTACHED IMAGES FOR MULTI-PHOTO PDF CREATOR (WITHOUT REPLYING/SPAMMING)
        low_txt = (text or "").lower()
        if media_type == "image" and media_path and not low_txt:
            # Copy before Go cleans up temp file, in case user asks "pdf hadanna" next
            os.makedirs("/tmp/wa_media", exist_ok=True)
            fd, buf_p = tempfile.mkstemp(prefix="pdfbuf_", suffix=".jpg", dir="/tmp/wa_media")
            os.close(fd)
            shutil.copy2(media_path, buf_p)
            PENDING_PDF_IMGS.setdefault(chat_jid, []).append(buf_p)
            PENDING_PDF_IMGS[chat_jid] = PENDING_PDF_IMGS[chat_jid][-20:]
            return web.json_response({"actions": []})

        # 4. ZERO-MENU AI INTENT ROUTER (STRICTLY SELECTIVE — NO SPAM)
        intent = await asyncio.to_thread(gs.detect_intent, text, media_type, file_name)
        act = intent.get("action", "ignore")
        print(f"[Intent] chat={chat_jid} group={is_group} action={act} data={intent}")

        if act == "ignore":
            return web.json_response({"actions": []})

        # A. MOVIE / ANIME / SERIES REQUEST -> TEXT LIST + SWEET FEMALE VOICE NOTE (NO POLL)
        if act == "movie_request":
            query = (intent.get("query") or "").strip()
            if is_group:
                actions.append({"type": "text", "target_jid": chat_jid, "text": "📥 ෆිල්ම් එක ගන්න මගේ inbox එකට නම එවන්නකෝ!"})
                return web.json_response({"actions": actions})
            if not query or query.lower() in ("movie", "film", "මූවි", "ෆිල්ම්"):
                actions.append({"type": "text", "target_jid": chat_jid, "text": "🎬 ඔයාට ඕනෙ මොන ෆිල්ම් එකද? නම එවන්නකෝ — මම හොයලා දෙන්නම්!"})
                return web.json_response({"actions": actions})
            cands = await asyncio.to_thread(mb.search_movies, query, 4)
            if not cands:
                actions.append({"type": "text", "target_jid": chat_jid, "text": f"😔 '{query}' වලට ගැළපෙන ෆිල්ම් එකක් හම්බුනේ නෑනේ — නම ටිකක් වෙනස් කරලා බලමුද?"})
                return web.json_response({"actions": actions})

            PENDING_MOVIES[chat_jid] = {"candidates": cands}
            num_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]
            lines = [f"{num_emojis[i]} *{c['title']}*" + (f" (⭐ {c['rating']})" if c.get("rating") else "") for i, c in enumerate(cands)]
            list_msg = (
                f"🎬 *FILMFEED MOVIE BOT* 🍿\n"
                f"ඔයා හොයන්නෙ මේ ෆිල්ම් එකද? අංකය (*1*, *2*, ...) reply කරන්නකෝ:\n\n"
                + "\n".join(lines)
                + "\n\n_(නැත්නම් cancel කියලා එවන්න)_"
            )
            actions.append({"type": "text", "target_jid": chat_jid, "text": list_msg})
            try:
                voice_prompt = (
                    f"හලෝ, ඔයා හොයන්නෙ '{cands[0]['title']}' ෆිල්ම් එකද? "
                    "මම එවපු ලැයිස්තුවෙන් අංක 1, 2 කියලා reply කරන්නකෝ — කිව්ව ගමන්ම මම ගෲප් එකට දාන්නම් හරිද!"
                )
                ogg = await asyncio.to_thread(gs.generate_tts_ogg, voice_prompt, "Leda")
                actions.append({"type": "voice", "target_jid": chat_jid, "file_path": ogg})
            except Exception as e:
                print(f"[TTS] Note: {e}")

        # B. AI LIVE SINHALA SUBTITLE TRANSLATOR (FILE OR MOVIE NAME)
        elif act == "translate_sub":
            if media_type == "document" and media_path and file_name.lower().endswith((".srt", ".vtt", ".ass", ".zip")):
                out_srt = await asyncio.to_thread(gs.translate_subtitle_file, media_path)
                actions.append({
                    "type": "document",
                    "target_jid": chat_jid,
                    "file_path": out_srt,
                    "file_name": os.path.basename(out_srt),
                    "mime_type": "application/x-subrip",
                    "caption": "✅ 100% Exact Timestamps එක්ක සිංහල Subtitle එක translate කළා! (FILMFEED MOVIE BOT)",
                })
            else:
                q_sub = (intent.get("query") or text or "").strip()
                if q_sub and len(q_sub) >= 2:
                    out_srt = await asyncio.to_thread(gs.fetch_and_translate_movie_sub, q_sub)
                    actions.append({
                        "type": "document",
                        "target_jid": chat_jid,
                        "file_path": out_srt,
                        "file_name": os.path.basename(out_srt),
                        "mime_type": "application/x-subrip",
                        "caption": f"✅ '{q_sub}' සිංහල Subtitle එක Exact Timestamps එක්ක translate කළා! (FILMFEED MOVIE BOT)",
                    })
                else:
                    actions.append({"type": "text", "target_jid": chat_jid, "text": "🎬 `.srt`, `.vtt`, `.ass`, `.zip` file එකක් හරි Movie නමක් හරි එවන්නකෝ — සිංහලට translate කරලා දෙන්නම්!"})

        # C. SINHALA UNICODE PDF CREATOR (MULTI-PHOTO OR NOTES)
        elif act == "create_pdf":
            imgs = list(PENDING_PDF_IMGS.pop(chat_jid, []))
            if media_type == "image" and media_path:
                imgs.append(media_path)
            note_txt = re.sub(r"\b(pdf|make pdf|create pdf|hadanna|karanna)\b", "", text, flags=re.I).strip()
            if not imgs and not note_txt:
                actions.append({"type": "text", "target_jid": chat_jid, "text": "📄 PDF එක හදන්න ඕනෙ photos හරි notes ටික හරි එවන්නකෝ!"})
                return web.json_response({"actions": actions})
            pdf_path = await asyncio.to_thread(gs.create_unicode_pdf, note_txt, imgs)
            for p in imgs:
                if "pdfbuf_" in p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass
            actions.append({
                "type": "document",
                "target_jid": chat_jid,
                "file_path": pdf_path,
                "file_name": "filmfeed_sinhala_doc.pdf",
                "mime_type": "application/pdf",
                "caption": "📄 FILMFEED MOVIE BOT — Sinhala Unicode PDF ready!",
            })

        # D. VIDEO MUTE
        elif act == "video_mute" and media_type == "video" and media_path:
            out_vid = await asyncio.to_thread(gs.mute_video, media_path)
            actions.append({"type": "video", "target_jid": chat_jid, "file_path": out_vid, "caption": "🔇 Video audio muted! (FILMFEED MOVIE BOT)"})

        # E. AI VIDEO DUBBING / VOICEOVER / RAP
        elif act == "video_dub" and media_type == "video" and media_path:
            script = await asyncio.to_thread(
                gs.analyze_and_chat,
                f"Write a short, fun spoken Sinhala voiceover or rap (2-4 sentences, no stage directions) matching this video & request: {intent.get('dub_prompt') or text}",
                media_path,
                mime_type or "video/mp4",
            )
            ogg = await asyncio.to_thread(gs.generate_tts_ogg, script, intent.get("voice") or "Leda")
            dubbed = await asyncio.to_thread(gs.dub_video, media_path, ogg)
            actions.append({"type": "video", "target_jid": chat_jid, "file_path": dubbed, "caption": "🎤 AI Voiceover Dubbed Video (FILMFEED MOVIE BOT)"})

        # F. SMART YOUTUBE & MEME SOUND STUDIO
        elif act == "sound_studio":
            q = intent.get("sound_query") or text
            mtype, out_file = await asyncio.to_thread(gs.sound_studio_merge, media_path, media_type, q)
            actions.append({"type": mtype, "target_jid": chat_jid, "file_path": out_file, "caption": f"🎵 Sound Studio: {q}"})

        # G. SOCIAL VIDEO / AUDIO DOWNLOADER (TIKTOK / YT / IG / FB / X)
        elif act == "social_download" and intent.get("url"):
            mtype, out_file = await asyncio.to_thread(gs.download_social, intent["url"], bool(intent.get("audio_only", False)))
            actions.append({"type": mtype, "target_jid": chat_jid, "file_path": out_file, "file_name": os.path.basename(out_file), "caption": "📥 Downloaded via FILMFEED MOVIE BOT"})

        # H. IMAGE / STICKER STUDIO
        elif act == "image_edit":
            img_prompt = intent.get("image_prompt") or text
            wants_sticker = ("sticker" in low_txt) or ("ස්ටිකර්" in text) or (media_type == "sticker")
            out_img = await asyncio.to_thread(
                gs.generate_or_edit_image,
                img_prompt,
                media_path if media_type in ("image", "sticker") else "",
            )
            if wants_sticker:
                webp_path = await asyncio.to_thread(gs.convert_to_webp_sticker, out_img)
                actions.append({"type": "sticker", "target_jid": chat_jid, "file_path": webp_path})
            else:
                actions.append({"type": "image", "target_jid": chat_jid, "file_path": out_img, "caption": "🎨 FILMFEED MOVIE BOT — Image Studio"})

        # I. VOICE REPLY / SINGING / RAP (OFFICIAL VOICES 18+)
        elif act == "voice_reply":
            reply_txt = await asyncio.to_thread(
                gs.analyze_and_chat,
                text,
                media_path,
                mime_type,
                "You are FILMFEED MOVIE BOT's sweet female voice singer & AI assistant. If asked to sing, rap, or reply in voice, output ONLY crisp lyrical Sinhala/English lines ready to be spoken/sung aloud (max 5 lines).",
            )
            voice = intent.get("voice") or "Leda"
            ogg = await asyncio.to_thread(gs.generate_tts_ogg, reply_txt, voice)
            actions.append({"type": "voice", "target_jid": chat_jid, "file_path": ogg})

        # J. EXPLICIT AI CHAT / VISION / PAST PAPERS / WEATHER / NEWS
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
    print(f"🎬 FILMFEED MOVIE BOT Worker listening on 127.0.0.1:{port}")
    web.run_app(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
