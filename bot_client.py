"""
Telegram VLC Stream Bot - Bot Client Module
Copyright (c) 2025 Akhil TG. All Rights Reserved.
"""

from pyrogram import Client
from config import Config
import os
import shutil
import logging

logger = logging.getLogger(__name__)

SESSION_DIR = os.getenv("SESSION_DIR", "/app/sessions" if os.path.exists("/app/sessions") else ".")
os.makedirs(SESSION_DIR, exist_ok=True)


class Bot(Client):
    def __init__(self):
        super().__init__(
            "StreamBot",
            api_id=Config.API_ID,
            api_hash=Config.API_HASH,
            bot_token=Config.BOT_TOKEN,
            # In "botapi" mode the HTTP poller owns all update handling, so
            # Pyrogram must not load plugins or updates get processed twice.
            plugins=dict(root="plugins") if Config.UPDATE_MODE != "botapi" else None,
            workdir=SESSION_DIR,
        )
        self.boot_status = "Starting..."

    async def start(self):
        await super().start()
        logger.info("Pyrogram MTProto client connected successfully")

    async def stop(self, *args):
        try:
            await super().stop()
        except RuntimeError as e:
            if "attached to a different loop" not in str(e):
                raise

bot = Bot()
