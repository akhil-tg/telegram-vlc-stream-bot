"""
HTTP Bot API Poller - Fallback for when MTProto update delivery fails.
Uses Telegram's HTTP Bot API getUpdates endpoint to receive updates.
"""
import asyncio
import logging
import json
import os
import re
import random
import time
from typing import Optional, Any

import httpx

from config import Config

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"

# Admin state storage (same as admin.py)
broadcast_state = {}
_BROADCAST_STATE_TTL = 300
USERS_FILE = "users.json"

BANNERS = ["assets/banner.png", "assets/banner1.png", "assets/banner2.png", "assets/banner3.png"]


def _clean_stale_states():
    now = time.time()
    stale = [uid for uid, data in broadcast_state.items()
             if now - data.get("ts", 0) > _BROADCAST_STATE_TTL]
    for uid in stale:
        del broadcast_state[uid]


def _set_state(user_id, state):
    broadcast_state[user_id] = {"state": state, "ts": time.time()}


def _get_state(user_id):
    data = broadcast_state.get(user_id)
    if data and time.time() - data.get("ts", 0) < _BROADCAST_STATE_TTL:
        return data["state"]
    broadcast_state.pop(user_id, None)
    return None


def is_admin(user_id):
    return user_id in Config.ADMINS


def load_users_local():
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_user_local(user_id):
    users = load_users_local()
    if user_id not in users:
        users.add(user_id)
        with open(USERS_FILE, "w") as f:
            json.dump(list(users), f)


def format_file_size(size_bytes: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(size_bytes)
    unit_index = 0
    while size >= 1024.0 and unit_index < len(units) - 1:
        size /= 1024.0
        unit_index += 1
    return f"{size:.2f} {units[unit_index]}"


def format_duration(seconds: int) -> str:
    if seconds == 0:
        return "N/A"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _extract_from_user(update: dict) -> dict:
    """Extract from_user dict from an update."""
    msg = update.get("message") or update.get("edited_message") or update.get("callback_query", {}).get("message", {})
    from_user = update.get("message", {}).get("from") or update.get("callback_query", {}).get("from") or msg.get("from")
    return from_user or {}


class HTTPPoller:
    """Polls Telegram Bot API getUpdates endpoint and dispatches handlers."""

    def __init__(self, pyrogram_client=None):
        self.token = Config.BOT_TOKEN
        self.base_url = f"{TELEGRAM_API}/bot{self.token}"
        self.offset = 0
        self.running = False
        self.client = pyrogram_client  # Pyrogram client for MTProto operations
        self.http: Optional[httpx.AsyncClient] = None

    async def _api(self, method: str, data: dict = None, files: dict = None) -> dict:
        """Call a Telegram Bot API method."""
        url = f"{self.base_url}/{method}"
        if files:
            resp = await self.http.post(url, data=data, files=files)
        else:
            resp = await self.http.post(url, json=data)
        result = resp.json()
        if not result.get("ok"):
            logger.error("Bot API %s failed: %s", method, result.get("description", "Unknown error"))
        return result

    async def send_message(self, chat_id: int, text: str, reply_markup: dict = None,
                           disable_web_page_preview: bool = False, parse_mode: str = "Markdown") -> dict:
        data = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if reply_markup:
            data["reply_markup"] = reply_markup
        return await self._api("sendMessage", data)

    async def edit_message_text(self, chat_id: int, message_id: int, text: str,
                                reply_markup: dict = None, disable_web_page_preview: bool = False) -> dict:
        data = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": disable_web_page_preview,
        }
        if reply_markup:
            data["reply_markup"] = reply_markup
        return await self._api("editMessageText", data)

    async def edit_message_caption(self, chat_id: int, message_id: int, caption: str,
                                   reply_markup: dict = None) -> dict:
        data = {
            "chat_id": chat_id,
            "message_id": message_id,
            "caption": caption,
            "parse_mode": "Markdown",
        }
        if reply_markup:
            data["reply_markup"] = reply_markup
        return await self._api("editMessageCaption", data)

    async def answer_callback_query(self, callback_query_id: str, text: str = None,
                                    show_alert: bool = False) -> dict:
        data = {"callback_query_id": callback_query_id, "show_alert": show_alert}
        if text:
            data["text"] = text
        return await self._api("answerCallbackQuery", data)

    async def delete_message(self, chat_id: int, message_id: int) -> dict:
        return await self._api("deleteMessage", {"chat_id": chat_id, "message_id": message_id})

    def _inline_keyboard(self, rows: list) -> dict:
        """Convert [[{text, url/callback_data}...]] to Telegram inline_keyboard format."""
        keyboard = []
        for row in rows:
            krow = []
            for btn in row:
                if "url" in btn:
                    krow.append({"text": btn["text"], "url": btn["url"]})
                elif "callback_data" in btn:
                    krow.append({"text": btn["text"], "callback_data": btn["callback_data"]})
            keyboard.append(krow)
        return {"inline_keyboard": keyboard}

    def _reply_keyboard(self, rows: list) -> dict:
        keyboard = []
        for row in rows:
            krow = []
            for btn in row:
                krow.append({"text": btn["text"]})
            keyboard.append(krow)
        return {"keyboard": keyboard, "resize_keyboard": True}

    # ─── Handler: /start ───
    async def handle_start(self, chat_id: int, user: dict):
        user_id = user.get("id")
        first_name = user.get("first_name", "User")

        # Save user
        if user_id:
            try:
                from database import db
                if db:
                    await db.update_user_activity(user_id, {
                        'username': user.get("username"),
                        'first_name': user.get("first_name"),
                        'last_name': user.get("last_name"),
                        'is_premium': user.get("is_premium", False),
                        'language_code': user.get("language_code"),
                    })
            except Exception:
                pass
            save_user_local(user_id)
            # Log new user to channel
            if Config.LOG_CHANNEL and user_id:
                try:
                    log_text = (
                        "**#NEW_USER**\n\n"
                        f"**User:** [{first_name}](tg://user?id={user_id})\n"
                        f"**ID:** `{user_id}`\n"
                        f"**Username:** @{user.get('username', 'None')}"
                    )
                    await self.send_message(Config.LOG_CHANNEL, log_text)
                except Exception:
                    pass

        selected_banner = random.choice(BANNERS)
        buttons = self._inline_keyboard([
            [{"text": "📚 Help", "callback_data": "help"}, {"text": "ℹ️ About", "callback_data": "about"}],
            [{"text": "🤖 Bot Info", "callback_data": "bot_info"}, {"text": "👨‍💻 Owner Info", "callback_data": "owner_info"}],
            [{"text": "🔗 GitHub", "url": "https://github.com/ytcreatorstudio2001/telegram-vlc-stream-bot"},
             {"text": "📢 Updates", "url": "https://t.me/akhil_tg"}],
        ])
        welcome_text = (
            "**🎬 VLC Stream Bot**\n\n"
            f"👋 Hey **{first_name}**!\n\n"
            "**Stream Telegram files instantly** 🚀\n"
            "No downloads • Fast • Secure\n\n"
            "**Quick Start:**\n"
            "📤 Send any file → Get stream link\n"
            "🎥 Open in VLC → Enjoy!\n\n"
            "**Commands:**\n"
            "`/stream` • `/batch` • `/help` • `/about`\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "_© 2025 Akhil TG_"
        )
        # Try sending photo, fallback to text
        if os.path.exists(selected_banner):
            try:
                with open(selected_banner, "rb") as f:
                    photo_bytes = f.read()
                url = f"{self.base_url}/sendPhoto"
                resp = await self.http.post(url, data={
                    "chat_id": chat_id,
                    "caption": welcome_text,
                    "parse_mode": "Markdown",
                    "reply_markup": json.dumps(buttons),
                }, files={"photo": ("banner.png", photo_bytes, "image/png")})
                if resp.status_code == 200 and resp.json().get("ok"):
                    return
            except Exception as e:
                logger.error("Failed to send banner photo: %s", e)
        await self.send_message(chat_id, welcome_text, reply_markup=buttons)

    # ─── Handler: /help ───
    async def handle_help(self, chat_id: int, user: dict):
        text = (
            "📚 **Detailed Help**\n\n"
            "**How to use:**\n\n"
            "1️⃣ **Single File:**\n"
            "   • Send any file to the bot\n"
            "   • You'll receive a stream link\n"
            "   • Copy and paste in VLC\n\n"
            "2️⃣ **Using /stream:**\n"
            "   • Reply to any file with `/stream`\n"
            "   • Get stream link instantly\n\n"
            "3️⃣ **Batch Links:**\n"
            "   • Use `/batch <first_link> <last_link>`\n"
            "   • Example: `/batch https://t.me/c/123/10 https://t.me/c/123/20`\n"
            "   • Generate links for multiple files at once\n\n"
            "**VLC Setup:**\n"
            "1. Open VLC Media Player\n"
            "2. Go to Media → Open Network Stream\n"
            "3. Paste the stream URL\n"
            "4. Click Play\n\n"
            "**Supported Formats:**\n"
            "✅ Videos (MP4, MKV, AVI, etc.)\n"
            "✅ Audio (MP3, FLAC, WAV, etc.)\n"
            "✅ Documents\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "**👨‍💻 Developer:** Akhil TG\n"
            "**© 2025** All Rights Reserved"
        )
        await self.send_message(chat_id, text, disable_web_page_preview=True)

    # ─── Handler: /about ───
    async def handle_about(self, chat_id: int, user: dict):
        text = (
            "ℹ️ **About Telegram VLC Stream Bot**\n\n"
            "**🎬 What is this bot?**\n"
            "This bot allows you to stream large media files from Telegram "
            "directly to VLC or any media player without downloading the entire file.\n\n"
            "**✨ Key Features:**\n"
            "• 🚀 Direct streaming without full download\n"
            "• ⏯️ Seek/Resume support (HTTP Range Headers)\n"
            "• 📱 Universal compatibility (VLC, MX Player, Browsers)\n"
            "• 💾 Handles large files (2GB+)\n"
            "• ⚡ Fast and efficient streaming\n"
            "• 🔒 Secure - no data storage\n"
            "• 📦 Batch link generation\n\n"
            "**🛠️ Technology Stack:**\n"
            "• Python 3.11+\n"
            "• FastAPI Framework\n"
            "• Pyrogram Library\n"
            "• Uvicorn Server\n\n"
            "**📊 Version:** 2.0.0\n"
            f"**🌐 Server:** `{Config.URL}`\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "**👨‍💻 Developer & Owner**\n"
            "**Name:** Akhil TG\n"
            "**Copyright:** © 2025 Akhil TG\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "**💡 Support the Project:**\n"
            "If you find this bot useful, please star the repository on GitHub!"
        )
        await self.send_message(chat_id, text, disable_web_page_preview=True)

    # ─── Handler: /cancel ───
    async def handle_cancel(self, chat_id: int, user: dict):
        user_id = user.get("id")
        if user_id in broadcast_state:
            del broadcast_state[user_id]
            await self.send_message(chat_id, "✅ Action cancelled.")
        else:
            await self.send_message(chat_id, "ℹ️ No active action to cancel.")

    # ─── Handler: File messages (auto-stream) ───
    async def handle_file_message(self, update: dict):
        message = update.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")
        user = message.get("from", {})
        user_id = user.get("id")

        if not chat_id or not message_id:
            return

        # Check if it has media
        has_media = any(message.get(k) for k in ["document", "video", "audio", "photo", "voice", "video_note"])
        if not has_media:
            return

        # Get file info
        file_info = self._get_file_info(message)
        if not file_info:
            return

        # Update user stats
        try:
            from database import db
            if db:
                await db.increment_user_stats(user_id)
        except Exception:
            pass

        # Log to channel
        if Config.LOG_CHANNEL:
            try:
                log_text = (
                    "**#NEW_FILE_REQUEST**\n\n"
                    f"**User:** [{user.get('first_name', 'Unknown')}](tg://user?id={user_id})\n"
                    f"**ID:** `{user_id}`\n"
                    f"**File Name:** `{file_info.get('file_name', 'Unknown')}`\n"
                    f"**File Size:** `{format_file_size(file_info.get('file_size', 0))}`\n"
                    f"**Mime Type:** `{file_info.get('mime_type', 'Unknown')}`"
                )
                await self.send_message(Config.LOG_CHANNEL, log_text)
            except Exception:
                pass

        # Generate stream link
        stream_link = f"{Config.URL}/stream/{chat_id}/{message_id}"
        file_name = file_info.get("file_name", "Unknown")
        file_size = file_info.get("file_size", 0)
        duration = file_info.get("duration", 0)
        mime_type = file_info.get("mime_type", "Unknown")

        file_type_emoji = "📄"
        if "video" in mime_type.lower():
            file_type_emoji = "🎬"
        elif "audio" in mime_type.lower():
            file_type_emoji = "🎵"
        elif "image" in mime_type.lower():
            file_type_emoji = "🖼️"

        buttons = self._inline_keyboard([
            [{"text": "▶️ Stream Now", "url": stream_link}, {"text": "📥 Download", "url": stream_link}],
            [{"text": "📋 Copy Link", "callback_data": f"copy_{chat_id}_{message_id}"}],
        ])

        message_text = (
            f"╭━━ ⚡ **STREAM READY** ⚡ ━━╮\n\n"
            f"🎬 **{file_name}**\n\n"
            f"📊 **Size:** `{format_file_size(file_size)}`"
        )
        if duration > 0:
            message_text += f"  |  ⏳ `{format_duration(duration)}`"
        message_text += (
            f"\n\n🔗 **YOUR LINK** _(Tap to copy)_\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"`{stream_link}`\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"⚠️ _Note: Allow 10-15s for buffer_\n\n"
            f"╰━━ 🚀 **ENJOY WATCHING** 🚀 ━━╯"
        )

        await self.send_message(chat_id, message_text, reply_markup=buttons)

    def _get_file_info(self, message: dict) -> dict:
        """Extract file info from a Telegram message dict."""
        for media_type in ["document", "video", "audio", "photo", "voice", "video_note"]:
            media = message.get(media_type)
            if media:
                if media_type == "photo":
                    # Photos have sizes, take the largest
                    sizes = media.get("photo", [media])
                    if isinstance(sizes, list) and sizes:
                        media = sizes[-1]
                return {
                    "file_name": media.get("file_name", "Unknown"),
                    "file_size": media.get("file_size", 0),
                    "mime_type": media.get("mime_type", "Unknown"),
                    "duration": media.get("duration", 0),
                }
        return {}

    # ─── Handler: /stream (reply to file) ───
    async def handle_stream_command(self, chat_id: int, user: dict, message: dict):
        reply_to_message = message.get("reply_to_message")
        if not reply_to_message:
            await self.send_message(chat_id, "❌ Please reply to a message with media.")
            return

        has_media = any(reply_to_message.get(k) for k in ["document", "video", "audio", "photo"])
        if not has_media:
            await self.send_message(chat_id, "❌ Please reply to a message with media.")
            return

        # Reuse file message handler with the replied message
        fake_update = {"message": reply_to_message}
        await self.handle_file_message(fake_update)

    # ─── Handler: /batch ───
    async def handle_batch_command(self, chat_id: int, user: dict, message: dict):
        user_id = user.get("id")
        text = message.get("text", "")

        if " " not in text:
            await self.send_message(chat_id,
                "❌ **Invalid format!**\n\n"
                "**Usage:** `/batch <first_link> <last_link>`\n\n"
                "**Example:**\n"
                "`/batch https://t.me/c/123456/10 https://t.me/c/123456/20`\n\n"
                "This will generate stream links for messages 10 to 20.")
            return

        links = text.strip().split(" ")
        if len(links) != 3:
            await self.send_message(chat_id,
                "❌ **Invalid format!**\n\n"
                "Please provide exactly 2 links (first and last message).")
            return

        _, first_link, last_link = links
        regex = re.compile(r"(https://)?(t\.me/|telegram\.me/|telegram\.dog/)(c/)?(\d+|[a-zA-Z_0-9]+)/(\d+)$")
        first_match = regex.match(first_link)
        last_match = regex.match(last_link)

        if not first_match or not last_match:
            await self.send_message(chat_id, "❌ Invalid Telegram link format!")
            return

        first_chat_id = first_match.group(4)
        first_msg_id = int(first_match.group(5))
        last_chat_id = last_match.group(4)
        last_msg_id = int(last_match.group(5))

        if first_chat_id.isnumeric():
            first_chat_id = int("-100" + first_chat_id)
        if last_chat_id.isnumeric():
            last_chat_id = int("-100" + last_chat_id)

        if first_chat_id != last_chat_id:
            await self.send_message(chat_id, "❌ Both links must be from the same chat!")
            return

        if first_msg_id > last_msg_id:
            await self.send_message(chat_id, "❌ First message ID must be less than last message ID!")
            return

        sts_msg = await self.send_message(chat_id, "🔄 **Generating batch links...**\n\nPlease wait...")
        sts_chat_id = sts_msg.get("result", {}).get("chat", {}).get("id", chat_id)
        sts_msg_id = sts_msg.get("result", {}).get("message_id")

        try:
            from database import db
            if db:
                await db.increment_batch_requests(user_id)
        except Exception:
            pass

        total_messages = last_msg_id - first_msg_id + 1
        links_generated = []

        # Use Pyrogram for get_messages if available
        if self.client and self.client.is_connected:
            try:
                for msg_id in range(first_msg_id, last_msg_id + 1):
                    try:
                        msg = await self.client.get_messages(first_chat_id, msg_id)
                        if msg and msg.media:
                            media = getattr(msg, msg.media.value)
                            file_name = getattr(media, "file_name", "Unknown")
                            file_size = getattr(media, "file_size", 0)
                            stream_link = f"{Config.URL}/stream/{first_chat_id}/{msg_id}"
                            links_generated.append({
                                "message_id": msg_id,
                                "file_name": file_name,
                                "file_size": file_size,
                                "stream_link": stream_link,
                            })
                            try:
                                from database import db
                                if db:
                                    await db.increment_files(user_id)
                            except Exception:
                                pass
                    except Exception as e:
                        logger.error("Batch fetch error for %s: %s", msg_id, e)

                    # Update progress every 10
                    if len(links_generated) % 10 == 0 and sts_msg_id:
                        try:
                            await self.edit_message_text(sts_chat_id, sts_msg_id,
                                f"🔄 **Generating batch links...**\n\n"
                                f"Progress: {min(msg_id - first_msg_id + 1, total_messages)}/{total_messages}")
                        except Exception:
                            pass
            except Exception as e:
                logger.error("Batch generation error: %s", e)
        else:
            await self.send_message(chat_id, "❌ Pyrogram client not available for batch operations.")
            return

        # Build result
        if links_generated:
            result_text = "✅ **Batch Links Generated!**\n\n"
            result_text += f"**Total Files:** {len(links_generated)}\n\n"
            for idx, ld in enumerate(links_generated, 1):
                result_text += (
                    f"{idx}. **{ld['file_name']}**\n"
                    f"   Size: {format_file_size(ld['file_size'])}\n"
                    f"   Link: `{ld['stream_link']}`\n\n"
                )

            if len(result_text) > 4000:
                # Send as document
                content = ""
                for ld in links_generated:
                    content += f"{ld['file_name']}\n{ld['stream_link']}\n\n"
                import io
                buf = io.BytesIO(content.encode("utf-8"))
                buf.name = f"batch_links_{user_id}.txt"
                url = f"{self.base_url}/sendDocument"
                await self.http.post(url, data={
                    "chat_id": chat_id,
                    "caption": f"✅ **Batch Links Generated!**\n\n**Total Files:** {len(links_generated)}",
                    "parse_mode": "Markdown",
                }, files={"document": (buf.name, buf, "text/plain")})
            elif sts_msg_id:
                await self.edit_message_text(sts_chat_id, sts_msg_id, result_text)
        elif sts_msg_id:
            await self.edit_message_text(sts_chat_id, sts_msg_id, "❌ No media files found in the specified range!")

    # ─── Handler: /admin ───
    async def handle_admin_command(self, chat_id: int, user: dict):
        user_id = user.get("id")
        if not is_admin(user_id):
            await self.send_message(chat_id, "❌ You are not authorized to use this command.")
            return

        from database import db
        users_count = 0
        try:
            if db:
                users_count = await db.total_users_count()
        except Exception:
            users_count = len(load_users_local())

        text = (
            "👮‍♂️ **Admin Control Panel**\n\n"
            f"📊 **Total Users:** `{users_count}`\n"
            f"📢 **Force Sub:** `{Config.FORCE_SUB_CHANNEL or 'Disabled'}`\n"
            f"🤖 **Bot Status:** `Running`\n\n"
            "Select an action below:"
        )
        buttons = self._inline_keyboard([
            [{"text": "📢 Broadcast", "callback_data": "admin_broadcast"},
             {"text": "📊 Stats", "callback_data": "admin_stats"}],
            [{"text": "👥 View Users", "callback_data": "admin_users"},
             {"text": "🔍 Find User", "callback_data": "admin_find_user"}],
            [{"text": "🖼️ Change Banners", "callback_data": "admin_banners"},
             {"text": "🔒 Force Sub", "callback_data": "admin_forcesub"}],
            [{"text": "❌ Close", "callback_data": "close_admin"}],
        ])
        await self.send_message(chat_id, text, reply_markup=buttons)

    # ─── Handler: Callback queries ───
    async def handle_callback_query(self, update: dict):
        callback_query = update.get("callback_query", {})
        cq_id = callback_query.get("id")
        data = callback_query.get("data", "")
        user = callback_query.get("from", {})
        user_id = user.get("id")
        message = callback_query.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")

        if not data:
            return

        # Copy link callback
        if data.startswith("copy_"):
            try:
                _, chat_id_str, msg_id_str = data.split("_")
                stream_link = f"{Config.URL}/stream/{chat_id_str}/{msg_id_str}"
                await self.answer_callback_query(cq_id, "🔗 Link generated!")
                await self.send_message(chat_id,
                    f"**Here is your stream link:**\n\n`{stream_link}`",
                    disable_web_page_preview=True)
            except Exception as e:
                logger.error("Copy link error: %s", e)
                await self.answer_callback_query(cq_id, "❌ Error generating link", show_alert=True)
            return

        # Back to menu
        if data == "start":
            await self._cb_start(chat_id, message_id, user)
            await self.answer_callback_query(cq_id)
            return

        # Help
        if data == "help":
            help_text = (
                "📚 **Help Guide** 📚\n\n"
                "**🎯 How to Use:**\n"
                "1️⃣ Send any file → Get link instantly\n"
                "2️⃣ Reply to file with `/stream`\n"
                "3️⃣ Use `/batch <link1> <link2>` for multiple files\n\n"
                "**📺 VLC Setup:**\n"
                "Media → Open Network Stream → Paste URL → Play\n\n"
                "**🎬 Supported:**\n"
                "✅ Videos (MP4, MKV, AVI, etc.)\n"
                "✅ Audio (MP3, FLAC, WAV, etc.)\n"
                "✅ All file types\n\n"
                "💡 **Tips:** Seek/forward works • No size limits\n\n"
                "© 2025 Akhil TG"
            )
            buttons = self._inline_keyboard([[{"text": "🔙 Back to Menu", "callback_data": "start"}]])
            try:
                await self.edit_message_caption(chat_id, message_id, help_text, buttons)
            except Exception:
                await self.send_message(chat_id, help_text, reply_markup=buttons)
            await self.answer_callback_query(cq_id)
            return

        # About
        if data == "about":
            about_text = (
                "ℹ️ **About** ℹ️\n\n"
                "Stream Telegram files directly to VLC without downloading!\n\n"
                "**✨ Features:**\n"
                "🚀 Direct streaming • ⏯️ Seek/Resume • 📱 Universal\n"
                "💾 Large files (2GB+) • ⚡ Fast • 🔒 Secure • 📦 Batch\n\n"
                "**🛠️ Tech Stack:**\n"
                "Python • FastAPI • Pyrogram • Uvicorn\n\n"
                f"**📊 Version:** 2.0.0 • **Server:** {Config.URL}\n\n"
                "© 2025 Akhil TG"
            )
            buttons = self._inline_keyboard([[{"text": "🔙 Back to Menu", "callback_data": "start"}]])
            try:
                await self.edit_message_caption(chat_id, message_id, about_text, buttons)
            except Exception:
                await self.send_message(chat_id, about_text, reply_markup=buttons)
            await self.answer_callback_query(cq_id)
            return

        # Bot info
        if data == "bot_info":
            bot_info_text = (
                "🤖 **Bot Info** 🤖\n\n"
                f"**Username:** @FileToLinc_bot\n"
                f"**Version:** 2.0.0\n"
                f"**Status:** 🟢 Active\n\n"
                f"**🌐 Server:** `{Config.URL}`\n"
                "Framework: FastAPI • Library: Pyrogram\n\n"
                "© 2025 Akhil TG"
            )
            buttons = self._inline_keyboard([[{"text": "🔙 Back to Menu", "callback_data": "start"}]])
            try:
                await self.edit_message_caption(chat_id, message_id, bot_info_text, buttons)
            except Exception:
                await self.send_message(chat_id, bot_info_text, reply_markup=buttons)
            await self.answer_callback_query(cq_id)
            return

        # Owner info
        if data == "owner_info":
            owner_text = (
                "👨‍💻 **Owner Info** 👨‍💻\n\n"
                "**Name:** Akhil TG\n"
                "**Role:** Full Stack Developer\n"
                "**Location:** India 🇮🇳\n\n"
                "**💼 Skills:**\n"
                "🔹 Backend: Python, FastAPI, Node.js\n"
                "🔹 Frontend: React, Next.js\n"
                "🔹 DevOps: Docker, AWS, Koyeb\n"
                "🔹 Bots: Pyrogram, Telethon\n\n"
                "📬 Telegram: @akhil_tg\n"
                "GitHub: @ytcreatorstudio2001\n\n"
                "© 2025 Akhil TG"
            )
            buttons = self._inline_keyboard([
                [{"text": "🔗 GitHub", "url": "https://github.com/ytcreatorstudio2001"},
                 {"text": "📢 Telegram", "url": "https://t.me/akhil_tg"}],
                [{"text": "🔙 Back to Menu", "callback_data": "start"}],
            ])
            try:
                await self.edit_message_caption(chat_id, message_id, owner_text, buttons)
            except Exception:
                await self.send_message(chat_id, owner_text, reply_markup=buttons)
            await self.answer_callback_query(cq_id)
            return

        # Admin callbacks
        if data.startswith("admin_") or data.startswith("back_to_admin") or data.startswith("close_admin") or data.startswith("confirm_broadcast_") or data.startswith("refresh_user_"):
            await self._handle_admin_callback(update)
            return

    async def _cb_start(self, chat_id: int, message_id: int, user: dict):
        first_name = user.get("first_name", "User")
        selected_banner = random.choice(BANNERS)
        buttons = self._inline_keyboard([
            [{"text": "📚 Help", "callback_data": "help"}, {"text": "ℹ️ About", "callback_data": "about"}],
            [{"text": "🤖 Bot Info", "callback_data": "bot_info"}, {"text": "👨‍💻 Owner Info", "callback_data": "owner_info"}],
            [{"text": "🔗 GitHub", "url": "https://github.com/ytcreatorstudio2001/telegram-vlc-stream-bot"},
             {"text": "📢 Updates", "url": "https://t.me/akhil_tg"}],
        ])
        welcome_text = (
            "**🎬 VLC Stream Bot**\n\n"
            f"👋 Hey **{first_name}**!\n\n"
            "**Stream Telegram files instantly** 🚀\n"
            "No downloads • Fast • Secure\n\n"
            "**Quick Start:**\n"
            "📤 Send any file → Get stream link\n"
            "🎥 Open in VLC → Enjoy!\n\n"
            "**Commands:**\n"
            "`/stream` • `/batch` • `/help` • `/about`\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "_© 2025 Akhil TG_"
        )
        # Try edit with photo
        if os.path.exists(selected_banner):
            try:
                with open(selected_banner, "rb") as f:
                    photo_bytes = f.read()
                url = f"{self.base_url}/editMessageMedia"
                await self.http.post(url, data={
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "media": json.dumps({"type": "photo", "media": "attach://photo", "caption": welcome_text, "parse_mode": "Markdown"}),
                    "reply_markup": json.dumps(buttons),
                }, files={"photo": ("banner.png", photo_bytes, "image/png")})
                return
            except Exception:
                pass
        try:
            await self.edit_message_text(chat_id, message_id, welcome_text, buttons)
        except Exception:
            pass

    async def _handle_admin_callback(self, update: dict):
        callback_query = update.get("callback_query", {})
        cq_id = callback_query.get("id")
        data = callback_query.get("data", "")
        user = callback_query.get("from", {})
        user_id = user.get("id")
        message = callback_query.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")

        if not is_admin(user_id):
            await self.answer_callback_query(cq_id, "❌ You are not an admin!", show_alert=True)
            return

        _clean_stale_states()

        if data == "admin_stats":
            from database import db
            users_count = 0
            try:
                if db:
                    users_count = await db.total_users_count()
            except Exception:
                users_count = len(load_users_local())
            await self.answer_callback_query(cq_id, f"📊 Total Users: {users_count}", show_alert=True)

        elif data == "admin_broadcast":
            _set_state(user_id, "waiting_for_message")
            await self.edit_message_text(chat_id, message_id,
                "📢 **Broadcast Message**\n\n"
                "Send me the message you want to broadcast to all users.\n\n"
                "**Supported:**\n"
                "✅ Text messages • Photos • Videos • Documents\n\n"
                "Send /cancel to cancel the broadcast.",
                self._inline_keyboard([[{"text": "🔙 Back", "callback_data": "back_to_admin"}]]))
            await self.answer_callback_query(cq_id)

        elif data == "admin_users":
            from database import db
            users = load_users_local()
            try:
                if db:
                    db_users = await db.get_all_users()
                    if db_users:
                        users = db_users
            except Exception:
                pass
            user_list = "\n".join([f"• `{uid}`" for uid in list(users)[:20]])
            count = len(users)
            text = f"👥 **User List** (Total: {count})\n\n{user_list}\n\n"
            if count > 20:
                text += f"_Showing first 20 users. Total: {count}_"
            await self.edit_message_text(chat_id, message_id, text,
                self._inline_keyboard([[{"text": "🔙 Back", "callback_data": "back_to_admin"}]]))
            await self.answer_callback_query(cq_id)

        elif data == "admin_find_user":
            _set_state(user_id, "waiting_for_user_id")
            await self.edit_message_text(chat_id, message_id,
                "🔍 **Find User**\n\nSend me the User ID to get information.\n\nSend /cancel to cancel.",
                self._inline_keyboard([[{"text": "🔙 Back", "callback_data": "back_to_admin"}]]))
            await self.answer_callback_query(cq_id)

        elif data == "admin_banners":
            banner_files = ["banner.png", "banner1.png", "banner2.png", "banner3.png"]
            banners_info = []
            for b in banner_files:
                path = f"assets/{b}"
                if os.path.exists(path):
                    size = os.path.getsize(path) / 1024
                    banners_info.append(f"✅ `{b}` ({size:.1f} KB)")
                else:
                    banners_info.append(f"❌ `{b}` (Missing)")
            _set_state(user_id, "waiting_for_banner")
            await self.edit_message_text(chat_id, message_id,
                "🖼️ **Banner Management**\n\n**Current Banners:**\n" + "\n".join(banners_info) + "\n\n"
                "Send me a photo with caption:\n`banner1` or `banner2` or `banner3` or `banner`\n\nSend /cancel to cancel.",
                self._inline_keyboard([[{"text": "🔙 Back", "callback_data": "back_to_admin"}]]))
            await self.answer_callback_query(cq_id)

        elif data == "admin_forcesub":
            status = Config.FORCE_SUB_CHANNEL if Config.FORCE_SUB_CHANNEL else "Disabled"
            await self.edit_message_text(chat_id, message_id,
                f"🔒 **Force Subscription**\n\n**Current Channel:** `{status}`\n\n"
                "Update `FORCE_SUB_CHANNEL` in your environment variables.",
                self._inline_keyboard([[{"text": "🔙 Back", "callback_data": "back_to_admin"}]]))
            await self.answer_callback_query(cq_id)

        elif data == "back_to_admin":
            broadcast_state.pop(user_id, None)
            from database import db
            users_count = 0
            try:
                if db:
                    users_count = await db.total_users_count()
            except Exception:
                users_count = len(load_users_local())
            text = (
                "👮‍♂️ **Admin Control Panel**\n\n"
                f"📊 **Total Users:** `{users_count}`\n"
                f"📢 **Force Sub:** `{Config.FORCE_SUB_CHANNEL or 'Disabled'}`\n"
                f"🤖 **Bot Status:** `Running`\n\n"
                "Select an action below:"
            )
            buttons = self._inline_keyboard([
                [{"text": "📢 Broadcast", "callback_data": "admin_broadcast"},
                 {"text": "📊 Stats", "callback_data": "admin_stats"}],
                [{"text": "👥 View Users", "callback_data": "admin_users"},
                 {"text": "🔍 Find User", "callback_data": "admin_find_user"}],
                [{"text": "🖼️ Change Banners", "callback_data": "admin_banners"},
                 {"text": "🔒 Force Sub", "callback_data": "admin_forcesub"}],
                [{"text": "❌ Close", "callback_data": "close_admin"}],
            ])
            try:
                await self.edit_message_text(chat_id, message_id, text, buttons)
            except Exception:
                await self.send_message(chat_id, text, reply_markup=buttons)
            await self.answer_callback_query(cq_id)

        elif data == "close_admin":
            broadcast_state.pop(user_id, None)
            try:
                await self.delete_message(chat_id, message_id)
            except Exception:
                pass
            await self.answer_callback_query(cq_id)

        elif data.startswith("confirm_broadcast_"):
            await self._handle_confirm_broadcast(update)

        elif data.startswith("refresh_user_"):
            parts = data.split("_")
            if len(parts) >= 3:
                try:
                    target_user_id = int(parts[2])
                    await self._show_user_info(chat_id, message_id, target_user_id, cq_id)
                except Exception as e:
                    await self.answer_callback_query(cq_id, f"❌ Error: {str(e)}", show_alert=True)

    async def _handle_confirm_broadcast(self, update: dict):
        callback_query = update.get("callback_query", {})
        cq_id = callback_query.get("id")
        data = callback_query.get("data", "")
        user = callback_query.get("from", {})
        user_id = user.get("id")
        message = callback_query.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        message_id = message.get("message_id")

        if not is_admin(user_id):
            await self.answer_callback_query(cq_id, "❌ Not authorized!", show_alert=True)
            return

        parts = data.split("_")
        if len(parts) < 3:
            await self.answer_callback_query(cq_id, "❌ Invalid callback data", show_alert=True)
            return

        try:
            msg_id = int(parts[2])
        except ValueError:
            await self.answer_callback_query(cq_id, "❌ Invalid message ID", show_alert=True)
            return

        # Get the broadcast message content from Pyrogram
        if not self.client or not self.client.is_connected:
            await self.answer_callback_query(cq_id, "❌ Bot not connected", show_alert=True)
            return

        try:
            broadcast_msg = await self.client.get_messages(chat_id, msg_id)
        except Exception:
            await self.answer_callback_query(cq_id, "❌ Message not found!", show_alert=True)
            return

        await self.edit_message_text(chat_id, message_id, "📢 **Broadcasting...**\n\nPlease wait...")

        users = load_users_local()
        try:
            from database import db
            if db:
                db_users = await db.get_all_users()
                if db_users:
                    users = set(db_users) if isinstance(db_users, list) else db_users
        except Exception:
            pass

        if not users:
            await self.edit_message_text(chat_id, message_id, "❌ No users to broadcast to.")
            return

        success = 0
        failed = 0
        blocked = 0

        for target_id in users:
            try:
                await broadcast_msg.copy(target_id)
                success += 1
                if success % 10 == 0:
                    await self.edit_message_text(chat_id, message_id,
                        f"📢 **Broadcasting...**\n\n"
                        f"✅ Success: {success}\n❌ Failed: {failed}\n🚫 Blocked: {blocked}\n"
                        f"📊 Progress: {success + failed + blocked}/{len(users)}")
                await asyncio.sleep(0.05)
            except Exception as e:
                if "blocked" in str(e).lower() or "deactivated" in str(e).lower():
                    blocked += 1
                else:
                    failed += 1
                logger.error("Broadcast error for %s: %s", target_id, e)

        success_rate = (success / len(users) * 100) if len(users) > 0 else 0
        await self.edit_message_text(chat_id, message_id,
            f"✅ **Broadcast Complete!**\n\n"
            f"✅ Success: {success}\n❌ Failed: {failed}\n🚫 Blocked: {blocked}\n"
            f"📈 Total: {len(users)}\n\nSuccess Rate: {success_rate:.1f}%")

    async def _show_user_info(self, chat_id, message_id, target_user_id, cq_id):
        """Show user info in admin panel."""
        from database import db
        user_db_data = None
        try:
            if db:
                user_db_data = await db.get_user_details(target_user_id)
        except Exception:
            pass

        # Try to get user from Pyrogram
        name = "N/A"
        username = "@None"
        is_bot = "N/A"
        lang = "N/A"
        premium = "No"

        if self.client and self.client.is_connected:
            try:
                user_obj = await self.client.get_users(target_user_id)
                name = f"{user_obj.first_name} {user_obj.last_name or ''}"
                username = f"@{user_obj.username}" if user_obj.username else "@None"
                is_bot = user_obj.is_bot
                lang = (getattr(user_obj, "language_code", None) or "N/A").upper()
                premium = "Yes" if getattr(user_obj, "is_premium", False) else "No"
            except Exception:
                pass

        user_info = (
            "╔═══════════════════════════╗\n"
            "║   👤 **USER DETAILS**   ║\n"
            "╚═══════════════════════════╝\n\n"
            f"🆔 **ID:** `{target_user_id}`\n"
            f"👤 **Name:** {name}\n"
            f"📱 **Username:** {username}\n"
            f"💎 **Premium:** {'✅' if premium == 'Yes' else '❌'}\n"
            f"🤖 **Bot:** {is_bot}\n"
            f"🌐 **Language:** {lang}\n\n"
        )

        if user_db_data:
            user_info += (
                f"📊 **Stats:**\n"
                f"🎬 Streams: `{user_db_data.get('total_streams', 0)}`\n"
                f"📁 Files: `{user_db_data.get('total_files', 0)}`\n"
                f"📦 Batch: `{user_db_data.get('total_batch_requests', 0)}`\n\n"
            )

        buttons = self._inline_keyboard([
            [{"text": "💬 Message User", "url": f"tg://user?id={target_user_id}"},
             {"text": "🔄 Refresh", "callback_data": f"refresh_user_{target_user_id}"}],
            [{"text": "🔙 Back to Admin", "callback_data": "back_to_admin"}],
        ])

        try:
            await self.edit_message_text(chat_id, message_id, user_info, buttons)
            await self.answer_callback_query(cq_id, "✅ User details refreshed!")
        except Exception as e:
            await self.answer_callback_query(cq_id, f"❌ Error: {str(e)}", show_alert=True)

    # ─── Handler: Admin text input ───
    async def handle_admin_input(self, update: dict):
        message = update.get("message", {})
        chat_id = message.get("chat", {}).get("id")
        user = message.get("from", {})
        user_id = user.get("id")

        if not is_admin(user_id):
            return

        state = _get_state(user_id)
        if state is None:
            return

        if state == "waiting_for_message":
            broadcast_state.pop(user_id, None)
            msg_id = message.get("message_id")
            confirm_text = (
                "📢 **Confirm Broadcast**\n\n"
                "Are you sure you want to send this message to all users?\n\n"
                "This action cannot be undone!"
            )
            buttons = self._inline_keyboard([
                [{"text": "✅ Confirm", "callback_data": f"confirm_broadcast_{msg_id}"},
                 {"text": "❌ Cancel", "callback_data": "back_to_admin"}],
            ])
            await self.send_message(chat_id, confirm_text, reply_markup=buttons)

        elif state == "waiting_for_user_id":
            broadcast_state.pop(user_id, None)
            try:
                search_id = int(message.get("text", "").strip())
                await self._show_user_info(chat_id, message.get("message_id"), search_id, None)
            except ValueError:
                await self.send_message(chat_id,
                    "❌ **Invalid User ID**\n\nPlease send a valid numeric User ID.\n\n**Example:** `123456789`",
                    reply_markup=self._inline_keyboard([[{"text": "🔙 Back", "callback_data": "back_to_admin"}]]))

        elif state == "waiting_for_banner":
            broadcast_state.pop(user_id, None)
            photo = message.get("photo")
            if not photo:
                await self.send_message(chat_id, "❌ Please send a photo!")
                return
            caption = (message.get("caption") or "").strip().lower()
            if caption not in ["banner", "banner1", "banner2", "banner3"]:
                await self.send_message(chat_id,
                    "❌ Invalid banner name!\n\nPlease send photo with caption:\n`banner` or `banner1` or `banner2` or `banner3`")
                return
            # Download the photo
            try:
                file_id = photo[-1]["file_id"] if isinstance(photo, list) else photo["file_id"]
                url = f"{self.base_url}/getFile"
                resp = await self.http.get(url, params={"file_id": file_id})
                result = resp.json()
                if result.get("ok"):
                    file_path = result["result"]["file_path"]
                    file_url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
                    img_resp = await self.http.get(file_url)
                    save_path = f"assets/{caption}.png"
                    os.makedirs("assets", exist_ok=True)
                    with open(save_path, "wb") as f:
                        f.write(img_resp.content)
                    await self.send_message(chat_id,
                        f"✅ **Banner Updated!**\n\nSuccessfully updated `{caption}.png`")
                else:
                    await self.send_message(chat_id, "❌ Failed to download photo.")
            except Exception as e:
                await self.send_message(chat_id, f"❌ Error saving banner: {str(e)}")

    # ─── Main polling loop ───
    async def start(self):
        """Start the HTTP polling loop."""
        self.running = True
        self.http = httpx.AsyncClient(timeout=60)

        # Delete webhook and get first updates
        await self._api("deleteWebhook", {"drop_pending_updates": True})
        logger.info("HTTP Poller: Webhook deleted, starting poll loop")

        while self.running:
            try:
                params = {"offset": self.offset, "timeout": 30, "allowed_updates": json.dumps([
                    "message", "edited_message", "callback_query"
                ])}
                url = f"{self.base_url}/getUpdates"
                resp = await self.http.get(url, params=params)
                data = resp.json()

                if not data.get("ok"):
                    logger.error("getUpdates failed: %s", data.get("description"))
                    await asyncio.sleep(5)
                    continue

                updates = data.get("result", [])
                if updates:
                    logger.info("HTTP Poller: Received %d update(s)", len(updates))

                for update in updates:
                    self.offset = update["update_id"] + 1
                    await self._dispatch(update)

            except httpx.TimeoutException:
                pass  # Normal long poll timeout
            except httpx.ConnectError as e:
                logger.error("HTTP Poller connection error: %s", e)
                await asyncio.sleep(10)
            except Exception as e:
                logger.error("HTTP Poller error: %s", e)
                await asyncio.sleep(5)

    async def _dispatch(self, update: dict):
        """Dispatch an update to the appropriate handler."""
        try:
            if "message" in update:
                message = update["message"]
                user = message.get("from", {})
                user_id = user.get("id")
                text = message.get("text", "")
                chat_type = message.get("chat", {}).get("type", "")

                # Check for admin input states first
                if is_admin(user_id) and _get_state(user_id):
                    await self.handle_admin_input(update)
                    return

                # Commands
                if text.startswith("/start"):
                    await self.handle_start(message["chat"]["id"], user)
                elif text.startswith("/help"):
                    await self.handle_help(message["chat"]["id"], user)
                elif text.startswith("/about"):
                    await self.handle_about(message["chat"]["id"], user)
                elif text.startswith("/stream"):
                    await self.handle_stream_command(message["chat"]["id"], user, message)
                elif text.startswith("/batch"):
                    await self.handle_batch_command(message["chat"]["id"], user, message)
                elif text.startswith("/admin"):
                    await self.handle_admin_command(message["chat"]["id"], user)
                elif text.startswith("/cancel"):
                    await self.handle_cancel(message["chat"]["id"], user)
                else:
                    # Check if it's a file message (auto-stream)
                    has_media = any(message.get(k) for k in ["document", "video", "audio", "photo"])
                    if has_media and chat_type == "private":
                        await self.handle_file_message(update)

            elif "callback_query" in update:
                await self.handle_callback_query(update)

        except Exception as e:
            logger.error("Dispatch error: %s", e, exc_info=True)

    async def stop(self):
        """Stop the polling loop."""
        self.running = False
        if self.http:
            await self.http.aclose()
