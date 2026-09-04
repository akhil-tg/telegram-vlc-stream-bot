"""
DC Manager - Cleanup utility for DC clients.
Note: ByteStreamer handles DC session management directly via client.media_sessions.
This module only provides shutdown cleanup.
"""
import logging

logger = logging.getLogger(__name__)


async def cleanup_dc_clients():
    """No-op for backward compatibility.
    ByteStreamer manages sessions via client.media_sessions, which are
    cleaned up when the Pyrogram client stops.
    """
    pass
