import os
import time
import asyncio
import logging
from datetime import datetime
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from pyrogram.errors import FloodWait, UserIsBlocked, InputUserDeactivated
from config import Config
from database import db

logger = logging.getLogger(__name__)

# Fallback JSON storage if DB is not available
import json
USERS_FILE = "users.json"

# Store broadcast state with TTL
broadcast_state = {}
_BROADCAST_STATE_TTL = 300  # 5 minutes


def _clean_stale_states():
    """Remove broadcast states older than _BROADCAST_STATE_TTL."""
    now = time.time()
    stale = [uid for uid, data in broadcast_state.items()
             if now - data.get("ts", 0) > _BROADCAST_STATE_TTL]
    for uid in stale:
        del broadcast_state[uid]


def _set_state(user_id, state):
    broadcast_state[user_id] = {"state": state, "ts": time.time()}


def _get_state(user_id):
    data = broadcast_state.get(user_id)
    if data and time.time() - data.get("ts", 0) < _BROADCAST_STATE_TTL:
        return data["state"]
    broadcast_state.pop(user_id, None)
    return None


def load_users_local():
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_user_local(user_id):
    users = load_users_local()
    if user_id not in users:
        users.add(user_id)
        with open(USERS_FILE, "w") as f:
            json.dump(list(users), f)


async def add_user(user_id, user_obj=None, client=None):
    try:
        is_new = False
        if db:
            user_data = None
            if user_obj:
                user_data = {
                    'username': user_obj.username,
                    'first_name': user_obj.first_name,
                    'last_name': user_obj.last_name,
                    'is_premium': getattr(user_obj, 'is_premium', False),
                    'language_code': getattr(user_obj, 'language_code', None)
                }
            if await db.add_user(user_id, user_data):
                is_new = True
        else:
            if user_id not in load_users_local():
                save_user_local(user_id)
                is_new = True

        if is_new and client and Config.LOG_CHANNEL and user_obj:
            try:
                log_text = (
                    "**#NEW_USER**\n\n"
                    f"**User:** [{user_obj.first_name}](tg://user?id={user_id})\n"
                    f"**ID:** `{user_id}`\n"
                    f"**Username:** @{user_obj.username if user_obj.username else 'None'}\n"
                    f"**Language:** {getattr(user_obj, 'language_code', 'N/A')}"
                )
                await client.send_message(Config.LOG_CHANNEL, log_text)
            except Exception as e:
                logger.error("Error sending new user log: %s", e)

    except Exception as e:
        if "duplicate" not in str(e).lower():
            logger.error("Error adding user %s: %s", user_id, e)
        try:
            save_user_local(user_id)
        except Exception:
            pass


async def get_users_count():
    try:
        if db:
            count = await db.total_users_count()
            if count == 0:
                local_count = len(load_users_local())
                return local_count if local_count > 0 else 0
            return count
        else:
            return len(load_users_local())
    except Exception as e:
        logger.error("Error getting user count: %s", e)
        return len(load_users_local())


async def get_all_users():
    try:
        if db:
            users = await db.get_all_users()
            if not users:
                local_users = list(load_users_local())
                return local_users if local_users else []
            return users
        else:
            return list(load_users_local())
    except Exception as e:
        logger.error("Error getting all users: %s", e)
        return list(load_users_local())


def is_admin(user_id):
    return user_id in Config.ADMINS


def format_time(dt):
    if not dt:
        return "N/A"
    if isinstance(dt, str):
        return dt
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def time_ago(dt):
    if not dt:
        return "N/A"
    if isinstance(dt, str):
        return "N/A"
    now = datetime.now(tz=dt.tzinfo) if dt.tzinfo else datetime.now()
    delta = now - dt
    if delta.days > 0:
        return f"{delta.days} day{'s' if delta.days > 1 else ''} ago"
    elif delta.seconds >= 3600:
        hours = delta.seconds // 3600
        return f"{hours} hour{'s' if hours > 1 else ''} ago"
    elif delta.seconds >= 60:
        minutes = delta.seconds // 60
        return f"{minutes} minute{'s' if minutes > 1 else ''} ago"
    else:
        return "Just now"


def build_user_info(user, user_db_data=None, search_id=None):
    """Build the user info display string. Used in 3 places to avoid duplication."""
    uid = user.id if user else search_id
    name = f"{user.first_name} {user.last_name or ''}" if user else user_db_data.get('first_name', 'N/A') + ' ' + (user_db_data.get('last_name', '') or '')
    username = f"@{user.username}" if user and user.username else f"@{user_db_data.get('username')}" if user_db_data and user_db_data.get('username') else "@None"
    premium = 'Yes' if (user and getattr(user, 'is_premium', False)) or (user_db_data and user_db_data.get('is_premium', False)) else 'No'
    is_bot = user.is_bot if user else 'N/A'
    lang = (getattr(user, 'language_code', None) or 'N/A').upper() if user else (user_db_data.get('language_code', 'N/A') or 'N/A').upper()
    status = 'Verified' if user and user.is_verified else 'Active' if user else 'Unknown'

    user_info = (
        "╔═══════════════════════════╗\n"
        "║   👤 **USER DETAILS**   ║\n"
        "╚═══════════════════════════╝\n\n"
        "**📋 PROFILE INFORMATION**\n"
        f"┣━ 🆔 **ID:** `{uid}`\n"
        f"┣━ 👤 **Name:** {name}\n"
        f"┣━ 📱 **Username:** {username}\n"
        f"┣━ 💎 **Premium:** {'✅ Yes' if premium == 'Yes' else '❌ No'}\n"
        f"┣━ 🤖 **Bot:** {is_bot}\n"
        f"┣━ 🌐 **Language:** {lang}\n"
    )

    if user_db_data:
        user_info += (
            f"┗━ 🔐 **Status:** {status}\n\n"
            "**📊 ACTIVITY STATISTICS**\n"
            f"┣━ 🎬 **Total Streams:** `{user_db_data.get('total_streams', 0)}`\n"
            f"┣━ 📁 **Total Files:** `{user_db_data.get('total_files', 0)}`\n"
            f"┣━ 📦 **Batch Requests:** `{user_db_data.get('total_batch_requests', 0)}`\n"
            f"┗━ 📈 **Total Actions:** `{user_db_data.get('total_streams', 0) + user_db_data.get('total_files', 0) + user_db_data.get('total_batch_requests', 0)}`\n\n"
            "**⏰ TIMESTAMPS**\n"
            f"┣━ 🎯 **First Seen:** `{format_time(user_db_data.get('first_seen'))}`\n"
            f"┃   _{time_ago(user_db_data.get('first_seen'))}_\n"
            f"┣━ 👁️ **Last Seen:** `{format_time(user_db_data.get('last_seen'))}`\n"
            f"┃   _{time_ago(user_db_data.get('last_seen'))}_\n"
            f"┗━ 📅 **Join Date:** `{format_time(user_db_data.get('join_date'))}`\n\n"
        )
    else:
        user_info += (
            f"┗━ 🔐 **Status:** {status}\n\n"
            "**📊 ACTIVITY STATISTICS**\n"
            "⚠️ _No activity data available_\n"
            "_User has not been tracked in database_\n\n"
        )

    if user_db_data:
        total_actions = user_db_data.get('total_streams', 0) + user_db_data.get('total_files', 0) + user_db_data.get('total_batch_requests', 0)
        if total_actions >= 100:
            engagement = "🔥 **Power User**"
        elif total_actions >= 50:
            engagement = "⭐ **Active User**"
        elif total_actions >= 10:
            engagement = "✅ **Regular User**"
        elif total_actions > 0:
            engagement = "🆕 **New User**"
        else:
            engagement = "😴 **Inactive**"
        user_info += f"**🎯 ENGAGEMENT LEVEL**\n{engagement}\n\n"

    user_info += (
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "_© 2025 VLC Stream Bot Admin Panel_"
    )
    return user_info


@Client.on_message(filters.command("admin") & filters.private)
async def admin_panel(client: Client, message: Message):
    if not is_admin(message.from_user.id):
        await message.reply_text("❌ You are not authorized to use this command.")
        return
    await show_admin_panel(message)


async def show_admin_panel(message: Message, is_edit=False):
    users_count = await get_users_count()
    text = (
        "👮‍♂️ **Admin Control Panel**\n\n"
        f"📊 **Total Users:** `{users_count}`\n"
        f"📢 **Force Sub:** `{Config.FORCE_SUB_CHANNEL or 'Disabled'}`\n"
        f"🤖 **Bot Status:** `Running`\n\n"
        "Select an action below:"
    )
    buttons = [
        [
            InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast"),
            InlineKeyboardButton("📊 Stats", callback_data="admin_stats")
        ],
        [
            InlineKeyboardButton("👥 View Users", callback_data="admin_users"),
            InlineKeyboardButton("🔍 Find User", callback_data="admin_find_user")
        ],
        [
            InlineKeyboardButton("🖼️ Change Banners", callback_data="admin_banners"),
            InlineKeyboardButton("🔒 Force Sub", callback_data="admin_forcesub")
        ],
        [
            InlineKeyboardButton("❌ Close", callback_data="close_admin")
        ]
    ]
    if is_edit:
        await message.edit_text(text, reply_markup=InlineKeyboardMarkup(buttons))
    else:
        await message.reply_text(text, reply_markup=InlineKeyboardMarkup(buttons))


@Client.on_callback_query(filters.regex("^admin_"))
async def admin_callbacks(client: Client, callback_query: CallbackQuery):
    if not is_admin(callback_query.from_user.id):
        await callback_query.answer("❌ You are not an admin!", show_alert=True)
        return

    data = callback_query.data

    if data == "admin_stats":
        users_count = await get_users_count()
        await callback_query.answer(f"📊 Total Users: {users_count}", show_alert=True)

    elif data == "admin_broadcast":
        _set_state(callback_query.from_user.id, "waiting_for_message")
        await callback_query.edit_message_text(
            "📢 **Broadcast Message**\n\n"
            "Send me the message you want to broadcast to all users.\n\n"
            "**Supported:**\n"
            "✅ Text messages\n"
            "✅ Photos with captions\n"
            "✅ Videos with captions\n"
            "✅ Documents\n"
            "✅ Stickers\n\n"
            "Send /cancel to cancel the broadcast.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
        )

    elif data == "admin_users":
        users = await get_all_users()
        users_count = len(users)
        user_list = "\n".join([f"• `{uid}`" for uid in users[:20]])
        text = (
            f"👥 **User List** (Total: {users_count})\n\n"
            f"{user_list}\n\n"
        )
        if users_count > 20:
            text += f"_Showing first 20 users. Total: {users_count}_"
        await callback_query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
        )

    elif data == "admin_find_user":
        _set_state(callback_query.from_user.id, "waiting_for_user_id")
        await callback_query.edit_message_text(
            "🔍 **Find User**\n\n"
            "Send me the User ID to get information.\n\n"
            "Send /cancel to cancel.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
        )

    elif data == "admin_banners":
        banners_info = []
        banner_files = ["banner.png", "banner1.png", "banner2.png", "banner3.png"]
        for banner in banner_files:
            path = f"assets/{banner}"
            if os.path.exists(path):
                size = os.path.getsize(path) / 1024
                banners_info.append(f"✅ `{banner}` ({size:.1f} KB)")
            else:
                banners_info.append(f"❌ `{banner}` (Missing)")
        _set_state(callback_query.from_user.id, "waiting_for_banner")
        await callback_query.edit_message_text(
            "🖼️ **Banner Management**\n\n"
            "**Current Banners:**\n" + "\n".join(banners_info) + "\n\n"
            "**To update a banner:**\n"
            "Send me a photo with caption:\n"
            "`banner1` or `banner2` or `banner3` or `banner`\n\n"
            "The photo will replace the corresponding banner.\n\n"
            "Send /cancel to cancel.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
        )

    elif data == "admin_forcesub":
        status = Config.FORCE_SUB_CHANNEL if Config.FORCE_SUB_CHANNEL else "Disabled"
        channel_info = ""
        if Config.FORCE_SUB_CHANNEL:
            try:
                chat = await client.get_chat(Config.FORCE_SUB_CHANNEL)
                channel_info = f"\n**Channel Name:** {chat.title}\n**Members:** {chat.members_count if hasattr(chat, 'members_count') else 'N/A'}"
            except Exception:
                channel_info = "\n⚠️ Unable to fetch channel info"
        await callback_query.edit_message_text(
            f"🔒 **Force Subscription**\n\n"
            f"**Current Channel:** `{status}`{channel_info}\n\n"
            "**How to change:**\n"
            "Update `FORCE_SUB_CHANNEL` in your environment variables.\n\n"
            "**Format:**\n"
            "• Username: `@YourChannel`\n"
            "• ID: `-100123456789`\n\n"
            "**Note:** Make sure the bot is admin in the channel!",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
        )

    elif data.startswith("refresh_user_"):
        parts = data.split("_")
        if len(parts) >= 3:
            user_id = int(parts[2])
        else:
            await callback_query.answer("❌ Invalid callback data", show_alert=True)
            return

        try:
            user = await client.get_users(user_id)
            user_db_data = None
            if db:
                await db.update_user_activity(user_id)
                user_db_data = await db.get_user_details(user_id)

            user_info = build_user_info(user, user_db_data)

            action_buttons = [
                [
                    InlineKeyboardButton("💬 Message User", url=f"tg://user?id={user.id}"),
                    InlineKeyboardButton("🔄 Refresh", callback_data=f"refresh_user_{user.id}")
                ],
                [InlineKeyboardButton("🔙 Back to Admin", callback_data="back_to_admin")]
            ]
            await callback_query.edit_message_text(
                user_info,
                reply_markup=InlineKeyboardMarkup(action_buttons)
            )
            await callback_query.answer("✅ User details refreshed!")

        except Exception as e:
            await callback_query.answer(f"❌ Error refreshing: {str(e)}", show_alert=True)


@Client.on_callback_query(filters.regex("^back_to_admin$"))
async def back_to_admin(client: Client, callback_query: CallbackQuery):
    if not is_admin(callback_query.from_user.id):
        return
    broadcast_state.pop(callback_query.from_user.id, None)
    await show_admin_panel(callback_query.message, is_edit=True)


@Client.on_callback_query(filters.regex("^close_admin$"))
async def close_admin(client: Client, callback_query: CallbackQuery):
    broadcast_state.pop(callback_query.from_user.id, None)
    await callback_query.message.delete()


@Client.on_message(
    filters.private &
    ~filters.command(["start", "help", "about", "stream", "batch", "admin", "cancel"]) &
    ~filters.document & ~filters.video & ~filters.audio
)
async def handle_admin_input(client: Client, message: Message):
    if not is_admin(message.from_user.id):
        return

    user_id = message.from_user.id
    state = _get_state(user_id)

    if state is None:
        return

    if state == "waiting_for_message":
        broadcast_state.pop(user_id, None)
        confirm_text = (
            "📢 **Confirm Broadcast**\n\n"
            "Are you sure you want to send this message to all users?\n\n"
            "This action cannot be undone!"
        )
        buttons = [
            [
                InlineKeyboardButton("✅ Confirm", callback_data=f"confirm_broadcast_{message.id}"),
                InlineKeyboardButton("❌ Cancel", callback_data="back_to_admin")
            ]
        ]
        await message.reply_text(
            confirm_text,
            reply_markup=InlineKeyboardMarkup(buttons)
        )

    elif state == "waiting_for_user_id":
        broadcast_state.pop(user_id, None)
        try:
            search_id = int(message.text.strip())
            try:
                user = await client.get_users(search_id)
                user_db_data = None
                if db:
                    user_db_data = await db.get_user_details(search_id)
                user_info = build_user_info(user, user_db_data)
                action_buttons = [
                    [
                        InlineKeyboardButton("💬 Message User", url=f"tg://user?id={user.id}"),
                        InlineKeyboardButton("🔄 Refresh", callback_data=f"refresh_user_{user.id}")
                    ],
                    [InlineKeyboardButton("🔙 Back to Admin", callback_data="back_to_admin")]
                ]
                await message.reply_text(
                    user_info,
                    reply_markup=InlineKeyboardMarkup(action_buttons)
                )
            except Exception as e:
                users = await get_all_users()
                if search_id in users:
                    user_db_data = None
                    if db:
                        user_db_data = await db.get_user_details(search_id)
                    if user_db_data:
                        user_info = build_user_info(None, user_db_data, search_id)
                    else:
                        user_info = f"✅ User ID `{search_id}` exists in database.\n\n❌ But couldn't fetch details: {str(e)}"
                    await message.reply_text(
                        user_info,
                        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
                    )
                else:
                    await message.reply_text(
                        f"❌ **User Not Found**\n\n"
                        f"User ID `{search_id}` does not exist in the database.\n\n"
                        f"**Possible reasons:**\n"
                        f"• User has never interacted with the bot\n"
                        f"• Invalid User ID\n"
                        f"• User data was deleted\n\n"
                        f"_Error: {str(e)}_",
                        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
                    )
        except ValueError:
            await message.reply_text(
                "❌ **Invalid User ID**\n\n"
                "Please send a valid numeric User ID.\n\n"
                "**Example:** `123456789`",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Back", callback_data="back_to_admin")]])
            )

    elif state == "waiting_for_banner":
        broadcast_state.pop(user_id, None)
        if not message.photo:
            await message.reply_text("❌ Please send a photo!")
            return
        caption = message.caption.strip().lower() if message.caption else ""
        if caption not in ["banner", "banner1", "banner2", "banner3"]:
            await message.reply_text(
                "❌ Invalid banner name!\n\n"
                "Please send photo with caption:\n"
                "`banner` or `banner1` or `banner2` or `banner3`"
            )
            return
        try:
            file_path = f"assets/{caption}.png"
            await message.download(file_path)
            await message.reply_text(
                f"✅ **Banner Updated!**\n\n"
                f"Successfully updated `{caption}.png`\n\n"
                f"The new banner will be used in the welcome message."
            )
        except Exception as e:
            await message.reply_text(f"❌ Error saving banner: {str(e)}")


@Client.on_message(filters.command("cancel") & filters.private)
async def cancel_admin_action(client: Client, message: Message):
    if not is_admin(message.from_user.id):
        return
    if message.from_user.id in broadcast_state:
        del broadcast_state[message.from_user.id]
        await message.reply_text("✅ Action cancelled.")
    else:
        await message.reply_text("ℹ️ No active action to cancel.")


@Client.on_callback_query(filters.regex("^confirm_broadcast_"))
async def confirm_broadcast(client: Client, callback_query: CallbackQuery):
    if not is_admin(callback_query.from_user.id):
        await callback_query.answer("❌ You are not an admin!", show_alert=True)
        return

    # Safer callback data parsing
    parts = callback_query.data.split("_")
    if len(parts) < 3:
        await callback_query.answer("❌ Invalid callback data", show_alert=True)
        return
    try:
        msg_id = int(parts[2])
    except ValueError:
        await callback_query.answer("❌ Invalid message ID", show_alert=True)
        return

    try:
        broadcast_msg = await client.get_messages(callback_query.message.chat.id, msg_id)
    except Exception:
        await callback_query.answer("❌ Message not found!", show_alert=True)
        return

    await callback_query.edit_message_text("📢 **Broadcasting...**\n\nPlease wait...")

    users = await get_all_users()
    if not users:
        await callback_query.edit_message_text("❌ No users to broadcast to.")
        return

    success = 0
    failed = 0
    blocked = 0

    for user_id in users:
        try:
            await broadcast_msg.copy(user_id)
            success += 1

            if success % 10 == 0:
                await callback_query.edit_message_text(
                    f"📢 **Broadcasting...**\n\n"
                    f"✅ Success: {success}\n"
                    f"❌ Failed: {failed}\n"
                    f"🚫 Blocked: {blocked}\n"
                    f"📊 Progress: {success + failed + blocked}/{len(users)}"
                )

            await asyncio.sleep(0.05)

        except (UserIsBlocked, InputUserDeactivated):
            blocked += 1
        except FloodWait as e:
            await asyncio.sleep(e.value)
            try:
                await broadcast_msg.copy(user_id)
                success += 1
            except Exception:
                failed += 1
        except Exception as e:
            failed += 1
            logger.error("Broadcast error for user %s: %s", user_id, e)

    success_rate = (success / len(users) * 100) if len(users) > 0 else 0
    await callback_query.edit_message_text(
        f"✅ **Broadcast Complete!**\n\n"
        f"📊 **Results:**\n"
        f"✅ Success: {success}\n"
        f"❌ Failed: {failed}\n"
        f"🚫 Blocked: {blocked}\n"
        f"📈 Total: {len(users)}\n\n"
        f"Success Rate: {success_rate:.1f}%"
    )


@Client.on_message(filters.command("start"), group=-1)
async def log_user(client: Client, message: Message):
    asyncio.create_task(add_user(message.from_user.id, message.from_user, client))
