"""
Modern stream-ready message card with one-tap link copy.

The card uses Telegram Bot API HTML formatting (native blockquote) and a
`copy_text` inline button so the stream URL can be copied in a single tap
without sending another message. Falls back to a simple Markdown card if
the Bot API request fails.
"""
import html
import logging

import httpx

from config import Config

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org"


def esc(value) -> str:
    return html.escape(str(value), quote=False)


def format_file_size(size_bytes: int) -> str:
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(size_bytes or 0)
    unit_index = 0
    while size >= 1024.0 and unit_index < len(units) - 1:
        size /= 1024.0
        unit_index += 1
    return f"{size:.2f} {units[unit_index]}"


def format_duration(seconds: int) -> str:
    if not seconds:
        return "N/A"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_ttl(seconds: int) -> str:
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"


def _kind_and_icon(mime_type: str):
    mime = (mime_type or "").lower()
    if "video" in mime:
        return "🎬", "Video"
    if "audio" in mime:
        return "🎵", "Audio"
    if "image" in mime:
        return "🖼️", "Image"
    return "📄", "Document"


def truncate_filename(name: str, max_len: int = 48) -> str:
    """Middle-ellipsis truncation that keeps the file extension."""
    name = str(name or "Unknown")
    if len(name) <= max_len:
        return name
    dot = name.rfind(".")
    ext = name[dot:] if dot > 0 and 1 < len(name) - dot <= 10 else ""
    stem = name[:dot] if ext else name
    keep = max_len - len(ext) - 1
    if keep < 4:
        return name[:max_len - 1] + "…"
    head = (keep + 1) // 2
    tail = keep - head
    return stem[:head] + "…" + (stem[-tail:] if tail else "") + ext


def _card_parts(file_info: dict, message_id, origin: str):
    file_name = truncate_filename(file_info.get("file_name", "Unknown") or "Unknown")
    file_size = file_info.get("file_size", 0) or 0
    duration = file_info.get("duration", 0) or 0
    mime_type = file_info.get("mime_type", "Unknown") or "Unknown"
    width = file_info.get("width", 0) or 0
    height = file_info.get("height", 0) or 0
    fps = file_info.get("fps", 0) or 0
    title = file_info.get("title", "") or ""
    performer = file_info.get("performer", "") or ""

    icon, kind = _kind_and_icon(mime_type)
    ext = file_name.rsplit(".", 1)[-1].upper() if "." in file_name else "BIN"
    if len(ext) > 6:
        ext = "BIN"

    meta_parts = [kind, ext, f"📊 {format_file_size(file_size)}"]
    if duration > 0:
        meta_parts.append(f"⏱ {format_duration(duration)}")
    meta_line = " · ".join(meta_parts)

    details = []
    res = ""
    if width and height:
        res = f"{width}×{height}"
        if fps:
            res += f" @ {fps:g} fps"
    track = " — ".join(v for v in (title, performer) if v)
    if res and track:
        details.append(f"{res} · 🎧 {track}")
    elif res:
        details.append(res)
    elif track:
        details.append(f"🎧 {track}")
    details.append(mime_type)
    details.append(f"{origin} · #{message_id}")

    return file_name, icon, meta_line, details


def build_stream_card_html(file_info: dict, stream_link: str, message_id, origin: str = "Direct upload") -> str:
    file_name, icon, meta_line, details = _card_parts(file_info, message_id, origin)
    ttl_text = format_ttl(Config.STREAM_URL_TTL)
    lines = [
        f"{icon} <b>{esc(file_name)}</b>",
        f"<i>{esc(meta_line)}</i>",
        "",
        "<blockquote>" + "\n".join(esc(d) for d in details) + "</blockquote>",
        "",
        "🔗 Tap link to copy",
        f"<code>{esc(stream_link)}</code>",
        "",
        f"🔐 Signed · ⏳ Valid {ttl_text}",
    ]
    return "\n".join(lines)


def build_stream_card_markdown(file_info: dict, stream_link: str, message_id, origin: str = "Direct upload") -> str:
    """Fallback card for Pyrogram Markdown (no blockquote / HTML)."""
    file_name, icon, meta_line, details = _card_parts(file_info, message_id, origin)
    ttl_text = format_ttl(Config.STREAM_URL_TTL)
    safe_name = file_name.replace("*", "").replace("`", "").replace("_", " ")
    safe_details = [d.replace("**", "").replace("`", "").replace("*", "") for d in details]
    safe_meta = meta_line.replace("*", "").replace("_", " ").replace("`", "")
    lines = [
        f"{icon} **{safe_name}**",
        f"_{safe_meta}_",
        "",
        *[f"┃ {d}" for d in safe_details],
        "",
        "🔗 Tap link to copy",
        f"`{stream_link}`",
        "",
        f"🔐 Signed · ⏳ Valid {ttl_text}",
    ]
    return "\n".join(lines)


def build_stream_keyboard(stream_link: str) -> dict:
    """Bot API inline keyboard with one-tap copy_text button."""
    return {
        "inline_keyboard": [
            [
                {"text": "▶️ Stream Now", "url": stream_link},
                {"text": "📋 Copy Link", "copy_text": {"text": stream_link}},
            ],
            [
                {"text": "📥 Download", "url": stream_link},
            ],
        ]
    }


async def send_stream_card(
    chat_id: int,
    file_info: dict,
    stream_link: str,
    message_id,
    origin: str = "Direct upload",
    reply_to_message_id: int = None,
) -> bool:
    """Send the HTML stream card through the Telegram Bot API.

    Returns True on success, False on any failure so callers can fall back
    to a plain Pyrogram message.
    """
    if not Config.BOT_TOKEN:
        return False
    payload = {
        "chat_id": chat_id,
        "text": build_stream_card_html(file_info, stream_link, message_id, origin),
        "parse_mode": "HTML",
        "reply_markup": build_stream_keyboard(stream_link),
        "link_preview_options": {"is_disabled": True},
    }
    if reply_to_message_id:
        payload["reply_parameters"] = {
            "message_id": reply_to_message_id,
            "allow_sending_without_reply": True,
        }
    url = f"{TELEGRAM_API}/bot{Config.BOT_TOKEN}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(url, json=payload)
            data = resp.json()
        if not data.get("ok"):
            logger.warning("Bot API sendMessage failed: %s", data.get("description"))
            return False
        return True
    except Exception as e:
        logger.warning("Bot API sendMessage error: %s", e)
        return False
