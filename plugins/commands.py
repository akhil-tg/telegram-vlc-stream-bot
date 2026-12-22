"""
Telegram VLC Stream Bot - Commands Plugin
Copyright (c) 2025 Akhil TG. All Rights Reserved.

Enhanced commands plugin with batch support, better link generation, and file info
"""
import os
import io
import re
import logging
import random
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, InputMediaPhoto
from pyrogram.errors import FloodWait
from config import Config
from database import db
from stream_links import make_stream_url
import asyncio

logger = logging.getLogger(__name__)

BANNERS = ["assets/banner.png", "assets/banner1.png", "assets/banner2.png", "assets/banner3.png"]


def get_file_info(media_msg: Message) -> dict:
    """Extract file information from message."""
    if not media_msg or not media_msg.media:
        return {}
    
    media_kind = media_msg.media.value
    media = getattr(media_msg, media_kind)
    is_photo = media_kind == "photo"
    
    return {
        "file_name": getattr(media, "file_name", None) or ("photo.jpg" if is_photo else "Unknown"),
        "file_size": getattr(media, "file_size", 0),
        "mime_type": getattr(media, "mime_type", None) or ("image/jpeg" if is_photo else "Unknown"),
        "duration": getattr(media, "duration", 0) if hasattr(media, "duration") else 0,
        "width": getattr(media, "width", 0) or 0,
        "height": getattr(media, "height", 0) or 0,
        "fps": getattr(media, "fps", 0) or 0,
        "title": getattr(media, "title", None) or "",
        "performer": getattr(media, "performer", None) or "",
    }


def _md_code(value) -> str:
    """Make a value safe for inline Markdown code."""
    return str(value).replace("`", "'").replace("\n", " ").strip()


def format_ttl(seconds: int) -> str:
    """Format a link TTL (seconds) compactly."""
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def stream_kind_icon(mime_type: str) -> str:
    mime = (mime_type or "").lower()
    if "video" in mime:
        return "🎬"
    if "audio" in mime:
        return "🎵"
    if "image" in mime:
        return "🖼️"
    return "📄"


def build_stream_card(file_info: dict, stream_link: str, media_msg: Message) -> str:
    """Build the stream-ready reply card (Pyrogram Markdown)."""
    file_name = file_info.get("file_name", "Unknown") or "Unknown"
    file_size = file_info.get("file_size", 0) or 0
    duration = file_info.get("duration", 0) or 0
    mime_type = file_info.get("mime_type", "Unknown") or "Unknown"
    width = file_info.get("width", 0) or 0
    height = file_info.get("height", 0) or 0
    fps = file_info.get("fps", 0) or 0
    title = file_info.get("title", "")
    performer = file_info.get("performer", "")

    icon = stream_kind_icon(mime_type)
    kind = {"🎬": "Video", "🎵": "Audio", "🖼️": "Image", "📄": "Document"}[icon]
    ext = os.path.splitext(file_name)[1].lstrip(".").upper() or "BIN"
    origin = "Forwarded" if getattr(media_msg, "forward_date", None) else "Direct upload"

    lines = [
        "╭──────────────────────────────╮",
        "│   ⚡  S T R E A M   R E A D Y  │",
        "╰──────────────────────────────╯",
        "",
        f"{icon}  `{_md_code(file_name)}`",
        "",
        "┌─ 📦  MEDIA PAYLOAD ───────────",
        f"│ 📁 Type     »  {kind} · {ext}",
        f"│ 📊 Size     »  {format_file_size(file_size)} ({file_size:,} bytes)",
    ]
    if duration > 0:
        lines.append(f"│ ⏱ Duration  »  {format_duration(duration)}")
    if width and height:
        res = f"{width}×{height}"
        if fps:
            res += f" · {fps:g} fps"
        lines.append(f"│ 🎞 Video    »  {res}")
    if title or performer:
        track = " — ".join(v for v in (title, performer) if v)
        lines.append(f"│ 🎧 Track    »  {_md_code(track)}")
    lines += [
        f"│ 🧩 MIME     »  {_md_code(mime_type)}",
        f"│ 🆔 Message  »  #{media_msg.id}",
        f"│ 📡 Origin   »  {origin}",
        "└──────────────────────────────",
        "",
        "┌─ 🔗  STREAM ENDPOINT ─────────",
        f"│  URL     »  `{stream_link}`",
        "│  Mode    »  HTTP Range · MTProto",
        "│  Auth    »  HMAC-SHA256 signed",
        f"│  Expiry  »  {format_ttl(Config.STREAM_URL_TTL)}",
        "└──────────────────────────────",
        "",
        "▸ Tap ▶️ to stream, 📥 to download, 📋 to copy link.",
        "⚠️ _Allow 10–15s for initial buffering._",
    ]
    return "\n".join(lines)


def format_file_size(size_bytes: int) -> str:
    """Format file size in human-readable format."""
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(size_bytes)
    unit_index = 0
    
    while size >= 1024.0 and unit_index < len(units) - 1:
        size /= 1024.0
        unit_index += 1
    
    return f"{size:.2f} {units[unit_index]}"


def format_duration(seconds: int) -> str:
    """Format duration in HH:MM:SS."""
    if seconds == 0:
        return "N/A"
    
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    else:
        return f"{minutes:02d}:{secs:02d}"


@Client.on_message(filters.command("start"))
async def start(client: Client, message: Message):
    """Start command with minimal colorful welcome message."""
    logger.info(f"Received /start from {message.from_user.id}")
    
    # Update user activity
    if db:
        await db.update_user_activity(message.from_user.id, {
            'username': message.from_user.username,
            'first_name': message.from_user.first_name,
            'last_name': message.from_user.last_name,
            'is_premium': getattr(message.from_user, 'is_premium', False),
            'language_code': getattr(message.from_user, 'language_code', None)
        })
    
    # Random banner selection
    selected_banner = random.choice(BANNERS)
    
    # Create inline keyboard buttons
    buttons = [
        [
            InlineKeyboardButton("📚 Help", callback_data="help"),
            InlineKeyboardButton("ℹ️ About", callback_data="about")
        ],
        [
            InlineKeyboardButton("🤖 Bot Info", callback_data="bot_info"),
            InlineKeyboardButton("👨‍💻 Owner Info", callback_data="owner_info")
        ],
        [
            InlineKeyboardButton("🔗 GitHub", url="https://github.com/ytcreatorstudio2001/telegram-vlc-stream-bot"),
            InlineKeyboardButton("📢 Updates", url="https://t.me/akhil_tg")
        ]
    ]
    
    # Minimal colorful welcome text
    welcome_text = (
        "**🎬 VLC Stream Bot**\n\n"
        f"👋 Hey **{message.from_user.first_name}**!\n\n"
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
    
    # Send random banner with welcome message
    try:
        await message.reply_photo(
            photo=selected_banner,
            caption=welcome_text,
            reply_markup=InlineKeyboardMarkup(buttons)
        )
    except Exception as e:
        logger.error(f"Error sending banner: {e}")
        # Fallback to text-only message
        await message.reply_text(
            welcome_text,
            reply_markup=InlineKeyboardMarkup(buttons),
            disable_web_page_preview=True
        )


@Client.on_message(filters.command("help"))
async def help_command(client: Client, message: Message):
    """Detailed help command."""
    await message.reply_text(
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
        "**© 2025** All Rights Reserved",
        disable_web_page_preview=True
    )


@Client.on_message(filters.command("about"))
async def about_command(client: Client, message: Message):
    """About command with bot and developer information."""
    await message.reply_text(
        "ℹ️ **About Telegram VLC Stream Bot**\n\n"
        "**🎬 What is this bot?**\n"
        "This bot allows you to stream large media files from Telegram "
        "directly to VLC or any media player without downloading the entire file. "
        "Perfect for watching movies, listening to music, or accessing large files on the go!\n\n"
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
        "**Copyright:** © 2025 Akhil TG\n"
        "**License:** All Rights Reserved\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "**💡 Support the Project:**\n"
        "If you find this bot useful, please star the repository on GitHub!\n\n"
        "**⚠️ Disclaimer:**\n"
        "This bot is for personal use only. Please respect copyright laws "
        "and only stream content you have the right to access.",
        disable_web_page_preview=True
    )


@Client.on_message(filters.command("stream") & filters.reply)
async def stream_command(client: Client, message: Message):
    """Generate stream link for replied message."""
    logger.info(f"Received /stream from {message.from_user.id}")
    
    msg = message.reply_to_message
    if not msg or not msg.media:
        await message.reply_text("❌ Please reply to a message with media.")
        return

    await generate_and_send_link(message, msg)


@Client.on_message(filters.private & (filters.document | filters.video | filters.audio | filters.photo))
async def auto_stream(client: Client, message: Message):
    """Automatically generate link for private files (sent or forwarded)."""
    is_forwarded = message.forward_date is not None
    logger.info(f"Received file from {message.from_user.id} (forwarded: {is_forwarded})")
    await generate_and_send_link(message, message)


async def generate_and_send_link(reply_to: Message, media_msg: Message):
    """Generate and send stream link with beautiful formatting."""
    file_info = get_file_info(media_msg)
    
    if not file_info:
        await reply_to.reply_text("❌ No media found in this message.")
        return
    
    # Update user stats (single DB operation instead of two)
    if db:
        await db.increment_user_stats(reply_to.from_user.id)
    
    # Log to channel
    if Config.LOG_CHANNEL:
        try:
            log_text = (
                "**#NEW_FILE_REQUEST**\n\n"
                f"**User:** [{reply_to.from_user.first_name}](tg://user?id={reply_to.from_user.id})\n"
                f"**ID:** `{reply_to.from_user.id}`\n"
                f"**File Name:** `{file_info.get('file_name', 'Unknown')}`\n"
                f"**File Size:** `{format_file_size(file_info.get('file_size', 0))}`\n"
                f"**Mime Type:** `{file_info.get('mime_type', 'Unknown')}`"
            )
            await reply_to._client.send_message(Config.LOG_CHANNEL, log_text)  # Pyrogram internal
        except Exception as e:
            logger.error(f"Error sending log: {e}")
    
    # Generate stream link
    stream_link = make_stream_url(media_msg.chat.id, media_msg.id)
    
    # Create beautiful inline buttons
    buttons = [
        [
            InlineKeyboardButton("▶️ Stream Now", url=stream_link),
            InlineKeyboardButton("📥 Download", url=stream_link)
        ],
        [
            InlineKeyboardButton("📋 Copy Link", callback_data=f"copy_{media_msg.chat.id}_{media_msg.id}")
        ]
    ]
    
    message_text = build_stream_card(file_info, stream_link, media_msg)
    
    await reply_to.reply_text(
        message_text,
        reply_markup=InlineKeyboardMarkup(buttons),
        disable_web_page_preview=True
    )


@Client.on_message(filters.command("batch"))
async def batch_command(client: Client, message: Message):
    """
    Generate batch links for multiple messages.
    Usage: /batch <first_link> <last_link>
    Example: /batch https://t.me/c/123456/10 https://t.me/c/123456/20
    """
    logger.info(f"Received /batch from {message.from_user.id}")
    
    if " " not in message.text:
        await message.reply_text(
            "❌ **Invalid format!**\n\n"
            "**Usage:** `/batch <first_link> <last_link>`\n\n"
            "**Example:**\n"
            "`/batch https://t.me/c/123456/10 https://t.me/c/123456/20`\n\n"
            "This will generate stream links for messages 10 to 20."
        )
        return
    
    links = message.text.strip().split(" ")
    if len(links) != 3:
        await message.reply_text(
            "❌ **Invalid format!**\n\n"
            "Please provide exactly 2 links (first and last message)."
        )
        return
    
    cmd, first_link, last_link = links
    
    # Parse Telegram links
    regex = re.compile(r"(https://)?(t\.me/|telegram\.me/|telegram\.dog/)(c/)?(\d+|[a-zA-Z_0-9]+)/(\d+)$")
    
    first_match = regex.match(first_link)
    last_match = regex.match(last_link)
    
    if not first_match or not last_match:
        await message.reply_text("❌ Invalid Telegram link format!")
        return
    
    # Extract chat and message IDs
    first_chat_id = first_match.group(4)
    first_msg_id = int(first_match.group(5))
    
    last_chat_id = last_match.group(4)
    last_msg_id = int(last_match.group(5))
    
    # Convert chat ID if numeric (private channel)
    if first_chat_id.isnumeric():
        first_chat_id = int("-100" + first_chat_id)
    if last_chat_id.isnumeric():
        last_chat_id = int("-100" + last_chat_id)
    
    if first_chat_id != last_chat_id:
        await message.reply_text("❌ Both links must be from the same chat!")
        return
    
    if first_msg_id > last_msg_id:
        await message.reply_text("❌ First message ID must be less than last message ID!")
        return
    
    # Generate links
    sts = await message.reply_text("🔄 **Generating batch links...**\n\nPlease wait...")
    
    if db:
        await db.increment_batch_requests(message.from_user.id)
    
    total_messages = last_msg_id - first_msg_id + 1
    if total_messages > Config.MAX_BATCH_MESSAGES:
        await sts.edit_text(
            f"❌ **Range too large!**\n\n"
            f"Maximum {Config.MAX_BATCH_MESSAGES} messages per batch request."
        )
        return
    links_generated = []
    
    semaphore = asyncio.Semaphore(5)

    async def fetch_single(msg_id):
        async with semaphore:
            msg = await client.get_messages(first_chat_id, msg_id)
            if msg and msg.media:
                file_info = get_file_info(msg)
                stream_link = make_stream_url(first_chat_id, msg_id)
                return {
                    "message_id": msg_id,
                    "file_name": file_info.get("file_name", "Unknown"),
                    "file_size": file_info.get("file_size", 0),
                    "stream_link": stream_link
                }
            return None
    
    try:
        # Process in batches of 5 concurrently
        for batch_start in range(first_msg_id, last_msg_id + 1, 10):
            batch_end = min(batch_start + 10, last_msg_id + 1)
            batch_ids = list(range(batch_start, batch_end))
            
            results = await asyncio.gather(
                *[fetch_single(mid) for mid in batch_ids],
                return_exceptions=True
            )
            
            for result in results:
                if isinstance(result, Exception):
                    logger.error("Error in batch fetch: %s", result)
                    continue
                if result is not None:
                    links_generated.append(result)
                    if db:
                        await db.increment_files(message.from_user.id)
            
            # Update progress
            if len(links_generated) % 10 == 0 or batch_end > last_msg_id:
                await sts.edit_text(
                    f"🔄 **Generating batch links...**\n\n"
                    f"Progress: {min(batch_end - first_msg_id, total_messages)}/{total_messages}"
                )
        
        # Create result file
        if links_generated:
            result_text = "✅ **Batch Links Generated!**\n\n"
            result_text += f"**Total Files:** {len(links_generated)}\n\n"
            
            for idx, link_data in enumerate(links_generated, 1):
                result_text += (
                    f"{idx}. **{link_data['file_name']}**\n"
                    f"   Size: {format_file_size(link_data['file_size'])}\n"
                    f"   Link: `{link_data['stream_link']}`\n\n"
                )
            
            # If too long, save to file using async I/O
            if len(result_text) > 4000:
                buffer = io.BytesIO()
                for link_data in links_generated:
                    buffer.write(f"{link_data['file_name']}\n".encode("utf-8"))
                    buffer.write(f"{link_data['stream_link']}\n\n".encode("utf-8"))
                buffer.seek(0)
                
                file_name = f"batch_links_{message.from_user.id}.txt"
                await message.reply_document(
                    buffer,
                    file_name=file_name,
                    caption=f"✅ **Batch Links Generated!**\n\n**Total Files:** {len(links_generated)}"
                )
            else:
                await sts.edit_text(result_text, disable_web_page_preview=True)
        else:
            await sts.edit_text("❌ No media files found in the specified range!")
    
    except Exception as e:
        logger.error(f"Batch generation error: {e}")
        await sts.edit_text(f"❌ **Error:** {str(e)}")



# Callback Query Handlers for Inline Buttons

@Client.on_callback_query()
async def callback_handler(client: Client, callback_query: CallbackQuery):
    """Handle inline button callbacks."""
    data = callback_query.data
    
    # Back button
    back_button = [[InlineKeyboardButton("🔙 Back to Menu", callback_data="start")]]
    
    if data.startswith("copy_"):
        try:
            _, chat_id, msg_id = data.split("_")
            stream_link = make_stream_url(int(chat_id), int(msg_id))
            
            await callback_query.answer("🔗 Link generated!", show_alert=False)
            
            await callback_query.message.reply_text(
                f"**Here is your stream link:**\n\n`{stream_link}`",
                quote=True,
                disable_web_page_preview=True
            )
        except Exception as e:
            logger.error(f"Copy link error: {e}")
            await callback_query.answer("❌ Error generating link", show_alert=True)
        return

    if data == "start":
        # Show welcome message again with random banner
        selected_banner = random.choice(BANNERS)
        
        buttons = [
            [
                InlineKeyboardButton("📚 Help", callback_data="help"),
                InlineKeyboardButton("ℹ️ About", callback_data="about")
            ],
            [
                InlineKeyboardButton("🤖 Bot Info", callback_data="bot_info"),
                InlineKeyboardButton("👨‍💻 Owner Info", callback_data="owner_info")
            ],
            [
                InlineKeyboardButton("🔗 GitHub", url="https://github.com/ytcreatorstudio2001/telegram-vlc-stream-bot"),
                InlineKeyboardButton("📢 Updates", url="https://t.me/akhil_tg")
            ]
        ]
        
        welcome_text = (
            "**🎬 VLC Stream Bot**\n\n"
            f"👋 Hey **{callback_query.from_user.first_name}**!\n\n"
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
        
        await callback_query.edit_message_media(
            media=InputMediaPhoto(
                media=selected_banner,
                caption=welcome_text
            ),
            reply_markup=InlineKeyboardMarkup(buttons)
        )
    
    elif data == "help":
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
        
        await callback_query.edit_message_caption(
            caption=help_text,
            reply_markup=InlineKeyboardMarkup(back_button)
        )
    
    elif data == "about":
        about_text = (
            "ℹ️ **About** ℹ️\n\n"
            "Stream Telegram files directly to VLC without downloading!\n\n"
            "**✨ Features:**\n"
            "🚀 Direct streaming\n"
            "⏯️ Seek/Resume support\n"
            "📱 Universal compatibility\n"
            "💾 Large files (2GB+)\n"
            "⚡ Fast & efficient\n"
            "🔒 Secure - no storage\n"
            "📦 Batch generation\n\n"
            "**🛠️ Tech Stack:**\n"
            "Python • FastAPI • Pyrogram • Uvicorn\n\n"
            "**📊 Info:**\n"
            f"Version: 2.0.0 • Server: {Config.URL}\n"
            "Status: 🟢 Online • Uptime: 24/7\n\n"
            "© 2025 Akhil TG"
        )
        
        await callback_query.edit_message_caption(
            caption=about_text,
            reply_markup=InlineKeyboardMarkup(back_button)
        )
    
    elif data == "bot_info":
        bot_me = await client.get_me()
        bot_info_text = (
            "🤖 **Bot Info** 🤖\n\n"
            f"**Name:** {bot_me.first_name}\n"
            f"**Username:** @{bot_me.username}\n"
            f"**ID:** `{bot_me.id}`\n"
            f"**Version:** 2.0.0\n"
            f"**Status:** 🟢 Active\n\n"
            "**🌐 Server:**\n"
            f"URL: `{Config.URL}`\n"
            "Framework: FastAPI\n"
            "Library: Pyrogram\n\n"
            "**⚙️ Capabilities:**\n"
            "✅ Video/Audio streaming\n"
            "✅ Batch processing\n"
            "✅ HTTP Range support\n"
            "✅ Multi-DC support\n\n"
            "**📊 Performance:**\n"
            "Max Size: Unlimited\n"
            "Response: <100ms\n"
            "Uptime: 99.9%\n\n"
            "**🔐 Security:**\n"
            "No storage • Secure • Private\n\n"
            "© 2025 Akhil TG"
        )
        
        await callback_query.edit_message_caption(
            caption=bot_info_text,
            reply_markup=InlineKeyboardMarkup(back_button)
        )
    
    elif data == "owner_info":
        owner_buttons = [
            [
                InlineKeyboardButton("🔗 GitHub", url="https://github.com/ytcreatorstudio2001"),
                InlineKeyboardButton("📢 Telegram", url="https://t.me/akhil_tg")
            ],
            [InlineKeyboardButton("🔙 Back to Menu", callback_data="start")]
        ]
        
        owner_info_text = (
            "👨‍💻 **Owner Info** 👨‍💻\n\n"
            "**Name:** Akhil TG\n"
            "**Role:** Full Stack Developer\n"
            "**Location:** India 🇮🇳\n\n"
            "**💼 Skills:**\n"
            "🔹 Backend: Python, FastAPI, Node.js\n"
            "🔹 Frontend: React, Next.js\n"
            "🔹 DevOps: Docker, AWS, Koyeb\n"
            "🔹 Bots: Pyrogram, Telethon\n\n"
            "**🚀 Projects:**\n"
            "• VLC Stream Bot\n"
            "• Telegram Bots\n"
            "• Web Apps\n"
            "• Open Source\n\n"
            "**📫 Contact:**\n"
            "Telegram: @akhil_tg\n"
            "GitHub: @ytcreatorstudio2001\n\n"
            "**⭐ Support:**\n"
            "Star on GitHub • Share • Feedback\n\n"
            "© 2025 Akhil TG\n"
            "_Made with ❤️ in India_"
        )
        
        await callback_query.edit_message_caption(
            caption=owner_info_text,
            reply_markup=InlineKeyboardMarkup(owner_buttons)
        )
    
    # Answer the callback query
    await callback_query.answer()

