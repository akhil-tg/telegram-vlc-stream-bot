"""
Improved streaming routes with ByteStreamer integration
"""
import re
import time
import math
import logging
import asyncio
import mimetypes
from collections import OrderedDict
from urllib.parse import quote
from fastapi import APIRouter, Request, HTTPException, Response
from fastapi.responses import StreamingResponse
from bot_client import bot
from server.byte_streamer import ByteStreamer
from stream_links import TOKEN_PARAM, verify_stream_token

router = APIRouter()
logger = logging.getLogger(__name__)

_RANGE_RE = re.compile(r"(\d*)-(\d*)")
_SUFFIX_RANGE_RE = re.compile(r"-(\d+)")


class RateLimiter:
    """In-memory per-IP rate limiter with bounded key storage."""

    def __init__(self, max_requests: int = 30, window_seconds: int = 60, max_keys: int = 10000):
        self._max = max_requests
        self._window = window_seconds
        self._max_keys = max_keys
        self._hits: OrderedDict[str, list] = OrderedDict()

    def is_allowed(self, key: str) -> bool:
        now = time.monotonic()
        hits = [t for t in self._hits.get(key, []) if now - t < self._window]
        if len(hits) >= self._max:
            self._hits[key] = hits
            self._hits.move_to_end(key)
            return False
        hits.append(now)
        self._hits[key] = hits
        self._hits.move_to_end(key)
        # Drop oldest entries if the map grows too large
        while len(self._hits) > self._max_keys:
            self._hits.popitem(last=False)
        return True


def _ascii_filename(name: str) -> str:
    """Safe ASCII fallback for Content-Disposition."""
    cleaned = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name)
    return cleaned.strip() or "file"


def _content_disposition(file_name: str) -> str:
    """Build an RFC 6266/5987 compliant header that survives non-ASCII names."""
    fallback = _ascii_filename(file_name)
    encoded = quote(file_name, safe="")
    return f"inline; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


def _parse_range(range_header: str, file_size: int):
    """Return (start, end) for a single byte range, or None if unparseable."""
    if not range_header or not range_header.startswith("bytes="):
        return None
    value = range_header[len("bytes="):].split(",", 1)[0].strip()
    suffix = _SUFFIX_RANGE_RE.fullmatch(value)
    if suffix:
        length = int(suffix.group(1))
        if length <= 0:
            return None
        start = max(file_size - length, 0)
        return start, file_size - 1
    match = _RANGE_RE.fullmatch(value)
    if not match or not match.group(1):
        return None
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else file_size - 1
    end = min(end, file_size - 1)
    return start, end


class MetadataCache:
    """Bounded TTL cache for stable message metadata only (no FileId)."""

    def __init__(self, maxsize: int = 512, ttl: int = 60):
        self._maxsize = maxsize
        self._ttl = ttl
        self._cache: OrderedDict[str, tuple] = OrderedDict()

    def get(self, key: str):
        if key in self._cache:
            value, ts = self._cache[key]
            if time.monotonic() - ts < self._ttl:
                self._cache.move_to_end(key)
                return value
            del self._cache[key]
        return None

    def set(self, key: str, value):
        if key in self._cache:
            del self._cache[key]
        elif len(self._cache) >= self._maxsize:
            self._cache.popitem(last=False)
        self._cache[key] = (value, time.monotonic())


# Module-level singletons
byte_streamer: ByteStreamer = None
rate_limiter = RateLimiter(max_requests=30, window_seconds=60)


def init_streamer(client) -> ByteStreamer:
    """Eagerly create the ByteStreamer singleton."""
    global byte_streamer
    if byte_streamer is None:
        byte_streamer = ByteStreamer(client)
    return byte_streamer


async def shutdown_streamer():
    """Cancel cleanup tasks on shutdown."""
    global byte_streamer
    if byte_streamer is not None:
        await byte_streamer.close()
        byte_streamer = None


@router.api_route("/stream/{chat_id}/{message_id}", methods=["GET", "HEAD"])
async def stream_media(chat_id: int, message_id: int, request: Request):
    """
    Stream media files from Telegram with Range request support.
    FileId is always decoded fresh to avoid stale file_reference issues.
    """
    logger.debug("Stream request: Chat %s, Message %s", chat_id, message_id)

    # Rate limit per IP
    client_ip = request.client.host if request.client else "unknown"
    if not rate_limiter.is_allowed(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded. Try again later.")

    # Require a valid signed token so stream URLs cannot be guessed/enumerated
    token = request.query_params.get(TOKEN_PARAM, "")
    if not verify_stream_token(chat_id, message_id, token):
        raise HTTPException(status_code=403, detail="Invalid or expired stream link")

    if not bot.is_connected:
        logger.warning("Bot not connected. Status: %s", bot.boot_status)
        raise HTTPException(status_code=503, detail="Bot is not connected. Please wait for startup.")

    # Always fetch message to get a fresh file_reference
    try:
        msg = await bot.get_messages(chat_id, message_id)
    except Exception as e:
        logger.error("Failed to get message %s from chat %s: %s", message_id, chat_id, e)
        raise HTTPException(status_code=404, detail="Message not found")

    if not msg or not msg.media:
        raise HTTPException(status_code=404, detail="No media found in message")

    media = getattr(msg, msg.media.value)
    file_size = getattr(media, "file_size", None)
    if not file_size:
        raise HTTPException(status_code=404, detail="Media has no downloadable file")
    is_photo = msg.media.value == "photo"
    mime_type = getattr(media, "mime_type", None) or ("image/jpeg" if is_photo else "application/octet-stream")
    file_name = getattr(media, "file_name", None) or ("photo.jpg" if is_photo else "file.bin")

    if mime_type == "application/octet-stream" and file_name:
        guessed_type, _ = mimetypes.guess_type(file_name)
        if guessed_type:
            mime_type = guessed_type

    # Decode FileId from fresh media — ensures file_reference is current
    streamer = byte_streamer or init_streamer(bot)
    file_id_obj = streamer.get_file_properties_from_media(media)

    # Parse Range header (supports "bytes=a-b", "bytes=a-", "bytes=-n")
    range_header = request.headers.get("range")
    parsed_range = _parse_range(range_header, file_size) if range_header else None
    if range_header and parsed_range is None:
        logger.warning("Ignoring unsupported/invalid Range header: %r", range_header)
        range_header = None
    if parsed_range is not None:
        start, end = parsed_range
        if start >= file_size or start < 0 or end < start:
            return Response(
                status_code=416,
                headers={"Content-Range": f"bytes */{file_size}"}
            )
    else:
        start, end = 0, file_size - 1

    # Calculate chunk parameters (aligned to 4096 bytes for Telegram)
    chunk_size = 1024 * 1024  # 1 MB chunks
    until_bytes = min(end, file_size - 1)

    offset = start - (start % chunk_size)
    first_part_cut = start - offset
    last_part_cut = (until_bytes % chunk_size) + 1

    part_count = math.ceil((until_bytes + 1) / chunk_size) - math.floor(offset / chunk_size)
    req_length = until_bytes - start + 1
    is_partial = parsed_range is not None

    logger.debug(
        "Range: %s-%s/%s, Offset: %s, Parts: %s, First cut: %s, Last cut: %s",
        start, until_bytes, file_size, offset, part_count, first_part_cut, last_part_cut
    )

    headers = {
        "Content-Type": mime_type,
        "Content-Length": str(req_length),
        "Content-Disposition": _content_disposition(file_name),
        "Accept-Ranges": "bytes",
    }
    if is_partial:
        headers["Content-Range"] = f"bytes {start}-{until_bytes}/{file_size}"

    if request.method == "HEAD":
        return Response(status_code=206 if is_partial else 200, headers=headers)

    # Track active streams for graceful shutdown
    import main
    main.active_streams += 1
    shutdown_event = main.shutdown_event

    async def stream_generator():
        try:
            async for chunk in streamer.yield_file(
                file_id_obj,
                chat_id,
                message_id,
                offset,
                first_part_cut,
                last_part_cut,
                part_count,
                chunk_size
            ):
                yield chunk
        except Exception as e:
            logger.error("Streaming error: %s", e)
        finally:
            main.active_streams -= 1
            if main.active_streams <= 0:
                shutdown_event.set()

    return StreamingResponse(
        stream_generator(),
        status_code=206 if is_partial else 200,
        headers=headers,
        media_type=mime_type
    )


@router.get("/")
async def root():
    """Root endpoint with bot status."""
    return {
        "status": "running",
        "service": "Telegram Stream Bot",
        "version": "2.0.0",
        "bot_status": bot.boot_status if hasattr(bot, 'boot_status') else "Unknown",
        "features": [
            "Range request support",
            "Media session management",
            "VLC compatible streaming"
        ],
        "message": "Send a file to the bot to get a stream link."
    }


@router.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "healthy",
        "bot_connected": bot.is_connected,
        "bot_status": bot.boot_status if hasattr(bot, 'boot_status') else "Unknown"
    }
