"""
Signed, expiring stream URLs.

Every stream link embeds a short-lived HMAC token so that
/stream/{chat_id}/{message_id} cannot be enumerated by guessing IDs.
"""
import hashlib
import hmac
import time

from config import Config

TOKEN_PARAM = "t"


def _secret() -> bytes:
    material = Config.STREAM_SECRET or f"{Config.BOT_TOKEN}:{Config.API_HASH}"
    return hashlib.sha256(material.encode("utf-8")).digest()


def _sign(chat_id, message_id: int, expiry: int) -> str:
    payload = f"{chat_id}:{message_id}:{expiry}".encode("utf-8")
    return hmac.new(_secret(), payload, hashlib.sha256).hexdigest()[:32]


def make_stream_token(chat_id, message_id: int, ttl: int = None) -> str:
    lifetime = Config.STREAM_URL_TTL if ttl is None else ttl
    expiry = int(time.time()) + lifetime
    return f"{expiry}.{_sign(chat_id, message_id, expiry)}"


def verify_stream_token(chat_id, message_id: int, token: str) -> bool:
    if not token or "." not in token:
        return False
    expiry_part, signature = token.split(".", 1)
    try:
        expiry = int(expiry_part)
    except ValueError:
        return False
    if expiry < int(time.time()):
        return False
    return hmac.compare_digest(signature, _sign(chat_id, message_id, expiry))


def make_stream_url(chat_id, message_id: int, base_url: str = None, ttl: int = None) -> str:
    base = (base_url or Config.URL).rstrip("/")
    token = make_stream_token(chat_id, message_id, ttl)
    return f"{base}/stream/{chat_id}/{message_id}?{TOKEN_PARAM}={token}"
