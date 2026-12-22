"""
Telegram VLC Stream Bot
Copyright (c) 2025 Akhil TG. All Rights Reserved.

This bot allows streaming of large media files from Telegram directly to VLC
or any media player without requiring a full download.
"""

import os
import sys
import asyncio

# Ensure the working directory and sys.path are set to the script's directory
current_dir = os.path.dirname(os.path.abspath(__file__))
os.chdir(current_dir)
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)

import logging
from logging.handlers import RotatingFileHandler
import uvicorn
from fastapi import FastAPI
from bot_client import bot, SESSION_DIR
from server.routes_improved import router, init_streamer, shutdown_streamer
from config import Config
from http_poller import HTTPPoller

# Only delete corrupt/empty session files (not healthy ones)
session_file = os.path.join(SESSION_DIR, "StreamBot.session")
if os.path.exists(session_file) and os.path.getsize(session_file) == 0:
    os.remove(session_file)

# Configure logging with rotation
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        RotatingFileHandler("bot.log", maxBytes=5*1024*1024, backupCount=3),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Track active streams for graceful shutdown
active_streams = 0
shutdown_event = asyncio.Event()

# HTTP Poller instance
http_poller: HTTPPoller = None

from contextlib import asynccontextmanager

async def _start_bot_background():
    """Connect the bot in the background so the web server never blocks on startup."""
    from pyrogram.errors import FloodWait
    max_retries = 10
    for attempt in range(max_retries):
        try:
            logger.info("Attempting to start bot (Attempt %s/%s)...", attempt + 1, max_retries)
            bot.boot_status = f"Connecting... (Attempt {attempt + 1})"
            await bot.start()
            bot.boot_status = "Online"
            # Initialize ByteStreamer eagerly
            init_streamer(bot)
            logger.info("Bot Started!")
            return
        except FloodWait as e:
            wait_time = e.value
            bot.boot_status = f"FloodWait: waiting {wait_time}s"
            logger.warning("FloodWait: Telegram requires a wait of %s seconds.", wait_time)
            await asyncio.sleep(wait_time)
        except Exception as e:
            bot.boot_status = f"Error: {e}"
            logger.error("Failed to start bot: %s", e)
            await asyncio.sleep(5)
    bot.boot_status = "Failed to start (Max retries)"
    logger.error("Max retries reached. Bot will not start.")


async def _start_http_poller_background():
    """Start the HTTP Bot API poller for receiving updates."""
    global http_poller
    await asyncio.sleep(3)  # Wait for Pyrogram to connect first
    http_poller = HTTPPoller(pyrogram_client=bot)
    logger.info("Starting HTTP Bot API poller...")
    bot.boot_status = "HTTP Poller: Starting..."
    try:
        await http_poller.start()
    except Exception as e:
        logger.error("HTTP Poller error: %s", e)
        bot.boot_status = f"HTTP Poller Error: {e}"


@asynccontextmanager
async def lifespan(app: FastAPI):
    bot.task = None
    bot.http_poller_task = None
    if not Config.API_ID or not Config.API_HASH or not Config.BOT_TOKEN:
        logger.error("API_ID, API_HASH, or BOT_TOKEN not found in .env file.")
        yield
    else:
        bot.task = asyncio.create_task(_start_bot_background())
        if Config.UPDATE_MODE == "botapi":
            logger.info("Update mode: botapi (HTTP poller only; Pyrogram plugins disabled)")
            bot.http_poller_task = asyncio.create_task(_start_http_poller_background())
        else:
            if Config.UPDATE_MODE != "mtproto":
                logger.warning("Unknown UPDATE_MODE=%r, falling back to mtproto", Config.UPDATE_MODE)
            logger.info("Update mode: mtproto (Pyrogram plugins only; HTTP poller disabled)")
        yield

    # Graceful shutdown: wait for active streams to complete (max 10s)
    if active_streams > 0:
        logger.info("Waiting for %s active stream(s) to complete...", active_streams)
        try:
            await asyncio.wait_for(shutdown_event.wait(), timeout=10.0)
        except asyncio.TimeoutError:
            logger.warning("Timed out waiting for active streams, forcing shutdown")

    try:
        # Stop HTTP poller first
        if http_poller:
            await http_poller.stop()
            logger.info("HTTP Poller Stopped")

        await shutdown_streamer()
        # Clean up DC clients
        from server.dc_manager import cleanup_dc_clients
        await cleanup_dc_clients()
        if getattr(bot, "http_poller_task", None):
            bot.http_poller_task.cancel()
            try:
                await bot.http_poller_task
            except asyncio.CancelledError:
                pass
        if getattr(bot, "task", None):
            bot.task.cancel()
            try:
                await bot.task
            except asyncio.CancelledError:
                pass
        await bot.stop()
        logger.info("Bot Stopped")
    except Exception as e:
        logger.error("Bot shutdown error: %s", e)

app = FastAPI(lifespan=lifespan)

# Add AI Error Handler Middleware
from server.error_handler import AIErrorMiddleware
app.add_middleware(AIErrorMiddleware)

app.include_router(router)

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=Config.HOST,
        port=Config.PORT,
        workers=1
    )
