"""
ByteStreamer - Advanced file streaming with caching and session management
Inspired by: https://github.com/eyaadh/megadlbot_oss
"""
import copy
import time
import asyncio
import logging
from collections import OrderedDict
from typing import Union, AsyncGenerator
from pyrogram import Client
from pyrogram.file_id import FileId, FileType, ThumbnailSource
from pyrogram.session import Session, Auth
from pyrogram.errors import (
    AuthBytesInvalid, FileMigrate, FloodWait,
    FileReferenceExpired, FileReferenceInvalid,
)
from pyrogram import raw, utils

logger = logging.getLogger(__name__)

MAX_FILE_REF_RETRIES = 3
MAX_MIGRATE_RETRIES = 5


def _file_id_for_dc(file_id: FileId, dc_id: int) -> FileId:
    """Return a copy of FileId pointing at a different data center."""
    new_file_id = copy.copy(file_id)
    try:
        new_file_id.dc_id = dc_id
    except Exception:
        object.__setattr__(new_file_id, "dc_id", dc_id)
    return new_file_id


class TTLCache:
    """Simple bounded cache with per-entry TTL and max size."""

    def __init__(self, maxsize: int = 1024, ttl: int = 600):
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

    def clear(self):
        self._cache.clear()


class ByteStreamer:
    """
    Handles file streaming with automatic file_reference refresh
    and DC migration support.
    """

    def __init__(self, client: Client):
        self.client: Client = client
        logger.info("ByteStreamer initialized")

    async def close(self):
        logger.info("ByteStreamer closed")

    def get_file_properties_from_media(self, media) -> FileId:
        """Decode FileId directly from an already-fetched media object.
        Always decodes fresh — file_references rotate and caching them causes stale refs."""
        return FileId.decode(media.file_id)

    async def refresh_file_reference(self, chat_id: int, message_id: int) -> FileId:
        """Re-fetch message from Telegram to get a fresh file_reference."""
        try:
            msg = await self.client.get_messages(chat_id, message_id)
            if not msg or not msg.media:
                raise ValueError(f"No media found in message {message_id}")
            media = getattr(msg, msg.media.value)
            return self.get_file_properties_from_media(media)
        except Exception as e:
            logger.error("Failed to refresh file reference for %s/%s: %s", chat_id, message_id, e)
            raise

    async def generate_media_session(self, client: Client, file_id: FileId) -> Session:
        media_session = client.media_sessions.get(file_id.dc_id, None)

        if media_session is None:
            if file_id.dc_id != await client.storage.dc_id():
                media_session = Session(
                    client,
                    file_id.dc_id,
                    await Auth(
                        client, file_id.dc_id, await client.storage.test_mode()
                    ).create(),
                    await client.storage.test_mode(),
                    is_media=True,
                )
                await media_session.start()

                for attempt in range(6):
                    try:
                        exported_auth = await client.invoke(
                            raw.functions.auth.ExportAuthorization(dc_id=file_id.dc_id)
                        )
                        await media_session.send(
                            raw.functions.auth.ImportAuthorization(
                                id=exported_auth.id, bytes=exported_auth.bytes
                            )
                        )
                        break
                    except AuthBytesInvalid:
                        logger.debug("Invalid auth bytes for DC %s, attempt %s", file_id.dc_id, attempt + 1)
                        if attempt == 5:
                            await media_session.stop()
                            raise
                        continue
            else:
                media_session = Session(
                    client,
                    file_id.dc_id,
                    await client.storage.auth_key(),
                    await client.storage.test_mode(),
                    is_media=True,
                )
                await media_session.start()

            logger.debug("Created media session for DC %s", file_id.dc_id)
            client.media_sessions[file_id.dc_id] = media_session
        else:
            logger.debug("Using cached media session for DC %s", file_id.dc_id)

        return media_session

    @staticmethod
    async def get_location(file_id: FileId) -> Union[
        raw.types.InputPhotoFileLocation,
        raw.types.InputDocumentFileLocation,
        raw.types.InputPeerPhotoFileLocation,
    ]:
        file_type = file_id.file_type

        if file_type == FileType.CHAT_PHOTO:
            if file_id.chat_id > 0:
                peer = raw.types.InputPeerUser(
                    user_id=file_id.chat_id, access_hash=file_id.chat_access_hash
                )
            else:
                if file_id.chat_access_hash == 0:
                    peer = raw.types.InputPeerChat(chat_id=-file_id.chat_id)
                else:
                    peer = raw.types.InputPeerChannel(
                        channel_id=utils.get_channel_id(file_id.chat_id),
                        access_hash=file_id.chat_access_hash,
                    )

            location = raw.types.InputPeerPhotoFileLocation(
                peer=peer,
                volume_id=file_id.volume_id,
                local_id=file_id.local_id,
                big=file_id.thumbnail_source == ThumbnailSource.CHAT_PHOTO_BIG,
            )
        elif file_type == FileType.PHOTO:
            location = raw.types.InputPhotoFileLocation(
                id=file_id.media_id,
                access_hash=file_id.access_hash,
                file_reference=file_id.file_reference,
                thumb_size=file_id.thumbnail_size,
            )
        else:
            location = raw.types.InputDocumentFileLocation(
                id=file_id.media_id,
                access_hash=file_id.access_hash,
                file_reference=file_id.file_reference,
                thumb_size=file_id.thumbnail_size,
            )

        return location

    async def _stream_chunks(
        self,
        initial_response,
        media_session,
        location,
        start_part: int,
        start_offset: int,
        first_part_cut: int,
        last_part_cut: int,
        part_count: int,
        chunk_size: int,
    ) -> AsyncGenerator[bytes, None]:
        """Core chunk-yield loop used by yield_file and FileMigrate retry."""
        current_part = start_part
        offset = start_offset
        r = initial_response

        if isinstance(r, raw.types.upload.File):
            while True:
                chunk = r.bytes
                if not chunk:
                    break

                if part_count == 1:
                    yield chunk[first_part_cut:last_part_cut]
                elif current_part == 1:
                    yield chunk[first_part_cut:]
                elif current_part == part_count:
                    yield chunk[:last_part_cut]
                else:
                    yield chunk

                current_part += 1
                offset += chunk_size

                if current_part > part_count:
                    break

                r = await media_session.send(
                    raw.functions.upload.GetFile(
                        location=location, offset=offset, limit=chunk_size
                    ),
                )

    async def yield_file(
        self,
        file_id: FileId,
        chat_id: int,
        message_id: int,
        offset: int,
        first_part_cut: int,
        last_part_cut: int,
        part_count: int,
        chunk_size: int,
    ) -> AsyncGenerator[bytes, None]:
        """
        Yield file chunks with automatic handling for:
        - FileReferenceExpired: re-fetches message, gets fresh reference, retries
        - FileMigrate: switches to correct DC, retries
        - FloodWait: sleeps and retries
        """
        client = self.client
        current_part = 1

        logger.debug("Starting to yield file %s/%s with %s parts", chat_id, message_id, part_count)

        media_session = await self.generate_media_session(client, file_id)
        location = await self.get_location(file_id)

        try:
            r = await media_session.send(
                raw.functions.upload.GetFile(
                    location=location, offset=offset, limit=chunk_size
                ),
            )

            async for chunk in self._stream_chunks(
                r, media_session, location,
                current_part, offset, first_part_cut, last_part_cut,
                part_count, chunk_size
            ):
                yield chunk
                current_part += 1
                offset += chunk_size

        except (FileReferenceExpired, FileReferenceInvalid) as e:
            logger.warning("FileReference expired for %s/%s, refreshing...", chat_id, message_id)
            for attempt in range(MAX_FILE_REF_RETRIES):
                try:
                    file_id = await self.refresh_file_reference(chat_id, message_id)
                    location = await self.get_location(file_id)
                    media_session = await self.generate_media_session(client, file_id)
                    remaining_parts = part_count - current_part + 1
                    # Preserve the original cut only if nothing was sent yet;
                    # otherwise offset already points at the next full part.
                    retry_first_cut = first_part_cut if current_part == 1 else 0
                    if remaining_parts > 0:
                        async for chunk in self.yield_file(
                            file_id, chat_id, message_id,
                            offset, retry_first_cut, last_part_cut,
                            remaining_parts, chunk_size
                        ):
                            yield chunk
                    return
                except (FileReferenceExpired, FileReferenceInvalid):
                    logger.warning("FileReference still expired after refresh, attempt %s/%s", attempt + 1, MAX_FILE_REF_RETRIES)
                    if attempt < MAX_FILE_REF_RETRIES - 1:
                        await asyncio.sleep(1)
                    continue
            logger.error("Failed to refresh file reference after %s attempts for %s/%s", MAX_FILE_REF_RETRIES, chat_id, message_id)

        except FileMigrate as e:
            target_dc = e.value
            logger.warning("FileMigrate to DC %s for %s/%s", target_dc, chat_id, message_id)
            for attempt in range(MAX_MIGRATE_RETRIES):
                try:
                    # Point the FileId at the DC that actually owns the file so a
                    # session for the target DC is used/created.
                    file_id = _file_id_for_dc(file_id, target_dc)
                    media_session = await self.generate_media_session(client, file_id)
                    location = await self.get_location(file_id)
                    r = await media_session.send(
                        raw.functions.upload.GetFile(
                            location=location, offset=offset, limit=chunk_size
                        ),
                    )
                    async for chunk in self._stream_chunks(
                        r, media_session, location,
                        current_part, offset, first_part_cut, last_part_cut,
                        part_count, chunk_size
                    ):
                        yield chunk
                        current_part += 1
                        offset += chunk_size
                    return
                except FileMigrate as inner_e:
                    e = inner_e
                    target_dc = e.value
                    logger.info("Still migrating, attempt %s/%s", attempt + 1, MAX_MIGRATE_RETRIES)
                    continue
                except Exception as retry_err:
                    logger.exception("Retry after FileMigrate failed: %s", retry_err)
                    return
            logger.error("Exceeded max DC migration attempts for %s/%s", chat_id, message_id)

        except FloodWait as e:
            logger.warning("FloodWait during file yield: %s", e.value)
            await asyncio.sleep(e.value)
            remaining_parts = part_count - current_part + 1
            retry_first_cut = first_part_cut if current_part == 1 else 0
            if remaining_parts > 0:
                async for chunk in self.yield_file(
                    file_id, chat_id, message_id,
                    offset, retry_first_cut, last_part_cut,
                    remaining_parts, chunk_size
                ):
                    yield chunk

        except (TimeoutError, AttributeError) as e:
            logger.error("Error while yielding file: %s", e)

        except Exception as e:
            logger.exception("Unexpected error during file yield: %s", e)

        finally:
            logger.debug("Finished yielding file with %s parts", current_part - 1)
