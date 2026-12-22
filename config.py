"""
Telegram VLC Stream Bot - Configuration Module
Copyright (c) 2025 Akhil TG. All Rights Reserved.
"""

import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    API_ID = int(os.getenv("API_ID", "0"))
    API_HASH = os.getenv("API_HASH", "")
    BOT_TOKEN = os.getenv("BOT_TOKEN", "")
    PORT = int(os.getenv("PORT", "8080"))
    HOST = os.getenv("HOST", "0.0.0.0")
    URL = os.getenv("URL", "http://localhost:8080")

    # Update handling: "mtproto" (Pyrogram only, default) or "botapi" (HTTP poller only).
    # Never run both at once - every message would be handled twice.
    UPDATE_MODE = (os.getenv("UPDATE_MODE") or "mtproto").strip().lower()

    # Stream link signing (defaults to a key derived from bot credentials)
    STREAM_SECRET = os.getenv("STREAM_SECRET", "")
    STREAM_URL_TTL = int(os.getenv("STREAM_URL_TTL") or "86400")  # seconds

    # Maximum messages a single /batch command may span
    MAX_BATCH_MESSAGES = int(os.getenv("MAX_BATCH_MESSAGES") or "100")
    
    # Admin Settings
    ADMINS = [int(x) for x in os.getenv("ADMINS", "").split()] if os.getenv("ADMINS") else []
    FORCE_SUB_CHANNEL = os.getenv("FORCE_SUB_CHANNEL", "") # Channel ID or Username
    LOG_CHANNEL = int(os.getenv("LOG_CHANNEL") or "0") # Log Channel ID
    
    # Database
    DATABASE_URL = os.getenv("DATABASE_URL", "")
