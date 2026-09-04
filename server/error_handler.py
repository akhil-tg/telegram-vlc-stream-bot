import logging
import traceback

logger = logging.getLogger(__name__)


class AIErrorMiddleware:
    """
    Raw ASGI middleware that does NOT buffer StreamingResponse bodies.
    Unlike Starlette's BaseHTTPMiddleware, this passes the response
    body through without reading it into memory.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        try:
            await self.app(scope, receive, send)
        except Exception as exc:
            tb_str = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))

            diagnosis = "Unknown Error"
            recommendation = "Check logs for details."

            if "FileMigrate" in str(exc) or "FILE_MIGRATE" in str(exc):
                diagnosis = "Data Center Migration Error"
                recommendation = "The file is on a different server (DC). The bot attempted to switch DCs but failed."
            elif "AUTH_KEY_UNREGISTERED" in str(exc):
                diagnosis = "Authentication Key Error"
                recommendation = "The bot's session key is invalid for the current DC. Re-login or session regeneration required."
            elif "Client has not been started yet" in str(exc):
                diagnosis = "Client State Error"
                recommendation = "The Pyrogram client is disconnected or wasn't started properly before use."
            elif "FloodWait" in str(exc):
                diagnosis = "Telegram Rate Limit"
                recommendation = "Too many requests. The bot must wait before retrying."

            log_report = (
                f"\n{'='*40}\n"
                f"AI ERROR DIAGNOSIS SYSTEM\n"
                f"{'='*40}\n"
                f"Request: {scope.get('method', '?')} {scope.get('path', '?')}\n"
                f"Error Type: {type(exc).__name__}\n"
                f"Message: {str(exc)}\n"
                f"Diagnosis: {diagnosis}\n"
                f"Recommendation: {recommendation}\n"
                f"{'-'*40}\n"
                f"Traceback:\n{tb_str}\n"
                f"{'='*40}\n"
            )

            logger.error(log_report)
            raise exc
