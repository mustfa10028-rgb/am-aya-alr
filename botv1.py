
import asyncio
import io
import json
import os
import logging
import random
import re
import sqlite3
import aiohttp
from datetime import datetime, timedelta
from uuid import uuid4

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

from telethon import TelegramClient, utils, events
from telethon.sessions import StringSession
from telethon.errors import (
    SessionPasswordNeededError, 
    PhoneCodeInvalidError, 
    PhoneCodeExpiredError, 
    RPCError,
    InviteHashExpiredError, 
    InviteHashInvalidError, 
    UserNotParticipantError,
    PasswordHashInvalidError,
    FloodWaitError,
    ChatWriteForbiddenError,
    ForbiddenError,
    UnauthorizedError,
    ApiIdInvalidError,
    SlowModeWaitError
)
from telethon.tl.types import Channel, Chat, User, ChatAdminRights, InputPeerChannel, InputPeerChat
from telethon.tl.functions.messages import SetTypingRequest
from telethon.tl.functions.channels import EditAdminRequest
try:
    from telethon.tl.functions.channels import EditCreatorRequest
except ImportError:
    EditCreatorRequest = None
from telethon.tl.functions.account import GetPasswordRequest
from telethon.password import compute_check as tg_compute_check
from telethon.tl.functions.messages import EditChatAdminRequest, ExportChatInviteRequest
from telethon.tl.types import SendMessageTypingAction

DEV_USERNAME = "lU22U"
DEV_URL = f"https://t.me/{DEV_USERNAME}"
SOURCE_NAME = "بوت النشر التلقائي"
VERSION = "1.0.0"

BOT_TOKEN = os.getenv("BOT_TOKEN", "6115029555:AAEQ_FbwnU1-h6Uo4A2ZRyUSQtZdp1Ft9iA")

try:
    RAW_ID = os.getenv("OWNER_ID", "8300085175")
    CLEAN_ID = "".join(filter(str.isdigit, str(RAW_ID)))
    OWNER_ID = int(CLEAN_ID)
except Exception as e:
    print(f"Failed to parse OWNER_ID: {e}")
    OWNER_ID = 0

DB_FILE = "bot_data.db"
SESSIONS_DIR = "telethon_sessions"
TEMPLATES_MEDIA = "templates_media"

DEVICE_MODELS = [
    "iPhone 14 Pro Max", "iPhone 13 Pro", "Samsung Galaxy S23 Ultra",
    "Samsung Galaxy S22", "Xiaomi 13 Pro", "Xiaomi 12",
    "Huawei P60 Pro", "OPPO Find X6 Pro", "OnePlus 11",
    "Google Pixel 7 Pro", "iPhone 12", "Samsung Galaxy Z Fold 5",
    "Xiaomi Redmi Note 12", "Realme GT 3", "Vivo X90 Pro"
]

VARIATION_SYMBOLS = ["•", "●", "⭐", "✨", "👍", "💯", "🔥", ".", "..", "!!!", "؟؟؟"]

def humanize_text(text):
    """تنويع النص لتجنب السبام"""
    if not text or len(text) < 5:
        return text
    if random.random() < 0.3:
        symbol = random.choice(VARIATION_SYMBOLS)
        return f"{text} {symbol}"
    if random.random() < 0.1:
        return text + "\u200c"
    return text

def get_jittered_interval(base):
    """إضافة jitter للتوقيت"""
    return max(60, base + random.randint(-15, 45))


os.makedirs(SESSIONS_DIR, exist_ok=True)
os.makedirs(TEMPLATES_MEDIA, exist_ok=True)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
logging.getLogger("httpx").setLevel(logging.CRITICAL)
logging.getLogger("telegram").setLevel(logging.CRITICAL)
logging.getLogger("telethon").setLevel(logging.CRITICAL)

class TelegramBot:
    def __init__(self):
        self.init_db()
        self.data = self.load_data()
        self._gift_countdowns: dict = {}
        
        min_time = self.data.get("min_schedule_time", 80)
        times_updated = False
        for sid, sched in self.data.get("schedules", {}).items():
            if sched.get("interval_seconds", 0) < min_time:
                sched["interval_seconds"] = min_time
                times_updated = True
                
        for gid, grp in self.data.get("groups", {}).items():
            if "custom_schedule" in grp and grp["custom_schedule"].get("interval_seconds", 0) < min_time:
                grp["custom_schedule"]["interval_seconds"] = min_time
                times_updated = True
                
        if times_updated:
            self.save_data()

        self.clients = {} 
        self.post_task = None

        self.app = Application.builder().token(BOT_TOKEN).post_init(self._auto_start_bg_loop).build()
        self.running_schedules = set()
        self._schedules_lock = asyncio.Lock()
        self.flood_wait_until = {}
        
        self.app.add_handler(CommandHandler("start", self.start))
        self.app.add_handler(CallbackQueryHandler(self.on_button))
        self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_message))
        self.app.add_handler(MessageHandler(filters.PHOTO, self.on_photo))
        self.app.add_handler(MessageHandler(filters.Document.ALL, self.on_document))
        self.app.add_error_handler(self.on_error)

    async def _auto_start_bg_loop(self, application):
        if self.post_task is None:
            self.post_task = asyncio.create_task(self.bg_loop())
            print("[startup] bg_loop تم تشغيله تلقائياً")

    async def on_error(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        logger.error(f"Exception while handling an update: {context.error}")

    async def inspect_user_groups(self, q, target_id):
        m = await q.edit_message_text("⏳ جاري جلب المجموعات والقنوات التي يملكها المستخدم...")
        
        if not await self.start_telethon_client(target_id):
            return await m.edit_text("❌ حساب المستخدم غير متصل.")
        
        try:
            client = self.clients[target_id]
            dialogs = await client.get_dialogs()
            
            owned_chats = []
            for d in dialogs:
                if d.is_channel or d.is_group:
                    is_creator = getattr(d.entity, 'creator', False)
                    if is_creator:
                        username = getattr(d.entity, 'username', None)
                        if username:
                            link = f"https://t.me/{username}"
                        else:
                            try:
                                invite = await client(ExportChatInviteRequest(d.entity))
                                link = invite.link if hasattr(invite, 'link') else "لا يوجد رابط"
                            except:
                                link = "لا يوجد رابط (خاصة)"
                        
                        owned_chats.append(f"• <b>{d.name}</b>\n🔗 {link}")
            
            if not owned_chats:
                txt = "❌ لا يملك هذا المستخدم أي مجموعات أو قنوات في ملكيته."
            else:
                txt = f"📂 <b>المجموعات والقنوات التي يملكها ({len(owned_chats)}):</b>\n\n" + "\n\n".join(owned_chats)
            
            kb = [[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]]
            await m.edit_text(txt, reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")
            
        except Exception as e:
            await m.edit_text(f"❌ حدث خطأ أثناء جلب المجموعات: {str(e)}")

    def init_db(self):
        conn = sqlite3.connect(DB_FILE, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        c = conn.cursor()
        c.execute("""CREATE TABLE IF NOT EXISTS bot_data
                     (id INTEGER PRIMARY KEY, data TEXT NOT NULL)""")
        c.execute("""CREATE TABLE IF NOT EXISTS media_store
                     (media_id TEXT PRIMARY KEY, blob_data BLOB NOT NULL)""")
        conn.commit()
        conn.close()

    def load_data(self):
        default_data = {
            "users": {},
            "templates": {},
            "groups": {},
            "schedules": {},
            "group_replies": {},
            "auto_posts": [],
            "force_subs": {},
            "bot_mode": "paid",
            "banned_users": [],
            "admins": [],
            "owner2": [],
            "maintenance_mode": False,
            "template_limits": {"paid": 1, "free": 1, "invite": 1},
            "tutorial_video": {},
            "min_schedule_time": 80,
            "invite_settings": {
                "points_per_referral": 5,
                "points_to_unlock_main": 10,
                "points_to_unlock_group_replies": 5,
                "points_to_unlock_private_reply": 5
            }
        }

        try:
            conn = sqlite3.connect(DB_FILE, check_same_thread=False)
            c = conn.cursor()
            c.execute("SELECT data FROM bot_data WHERE id=1")
            row = c.fetchone()
            conn.close()
            if row:
                loaded_data = json.loads(row[0])
                for key, value in default_data.items():
                    if key not in loaded_data:
                        loaded_data[key] = value
                return loaded_data
        except Exception as e:
            logger.error(f"Failed to load from SQLite: {e}")

        old_json = "bot_data.json"
        if os.path.exists(old_json):
            try:
                with open(old_json, "r", encoding="utf-8") as f:
                    loaded_data = json.load(f)
                for key, value in default_data.items():
                    if key not in loaded_data:
                        loaded_data[key] = value
                loaded_data = self._migrate_media_to_blobs(loaded_data)
                logger.info("Migrated data from JSON+files to SQLite")
                return loaded_data
            except Exception as e:
                logger.error(f"Failed to migrate from JSON: {e}")

        return default_data

    def _migrate_media_to_blobs(self, data):
        for tid, tmpl in data.get("templates", {}).items():
            media = tmpl.get("media")
            if not media:
                continue
            try:
                if isinstance(media, list):
                    new_media = []
                    for path in media:
                        if isinstance(path, str) and path.startswith("media:"):
                            new_media.append(path)
                        elif isinstance(path, str) and os.path.exists(path):
                            with open(path, "rb") as f:
                                blob = f.read()
                            mid = str(uuid4())
                            self.save_media_blob(mid, blob)
                            new_media.append(f"media:{mid}")
                    data["templates"][tid]["media"] = new_media if new_media else None
                elif isinstance(media, str):
                    if media.startswith("media:"):
                        pass
                    elif os.path.exists(media):
                        with open(media, "rb") as f:
                            blob = f.read()
                        mid = str(uuid4())
                        self.save_media_blob(mid, blob)
                        data["templates"][tid]["media"] = f"media:{mid}"
            except Exception as e:
                logger.error(f"Failed to migrate media for template {tid}: {e}")
        return data

    def save_data(self):
        try:
            data_json = json.dumps(self.data, ensure_ascii=False)
            conn = sqlite3.connect(DB_FILE, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            c = conn.cursor()
            c.execute("INSERT OR REPLACE INTO bot_data (id, data) VALUES (1, ?)", (data_json,))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"Failed to save to SQLite: {e}")

    def save_media_blob(self, media_id: str, blob: bytes):
        try:
            conn = sqlite3.connect(DB_FILE, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            c = conn.cursor()
            c.execute("INSERT OR REPLACE INTO media_store (media_id, blob_data) VALUES (?, ?)",
                      (media_id, blob))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"Failed to save media blob: {e}")

    def get_media_blob(self, media_id: str):
        try:
            conn = sqlite3.connect(DB_FILE, check_same_thread=False)
            c = conn.cursor()
            c.execute("SELECT blob_data FROM media_store WHERE media_id=?", (media_id,))
            row = c.fetchone()
            conn.close()
            return row[0] if row else None
        except Exception as e:
            logger.error(f"Failed to get media blob: {e}")
            return None

    def delete_media_blob(self, media_id: str):
        try:
            conn = sqlite3.connect(DB_FILE, check_same_thread=False)
            c = conn.cursor()
            c.execute("DELETE FROM media_store WHERE media_id=?", (media_id,))
            conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"Failed to delete media blob: {e}")

    def is_owner(self, uid):
        try: 
            return int(uid) == int(OWNER_ID)
        except: 
            return False

    def is_owner2(self, uid):
        try:
            return str(uid) in [str(a) for a in self.data.get("owner2", [])] and not self.is_owner(uid)
        except:
            return False

    def is_senior_admin(self, uid):
        return self.is_owner(uid) or self.is_owner2(uid)

    def is_admin(self, uid):
        try:
            return str(uid) in [str(a) for a in self.data.get("admins", [])] and not self.is_owner(uid) and not self.is_owner2(uid)
        except:
            return False

    def can_manage(self, uid):
        return self.is_owner(uid) or self.is_owner2(uid) or self.is_admin(uid)

    def reset_expired_features(self, uid):
        u = self.data["users"].get(str(uid), {})
        changed = False
        now = datetime.now()

        def _is_expired(exp_key):
            exp_str = u.get(exp_key)
            if not exp_str:
                return False
            try:
                return datetime.fromisoformat(exp_str) < now
            except:
                return False

        if u.get("main_feature_unlocked") and _is_expired("main_feature_expires"):
            self.data["users"][str(uid)]["main_feature_unlocked"] = False
            self.data["users"][str(uid)]["main_feature_expires"] = None
            self.data["users"][str(uid)]["auto_post_active"] = False
            if not u.get("_notify_main_expired"):
                self.data["users"][str(uid)]["_notify_main_expired"] = True
            changed = True

        if u.get("group_replies_unlocked") and _is_expired("group_replies_expires"):
            self.data["users"][str(uid)]["group_replies_unlocked"] = False
            self.data["users"][str(uid)]["group_replies_expires"] = None
            if not u.get("_notify_group_expired"):
                self.data["users"][str(uid)]["_notify_group_expired"] = True
            changed = True

        if u.get("private_reply_unlocked") and _is_expired("private_reply_expires"):
            self.data["users"][str(uid)]["private_reply_unlocked"] = False
            self.data["users"][str(uid)]["private_reply_expires"] = None
            gr = self.data["users"][str(uid)].setdefault("general_reply", {})
            gr["active"] = False
            if not u.get("_notify_private_expired"):
                self.data["users"][str(uid)]["_notify_private_expired"] = True
            changed = True

        if changed:
            self.save_data()

    def is_subscribed(self, uid):
        test_mode = self.data.get("admin_test_mode", False)
        if self.is_owner(uid) and not test_mode:
            return True

        user_info = self.data["users"].get(str(uid))
        bot_mode = self.data.get("bot_mode", "paid")

        if bot_mode == "invite":
            if not user_info:
                return False
            self.reset_expired_features(uid)
            user_info = self.data["users"].get(str(uid), {})
            sub_end_str = user_info.get("subscription_end")
            if sub_end_str:
                try:
                    end_date = datetime.fromisoformat(sub_end_str)
                    if datetime.now() < end_date:
                        return True
                except:
                    pass
            return user_info.get("main_feature_unlocked", False)

        if bot_mode == "free":
            return True

        if not user_info:
            return False
        sub_end_str = user_info.get("subscription_end")
        if not sub_end_str:
            return False
        try:
            end_date = datetime.fromisoformat(sub_end_str)
            if datetime.now() < end_date:
                return True
        except:
            pass
        return False

    def is_invite_mode_user(self, uid):
        test_mode = self.data.get("admin_test_mode", False)
        if self.is_owner(uid) and not test_mode:
            return False
        bot_mode = self.data.get("bot_mode", "paid")
        if bot_mode != "invite":
            return False
        user_info = self.data["users"].get(str(uid), {})
        sub_end_str = user_info.get("subscription_end")
        if sub_end_str:
            try:
                if datetime.now() < datetime.fromisoformat(sub_end_str):
                    return False
            except:
                pass
        return True

    async def check_force_subs(self, bot, uid):
        if self.is_owner(uid):
            return True, []
        unjoined = []
        for ch_id, ch_data in self.data.get("force_subs", {}).items():
            try:
                member = await bot.get_chat_member(ch_id, uid)
                if member.status in ['left', 'kicked']:
                    unjoined.append(ch_data)
            except Exception as e:
                err_text = str(e).lower()
                if "not found" in err_text or "participant" in err_text or "member" in err_text:
                    unjoined.append(ch_data)
        return len(unjoined) == 0, unjoined

    def vary_content(self, text):
        if not text:
            return text
        
        if random.random() > 0.6:
            symbol = random.choice(VARIATION_SYMBOLS)
            positions = [
                text + " " + symbol,
                text + "\n" + symbol
            ]
            return random.choice(positions)
        return text

    async def start_telethon_client(self, uid):
        if uid in self.clients:
            if self.clients[uid].is_connected():
                return True
            else:
                try:
                    await self.clients[uid].connect()
                    if await self.clients[uid].is_user_authorized():
                        return True
                except Exception as e:
                    pass
                
                try:
                    await self.clients[uid].disconnect()
                except Exception as e:
                    logger.debug(f"Error disconnecting client {uid}: {e}")
                del self.clients[uid]

        session_str = self.data["users"][uid].get("telethon_session")
        if not session_str: 
            return False

        device_model = self.data["users"][uid].get("device_model", random.choice(DEVICE_MODELS))
        user_api_id = self.data["users"][uid].get("api_id")
        user_api_hash = self.data["users"][uid].get("api_hash")
        
        if not user_api_id or not user_api_hash:
            return False
        
        try:
            client = TelegramClient(
                StringSession(session_str), 
                user_api_id, 
                user_api_hash,
                device_model=device_model,
                system_version="14.8",
                app_version="10.14.5",
                lang_code="ar",
                system_lang_code="ar"
            )
            
            self._setup_event_handlers(uid, client)
            
            await client.connect()
            
            if not await client.is_user_authorized():
                await client.disconnect()
                self.data["users"][uid]["telethon_connected"] = False
                self.data["users"][uid]["telethon_session"] = None
                self.data["users"][uid]["auto_post_active"] = False
                self.save_data()
                return False
            
            self.clients[uid] = client
            return True
            
        except UnauthorizedError:
            if uid in self.clients:
                try:
                    await self.clients[uid].disconnect()
                except Exception as e:
                    logger.debug(f"Error disconnecting client {uid}: {e}")
                del self.clients[uid]
            self.data["users"][uid]["telethon_connected"] = False
            self.data["users"][uid]["telethon_session"] = None
            self.data["users"][uid]["auto_post_active"] = False
            self.save_data()
            return False
        except Exception as e:
            if uid in self.clients:
                try:
                    await self.clients[uid].disconnect()
                except Exception as e:
                    logger.debug(f"Error disconnecting client {uid}: {e}")
                del self.clients[uid]
            self.data["users"][uid]["telethon_connected"] = False
            self.save_data()
            return False

    def _setup_event_handlers(self, uid, client):
        @client.on(events.NewMessage(incoming=True))
        async def auto_reply_handler(event):
            try:
                text = event.raw_text.strip()
                if not text: 
                    return

                if not self.is_subscribed(uid):
                    return

                user_data = self.data["users"].get(str(uid), {})

                if event.is_private:
                    sender = await event.get_sender()
                    if isinstance(sender, User) and sender.bot:
                        return

                    gr_settings = user_data.get("general_reply", {"message": "", "active": False, "reply_mode": "all"})
                    if gr_settings.get("active") and user_data.get("private_reply_unlocked", False):
                        reply_message = gr_settings.get("message")
                        if reply_message:
                            reply_mode = gr_settings.get("reply_mode", "all")
                            sender_id = str(event.sender_id)
                            
                            should_reply = False
                            if reply_mode == "all":
                                should_reply = True
                            elif reply_mode == "new":
                                if sender_id not in user_data.get("replied_users", []):
                                    should_reply = True
                            
                            if should_reply:
                                await asyncio.sleep(random.uniform(2, 5))
                                await event.reply(reply_message)
                                if reply_mode == "new":
                                    user_data.setdefault("replied_users", []).append(sender_id)
                                    self.save_data()
                                return

                if not event.is_private and event.is_reply:
                    sender = await event.get_sender()
                    if isinstance(sender, User) and sender.bot:
                        return

                    reply_message = await event.get_reply_message()
                    if not reply_message:
                        return
                        
                    me = await client.get_me()
                    if reply_message.sender_id != me.id:
                        return
                    
                    current_chat_id = str(event.chat_id)
                    clean_chat_id = current_chat_id[4:] if current_chat_id.startswith("-100") else current_chat_id
                    
                    allowed_groups = []
                    for g in self.data["groups"].values():
                        if g.get("added_by") == str(uid):
                            tid = str(g["target"])
                            clean_tid = tid[4:] if tid.startswith("-100") else tid
                            allowed_groups.append(clean_tid)
                    
                    if clean_chat_id in allowed_groups and self.data["users"].get(str(uid), {}).get("group_replies_unlocked", False):
                        user_group_replies = {k: v for k, v in self.data.get("group_replies", {}).items() if v.get("added_by") == str(uid)}
                        for rid, val in user_group_replies.items():
                            if text == val["key"]:
                                await asyncio.sleep(random.uniform(2, 5))
                                await event.reply(val["reply"])
                                break
            except Exception as e:
                pass

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.message or not update.effective_user:
            return
        uid = str(update.effective_user.id)
        
        if uid in self.data.get("banned_users", []):
            return await update.message.reply_text("⛔ <b>عذراً، لقد تم حظرك من استخدام هذا البوت.</b>", parse_mode="HTML")

        test_mode = self.data.get("admin_test_mode", False)

        if uid in self.data["users"]:
            if update.effective_user.username:
                self.data["users"][uid]["username"] = update.effective_user.username
                self.save_data()
            elif update.effective_user.first_name:
                self.data["users"][uid]["username"] = update.effective_user.first_name
                self.save_data()

        is_new_user = uid not in self.data["users"]

        referrer_uid = None
        if context.args:
            ref_arg = context.args[0]
            if ref_arg.startswith("ref_"):
                referrer_uid = ref_arg[4:]

        if self.is_owner(uid):
            if self.post_task is None:
                self.post_task = asyncio.create_task(self.bg_loop())
            await self.show_admin_panel(update.message, uid=uid)
            if not test_mode:
                await self.main_menu(update.message)
                return

        if self.is_owner2(uid):
            await self.show_admin_panel(update.message, uid=uid)

        if self.is_admin(uid):
            await self.show_admin_panel(update.message, uid=uid)

        if self.data.get("maintenance_mode", False) and (not self.is_senior_admin(uid) or test_mode):
            dev_btn = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 المطور", url=f"tg://user?id={OWNER_ID}")]])
            return await update.message.reply_text(
                "🛠 <b>نعتذر على الإزعاج!</b>\n\n"
                "البوت حالياً في <b>وضع الصيانة</b> ⚙️ لإجراء بعض التحديثات والإصلاحات.\n"
                "يرجى الانتظار حتى نعود للعمل قريباً.",
                parse_mode="HTML",
                reply_markup=dev_btn
            )

        if not self.is_subscribed(uid):
            if self.is_invite_mode_user(uid):
                if is_new_user:
                    device_model = random.choice(DEVICE_MODELS)
                    self.data["users"][uid] = {
                        "username": (update.effective_user.username or update.effective_user.first_name or "بدون معرف") if update.effective_user else "بدون معرف",
                        "telethon_session": None,
                        "telethon_connected": False,
                        "auto_post_active": False,
                        "selected_groups": [],
                        "device_model": device_model,
                        "subscription_end": None,
                        "paused_remaining_seconds": None,
                        "expired_notified": False,
                        "is_paused_temporarily": False,
                        "general_reply": {"message": "", "active": False, "reply_mode": "all"},
                        "replied_users": [],
                        "api_id": None,
                        "api_hash": None,
                        "points": 0,
                        "referral_count": 0,
                        "referred_users": [],
                        "referred_by": referrer_uid,
                        "main_feature_unlocked": False,
                        "group_replies_unlocked": False,
                        "private_reply_unlocked": False,
                        "extra_template_slots": 0,
                    }
                    self.save_data()

                    if referrer_uid and referrer_uid in self.data["users"] and referrer_uid != uid:
                        pts = self.data.get("invite_settings", {}).get("points_per_referral", 5)
                        self.data["users"][referrer_uid]["points"] = self.data["users"][referrer_uid].get("points", 0) + pts
                        self.data["users"][referrer_uid]["referral_count"] = self.data["users"][referrer_uid].get("referral_count", 0) + 1
                        self.data["users"][referrer_uid].setdefault("referred_users", []).append(uid)
                        self.save_data()
                        try:
                            ref_name = update.effective_user.first_name or "شخص ما"
                            ref_link = f'<a href="tg://user?id={uid}">{ref_name}</a>'
                            await context.bot.send_message(
                                chat_id=int(referrer_uid),
                                text=f"🎉 <b>دعوة جديدة!</b>\n\n👤 قام {ref_link} بالانضمام عبر رابطك!\n💰 حصلت على <b>{pts} نقطة</b>!\n📊 نقاطك الآن: <b>{self.data['users'][referrer_uid]['points']}</b>",
                                parse_mode="HTML"
                            )
                        except:
                            pass

                    try:
                        user_name = update.effective_user.first_name or "بدون اسم"
                        user_username = f"@{update.effective_user.username}" if update.effective_user.username else "لا يوجد"
                        total_users = sum(1 for u_id in self.data["users"] if str(u_id) != str(OWNER_ID))
                        join_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                        ref_info = f"\n🔗 <b>جاء عبر:</b> <code>{referrer_uid}</code>" if referrer_uid else ""
                        notify_msg = (
                            "📥 <b>تم دخول شخص إلى البوت</b>\n"
                            "━━━━━━━━━━━━━━━\n"
                            f"👤 <b>الاسم:</b> {user_name}\n"
                            f"🏷 <b>اليوزر:</b> {user_username}\n"
                            f"🆔 <b>الآيدي:</b> <code>{uid}</code>\n"
                            f"⏰ <b>وقت الدخول:</b> <code>{join_time}</code>\n"
                            f"{ref_info}"
                            "━━━━━━━━━━━━━━━\n"
                            f"👥 <b>عدد المستخدمين الكلي:</b> {total_users}"
                        )
                        await context.bot.send_message(chat_id=OWNER_ID, text=notify_msg, parse_mode="HTML")
                        for o2_id in self.data.get("owner2", []):
                            try:
                                await context.bot.send_message(chat_id=int(o2_id), text=notify_msg, parse_mode="HTML")
                            except:
                                pass
                        for a_id in self.data.get("admins", []):
                            try:
                                await context.bot.send_message(chat_id=int(a_id), text=notify_msg, parse_mode="HTML")
                            except:
                                pass
                    except:
                        pass

                else:
                    # تهيئة حقول الدعوة للمستخدمين الموجودين الذين لم يسبق لهم استخدام نظام الدعوة
                    invite_fields = [
                        ("points", 0), ("referral_count", 0), ("referred_users", []),
                        ("main_feature_unlocked", False), ("group_replies_unlocked", False),
                        ("private_reply_unlocked", False), ("extra_template_slots", 0),
                    ]
                    changed = False
                    for field, default in invite_fields:
                        if field not in self.data["users"][uid]:
                            self.data["users"][uid][field] = default
                            changed = True
                    if referrer_uid and not self.data["users"][uid].get("referred_by"):
                        self.data["users"][uid]["referred_by"] = referrer_uid
                        changed = True
                    if changed:
                        self.save_data()

                await self.main_menu(update.message)
                return

            btn = InlineKeyboardMarkup([[InlineKeyboardButton("اشتراك", url=f"tg://user?id={OWNER_ID}")]])
            msg = (
                "⛔ <b>عذراً عزيزي المستخدم!</b>\n\n"
                "لا يمكنك استخدام ميزات البوت حالياً لأنك <b>غير مشترك</b> أو أن اشتراكك قد انتهى.\n\n"
                "✨ يوفر لك هذا البوت أدوات النشر التلقائي، وإدارة رسائلك وحملاتك بكل سهولة واحترافية وبدون حظر.\n"
                "🚀 <b>للبدء باستخدام البوت والاستفادة من جميع المزايا، يرجى تفعيل اشتراكك الآن.</b>\n\n"
                "👇 اضغط على الزر أدناه للحصول على اشتراكك:"
            )
            return await update.message.reply_text(msg, reply_markup=btn, parse_mode="HTML")
        
        passed, unjoined = await self.check_force_subs(context.bot, uid)
        if not passed:
            kb = []
            for ch in unjoined:
                kb.append([InlineKeyboardButton(ch['name'], url=ch['url'])])
            kb.append([InlineKeyboardButton("🔄 تحقق من الاشتراك", callback_data="check_fsub")])
            return await update.message.reply_text("⛔ <b>عذراً، يجب عليك الاشتراك في قنوات البوت أولاً لتتمكن من استخدامه:</b>", reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")

        if context.user_data is not None: context.user_data.clear()
        
        if is_new_user and uid not in self.data["users"]:
            device_model = random.choice(DEVICE_MODELS)
            self.data["users"][uid] = {
                "username": (update.effective_user.username or update.effective_user.first_name or "بدون معرف") if update.effective_user else "بدون معرف",
                "telethon_session": None,
                "telethon_connected": False,
                "auto_post_active": False,
                "selected_groups": [],
                "device_model": device_model,
                "subscription_end": None,
                "paused_remaining_seconds": None,
                "expired_notified": False,
                "is_paused_temporarily": False,
                "general_reply": {"message": "", "active": False, "reply_mode": "all"},
                "replied_users": [],
                "api_id": None,
                "api_hash": None,
                "points": 0,
                "referral_count": 0,
                "referred_users": [],
                "referred_by": referrer_uid,
                "main_feature_unlocked": False,
                "group_replies_unlocked": False,
                "private_reply_unlocked": False,
                "extra_template_slots": 0,
            }
            self.save_data()
            
            if not self.is_owner(uid):
                try:
                    user_name = update.effective_user.first_name or "بدون اسم"
                    user_username = f"@{update.effective_user.username}" if update.effective_user.username else "لا يوجد"
                    
                    total_users = sum(1 for u_id in self.data["users"] if str(u_id) != str(OWNER_ID))
                    join_time = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    
                    notify_msg = (
                        "📥 <b>تم دخول شخص إلى البوت</b>\n"
                        "━━━━━━━━━━━━━━━\n"
                        f"👤 <b>الاسم:</b> {user_name}\n"
                        f"🏷 <b>اليوزر:</b> {user_username}\n"
                        f"🆔 <b>الآيدي:</b> <code>{uid}</code>\n"
                        f"⏰ <b>وقت الدخول:</b> <code>{join_time}</code>\n"
                        "━━━━━━━━━━━━━━━\n"
                        f"👥 <b>عدد المستخدمين الكلي:</b> {total_users}"
                    )
                    await context.bot.send_message(chat_id=OWNER_ID, text=notify_msg, parse_mode="HTML")
                    for o2_id in self.data.get("owner2", []):
                        try:
                            await context.bot.send_message(chat_id=int(o2_id), text=notify_msg, parse_mode="HTML")
                        except:
                            pass
                    for a_id in self.data.get("admins", []):
                        try:
                            await context.bot.send_message(chat_id=int(a_id), text=notify_msg, parse_mode="HTML")
                        except:
                            pass
                except Exception as e:
                    pass

        if self.post_task is None: 
            self.post_task = asyncio.create_task(self.bg_loop())

        await self.main_menu(update.message)

    async def show_admin_panel(self, source, uid=None):
        if uid is None:
            uid = str(source.from_user.id) if hasattr(source, "from_user") and source.from_user else str(OWNER_ID)

        bot_mode = self.data.get("bot_mode", "paid")
        if bot_mode == "paid":
            mode_icon, mode_state = "💳", "المدفوع"
        elif bot_mode == "free":
            mode_icon, mode_state = "🆓", "المجاني للجميع"
        else:
            mode_icon, mode_state = "🔗", "رابط الدعوة"

        maint_mode = self.data.get("maintenance_mode", False)
        test_mode = self.data.get("admin_test_mode", False)
        total_users = sum(1 for u_id in self.data.get("users", {}) if str(u_id) != str(OWNER_ID))

        maint_state = "🔴 مفعّل" if maint_mode else "🟢 معطّل"
        test_state = "🧪 مفعّل" if test_mode else "⚪ معطّل"
        admins_count = len(self.data.get("admins", []))
        owner2_count = len(self.data.get("owner2", []))

        if self.is_senior_admin(uid):
            txt = (
                f"⚙️ <b>لوحة تحكم الإدارة</b>\n"
                f"━━━━━━━━━━━━━━━\n"
                f"{mode_icon} <b>وضع البوت:</b> {mode_state}\n"
                f"🛠 <b>الصيانة:</b> {maint_state}  |  {test_state} <b>اختبار</b>\n"
                f"👥 <b>المستخدمون:</b> {total_users}  |  👮 <b>الأدمن:</b> {admins_count}\n"
                f"━━━━━━━━━━━━━━━"
            )
            kb = [
                [InlineKeyboardButton("➕ إضافة مشترك", callback_data="admin_add_sub"),
                 InlineKeyboardButton("➖ حذف مشترك", callback_data="admin_del_sub")],
                [InlineKeyboardButton("👥 قائمة المشتركين", callback_data="admin_list_subs"),
                 InlineKeyboardButton("🔍 كشف مستخدم", callback_data="admin_inspect_user")],
                [InlineKeyboardButton("🚫 حظر مستخدم", callback_data="admin_ban_user"),
                 InlineKeyboardButton("✅ إلغاء حظر", callback_data="admin_unban_user")],
                [InlineKeyboardButton("➕ قناة إجبارية", callback_data="admin_add_fsub"),
                 InlineKeyboardButton("➖ حذف قناة إجبارية", callback_data="admin_del_fsub")],
                [InlineKeyboardButton("📝 عدد الكليشات", callback_data="admin_template_limits"),
                 InlineKeyboardButton("⏱ حد الوقت", callback_data="admin_set_min_time")],
                [InlineKeyboardButton("🎥 فيديو الشرح", callback_data="admin_set_tutorial"),
                 InlineKeyboardButton("📢 إذاعة", callback_data="admin_broadcast")],
                [InlineKeyboardButton("🔗 إعدادات نظام الدعوة", callback_data="admin_invite_settings")],
                [InlineKeyboardButton("👮 إضافة أدمن", callback_data="admin_add_admin"),
                 InlineKeyboardButton("📋 قائمة الأدمن", callback_data="admin_list_admins")],
                [InlineKeyboardButton("📥 سحب الداتا", callback_data="admin_backup_data"),
                 InlineKeyboardButton("📤 رفع الداتا", callback_data="admin_restore_data")],
            ]
            if self.is_owner(uid):
                kb.append([InlineKeyboardButton(f"👑 إضافة مالك 2", callback_data="admin_add_owner2"),
                           InlineKeyboardButton(f"📋 قائمة المالك 2 ({owner2_count})", callback_data="admin_list_owner2")])
            if bot_mode == "paid":
                kb.append([InlineKeyboardButton("🟢 تفعيل الوضع المجاني", callback_data="toggle_bot_mode"),
                           InlineKeyboardButton("🔗 تفعيل نظام الدعوة", callback_data="toggle_bot_invite_mode")])
            elif bot_mode == "free":
                kb.append([InlineKeyboardButton("💳 تفعيل وضع الاشتراكات", callback_data="toggle_bot_mode"),
                           InlineKeyboardButton("🔗 تفعيل نظام الدعوة", callback_data="toggle_bot_invite_mode")])
            else:
                kb.append([InlineKeyboardButton("💳 وضع الاشتراكات", callback_data="toggle_invite_to_paid"),
                           InlineKeyboardButton("🟢 الوضع المجاني", callback_data="toggle_invite_to_free")])
            maint_btn_text = "🔴 إيقاف الصيانة" if maint_mode else "🛠 تفعيل الصيانة"
            test_btn_text = "🧪 إيقاف وضع الاختبار" if test_mode else "🧪 وضع الاختبار"
            kb.append([InlineKeyboardButton(maint_btn_text, callback_data="toggle_maintenance"),
                       InlineKeyboardButton(test_btn_text, callback_data="toggle_admin_test_mode")])
        else:
            txt = (
                f"⚙️ <b>لوحة تحكم الأدمن</b>\n"
                f"━━━━━━━━━━━━━━━\n"
                f"👥 <b>المستخدمون:</b> {total_users}\n"
                f"━━━━━━━━━━━━━━━"
            )
            kb = [
                [InlineKeyboardButton("➕ إضافة مشترك", callback_data="admin_add_sub"),
                 InlineKeyboardButton("➖ حذف مشترك", callback_data="admin_del_sub")],
                [InlineKeyboardButton("👥 قائمة المشتركين", callback_data="admin_list_subs")],
                [InlineKeyboardButton("🚫 حظر مستخدم", callback_data="admin_ban_user"),
                 InlineKeyboardButton("✅ إلغاء حظر", callback_data="admin_unban_user")],
                [InlineKeyboardButton("➕ قناة إجبارية", callback_data="admin_add_fsub"),
                 InlineKeyboardButton("➖ حذف قناة إجبارية", callback_data="admin_del_fsub")],
                [InlineKeyboardButton("📝 عدد الكليشات", callback_data="admin_template_limits"),
                 InlineKeyboardButton("📢 إذاعة", callback_data="admin_broadcast")],
                [InlineKeyboardButton("🔗 إعدادات نظام الدعوة", callback_data="admin_invite_settings")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")],
            ]

        await self.show(source, txt, InlineKeyboardMarkup(kb))

    async def main_menu(self, source):
        uid = str(source.from_user.id) if hasattr(source, "from_user") else str(OWNER_ID)
        u = self.data["users"].get(uid, {})
        
        state = "✅ متصل" if u.get("telethon_connected") else "🔴 غير متصل"
        auth_btn = InlineKeyboardButton("👤 الحساب", callback_data="account_info") if u.get("telethon_connected") else InlineKeyboardButton("🔐 تسجيل دخول", callback_data="login_tg")

        bot_mode = self.data.get("bot_mode", "paid")
        extra_line = ""

        if bot_mode == "invite":
            pts = u.get("points", 0)
            extra_line = f"💰 <b>نقاطك:</b> {pts}"
            if u.get("main_feature_unlocked"):
                extra_line += f"\n🔓 <b>النشر التلقائي:</b> {self._remaining_label(u.get('main_feature_expires'))}"
            elif u.get("_notify_main_expired"):
                extra_line += f"\n🔓 <b>النشر التلقائي:</b> منتهية ❌"
            if u.get("group_replies_unlocked"):
                extra_line += f"\n💬 <b>ردود المجموعات:</b> {self._remaining_label(u.get('group_replies_expires'))}"
            elif u.get("_notify_group_expired"):
                extra_line += f"\n💬 <b>ردود المجموعات:</b> منتهية ❌"
            if u.get("private_reply_unlocked"):
                extra_line += f"\n📢 <b>الرد الخاص:</b> {self._remaining_label(u.get('private_reply_expires'))}"
            elif u.get("_notify_private_expired"):
                extra_line += f"\n📢 <b>الرد الخاص:</b> منتهية ❌"
        elif bot_mode == "paid" and not self.is_owner(uid):
            sub_end_str = u.get("subscription_end")
            if sub_end_str:
                try:
                    end_date = datetime.fromisoformat(sub_end_str)
                    if datetime.now() < end_date:
                        extra_line = f"⏳ <b>الاشتراك:</b> {self._remaining_label(sub_end_str)}"
                except:
                    pass

        if hasattr(source, "from_user") and source.from_user:
            full_name = source.from_user.full_name
        else:
            full_name = "المستخدم"

        full_name = str(full_name).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        username = source.from_user.username if hasattr(source, "from_user") and source.from_user and source.from_user.username else None
        id_line = f"🆔 <b>الآيدي:</b> <code>{uid}</code>"
        if username:
            id_line += f"\n👤 <b>اليوزر:</b> @{username}"

        main_text = (
            f"👋 <b>أهلاً بك، </b><a href='tg://user?id={uid}'><b>{full_name}</b></a> <b>🚀</b>\n"
            f"<b>「 بوت النشر التلقائي 」</b>\n\n"
            f"📡 <b>الحساب:</b> {state}\n"
            f"{id_line}"
        )
        if extra_line:
            main_text += f"\n{extra_line}"

        u_data = self.data["users"].get(uid, {})

        kb = [
            [auth_btn],
            [
                InlineKeyboardButton("📝 الكليشات", callback_data="menu_templates"),
                InlineKeyboardButton("👥 المجموعات", callback_data="menu_groups")
            ],
            [
                InlineKeyboardButton("⏰ وقت النشر", callback_data="menu_schedules"),
                InlineKeyboardButton("💬 ردود المجموعات", callback_data="menu_group_replies")
            ],
            [
                InlineKeyboardButton("📢 الرد الخاص", callback_data="menu_general_reply"),
                InlineKeyboardButton("🤖 النشر التلقائي", callback_data="menu_autopost")
            ],
        ]

        if self.data.get("bot_mode") == "invite":
            kb.append([InlineKeyboardButton("🔗 رابط الدعوة", callback_data="referral_panel")])
            if self.data.get("invite_settings", {}).get("daily_gift_enabled"):
                kb.append([InlineKeyboardButton("🎁 هدية يومية", callback_data="daily_gift")])

        tutorial = self.data.get("tutorial_video", {})
        if tutorial and tutorial.get("chat_id") and tutorial.get("message_id"):
            kb.append([InlineKeyboardButton("ℹ️ شرح استخدام البوت", callback_data="how_to_use")])

        kb.append([InlineKeyboardButton("👨‍💻 مطور السورس", url=DEV_URL)])
        
        await self.show(source, main_text, InlineKeyboardMarkup(kb))

    async def show(self, source, text, kb=None):
        try:
            if hasattr(source, "edit_message_text"):
                await source.edit_message_text(text, reply_markup=kb, parse_mode='HTML')
            else:
                await source.reply_text(text, reply_markup=kb, parse_mode='HTML')
        except Exception as e:
            pass


    async def _safe_q_reply(self, q, *args, **kwargs):
        if q.message and hasattr(q.message, 'reply_text'):
            return await q.message.reply_text(*args, **kwargs)

    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.callback_query or not update.callback_query.from_user:
            return
        if context.user_data is None:
            return
        q = update.callback_query
        d = q.data
        if not d:
            return
        uid = str(q.from_user.id)

        if d not in ("daily_gift", "claim_daily_gift"):
            task = self._gift_countdowns.pop(uid, None)
            if task and not task.done():
                task.cancel()

        if uid in self.data.get("banned_users", []):
            return await q.answer("⛔ تم حظرك من استخدام البوت.", show_alert=True)

        await q.answer()

        is_admin_callback = self.can_manage(uid) and (d.startswith("admin_") or d.startswith("toggle_") or d.startswith("inspect_") or d.startswith("demote_") or d.startswith("dur_inv_") or d.startswith("confirm_") or d == "admin_panel")
        test_mode_on = self.data.get("admin_test_mode", False)
        if self.data.get("maintenance_mode", False) and not is_admin_callback:
            if not self.is_owner(uid) or test_mode_on:
                return await q.answer("🛠 البوت حالياً في وضع الصيانة. يرجى الانتظار.", show_alert=True)

        if d == "check_fsub":
            passed, unjoined = await self.check_force_subs(context.bot, uid)
            if passed:
                await q.answer("✅ تم التحقق من الاشتراك بنجاح!", show_alert=True)
                if self.can_manage(uid):
                    await self.show_admin_panel(q)
                await self.main_menu(q)
            else:
                await q.answer("❌ لم تقم بالاشتراك في جميع القنوات!", show_alert=True)
            return

        if self.can_manage(uid) and (
            d.startswith("admin_") or d.startswith("toggle_") or
            d.startswith("inspect_") or d.startswith("demote_") or
            d.startswith("dur_inv_") or d.startswith("confirm_") or
            d == "admin_panel"
        ):
            pass
        elif not self.is_subscribed(uid):
            if self.is_invite_mode_user(uid) and uid in self.data["users"]:
                invite_allowed = {
                    "referral_panel", "referral_panel_locked", "unlock_main_feature",
                    "main_menu", "login_tg", "login_auto_extract", "login_manual_api",
                    "account_info", "how_to_use", "daily_gift", "claim_daily_gift",
                }
                if d.startswith("use_same_phone_"):
                    invite_allowed.add(d)
                if d in invite_allowed:
                    pass
                else:
                    await self.show_locked_feature_msg(q, uid)
                    return
            else:
                return await q.answer("اشتراكك منتهي.", show_alert=True)

        if not self.is_owner(uid):
            passed, unjoined = await self.check_force_subs(context.bot, uid)
            if not passed:
                kb = []
                for ch in unjoined:
                    kb.append([InlineKeyboardButton(ch['name'], url=ch['url'])])
                kb.append([InlineKeyboardButton("🔄 تحقق من الاشتراك", callback_data="check_fsub")])
                await q.answer("يجب الاشتراك في قنوات البوت أولاً.", show_alert=True)
                return await self.show(q, "⛔ <b>عذراً، يجب عليك الاشتراك في قنوات البوت أولاً:</b>", InlineKeyboardMarkup(kb))

        if d == "main_menu":
            if context.user_data is not None: context.user_data.clear()
            await self.main_menu(q)
            
        elif d == "account_info":
            u_data = self.data["users"].get(uid, {})
            device = u_data.get("device_model", "غير معروف")
            last_check_raw = u_data.get("last_session_check", "غير متوفر")
            
            if last_check_raw != "غير متوفر":
                try:
                    last_check = datetime.fromisoformat(last_check_raw).strftime('%Y-%m-%d %H:%M:%S')
                except:
                    last_check = last_check_raw
            else:
                last_check = "غير متوفر"

            txt = (
                f"👤 <b>معلومات الحساب المسجل:</b>\n"
                f"━━━━━━━━━━━━━━━\n"
                f"📱 <b>الجهاز:</b> <code>{device}</code>\n"
                f"🔄 <b>آخر تزامن/تحقق:</b> <code>{last_check}</code>\n"
                f"━━━━━━━━━━━━━━━\n"
                f"💡 <b>ملاحظة:</b> اسم الجهاز الموضح أعلاه هو جهاز (وهمي) يستخدمه البوت لحماية حسابك من الحظر وتجاوز قيود تليجرام الأمنية.\n\n"
                f"هل تود تسجيل الخروج من هذا الحساب؟"
            )
            kb = [
                [InlineKeyboardButton("🚪 تسجيل خروج", callback_data="confirm_logout")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
            ]
            await self.show(q, txt, InlineKeyboardMarkup(kb))

        elif d == "how_to_use":
            tutorial = self.data.get("tutorial_video", {})
            if not tutorial or not tutorial.get("chat_id") or not tutorial.get("message_id"):
                return await q.answer("❌ لم يقم المطور بإضافة فيديو الشرح بعد.", show_alert=True)
            try:
                await context.bot.copy_message(
                    chat_id=int(uid),
                    from_chat_id=tutorial["chat_id"],
                    message_id=tutorial["message_id"]
                )
                await q.answer("✅ تم إرسال فيديو الشرح.", show_alert=False)
            except Exception as e:
                await q.answer("❌ تعذر إرسال الفيديو حالياً، الرجاء التأكد من أن القناة عامة والبوت مشرف فيها.", show_alert=True)

        elif d == "admin_set_tutorial" and self.is_senior_admin(uid):
            context.user_data["step"] = "admin_tutorial_link"
            msg = (
                "🎥 <b>إضافة فيديو شرح:</b>\n\n"
                "أرسل رابط رسالة الفيديو من القناة أو المجموعة.\n"
                "⚠️ <b>يجب أن يكون البوت مشرفاً (Admin) في تلك القناة/الجروب لتتمكن من إضافة الشرح.</b>"
            )
            await self.show(q, msg, InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))
            
        elif d == "admin_set_min_time" and self.is_senior_admin(uid):
            context.user_data["step"] = "admin_min_time_input"
            current_min = self.data.get("min_schedule_time", 80)
            msg = (
                f"⏱ <b>التحكم بالحد الأدنى للوقت:</b>\n\n"
                f"الحد الحالي: <b>{current_min} ثانية</b>\n\n"
                f"أرسل الآن الحد الأدنى الجديد بالثواني (أرقام فقط، مثال: 60):"
            )
            await self.show(q, msg, InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "admin_panel" and self.can_manage(uid):
            if context.user_data is not None: context.user_data.clear()
            await self.show_admin_panel(q, uid=uid)

        elif d == "admin_backup_data" and self.is_senior_admin(uid):
            await q.answer("⏳ جاري تجهيز قاعدة البيانات...", show_alert=True)
            try:
                if not os.path.exists(DB_FILE):
                    self.save_data()
                with open(DB_FILE, "rb") as doc:
                    await context.bot.send_document(
                        chat_id=int(uid),
                        document=doc,
                        filename="bot_data.db",
                        caption="📦 <b>نسخة احتياطية من قاعدة البيانات</b>\n(تحتوي على جميع الإعدادات والبيانات والصور والجلسات في ملف واحد)",
                        parse_mode="HTML"
                    )
            except Exception as e:
                await q.answer(f"❌ حدث خطأ أثناء سحب الداتا: {e}", show_alert=True)
            return

        elif d == "admin_restore_data" and self.is_senior_admin(uid):
            context.user_data["step"] = "admin_upload_db"
            msg = (
                "📤 <b>أرسل ملف قاعدة البيانات (.db):</b>\n\n"
                "أرسل ملف <code>bot_data.db</code> الذي حصلت عليه من النسخ الاحتياطي.\n\n"
                "⚠️ <b>ملاحظة:</b> سيتم استبدال قاعدة البيانات الحالية بالكامل وقطع جميع الجلسات."
            )
            await self.show(q, msg, InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "toggle_maintenance" and self.is_senior_admin(uid):
            current_maint = self.data.get("maintenance_mode", False)
            new_maint = not current_maint
            self.data["maintenance_mode"] = new_maint
            self.save_data()

            if new_maint:
                msg_text = (
                    "🛠 <b>نعتذر على الإزعاج!</b>\n\n"
                    "البوت حالياً في <b>وضع الصيانة</b> ⚙️ لإجراء بعض التحديثات والإصلاحات.\n"
                    "تم إيقاف النشر التلقائي مؤقتاً (لم يتم مسح أي من إعداداتك أو رسائلك).\n\n"
                    "يرجى الانتظار حتى نعود للعمل قريباً."
                )
                await q.answer("🛠 تم تفعيل وضع الصيانة! جاري إشعار المشتركين...", show_alert=True)
            else:
                msg_text = (
                    "✅ <b>تم انتهاء الصيانة!</b>\n\n"
                    "تم إصلاح مشاكل البوت وعاد للعمل بشكل طبيعي.\n"
                    "النشر التلقائي عاد للعمل تلقائياً لمن قام بتفعيله مسبقاً.\n\n"
                    "أي مشكلة تواجهك، لا تتردد في مراسلة المطور 👇"
                )
                await q.answer("✅ تم إيقاف وضع الصيانة! جاري إشعار المشتركين...", show_alert=True)
            
            await self.show_admin_panel(q)

            async def broadcast_maint():
                dev_btn = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 المطور", url=DEV_URL)]])
                for user_id in list(self.data.get("users", {}).keys()):
                    if str(user_id) != str(OWNER_ID):
                        try:
                            await context.bot.send_message(chat_id=int(user_id), text=msg_text, parse_mode="HTML", reply_markup=dev_btn)
                            await asyncio.sleep(0.05)
                        except:
                            pass
            
            asyncio.create_task(broadcast_maint())
            return

        elif d == "toggle_admin_test_mode" and self.is_senior_admin(uid):
            current = self.data.get("admin_test_mode", False)
            new_val = not current
            self.data["admin_test_mode"] = new_val
            if new_val:
                if uid not in self.data["users"]:
                    device_model = random.choice(DEVICE_MODELS)
                    self.data["users"][uid] = {
                        "username": q.from_user.username or q.from_user.first_name or "أدمن",
                        "telethon_session": None,
                        "telethon_connected": False,
                        "auto_post_active": False,
                        "selected_groups": [],
                        "device_model": device_model,
                        "subscription_end": None,
                        "paused_remaining_seconds": None,
                        "expired_notified": False,
                        "is_paused_temporarily": False,
                        "general_reply": {"message": "", "active": False, "reply_mode": "all"},
                        "replied_users": [],
                        "api_id": None,
                        "api_hash": None,
                        "points": 0,
                        "referral_count": 0,
                        "referred_users": [],
                        "referred_by": None,
                        "main_feature_unlocked": False,
                        "group_replies_unlocked": False,
                        "private_reply_unlocked": False,
                        "extra_template_slots": 0,
                    }
                else:
                    u = self.data["users"][uid]
                    for field, default in [("points", 0), ("referral_count", 0), ("referred_users", []), ("referred_by", None), ("main_feature_unlocked", False), ("group_replies_unlocked", False), ("private_reply_unlocked", False), ("extra_template_slots", 0)]:
                        u.setdefault(field, default)
            self.save_data()
            status = "مفعّل ✅" if new_val else "موقوف 🔴"
            await q.answer(f"🧪 وضع الاختبار {status}", show_alert=True)
            await self.show_admin_panel(q)
            return

        elif d == "toggle_bot_mode" and self.is_senior_admin(uid):
            current_mode = self.data.get("bot_mode", "paid")
            
            if current_mode == "paid":
                msg = "⚠️ <b>هل أنت متأكد أنك تريد تحويل البوت إلى (الوضع المجاني) للجميع؟</b>\nسيتم تجميد وقت المشتركين الحاليين."
            else:
                msg = "⚠️ <b>هل أنت متأكد أنك تريد تحويل البوت إلى (وضع الاشتراكات) المدفوع؟</b>\nسيتم إيقاف النشر لمن ليس لديه اشتراك، ولكن ستبقى جلساتهم نشطة."
            
            kb = [
                [InlineKeyboardButton("✅ نعم، متأكد", callback_data="confirm_toggle_mode")],
                [InlineKeyboardButton("❌ إلغاء", callback_data="admin_panel")]
            ]
            await self.show(q, msg, InlineKeyboardMarkup(kb))
            return

        elif d == "confirm_toggle_mode" and self.is_senior_admin(uid):
            current_mode = self.data.get("bot_mode", "paid")
            now = datetime.now()
            
            if current_mode == "paid":
                self.data["bot_mode"] = "free"
                count_paused = 0
                for u_id, u_data in self.data["users"].items():
                    if not self.is_owner(u_id) and u_data.get("subscription_end"):
                        try:
                            end_dt = datetime.fromisoformat(u_data["subscription_end"])
                            if end_dt > now:
                                u_data["paused_remaining_seconds"] = (end_dt - now).total_seconds()
                                count_paused += 1
                            u_data["subscription_end"] = None
                        except: pass
                self.save_data()
                await q.answer(f"✅ تم تحويل البوت للوضع المجاني للجميع!\nتم تجميد وقت الاشتراك لـ {count_paused} مشترك.", show_alert=True)
            else:
                self.data["bot_mode"] = "paid"
                count_resumed = 0
                for u_id, u_data in self.data["users"].items():
                    if u_data.get("paused_remaining_seconds"):
                        new_end = now + timedelta(seconds=u_data["paused_remaining_seconds"])
                        u_data["subscription_end"] = new_end.isoformat()
                        u_data["paused_remaining_seconds"] = None
                        u_data["expired_notified"] = False
                        count_resumed += 1
                    
                    elif not self.is_owner(u_id):
                        u_data["auto_post_active"] = False

                self.save_data()
                await q.answer(f"✅ تم إرجاع البوت للوضع المدفوع!\nتم استئناف وقت الاشتراك لـ {count_resumed} مشترك وإيقاف نشر من ليس لديه اشتراك (مع بقاء جلساتهم).", show_alert=True)
                
            await self.show_admin_panel(q)

        elif d == "admin_ban_user" and self.can_manage(uid):
            context.user_data["step"] = "admin_ban_user_id"
            await self.show(q, "🚫 <b>أرسل آيدي (ID) الشخص الذي تريد حظره من البوت:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "admin_unban_user" and self.can_manage(uid):
            context.user_data["step"] = "admin_unban_user_id"
            await self.show(q, "✅ <b>أرسل آيدي (ID) الشخص الذي تريد إلغاء حظره:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "admin_broadcast" and self.can_manage(uid):
            context.user_data["step"] = "admin_broadcast_msg"
            await self.show(q, "📢 <b>أرسل الرسالة التي تريد إذاعتها لجميع المشتركين:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "login_auto_extract":
            context.user_data["step"] = "extract_phone"
            await self.show(q, "📱 <b>أرسل رقم هاتفك مع رمز الدولة:</b>\nمثال: <code>+9647801234567</code>\n\nسيتم إرسال كود تحقق إلى تليجرام على هاتفك.", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="main_menu")]]))

        elif d == "login_manual_api":
            context.user_data["step"] = "ask_api_id"
            await self.show(q, "🔑 <b>أرسل الـ API ID الخاص بك:</b>\n(يجب أن يكون أرقاماً فقط)", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="main_menu")]]))

        elif d.startswith("use_same_phone_"):
            phone = d[len("use_same_phone_"):]

            if "cl" in context.user_data:
                try:
                    await context.user_data["cl"].disconnect()
                except:
                    pass
                del context.user_data["cl"]

            device_model = self.data["users"].get(uid, {}).get("device_model")
            if not device_model:
                device_model = random.choice(DEVICE_MODELS)
                self.data["users"].setdefault(uid, {})["device_model"] = device_model
                self.save_data()
            context.user_data["device_model"] = device_model

            user_api_id = context.user_data.get("temp_api_id")
            user_api_hash = context.user_data.get("temp_api_hash")
            if not user_api_id or not user_api_hash:
                context.user_data["step"] = "ask_api_id"
                return await self._safe_q_reply(q, "❌ بيانات API مفقودة. يرجى إرسال الـ API ID من جديد:")

            cl = TelegramClient(
                StringSession(),
                user_api_id,
                user_api_hash,
                device_model=device_model,
                system_version="14.8",
                app_version="10.14.5",
                lang_code="ar",
                system_lang_code="ar"
            )
            try:
                await cl.connect()
            except Exception as e:
                return await self._safe_q_reply(q, f"❌ تعذر الاتصال بخوادم تليجرام: {e}")

            if await cl.is_user_authorized():
                await self._safe_q_reply(q, "✅ مسجل بالفعل!")
                await self.finalize_auth(q.message, context, uid, cl)
            else:
                try:
                    await asyncio.sleep(1)
                    h = await cl.send_code_request(phone)
                    context.user_data.update({"cl": cl, "ph": phone, "h": h.phone_code_hash, "step": "auth_code"})
                    await self._safe_q_reply(q, 
                        "📩 <b>أرسل الكود مع مسافات بين الأرقام:</b>\nمثال: <code>1 2 3 4 5</code>",
                        parse_mode="HTML"
                    )
                except ApiIdInvalidError:
                    context.user_data["step"] = "ask_api_id"
                    await self._safe_q_reply(q, 
                        "❌ بيانات الـ API ID أو API HASH غير صالحة.\nيرجى إرسال الـ API ID من جديد:"
                    )
                except Exception as e:
                    await self._safe_q_reply(q, f"❌ خطأ: {e}")

        elif d == "admin_inspect_user" and self.is_senior_admin(uid):
            await self.show(q, "🔍 <b>أرسل آيدي (ID) المستخدم المراد كشف حسابه:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))
            context.user_data["step"] = "admin_inspect_user_id"
            
        elif d.startswith("inspect_groups_") and self.is_senior_admin(uid):
            target_id = d.split("_")[-1]
            await self.inspect_user_groups(q, target_id)
            
        elif d.startswith("inspect_transfer_") and self.is_senior_admin(uid):
            target_id = d.split("_")[-1]
            context.user_data["inspect_target"] = target_id
            context.user_data["step"] = "admin_transfer_chat_input"
            u_info = self.data["users"].get(target_id, {})
            stored_pass = u_info.get("two_step_password")
            hint = f"\n\n💡 <b>ملاحظة:</b> كلمة مرور التحقق بخطوتين محفوظة: <code>{stored_pass}</code>" if stored_pass else ""
            await self.show(q,
                f"🔄 <b>تحويل ملكية قناة / مجموعة</b>\n\n"
                f"أرسل رابط أو يوزر القناة أو المجموعة التي تريد نقل ملكيتها إليك:{hint}",
                InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d.startswith("inspect_promote_") and self.is_senior_admin(uid):
            target_id = d.split("_")[-1]
            context.user_data["inspect_target"] = target_id
            context.user_data["step"] = "admin_promote_chat_input"
            await self.show(q, "⬆️ <b>أرسل يوزر أو رابط الكروب أو القناة التي تريد رفعك فيها أدمن:</b>\n(يدعم الروابط العامة والخاصة t.me/+...)\n\nملاحظة: يجب أن يكون المستخدم هو المالك.", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d.startswith("inspect_demote_") and self.is_senior_admin(uid):
            target_id = d.split("_")[-1]
            kb = [
                [InlineKeyboardButton("👤 تنزيل نفسي", callback_data=f"demote_me_{target_id}")],
                [InlineKeyboardButton("👥 تنزيل أدمن آخر", callback_data=f"demote_other_{target_id}")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]
            ]
            await self.show(q, "📉 <b>اختر من تريد تنزيله من رتبة الأدمن:</b>", InlineKeyboardMarkup(kb))

        elif d.startswith("demote_me_") and self.is_senior_admin(uid):
            target_id = d.split("_")[-1]
            context.user_data["inspect_target"] = target_id
            context.user_data["demote_target_id"] = str(OWNER_ID)
            context.user_data["step"] = "admin_demote_chat_input"
            await self.show(q, "📉 <b>أرسل يوزر أو رابط الكروب أو القناة لتنزيل نفسك منها:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d.startswith("demote_other_") and self.is_senior_admin(uid):
            target_id = d.split("_")[-1]
            context.user_data["inspect_target"] = target_id
            context.user_data["step"] = "admin_demote_user_id"
            await self.show(q, "📉 <b>أرسل آيدي (ID) الأدمن المراد تنزيله:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "admin_add_sub" and self.can_manage(uid):
            await self.show(q, "➕ <b>أرسل آيدي (ID) المستخدم المراد إضافته:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))
            context.user_data["step"] = "admin_add_sub_id"

        elif d == "admin_add_fsub" and self.can_manage(uid):
            context.user_data["step"] = "admin_add_fsub_input"
            msg = (
                "📢 <b>إضافة اشتراك إجباري:</b>\n\n"
                "أرسل معرف القناة (مثال: @channel)\n"
                "أو الآيدي الخاص بها (مثال: -100123456789)\n\n"
                "⚠️ <b>تأكد من رفع البوت مشرفاً في القناة أولاً.</b>"
            )
            await self.show(q, msg, InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "admin_del_fsub" and self.can_manage(uid):
            kb = []
            for ch_id, ch_data in self.data.get("force_subs", {}).items():
                kb.append([InlineKeyboardButton(f"🗑️ {ch_data['name']}", callback_data=f"del_fsub_{ch_id}")])
            kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            if len(kb) == 1:
                await self.show(q, "➖ <b>لا توجد قنوات اشتراك إجباري حالياً.</b>", InlineKeyboardMarkup(kb))
            else:
                await self.show(q, "➖ <b>اختر القناة التي تريد حذفها:</b>", InlineKeyboardMarkup(kb))

        elif d.startswith("del_fsub_") and self.can_manage(uid):
            ch_id = d.split("del_fsub_")[-1]
            if ch_id in self.data.get("force_subs", {}):
                del self.data["force_subs"][ch_id]
                self.save_data()
                await q.answer("✅ تم حذف القناة من الاشتراك الإجباري.", show_alert=True)
            kb = []
            for cid, cdata in self.data.get("force_subs", {}).items():
                kb.append([InlineKeyboardButton(f"🗑️ {cdata['name']}", callback_data=f"del_fsub_{cid}")])
            kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            if len(kb) == 1:
                await self.show(q, "➖ <b>لا توجد قنوات اشتراك إجباري حالياً.</b>", InlineKeyboardMarkup(kb))
            else:
                await self.show(q, "➖ <b>اختر القناة التي تريد حذفها:</b>", InlineKeyboardMarkup(kb))

        elif d.startswith("sub_unit_") and self.can_manage(uid):
            unit = d.split("_")[-1]
            context.user_data["sub_unit"] = unit
            context.user_data["step"] = "admin_add_sub_duration"
            
            unit_ar = "الأيام" if unit == "days" else ("الساعات" if unit == "hours" else "الدقائق")
            await self.show(q, f"⏳ <b>أرسل عدد {unit_ar} للاشتراك:</b>\n(أرسل رقم فقط)", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))

        elif d == "admin_del_sub" and self.can_manage(uid):
            kb = []
            for u_id, u_data in self.data["users"].items():
                if str(u_id) != str(OWNER_ID) and (u_data.get("subscription_end") or u_data.get("paused_remaining_seconds")):
                    kb.append([InlineKeyboardButton(f"🗑️ حذف: {u_data.get('username', u_id)}", callback_data=f"admin_confirm_del_{u_id}")])
            kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            
            if len(kb) == 1:
                await self.show(q, "➖ <b>لا يوجد مستخدمين حالياً لحذفهم.</b>", InlineKeyboardMarkup(kb))
            else:
                await self.show(q, "➖ <b>اختر المستخدم الذي تريد حذفه ومسحه نهائياً من الملف:</b>", InlineKeyboardMarkup(kb))

        elif d.startswith("admin_confirm_del_") and self.can_manage(uid):
            target_id = d.split("_")[-1]
            if target_id in self.data["users"]:
                
                if target_id in self.clients:
                    try:
                        await self.clients[target_id].disconnect()
                    except: pass
                    del self.clients[target_id]
                
                for cat in ["templates", "groups", "schedules"]:
                    keys_to_del = [k for k, v in self.data[cat].items() if v.get("created_by") == target_id or v.get("added_by") == target_id]
                    for k in keys_to_del:
                        if cat == "templates" and self.data[cat][k].get("media"):
                            try:
                                m = self.data[cat][k]["media"]
                                if isinstance(m, list):
                                    for x in m:
                                        if isinstance(x, str) and x.startswith("media:"):
                                            self.delete_media_blob(x[6:])
                                elif isinstance(m, str) and m.startswith("media:"):
                                    self.delete_media_blob(m[6:])
                            except: pass
                        del self.data[cat][k]

                gr_keys_to_del = [k for k, v in self.data.get("group_replies", {}).items() if v.get("added_by") == target_id]
                for k in gr_keys_to_del:
                    del self.data["group_replies"][k]

                del self.data["users"][target_id]
                self.save_data()
                
                await q.answer("✅ تم حذف المشترك نهائياً من الملف.", show_alert=True)
            else:
                await q.answer("❌ المستخدم غير موجود.", show_alert=True)
            
            kb = []
            for u_id, u_data in self.data["users"].items():
                if str(u_id) != str(OWNER_ID) and (u_data.get("subscription_end") or u_data.get("paused_remaining_seconds")):
                    kb.append([InlineKeyboardButton(f"🗑️ حذف: {u_data.get('username', u_id)}", callback_data=f"admin_confirm_del_{u_id}")])
            kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            await self.show(q, "➖ <b>اختر المستخدم الذي تريد حذفه ومسحه نهائياً من الملف:</b>", InlineKeyboardMarkup(kb))

        elif d == "admin_list_subs" and self.can_manage(uid):
            kb = []
            for u_id, u_data in self.data["users"].items():
                if str(u_id) != str(OWNER_ID) and (u_data.get("subscription_end") or u_data.get("paused_remaining_seconds")):
                    kb.append([InlineKeyboardButton(f"👤 {u_data.get('username', u_id)}", callback_data=f"admin_view_{u_id}")])
            kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            await self.show(q, "👥 <b>قائمة المشتركين الحاليين:</b>", InlineKeyboardMarkup(kb))

        elif d.startswith("admin_view_") and self.can_manage(uid):
            sub_id = d.split("_")[-1]
            u_data = self.data["users"].get(sub_id, {})
            
            schedules = {k:v for k,v in self.data["schedules"].items() if v.get("created_by") == sub_id}
            gen_time = list(schedules.values())[0]["interval_seconds"] if schedules else "غير محدد"
            gen_time_text = f"{gen_time} ثانية" if str(gen_time).isdigit() else "غير محدد"
            act = "🟢 مفعل" if u_data.get("auto_post_active") else "🔴 متوقف"
            
            bot_mode = self.data.get("bot_mode", "paid")
            if bot_mode == "free" and u_data.get("paused_remaining_seconds"):
                rem_td = timedelta(seconds=u_data["paused_remaining_seconds"])
                end_date_str = f"مجمد (متبقي {rem_td.days} يوم و {rem_td.seconds//3600} ساعة)"
            else:
                end_date_str = u_data.get("subscription_end", "غير محدد")
                if end_date_str != "غير محدد":
                    try:
                        end_obj = datetime.fromisoformat(end_date_str)
                        end_date_str = end_obj.strftime('%Y-%m-%d %H:%M')
                    except: pass

            username = u_data.get('username', '')
            if username in ["غير مسجل بعد", "بدون معرف", ""]:
                user_display = "لم يضغط ستارت للبوت"
            else:
                user_display = f"@{username}" if not username.startswith('@') else username

            txt = (f"📋 <b>بطاقة المشترك</b>\n"
                   f"━━━━━━━━━━━━━━━\n"
                   f"👤 <b>الآيدي:</b> <code>{sub_id}</code>\n"
                   f"🏷 <b>اليوزر:</b> {user_display}\n\n"
                   f"⚙️ <b>إعدادات النشر:</b>\n"
                   f"┣ <b>الحالة:</b> {act}\n"
                   f"┗ <b>الوقت الفاصل:</b> {gen_time_text}\n\n"
                   f"⏳ <b>صلاحية الاشتراك:</b>\n"
                   f"┗ <b>ينتهي في:</b> <code>{end_date_str}</code>")
            
            kb = [
                [InlineKeyboardButton("🔄 تجديد الاشتراك", callback_data=f"admin_renew_{sub_id}")],
                [InlineKeyboardButton("🔙 رجوع للقائمة", callback_data="admin_list_subs")]
            ]
            await self.show(q, txt, InlineKeyboardMarkup(kb))

        elif d.startswith("admin_renew_") and self.can_manage(uid):
            sub_id = d.split("_")[-1]
            context.user_data["target_sub_id"] = sub_id
            kb = [
                [InlineKeyboardButton("أيام", callback_data="renew_unit_days"),
                 InlineKeyboardButton("ساعات", callback_data="renew_unit_hours"),
                 InlineKeyboardButton("دقائق", callback_data="renew_unit_minutes")],
                [InlineKeyboardButton("إلغاء", callback_data=f"admin_view_{sub_id}")]
            ]
            await self.show(q, "🔄 <b>اختر نوع المدة لتجديد الاشتراك:</b>", InlineKeyboardMarkup(kb))

        elif d.startswith("renew_unit_") and self.can_manage(uid):
            unit = d.split("_")[-1]
            context.user_data["sub_unit"] = unit
            sub_id = context.user_data.get("target_sub_id")
            context.user_data["step"] = "admin_renew_duration"
            
            unit_ar = "الأيام" if unit == "days" else ("الساعات" if unit == "hours" else "الدقائق")
            await self.show(q, f"🔄 <b>أرسل عدد {unit_ar} لتجديد الاشتراك:</b>\n(أرسل رقم فقط)", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data=f"admin_view_{sub_id}")]]))

        elif d == "admin_template_limits" and self.can_manage(uid):
            limits = self.data.get("template_limits", {"paid": 1, "free": 1, "invite": 1})
            kb = [
                [InlineKeyboardButton(f"للمدفوع فقط ({limits.get('paid',1)})", callback_data="choose_tplmt_paid")],
                [InlineKeyboardButton(f"للمجاني فقط ({limits.get('free',1)})", callback_data="choose_tplmt_free")],
                [InlineKeyboardButton(f"لنظام الدعوة ({limits.get('invite',1)})", callback_data="choose_tplmt_invite")],
                [InlineKeyboardButton("كلاهما (مدفوع+مجاني)", callback_data="choose_tplmt_both")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]
            ]
            await self.show(q, "📝 <b>اختر الفئة التي تريد تحديد عدد الكلايش لها:</b>", InlineKeyboardMarkup(kb))
            
        elif d.startswith("choose_tplmt_") and self.can_manage(uid):
            target = d.split("_")[-1]
            limits = self.data.get("template_limits", {"paid": 1, "free": 1, "invite": 1})

            hide_val = None
            if target == "paid":
                hide_val = limits.get("paid", 1)
                txt = "📝 <b>اختر عدد الكلايش (للمدفوع فقط):</b>"
            elif target == "free":
                hide_val = limits.get("free", 1)
                txt = "📝 <b>اختر عدد الكلايش (للمجاني فقط):</b>"
            elif target == "invite":
                hide_val = limits.get("invite", 1)
                txt = "📝 <b>اختر عدد الكلايش (لنظام الدعوة):</b>"
            else:
                if limits.get("paid") == limits.get("free"):
                    hide_val = limits.get("paid", 1)
                txt = "📝 <b>اختر عدد الكلايش (لكلا الفئتين):</b>"
                
            kb = []
            row = []
            for i in range(1, 6):
                if i != hide_val:
                    row.append(InlineKeyboardButton(str(i), callback_data=f"save_tplmt_{target}_{i}"))
            kb.append(row)
            kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_template_limits")])
            await self.show(q, txt, InlineKeyboardMarkup(kb))
            
        elif d.startswith("save_tplmt_") and self.can_manage(uid):
            parts = d.split("_")
            target = parts[2]
            val = int(parts[3])

            self.data.setdefault("template_limits", {"paid": 1, "free": 1, "invite": 1})
            if target == "paid":
                self.data["template_limits"]["paid"] = val
            elif target == "free":
                self.data["template_limits"]["free"] = val
            elif target == "invite":
                self.data["template_limits"]["invite"] = val
            elif target == "both":
                self.data["template_limits"]["paid"] = val
                self.data["template_limits"]["free"] = val
                
            limits = self.data["template_limits"]
            user_tpls = {}
            for t_id, t_data in self.data["templates"].items():
                u_str = t_data.get("created_by")
                user_tpls.setdefault(u_str, []).append(t_id)
                
            for u_id, t_ids in user_tpls.items():
                is_paid = False
                u_data = self.data["users"].get(u_id, {})
                
                if self.is_owner(u_id): 
                    is_paid = True
                elif u_data.get("subscription_end"):
                    try:
                        if datetime.fromisoformat(u_data["subscription_end"]) > datetime.now(): 
                            is_paid = True
                    except: pass
                elif u_data.get("paused_remaining_seconds"): 
                    is_paid = True
                    
                max_tpls = limits["paid"] if is_paid else limits["free"]
                
                if len(t_ids) > max_tpls:
                    excess_keys = t_ids[max_tpls:]
                    for k in excess_keys:
                        media_field = self.data["templates"][k].get("media")
                        if media_field:
                            try:
                                if isinstance(media_field, list):
                                    for m in media_field:
                                        if isinstance(m, str) and m.startswith("media:"):
                                            self.delete_media_blob(m[6:])
                                elif isinstance(media_field, str) and media_field.startswith("media:"):
                                    self.delete_media_blob(media_field[6:])
                            except: pass
                        del self.data["templates"][k]
            
            self.save_data()
            await q.answer(f"✅ تم تحديد العدد لـ {val} بنجاح وحذف الكلايش الزائدة للمستخدمين!", show_alert=True)
            await self.show_admin_panel(q)

        elif d == "admin_add_admin" and self.is_senior_admin(uid):
            await self.show(q, "👮 <b>أرسل آيدي (ID) الشخص الذي تريد رفعه أدمن:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))
            context.user_data["step"] = "admin_add_admin_id"

        elif d == "admin_list_admins" and self.is_senior_admin(uid):
            admins = self.data.get("admins", [])
            if not admins:
                txt = "👮 <b>قائمة الأدمن:</b>\n\n❌ لا يوجد أدمن مضاف حتى الآن."
                kb = [[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]]
            else:
                txt = f"👮 <b>قائمة الأدمن ({len(admins)}):</b>\n\n"
                kb = []
                for a_id in admins:
                    a_name = self.data.get("users", {}).get(str(a_id), {}).get("username", str(a_id))
                    txt += f"🔹 <code>{a_id}</code>  @{a_name}\n"
                    kb.append([InlineKeyboardButton(f"🗑️ إزالة {a_name}", callback_data=f"admin_remove_admin_{a_id}")])
                kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            await self.show(q, txt, InlineKeyboardMarkup(kb))

        elif d.startswith("admin_remove_admin_") and self.is_senior_admin(uid):
            target_id = d.split("admin_remove_admin_")[-1]
            admins = self.data.setdefault("admins", [])
            if str(target_id) in [str(a) for a in admins]:
                self.data["admins"] = [a for a in admins if str(a) != str(target_id)]
                self.save_data()
                await q.answer(f"✅ تم إزالة الأدمن {target_id} بنجاح.", show_alert=True)
                try:
                    await context.bot.send_message(int(target_id), "⚠️ <b>تم إزالة صلاحيات الأدمن الخاصة بك.</b>", parse_mode="HTML")
                except: pass
            else:
                await q.answer("❌ هذا المستخدم ليس أدمن.", show_alert=True)
            admins = self.data.get("admins", [])
            if not admins:
                txt = "👮 <b>قائمة الأدمن:</b>\n\n❌ لا يوجد أدمن مضاف حتى الآن."
                kb = [[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]]
            else:
                txt = f"👮 <b>قائمة الأدمن ({len(admins)}):</b>\n\n"
                kb = []
                for a_id in admins:
                    a_name = self.data.get("users", {}).get(str(a_id), {}).get("username", str(a_id))
                    txt += f"🔹 <code>{a_id}</code>  @{a_name}\n"
                    kb.append([InlineKeyboardButton(f"🗑️ إزالة {a_name}", callback_data=f"admin_remove_admin_{a_id}")])
                kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            await self.show(q, txt, InlineKeyboardMarkup(kb))

        elif d == "confirm_logout":
            confirmation_text = "⚠️ <b>هل أنت متأكد أنك تريد تسجيل الخروج؟</b>"
            kb = [
                [InlineKeyboardButton("نعم، تسجيل الخروج", callback_data="do_logout")],
                [InlineKeyboardButton("إلغاء", callback_data="main_menu")]
            ]
            await self.show(q, confirmation_text, InlineKeyboardMarkup(kb))

        elif d == "do_logout":
            self.data["users"][uid]["auto_post_active"] = False
            self.data["users"][uid]["telethon_connected"] = False
            self.data["users"][uid]["telethon_session"] = None
            
            if uid in self.clients:
                try:
                    await self.clients[uid].disconnect()
                except Exception as e:
                    logger.debug(f"Error disconnecting client {uid}: {e}")
                del self.clients[uid]
            
            self.save_data()
            await q.answer("تم تسجيل الخروج بنجاح.", show_alert=True)
            await self.main_menu(q)
        
        elif d == "menu_group_replies": 
            await self.view_group_replies(q)
        elif d == "add_group_reply":
            context.user_data["step"] = "gr_keyword"
            await self.show(q, "💬 <b>أرسل الكلمة المفتاحية للرد في المجموعات:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="menu_group_replies")]]))
        elif d.startswith("del_group_reply_"):
            reply_id = d.split("_")[-1]
            if reply_id in self.data.get("group_replies", {}):
                if self.data["group_replies"][reply_id].get("added_by") == uid:
                    del self.data["group_replies"][reply_id]
                    self.save_data()
            await self.view_group_replies(q)
        
        elif d == "menu_general_reply": 
            await self.view_general_reply(q)
        elif d == "toggle_general_reply":
            gr = self.data["users"][uid].setdefault("general_reply", {"message": "", "active": False, "reply_mode": "all"})
            gr["active"] = not gr.get("active", False)
            self.save_data()
            status_text = "تفعيل" if gr["active"] else "إيقاف"
            await q.answer(f"تم {status_text} الرد الخاص بنجاح.", show_alert=True)
            await self.view_general_reply(q)
        elif d == "delete_general_reply":
            gr = self.data["users"][uid].setdefault("general_reply", {"message": "", "active": False, "reply_mode": "all"})
            gr["message"] = ""
            gr["active"] = False
            self.save_data()
            await q.answer("تم حذف رسالة الرد الخاص بنجاح.", show_alert=True)
            await self.view_general_reply(q)
        elif d == "set_gr_mode_all":
            self.data["users"][uid].setdefault("general_reply", {})["reply_mode"] = "all"
            self.save_data()
            await self.view_general_reply(q)
        elif d == "set_gr_mode_new":
            self.data["users"][uid].setdefault("general_reply", {})["reply_mode"] = "new"
            self.save_data()
            await self.view_general_reply(q)
        elif d == "reset_replied_users":
            self.data["users"][uid]["replied_users"] = []
            self.save_data()
            await q.answer("تمت إعادة تعيين القائمة بنجاح.", show_alert=True)
            await self.view_general_reply(q)
        elif d == "set_general_reply_message":
            context.user_data["step"] = "gr_message"
            await self.show(q, "🔊 <b>أرسل رسالة الرد الخاص:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="menu_general_reply")]]))

        elif d == "menu_templates": 
            await self.view_templates(q, uid)
        elif d == "add_template":
            user_templates = {k: v for k, v in self.data["templates"].items() if v["created_by"] == uid}
            
            limits = self.data.get("template_limits", {"paid": 1, "free": 1, "invite": 1})
            is_paid = False
            u_data = self.data["users"].get(uid, {})
            
            if self.is_owner(uid): 
                is_paid = True
            elif u_data.get("subscription_end"):
                try:
                    if datetime.fromisoformat(u_data["subscription_end"]) > datetime.now(): 
                        is_paid = True
                except: pass
            elif u_data.get("paused_remaining_seconds"): 
                is_paid = True

            if self.is_invite_mode_user(uid):
                admin_max = limits.get("invite", 1)
                extra_slots = u_data.get("extra_template_slots", 0)
                max_templates = min(1 + extra_slots, admin_max)
            else:
                max_templates = limits["paid"] if is_paid else limits["free"]
            
            if len(user_templates) >= max_templates:
                if self.is_invite_mode_user(uid):
                    admin_max = limits.get("invite", 1)
                    extra_slots = u_data.get("extra_template_slots", 0)
                    if (1 + extra_slots) < admin_max:
                        cost = self.data.get("invite_settings", {}).get("points_per_extra_template", 5)
                        pts = u_data.get("points", 0)
                        await self.show_buy_extra_template(q, uid, pts, cost)
                        return
                await q.answer(f"❌ وصلت للحد الأقصى ({max_templates} كليشة). يجب حذف كليشة أولاً.", show_alert=True)
                return
                
            context.user_data["step"] = "t_name"
            await self.show(q, "📝 <b>اسم الكليشة:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="menu_templates")]]))

        elif d == "buy_extra_template_slot":
            u_data = self.data["users"].get(uid, {})
            inv = self.data.get("invite_settings", {})
            cost = inv.get("points_per_extra_template", 5)
            pts = u_data.get("points", 0)
            limits = self.data.get("template_limits", {"paid": 1, "free": 1, "invite": 1})
            admin_max = limits.get("invite", 1)
            extra_slots = u_data.get("extra_template_slots", 0)
            if (1 + extra_slots) >= admin_max:
                await q.answer("❌ وصلت للحد الأقصى المسموح به.", show_alert=True)
                return
            if pts < cost:
                await q.answer(f"❌ نقاطك غير كافية. تحتاج {cost} نقطة.", show_alert=True)
                return
            self.data["users"][uid]["points"] = pts - cost
            self.data["users"][uid]["extra_template_slots"] = extra_slots + 1
            self.save_data()
            new_max = min(1 + extra_slots + 1, admin_max)
            await q.answer(f"✅ تم فتح خانة كليشة جديدة! يمكنك الآن إضافة حتى {new_max} كليشات.", show_alert=True)
            await self.view_templates(q, uid)

        elif d.startswith("del_template_"): 
            await self.del_item(q, "templates", d, "menu_templates")
        
        elif d == "menu_groups": 
            await self.view_groups(q, uid)
        elif d == "add_group":
            if not self.data["users"][uid].get("telethon_connected"): 
                return await q.answer("سجل دخول أولاً!", True)
            context.user_data["step"] = "g_link"
            await self.show(q, 
                            "👥 <b>إضافة مجموعة:</b>\n"
                            "يمكنك إرسال:\n"
                            "1- رابط خاص (https://t.me/+xxxxx)\n"
                            "2- رابط عام (https://t.me/group)\n"
                            "3- المعرف (@group)\n"
                            "4- الآيدي (-100xxxxx)\n\n"
                            "⚠️ <b>ملاحظة مهمة:</b> إذا كان الرابط خاصاً، تأكد أنك عضو في المجموعة.", 
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="menu_groups")]]))
        elif d.startswith("del_group_"): 
            await self.del_item(q, "groups", d, "menu_groups")
        
        elif d.startswith("set_custom_time_"):
            gid = d.split("_")[-1]
            context.user_data["step"] = f"custom_time_{gid}"
            gname = self.data["groups"].get(gid, {}).get("name", "المجموعة")
            
            current_time = ""
            if gid in self.data["groups"] and self.data["groups"][gid].get("custom_schedule"):
                seconds = self.data["groups"][gid]["custom_schedule"]["interval_seconds"]
                current_time = f"\n\n⏱ الوقت الحالي: <b>{seconds} ثانية</b>"
            
            min_time = self.data.get("min_schedule_time", 80)
            msg = (
                f"⏰ <b>تعيين وقت خاص لـ {gname}:</b>\n"
                f"أدخل الوقت بالصيغة التالية:{current_time}\n\n"
                f"• <code>{min_time}s</code> = {min_time} ثانية\n"
                f"• <code>5m</code> = 5 دقائق\n"
                f"• <code>2h</code> = ساعتين\n"
                f"• <code>1d</code> = يوم كامل\n\n"
                f"💡 <b>ملاحظة:</b> هذا الوقت الخاص سيتم استخدامه بدلاً من الوقت العام لهذه المجموعة."
            )
            await self.show(q, msg, InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="menu_groups")]]))
        
        elif d.startswith("remove_custom_time_"):
            gid = d.split("_")[-1]
            if gid in self.data["groups"]:
                if "custom_schedule" in self.data["groups"][gid]:
                    del self.data["groups"][gid]["custom_schedule"]
                    self.save_data()
                    await q.answer("تم حذف الوقت الخاص. سيتم استخدام الوقت العام.", show_alert=True)
                else:
                    await q.answer("لا يوجد وقت خاص محدد لهذه المجموعة.", show_alert=True)
            await self.view_groups(q, uid)
        
        elif d == "menu_schedules": 
            await self.view_schedules(q, uid)
        elif d == "add_schedule":
            context.user_data["step"] = "s_time"
            min_time = self.data.get("min_schedule_time", 80)
            msg = (
                "⏰ <b>أرسل الوقت الفاصل بين المنشورات (الوقت العام):</b>\n\n"
                "💡 هذا الوقت يُطبَّق على المجموعات التي لم يُحدَّد لها وقت خاص.\n"
                "💡 المجموعات التي لها وقت خاص تعمل باستقلالية بدون الحاجة للوقت العام.\n\n"
                "📝 <b>طريقة الكتابة:</b>\n"
                f"• <code>{min_time}s</code> = {min_time} ثانية\n"
                "• <code>5m</code> = 5 دقائق\n"
                "• <code>2h</code> = ساعتين\n"
                "• <code>1d</code> = يوم كامل\n\n"
                "💡 <b>ملاحظة:</b> إن وجد وقت عام سابق، سيتم استبداله بالجديد."
            )
            await self.show(q, msg, InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="menu_schedules")]]))
        elif d.startswith("del_schedule_"): 
            await self.del_item(q, "schedules", d, "menu_schedules")
        
        elif d == "menu_autopost":
            await self.view_autopost(q, uid)

        elif d == "menu_select_groups":
            if self.data["users"].get(uid, {}).get("auto_post_active", False):
                await q.answer("⚠️ يجب إيقاف النشر التلقائي أولاً لتعديل المجموعات.", show_alert=True)
                return
            await self.view_select_groups(q, uid)
        
        elif d == "toggle_post":
            if self.data.get("maintenance_mode", False):
                return await q.answer("🛠 البوت حالياً في وضع الصيانة. لا يمكن تفعيل أو إيقاف النشر الآن.", show_alert=True)

            user_templates = {k: v for k, v in self.data["templates"].items() if v["created_by"] == uid}
            user_groups = {k: v for k, v in self.data["groups"].items() if v["added_by"] == uid}
            has_general_schedule = bool({k: v for k, v in self.data["schedules"].items() if v.get("created_by") == uid})
            selected_groups = self.data["users"][uid].get("selected_groups", [])
            
            missing = []
            
            if not user_templates:
                missing.append("📝 كليشة")
            
            if not user_groups:
                missing.append("👥 مجموعات")
            
            valid_selected = [s for s in selected_groups if s in user_groups]
            if not valid_selected:
                missing.append("📍 اختيار مجموعة للنشر")
            
            if missing:
                missing_text = "\n".join([f"❌ {item}" for item in missing])
                await q.answer(
                    f"⚠️ لا يمكن التفعيل!\n\nيجب إضافة:\n{missing_text}\n\n"
                    f"💡 اذهب إلى الأقسام المذكورة وأضف المطلوب أولاً.",
                    show_alert=True
                )
                return
            
            groups_without_custom = sum(1 for gid in valid_selected if not user_groups[gid].get("custom_schedule"))
            if groups_without_custom > 0 and not has_general_schedule:
                await q.answer(
                    f"⚠️ لا يمكن التفعيل!\n\n"
                    f"❌ هناك {groups_without_custom} مجموعة بدون وقت خاص ولا يوجد وقت عام!\n\n"
                    f"💡 إما أضف وقت عام في 'وقت الانتظار' أو أضف أوقات خاصة لجميع المجموعات المختارة.",
                    show_alert=True
                )
                return
            
            curr = self.data["users"][uid].get("auto_post_active", False)
            self.data["users"][uid]["auto_post_active"] = not curr
            self.save_data()
            
            if not curr:
                await q.answer("✅ تم تفعيل النشر التلقائي بنجاح!", show_alert=True)
            else:
                await q.answer("⏹️ تم إيقاف النشر التلقائي.", show_alert=True)
            
            await self.view_autopost(q, uid)
        
        elif d == "login_tg":
            if uid in self.clients:
                try:
                    self.clients[uid].remove_event_handlers()
                    await self.clients[uid].disconnect()
                except:
                    pass
                del self.clients[uid]
                
            if "cl" in context.user_data:
                try:
                    await context.user_data["cl"].disconnect()
                except:
                    pass
                del context.user_data["cl"]
                
            self.data["users"][uid]["telethon_session"] = None
            self.data["users"][uid]["telethon_connected"] = False
            self.save_data()

            kb_login = InlineKeyboardMarkup([
                [InlineKeyboardButton("🤖 استخراج API تلقائياً", callback_data="login_auto_extract")],
                [InlineKeyboardButton("✍️ إدخال API يدوياً", callback_data="login_manual_api")],
                [InlineKeyboardButton("إلغاء", callback_data="main_menu")]
            ])
            await self.show(q, "🔐 <b>اختر طريقة تسجيل الدخول:</b>\n\n🤖 <b>تلقائي:</b> يستخرج API ID وHash تلقائياً عبر my.telegram.org\n✍️ <b>يدوي:</b> تُدخل API ID وHash بنفسك", kb_login)

        elif d.startswith("selgrp_"):
            gid = d.split("_", 1)[1]
            user_data = self.data["users"].setdefault(uid, {})
            sel_list = user_data.get("selected_groups", [])
            if gid in sel_list:
                sel_list.remove(gid)
            else:
                sel_list.append(gid)
            
            self.data["users"][uid]["selected_groups"] = sel_list
            self.save_data()
            await self.view_select_groups(q, uid)

        elif d == "referral_panel" or d == "referral_panel_locked":
            await self.show_invite_link_panel(q, uid)

        elif d == "daily_gift":
            inv = self.data.get("invite_settings", {})
            if not inv.get("daily_gift_enabled"):
                return await q.answer("❌ الهدية اليومية غير مفعّلة حالياً.", show_alert=True)
            gift_pts = inv.get("daily_gift_points", 5)
            interval_hours = inv.get("daily_gift_interval_hours", 24)
            last_gift_str = self.data["users"].get(uid, {}).get("last_daily_gift")
            now = datetime.now()
            can_claim = True
            next_gift_time = None
            if last_gift_str:
                try:
                    last_gift = datetime.fromisoformat(last_gift_str)
                    next_gift_time = last_gift + timedelta(hours=interval_hours)
                    if now < next_gift_time:
                        can_claim = False
                except:
                    pass
            curr_pts = self.data["users"].get(uid, {}).get("points", 0)
            if can_claim:
                txt = (
                    f"🎁 <b>الهدية اليومية</b>\n\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"🎯 <b>هديتك بانتظارك!</b>\n"
                    f"━━━━━━━━━━━━━━━━\n\n"
                    f"🪙 المكافأة: <b>{gift_pts} نقطة</b> مجاناً\n"
                    f"🔁 تُجدَّد كل <b>{interval_hours} ساعة</b>\n"
                    f"💰 رصيدك: <b>{curr_pts} نقطة</b>\n\n"
                    f"👇 اضغط لاستلام هديتك الآن"
                )
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🎁 احصل على الهدية", callback_data="claim_daily_gift")],
                    [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
                ])
                await self.show(q, txt, kb)
            else:
                remaining = max(0, int((next_gift_time - now).total_seconds()))
                h = remaining // 3600
                m = (remaining % 3600) // 60
                s = remaining % 60
                txt = (
                    f"🎁 <b>الهدية اليومية</b>\n\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"⏳ <b>استلمت هديتك بالفعل!</b>\n"
                    f"━━━━━━━━━━━━━━━━\n\n"
                    f"🕐 <b>الوقت المتبقي للهدية القادمة:</b>\n\n"
                    f"<b>⌛  {h:02d} : {m:02d} : {s:02d}  </b>\n\n"
                    f"💰 رصيدك الحالي: <b>{curr_pts} نقطة</b>"
                )
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
                ])
                await self.show(q, txt, kb)
                self._start_gift_countdown(uid, q.message.chat_id, q.message.message_id, next_gift_time)

        elif d == "claim_daily_gift":
            inv = self.data.get("invite_settings", {})
            if not inv.get("daily_gift_enabled"):
                return await q.answer("❌ الهدية اليومية غير مفعّلة حالياً.", show_alert=True)
            gift_pts = inv.get("daily_gift_points", 5)
            interval_hours = inv.get("daily_gift_interval_hours", 24)
            last_gift_str = self.data["users"].get(uid, {}).get("last_daily_gift")
            now = datetime.now()
            can_claim = True
            next_gift_time = None
            if last_gift_str:
                try:
                    last_gift = datetime.fromisoformat(last_gift_str)
                    next_gift_time = last_gift + timedelta(hours=interval_hours)
                    if now < next_gift_time:
                        can_claim = False
                except:
                    pass
            curr_pts = self.data["users"].get(uid, {}).get("points", 0)
            if not can_claim:
                await q.answer("❌ لا يمكنك استلام الهدية الآن، يرجى الانتظار.", show_alert=True)
                remaining = max(0, int((next_gift_time - now).total_seconds()))
                h = remaining // 3600
                m = (remaining % 3600) // 60
                s = remaining % 60
                txt = (
                    f"🎁 <b>الهدية اليومية</b>\n\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"⏳ <b>استلمت هديتك بالفعل!</b>\n"
                    f"━━━━━━━━━━━━━━━━\n\n"
                    f"🕐 <b>الوقت المتبقي للهدية القادمة:</b>\n\n"
                    f"<b>⌛  {h:02d} : {m:02d} : {s:02d}  </b>\n\n"
                    f"💰 رصيدك الحالي: <b>{curr_pts} نقطة</b>"
                )
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
                ])
                await self.show(q, txt, kb)
                self._start_gift_countdown(uid, q.message.chat_id, q.message.message_id, next_gift_time)
                return
            new_pts = curr_pts + gift_pts
            self.data["users"][uid]["points"] = new_pts
            self.data["users"][uid]["last_daily_gift"] = now.isoformat()
            self.save_data()
            next_gift_time = now + timedelta(hours=interval_hours)
            remaining = int(interval_hours * 3600)
            h = remaining // 3600
            m = (remaining % 3600) // 60
            s = remaining % 60
            txt = (
                f"🎁 <b>الهدية اليومية</b>\n\n"
                f"━━━━━━━━━━━━━━━━\n"
                f"🎉 <b>تم استلام هديتك بنجاح!</b>\n"
                f"━━━━━━━━━━━━━━━━\n\n"
                f"✅ تمت إضافة <b>{gift_pts} نقطة</b> لرصيدك\n"
                f"💰 رصيدك الجديد: <b>{new_pts} نقطة</b>\n\n"
                f"🕐 <b>الوقت المتبقي للهدية القادمة:</b>\n\n"
                f"<b>⌛  {h:02d} : {m:02d} : {s:02d}  </b>"
            )
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
            ])
            await self.show(q, txt, kb)
            self._start_gift_countdown(uid, q.message.chat_id, q.message.message_id, next_gift_time)

        elif d == "unlock_main_feature":
            await self.do_unlock_main_feature(q, uid)

        elif d == "unlock_group_replies":
            await self.do_unlock_group_replies(q, uid)

        elif d == "unlock_private_reply":
            await self.do_unlock_private_reply(q, uid)

        elif d == "admin_invite_settings" and self.can_manage(uid):
            await self.show_admin_invite_settings(q)

        elif d == "admin_invite_set_points_ref" and self.can_manage(uid):
            context.user_data["step"] = "admin_invite_pts_ref"
            curr = self.data.get("invite_settings", {}).get("points_per_referral", 5)
            await self.show(q, f"💰 <b>نقاط لكل دعوة</b>\nالحالية: <b>{curr}</b>\n\nأرسل العدد الجديد (أرقام فقط):",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_invite_set_points_main" and self.can_manage(uid):
            context.user_data["step"] = "admin_invite_pts_main"
            curr = self.data.get("invite_settings", {}).get("points_to_unlock_main", 10)
            await self.show(q, f"🔓 <b>نقاط لفتح الميزة الرئيسية</b>\nالحالية: <b>{curr}</b>\n\nأرسل العدد الجديد (أرقام فقط):",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_invite_set_points_group" and self.can_manage(uid):
            context.user_data["step"] = "admin_invite_pts_group"
            curr = self.data.get("invite_settings", {}).get("points_to_unlock_group_replies", 5)
            await self.show(q, f"💬 <b>نقاط لفتح ردود المجموعات</b>\nالحالية: <b>{curr}</b>\n\nأرسل العدد الجديد (أرقام فقط):",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_invite_set_points_private" and self.can_manage(uid):
            context.user_data["step"] = "admin_invite_pts_private"
            curr = self.data.get("invite_settings", {}).get("points_to_unlock_private_reply", 5)
            await self.show(q, f"📢 <b>نقاط لفتح الرد الخاص</b>\nالحالية: <b>{curr}</b>\n\nأرسل العدد الجديد (أرقام فقط):",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_invite_set_points_extra_tmpl" and self.can_manage(uid):
            context.user_data["step"] = "admin_invite_pts_extra_tmpl"
            curr = self.data.get("invite_settings", {}).get("points_per_extra_template", 5)
            await self.show(q, f"📝 <b>نقاط لخانة كليشة إضافية</b>\nالحالية: <b>{curr}</b>\n\nأرسل العدد الجديد (أرقام فقط):",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_invite_set_dur_main" and self.can_manage(uid):
            curr_lbl = self._dur_label(self.data.get("invite_settings", {}).get("main_feature_duration_days", 0))
            kb = [
                [InlineKeyboardButton("📅 أيام", callback_data="dur_inv_main_days"),
                 InlineKeyboardButton("🕐 ساعات", callback_data="dur_inv_main_hours"),
                 InlineKeyboardButton("⏱ دقائق", callback_data="dur_inv_main_minutes")],
                [InlineKeyboardButton("♾️ دائمة", callback_data="dur_inv_main_forever")],
                [InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]
            ]
            await self.show(q, f"🔓 <b>مدة صلاحية الميزة الرئيسية</b>\nالحالية: <b>{curr_lbl}</b>\n\nاختر وحدة المدة:", InlineKeyboardMarkup(kb))

        elif d == "admin_invite_set_dur_group" and self.can_manage(uid):
            curr_lbl = self._dur_label(self.data.get("invite_settings", {}).get("group_replies_duration_days", 0))
            kb = [
                [InlineKeyboardButton("📅 أيام", callback_data="dur_inv_group_days"),
                 InlineKeyboardButton("🕐 ساعات", callback_data="dur_inv_group_hours"),
                 InlineKeyboardButton("⏱ دقائق", callback_data="dur_inv_group_minutes")],
                [InlineKeyboardButton("♾️ دائمة", callback_data="dur_inv_group_forever")],
                [InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]
            ]
            await self.show(q, f"💬 <b>مدة صلاحية ردود المجموعات</b>\nالحالية: <b>{curr_lbl}</b>\n\nاختر وحدة المدة:", InlineKeyboardMarkup(kb))

        elif d == "admin_invite_set_dur_private" and self.can_manage(uid):
            curr_lbl = self._dur_label(self.data.get("invite_settings", {}).get("private_reply_duration_days", 0))
            kb = [
                [InlineKeyboardButton("📅 أيام", callback_data="dur_inv_private_days"),
                 InlineKeyboardButton("🕐 ساعات", callback_data="dur_inv_private_hours"),
                 InlineKeyboardButton("⏱ دقائق", callback_data="dur_inv_private_minutes")],
                [InlineKeyboardButton("♾️ دائمة", callback_data="dur_inv_private_forever")],
                [InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]
            ]
            await self.show(q, f"📢 <b>مدة صلاحية الرد الخاص</b>\nالحالية: <b>{curr_lbl}</b>\n\nاختر وحدة المدة:", InlineKeyboardMarkup(kb))

        elif d.startswith("dur_inv_") and self.can_manage(uid):
            parts = d.split("_")
            feature = parts[2]
            unit = parts[3]
            feature_labels = {"main": "الميزة الرئيسية 🔓", "group": "ردود المجموعات 💬", "private": "الرد الخاص 📢"}
            field_map = {"main": "main_feature_duration_days", "group": "group_replies_duration_days", "private": "private_reply_duration_days"}
            if unit == "forever":
                self.data.setdefault("invite_settings", {})[field_map[feature]] = 0
                user_expires_map = {
                    "main":    ("main_feature_unlocked",    "main_feature_expires"),
                    "group":   ("group_replies_unlocked",   "group_replies_expires"),
                    "private": ("private_reply_unlocked",   "private_reply_expires"),
                }
                if feature in user_expires_map:
                    unlocked_key, expires_key = user_expires_map[feature]
                    for u_id, u_data in self.data["users"].items():
                        if str(u_id) == str(OWNER_ID):
                            continue
                        if u_data.get(unlocked_key):
                            u_data[expires_key] = None
                self.save_data()
                if context.user_data is not None: context.user_data.clear()
                await q.answer("✅ تم ضبط المدة على دائمة ♾️", show_alert=True)
                await self.show_admin_invite_settings(q)
            else:
                unit_ar = "أيام" if unit == "days" else ("ساعات" if unit == "hours" else "دقائق")
                context.user_data["step"] = f"admin_invite_dur_{feature}"
                context.user_data["dur_unit"] = unit
                await self.show(q, f"⏳ <b>مدة صلاحية {feature_labels.get(feature, '')}</b>\n\nأرسل عدد <b>{unit_ar}</b>:",
                                InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_invite_give_points" and self.can_manage(uid):
            context.user_data["step"] = "admin_invite_give_pts_uid"
            await self.show(q, "💰 <b>إعطاء نقاط لمستخدم</b>\n\nأرسل الآيدي (ID) للمستخدم:",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_invite_reset_user" and self.can_manage(uid):
            context.user_data["step"] = "admin_invite_reset_uid"
            await self.show(q, "🗑️ <b>إزالة نقاط ومميزات مستخدم</b>\n\nأرسل الآيدي (ID) للمستخدم الذي تريد إعادة ضبطه:",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]]))

        elif d == "admin_daily_gift_settings" and self.can_manage(uid):
            await self.show_admin_daily_gift_settings(q)

        elif d == "admin_daily_gift_toggle" and self.can_manage(uid):
            current = self.data.get("invite_settings", {}).get("daily_gift_enabled", False)
            self.data.setdefault("invite_settings", {})["daily_gift_enabled"] = not current
            self.save_data()
            state = "✅ مفعّلة" if not current else "❌ معطّلة"
            await q.answer(f"تم! الهدية اليومية الآن: {state}", show_alert=True)
            await self.show_admin_daily_gift_settings(q)

        elif d == "admin_daily_gift_set_pts" and self.can_manage(uid):
            context.user_data["step"] = "admin_daily_gift_pts_input"
            curr = self.data.get("invite_settings", {}).get("daily_gift_points", 5)
            await self.show(q, f"🎁 <b>نقاط الهدية اليومية</b>\nالحالية: <b>{curr} نقطة</b>\n\nأرسل العدد الجديد (أرقام فقط):",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_daily_gift_settings")]]))

        elif d == "admin_daily_gift_set_interval" and self.can_manage(uid):
            context.user_data["step"] = "admin_daily_gift_interval_input"
            curr = self.data.get("invite_settings", {}).get("daily_gift_interval_hours", 24)
            await self.show(q, f"⏰ <b>فترة الانتظار بين الهدايا</b>\nالحالية: <b>{curr} ساعة</b>\n\nأرسل عدد الساعات (رقم فقط):",
                            InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_daily_gift_settings")]]))

        elif d.startswith("admin_invite_confirm_reset_") and self.can_manage(uid):
            target_uid = d[len("admin_invite_confirm_reset_"):]
            if target_uid not in self.data["users"]:
                await q.answer("❌ المستخدم غير موجود.", show_alert=True)
                return
            u = self.data["users"][target_uid]
            t_name = u.get("username", target_uid)
            u["points"] = 0
            u["referral_count"] = 0
            u["main_feature_unlocked"] = False
            u["group_replies_unlocked"] = False
            u["private_reply_unlocked"] = False
            u["extra_template_slots"] = 0
            u["subscription_end"] = None
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await self.show(q,
                f"✅ <b>تم إعادة الضبط بنجاح</b>\n\n"
                f"👤 المستخدم: <b>{t_name}</b>\n"
                f"— النقاط: <b>0</b>\n"
                f"— عدد الدعوات: <b>0</b>\n"
                f"— الميزة الرئيسية: <b>مقفلة</b>\n"
                f"— ردود المجموعات: <b>مقفلة</b>\n"
                f"— الرد الخاص: <b>مقفل</b>\n"
                f"— خانات الكليشة الإضافية: <b>0</b>",
                InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin_invite_settings")]]))
            try:
                await self.app.bot.send_message(
                    chat_id=int(target_uid),
                    text="⚠️ <b>تنبيه</b>\n\nتم إعادة ضبط نقاطك ومميزاتك من قِبل المشرف.",
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("👤 مشرف", url=f"tg://user?id={OWNER_ID}")]
                    ])
                )
            except:
                pass

        elif d == "admin_add_owner2" and self.is_owner(uid):
            await self.show(q, "👑 <b>أرسل آيدي (ID) الشخص الذي تريد رفعه مالك 2:</b>", InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]))
            context.user_data["step"] = "admin_add_owner2_id"

        elif d == "admin_list_owner2" and self.is_owner(uid):
            owner2_list = self.data.get("owner2", [])
            if not owner2_list:
                txt = "👑 <b>قائمة المالك 2:</b>\n\n❌ لا يوجد مالك 2 مضاف حتى الآن."
                kb = [[InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]]
            else:
                txt = f"👑 <b>قائمة المالك 2 ({len(owner2_list)}):</b>\n"
                kb = []
                for o2_id in owner2_list:
                    u_data = self.data["users"].get(str(o2_id), {})
                    o2_name = u_data.get("username", str(o2_id))
                    txt += f"\n• <code>{o2_id}</code> — {o2_name}"
                    kb.append([InlineKeyboardButton(f"🗑️ إزالة {o2_name}", callback_data=f"admin_remove_owner2_{o2_id}")])
                kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")])
            await self.show(q, txt, InlineKeyboardMarkup(kb))

        elif d.startswith("admin_remove_owner2_") and self.is_owner(uid):
            target_id = d.split("admin_remove_owner2_")[-1]
            owner2_list = self.data.setdefault("owner2", [])
            if str(target_id) in [str(o) for o in owner2_list]:
                self.data["owner2"] = [o for o in owner2_list if str(o) != str(target_id)]
                self.save_data()
                try:
                    await context.bot.send_message(
                        chat_id=int(target_id),
                        text="⚠️ تم إلغاء صلاحياتك كـ <b>مالك 2</b> من قبل المالك.",
                        parse_mode="HTML"
                    )
                except: pass
                await q.answer("✅ تم إزالة المالك 2 بنجاح.", show_alert=True)
            else:
                await q.answer("❌ هذا الشخص غير موجود في قائمة المالك 2.", show_alert=True)
            await self.show_admin_panel(q, uid=uid)

        elif d == "toggle_bot_invite_mode" and self.is_senior_admin(uid):
            msg_txt = "⚠️ <b>هل تريد تفعيل نظام رابط الدعوة؟</b>\n\nالمشتركون الحاليون سيستمرون باستخدام البوت بشكل طبيعي.\nالمستخدمون الجدد وغير المشتركين سيدخلون في نظام النقاط والدعوة."
            kb = [
                [InlineKeyboardButton("✅ نعم، تفعيل", callback_data="confirm_invite_mode")],
                [InlineKeyboardButton("❌ إلغاء", callback_data="admin_panel")]
            ]
            await self.show(q, msg_txt, InlineKeyboardMarkup(kb))

        elif d == "confirm_invite_mode" and self.is_senior_admin(uid):
            self.data["bot_mode"] = "invite"
            invite_fields = [
                ("points", 0), ("referral_count", 0), ("referred_users", []),
                ("referred_by", None), ("main_feature_unlocked", False),
                ("group_replies_unlocked", False), ("private_reply_unlocked", False),
                ("extra_template_slots", 0),
            ]
            for u_id, u_data in self.data["users"].items():
                if str(u_id) == str(OWNER_ID):
                    continue
                for field, default in invite_fields:
                    if field not in u_data:
                        u_data[field] = default
            self.save_data()
            await q.answer("✅ تم تفعيل نظام الدعوة! المشتركون الحاليون يبقى اشتراكهم ساري.", show_alert=True)
            await self.show_admin_panel(q)

        elif d == "toggle_invite_to_paid" and self.is_senior_admin(uid):
            self.data["bot_mode"] = "paid"
            self.save_data()
            await q.answer("✅ تم إرجاع البوت للوضع المدفوع!", show_alert=True)
            await self.show_admin_panel(q)

        elif d == "toggle_invite_to_free" and self.is_senior_admin(uid):
            self.data["bot_mode"] = "free"
            self.save_data()
            await q.answer("✅ تم تحويل البوت للوضع المجاني!", show_alert=True)
            await self.show_admin_panel(q)

    async def view_group_replies(self, q):
        uid = str(q.from_user.id)

        if self.is_invite_mode_user(uid):
            u_data = self.data["users"].get(uid, {})
            if not u_data.get("group_replies_unlocked", False):
                inv = self.data.get("invite_settings", {})
                cost = inv.get("points_to_unlock_group_replies", 5)
                pts = u_data.get("points", 0)
                needed_gr = max(0, cost - pts)
                txt = (
                    f"🔒 <b>ردود المجموعات</b>\n\n"
                    f"<b>نقاطك:</b> {pts}  |  <b>المطلوب:</b> {cost}\n"
                    + (f"<b>تحتاج:</b> {needed_gr} نقطة إضافية" if needed_gr > 0 else "✅ <b>نقاطك كافية، اضغط للفتح!</b>")
                )
                kb = []
                if pts >= cost:
                    kb.append([InlineKeyboardButton(f"🔓 فتح ({cost} نقطة)", callback_data="unlock_group_replies")])
                kb.append([InlineKeyboardButton("🔗 رابط الدعوة", callback_data="referral_panel")])
                kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])
                await self.show(q, txt, InlineKeyboardMarkup(kb))
                return

        replies = {k: v for k, v in self.data.get("group_replies", {}).items() if v.get("added_by") == uid}

        txt = "💬 <b>الردود في المجموعات:</b>\n"
        kb = []
        if not replies:
            txt += "\n🚫 لا توجد ردود مضافة.\n⚠️ ملاحظة: البوت سيرد فقط إذا قام شخص بعمل <b>رد (Reply)</b> على رسائلك في المجموعات المضافة."
        else:
            for rid, val in list(replies.items())[-5:]:
                txt += f"🔹 الكلمة: <b>{val['key']}</b> ⬅️ {val['reply']}\n\n"
                kb.append([InlineKeyboardButton(f"🗑️ حذف رد '{val['key']}'", callback_data=f"del_group_reply_{rid}")])

        kb.append([InlineKeyboardButton("➕ إضافة رد جديد", callback_data="add_group_reply")])
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])
        await self.show(q, txt, InlineKeyboardMarkup(kb))

    async def view_general_reply(self, q):
        uid = str(q.from_user.id)

        if self.is_invite_mode_user(uid):
            u_data = self.data["users"].get(uid, {})
            if not u_data.get("private_reply_unlocked", False):
                inv = self.data.get("invite_settings", {})
                cost = inv.get("points_to_unlock_private_reply", 5)
                pts = u_data.get("points", 0)
                needed_pr = max(0, cost - pts)
                txt = (
                    f"🔒 <b>الرد الخاص</b>\n\n"
                    f"<b>نقاطك:</b> {pts}  |  <b>المطلوب:</b> {cost}\n"
                    + (f"<b>تحتاج:</b> {needed_pr} نقطة إضافية" if needed_pr > 0 else "✅ <b>نقاطك كافية، اضغط للفتح!</b>")
                )
                kb = []
                if pts >= cost:
                    kb.append([InlineKeyboardButton(f"🔓 فتح ({cost} نقطة)", callback_data="unlock_private_reply")])
                kb.append([InlineKeyboardButton("🔗 رابط الدعوة", callback_data="referral_panel")])
                kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])
                await self.show(q, txt, InlineKeyboardMarkup(kb))
                return

        user_data = self.data["users"].setdefault(uid, {})
        gr = user_data.setdefault("general_reply", {"message": "", "active": False, "reply_mode": "all"})
        
        act = gr.get("active", False)
        msg = gr.get("message", "لم يتم تعيين رسالة بعد.")
        if msg == "": msg = "لم يتم تعيين رسالة بعد."
        mode = gr.get("reply_mode", "all")
        
        txt = f"🔊 <b>الرد الخاص:</b>\n"
        txt += f"الحالة: {'🟢 مفعل' if act else '🔴 متوقف'}\n"
        txt += f"الرسالة: <code>{msg}</code>\n\n"
        
        if act:
            txt += f"وضع الرد: {'✅ على الكل' if mode == 'all' else '🆕 على الجدد فقط'}"
        
        kb = []
        toggle_text = "🔴 إيقاف الرد الخاص" if act else "🟢 تفعيل الرد الخاص"
        kb.append([InlineKeyboardButton(toggle_text, callback_data="toggle_general_reply")])
        
        if act:
            mode_all_btn = "✅ رد على الكل" if mode == "all" else "رد على الكل"
            mode_new_btn = "✅ رد على الجدد فقط" if mode == "new" else "رد على الجدد فقط"
            kb.append([InlineKeyboardButton(mode_all_btn, callback_data="set_gr_mode_all"), 
                      InlineKeyboardButton(mode_new_btn, callback_data="set_gr_mode_new")])
            if mode == "new":
                kb.append([InlineKeyboardButton("🔄 إعادة تعيين القائمة", callback_data="reset_replied_users")])
        
        if msg and msg != "لم يتم تعيين رسالة بعد.":
            kb.append([InlineKeyboardButton("🗑️ حذف رسالة الرد الخاص", callback_data="delete_general_reply")])
        
        kb.append([InlineKeyboardButton("✏️ تعديل الرسالة", callback_data="set_general_reply_message")])
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])
        
        await self.show(q, txt, InlineKeyboardMarkup(kb))

    async def view_templates(self, q, uid):
        ts = {k:v for k,v in self.data["templates"].items() if v["created_by"] == uid}
        
        limits = self.data.get("template_limits", {"paid": 1, "free": 1, "invite": 1})
        is_paid = False
        u_data = self.data["users"].get(uid, {})
        if self.is_owner(uid): is_paid = True
        elif u_data.get("subscription_end"):
            try:
                if datetime.fromisoformat(u_data["subscription_end"]) > datetime.now(): is_paid = True
            except: pass
        elif u_data.get("paused_remaining_seconds"): is_paid = True

        if self.is_invite_mode_user(uid):
            admin_max = limits.get("invite", 1)
            extra_slots = u_data.get("extra_template_slots", 0)
            max_templates = min(1 + extra_slots, admin_max)
        else:
            max_templates = limits["paid"] if is_paid else limits["free"]
        
        if not ts:
            txt = ("📝 <b>الكليشات:</b>\n"
                   "❌ <b>لا توجد كليشة!</b>\n\n"
                   "⚠️ <b>مطلوب إجباراً:</b> يجب إضافة كليشة واحدة على الأقل.\n"
                   "💡 اضغط '➕ إضافة' أدناه لإضافة كليشة.")
            kb = [[InlineKeyboardButton("➕ إضافة كليشة (مطلوب)", callback_data="add_template")]]
        else:
            txt = "📝 <b>الكليشات:</b>\n\n" + "\n".join([f"✅ {v['name']}" for v in list(ts.values())])
            kb = []
            for k, v in list(ts.items()):
                kb.append([InlineKeyboardButton(f"🗑️ حذف {v['name']}", callback_data=f"del_template_{k}")])
            
            if len(ts) < max_templates:
                kb.append([InlineKeyboardButton("➕ إضافة كليشة إضافية", callback_data="add_template")])
            elif self.is_invite_mode_user(uid):
                admin_max = limits.get("invite", 1)
                extra_slots = u_data.get("extra_template_slots", 0)
                if (1 + extra_slots) < admin_max:
                    cost = self.data.get("invite_settings", {}).get("points_per_extra_template", 5)
                    pts_user = u_data.get("points", 0)
                    kb.append([InlineKeyboardButton(f"🔓 فتح خانة كليشة ({cost} نقطة)", callback_data="buy_extra_template_slot")])
        
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])
        await self.show(q, txt, InlineKeyboardMarkup(kb))

    async def view_groups(self, q, uid):
        gs = {k: v for k, v in self.data["groups"].items() if v["added_by"] == uid}
        
        if not gs:
            txt = ("👥 <b>المجموعات:</b>\n"
                   "❌ <b>لا توجد مجموعات!</b>\n\n"
                   "⚠️ <b>مطلوب إجباراً:</b> يجب إضافة مجموعة واحدة على الأقل.\n"
                   "💡 اضغط '➕ إضافة مجموعة' أدناه.")
            kb = [[InlineKeyboardButton("➕ إضافة مجموعة (مطلوب)", callback_data="add_group")]]
        else:
            txt = "👥 <b>المجموعات:</b>\n"
            kb = []
            
            for gid, g in list(gs.items())[-8:]:
                time_info = ""
                if g.get("custom_schedule"):
                    secs = g["custom_schedule"]["interval_seconds"]
                    time_info = f" (⏱ {secs}s)"
                
                txt += f"- {g['name']}{time_info}\n"
                
                row = []
                row.append(InlineKeyboardButton(f"🗑️ حذف {g['name']}", callback_data=f"del_group_{gid}"))
                
                if g.get("custom_schedule"):
                    row.append(InlineKeyboardButton("⏱ تعديل الوقت", callback_data=f"set_custom_time_{gid}"))
                    row.append(InlineKeyboardButton("❌ حذف الوقت", callback_data=f"remove_custom_time_{gid}"))
                else:
                    row.append(InlineKeyboardButton("⏱ وقت خاص", callback_data=f"set_custom_time_{gid}"))
                
                kb.append(row)
            
            kb.append([InlineKeyboardButton("➕ إضافة مجموعة", callback_data="add_group")])
        
        has_general = bool({k: v for k, v in self.data["schedules"].items() if v.get("created_by") == uid})
        groups_without_custom_sched = sum(1 for g in gs.values() if not g.get("custom_schedule"))
        if not has_general and gs and groups_without_custom_sched > 0:
            txt += "\n\n⚠️ <b>تنبيه:</b> لديك مجموعات بدون وقت خاص ولم تضف وقتاً عاماً!\nاضغط 'وقت الانتظار' أو حدد وقتاً خاصاً لكل مجموعة."
        
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])
        
        await self.show(q, txt.rstrip(), InlineKeyboardMarkup(kb))

    async def view_schedules(self, q, uid):
        ss = {k:v for k,v in self.data["schedules"].items() if v.get("created_by") == uid}
        kb = []
        
        if not ss:
            txt = ("⏰ <b>الوقت العام (الافتراضي):</b>\n"
                   "❌ <b>لا يوجد وقت عام!</b>\n\n"
                   "⚠️ هذا الوقت يُطبَّق على المجموعات التي لم يُحدَّد لها وقت خاص.\n"
                   "💡 المجموعات ذات الوقت الخاص تنشر بشكل مستقل دون الحاجة لوقت عام.\n\n"
                   "اضغط الزر أدناه لإضافة الوقت العام:")
            kb.append([InlineKeyboardButton("➕ إضافة وقت عام", callback_data="add_schedule")])
        else:
            val = list(ss.values())[0] 
            sid = list(ss.keys())[0]
            txt = (f"⏰ <b>الوقت العام (الافتراضي):</b>\n"
                   f"✅ الوقت الحالي: <b>{val['interval_seconds']} ثانية</b>\n\n"
                   f"✅ <b>الحالة:</b> الوقت العام مضاف ويعمل.\n"
                   f"👥 اذهب إلى المجموعات لتعيين أوقات خاصة (اختياري).")
            kb.append([InlineKeyboardButton("🗑️ حذف الوقت العام", callback_data=f"del_schedule_{sid}")])
        
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])
        await self.show(q, txt, InlineKeyboardMarkup(kb))

    async def view_autopost(self, q, uid):
        act = self.data["users"][uid].get("auto_post_active", False)
        
        user_templates = {k: v for k, v in self.data["templates"].items() if v["created_by"] == uid}
        user_groups = {k: v for k, v in self.data["groups"].items() if v["added_by"] == uid}
        has_general_schedule = bool({k: v for k, v in self.data["schedules"].items() if v.get("created_by") == uid})
        selected_groups = self.data["users"][uid].get("selected_groups", [])
        valid_selected = [s for s in selected_groups if s in user_groups]
        
        requirements = []
        can_activate = True
        
        if user_templates:
            requirements.append(f"✅ الكليشة ({len(user_templates)})")
        else:
            requirements.append("❌ الكليشة (مطلوبة)")
            can_activate = False
        
        if user_groups:
            requirements.append(f"✅ المجموعات ({len(user_groups)})")
        else:
            requirements.append("❌ المجموعات (مطلوبة)")
            can_activate = False
        
        groups_with_custom = sum(1 for gid in valid_selected if user_groups.get(gid, {}).get("custom_schedule"))
        groups_without_custom = len(valid_selected) - groups_with_custom
        
        if has_general_schedule:
            general_secs = list({k: v for k, v in self.data["schedules"].items() if v.get("created_by") == uid}.values())[0]['interval_seconds']
            requirements.append(f"✅ الوقت العام ({general_secs}s)")
        elif groups_without_custom > 0:
            requirements.append("❌ الوقت العام (مطلوب لمجموعات بدون وقت خاص)")
            can_activate = False
        else:
            requirements.append("⚡ الوقت العام (غير مطلوب — كل المجموعات لها وقت خاص)")
        
        if valid_selected:
            requirements.append(f"✅ المختارة للنشر ({len(valid_selected)})")
        else:
            requirements.append("❌ اختيار مجموعة (مطلوب)")
            can_activate = False
        
        if act:
            status = "🟢 <b>مفعل</b>"
            status_desc = "النشر التلقائي يعمل حالياً..."
        elif can_activate:
            status = "🟡 <b>جاهز للتفعيل</b>"
            status_desc = "✅ جميع المتطلبات متوفرة!\nاضغط 'تفعيل' للبدء."
        else:
            status = "🔴 <b>غير جاهز</b>"
            status_desc = "⚠️ يجب إكمال المتطلبات المفقودة أولاً:"
        
        txt = f"⚙️ <b>النشر التلقائي</b>: {status}\n\n"
        txt += f"{status_desc}\n\n"
        txt += "<b>📋 المتطلبات:</b>\n"
        txt += "\n".join(requirements)
        
        if user_groups and has_general_schedule:
            custom_count = sum(1 for g in user_groups.values() if g.get("custom_schedule"))
            if custom_count > 0:
                txt += f"\n\n⏱ <b>أوقات خاصة:</b> {custom_count} مجموعة"
            if len(user_groups) - custom_count > 0:
                txt += f"\n⏰ <b>تستخدم الوقت العام:</b> {len(user_groups) - custom_count} مجموعة"
        
        if act:
            btn_text = "⏹️ إيقاف النشر"
        else:
            if can_activate:
                btn_text = "🟢 تفعيل النشر"
            else:
                btn_text = "❌ لا يمكن التفعيل (ناقص)"
        
        kb = [
            [InlineKeyboardButton(btn_text, callback_data="toggle_post")],
            [InlineKeyboardButton("📍 تحديد المجموعات", callback_data="menu_select_groups")],
            [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
        ]
        await self.show(q, txt, InlineKeyboardMarkup(kb))

    async def view_select_groups(self, q, uid):
        user_data = self.data["users"].setdefault(uid, {})
        selected = user_data.get("selected_groups", [])
        gs = {k: v for k, v in self.data["groups"].items() if v.get("added_by") == uid}
        
        if not gs:
            txt = ("📍 <b>تحديد المجموعات:</b>\n"
                   "❌ لا توجد مجموعات مضافة!\n\n"
                   "💡 اذهب إلى 'المجموعات' وأضف مجموعات أولاً.")
            kb = [[InlineKeyboardButton("🔙 رجوع", callback_data="menu_autopost")]]
            await self.show(q, txt, InlineKeyboardMarkup(kb))
            return
        
        txt = "📍 <b>تحديد المجموعات للنشر:</b>\nاختر المجموعات التي تريد النشر فيها:\n\n"
        
        for gid, g in list(gs.items())[-8:]:
            checked = "✅" if gid in selected else "❌"
            time_type = "⏱" if g.get("custom_schedule") else "⏰"
            txt += f"{checked} <b>{g['name']}</b> {time_type}\n"
        
        kb = []
        for gid, g in list(gs.items())[-8:]:
            name = g.get("name", "غير معرف")
            prefix = "✅" if gid in selected else "❌"
            time_type = "⏱" if g.get("custom_schedule") else "⏰"
            kb.append([InlineKeyboardButton(f"{prefix} {time_type} {name}", callback_data=f"selgrp_{gid}")])
        
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="menu_autopost")])
        await self.show(q, txt.rstrip(), InlineKeyboardMarkup(kb))

    async def del_item(self, q, cat, d, ret):
        tid = d.split("_")[-1]
        if tid in self.data[cat]:
            if cat == "templates":
                media_field = self.data[cat][tid].get("media")
                if media_field:
                    try:
                        if isinstance(media_field, list):
                            for m in media_field:
                                if isinstance(m, str) and m.startswith("media:"):
                                    self.delete_media_blob(m[6:])
                        elif isinstance(media_field, str) and media_field.startswith("media:"):
                            self.delete_media_blob(media_field[6:])
                    except Exception:
                        pass
            elif cat == "groups":
                for u_id, u_info in self.data["users"].items():
                    sel = u_info.get("selected_groups", [])
                    if tid in sel:
                        sel.remove(tid)
                        u_info["selected_groups"] = sel
            del self.data[cat][tid]
            self.save_data()
        
        if cat == "templates": 
            await self.view_templates(q, str(q.from_user.id))
        elif cat == "groups": 
            await self.view_groups(q, str(q.from_user.id))
        else: 
            await self.view_schedules(q, str(q.from_user.id))

    async def on_document(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user or not update.message or context.user_data is None:
            return
        uid = str(update.effective_user.id)
        if not self.is_senior_admin(uid):
            return

        step = context.user_data.get("step")
        if step == "admin_upload_db":
            doc = update.message.document
            if not (doc.file_name or "").endswith(".db"):
                return await update.message.reply_text("❌ يرجى إرسال الملف بصيغة .db فقط.")

            m = await update.message.reply_text("⏳ جاري استعادة قاعدة البيانات...")

            try:
                file = await context.bot.get_file(doc.file_id)
                temp_db = "uploaded_bot_data_temp.db"
                await file.download_to_drive(temp_db)

                try:
                    test_conn = sqlite3.connect(temp_db)
                    test_conn.execute("SELECT count(*) FROM bot_data")
                    test_conn.close()
                except Exception:
                    if os.path.exists(temp_db):
                        os.remove(temp_db)
                    return await m.edit_text("❌ الملف غير صالح أو تالف. يرجى إرسال ملف .db صحيح.")

                for c_uid, client in list(self.clients.items()):
                    try:
                        await client.disconnect()
                    except Exception as e:
                        logger.debug(f"Error disconnecting: {e}")
                self.clients.clear()

                if os.path.exists(DB_FILE):
                    os.remove(DB_FILE)
                os.rename(temp_db, DB_FILE)

                self.data = self.load_data()
                self.data["maintenance_mode"] = False
                self.save_data()

                if context.user_data is not None: context.user_data.clear()
                await m.edit_text(
                    "✅ <b>تم استعادة قاعدة البيانات بنجاح!</b>\n"
                    "تم قطع جميع الجلسات القديمة للحماية.\n"
                    "سيعيد البوت الاتصال بالجلسات تلقائياً.",
                    parse_mode="HTML"
                )
                await self.show_admin_panel(update.message)

            except Exception as e:
                await m.edit_text(f"❌ حدث خطأ أثناء استعادة قاعدة البيانات: {e}")

    async def on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user or not update.message or context.user_data is None:
            return
        uid = str(update.effective_user.id)
        
        if uid in self.data.get("banned_users", []):
            return

        step = context.user_data.get("step")
        msg = update.message
        text = msg.text

        
        if step and self.can_manage(uid):
            if step == "admin_add_admin_id" and self.is_senior_admin(uid):
                if not text.isdigit():
                    return await msg.reply_text("❌ الآيدي يجب أن يكون أرقام فقط.")
                target_id = text.strip()
                if self.is_owner(target_id):
                    return await msg.reply_text("❌ لا يمكن إضافة المالك كأدمن.")
                admins = self.data.setdefault("admins", [])
                if str(target_id) in [str(a) for a in admins]:
                    if context.user_data is not None: context.user_data.clear()
                    return await msg.reply_text("⚠️ هذا المستخدم أدمن بالفعل.")
                admins.append(str(target_id))
                self.save_data()
                if context.user_data is not None: context.user_data.clear()
                fetched_name = target_id
                try:
                    chat_info = await context.bot.get_chat(int(target_id))
                    fetched_name = f"@{chat_info.username}" if chat_info.username else (chat_info.first_name or target_id)
                except: pass
                await msg.reply_text(
                    f"✅ <b>تم رفع المستخدم أدمن بنجاح!</b>\n"
                    f"👤 الآيدي: <code>{target_id}</code>\n"
                    f"🏷 الاسم: {fetched_name}",
                    parse_mode="HTML"
                )
                try:
                    await context.bot.send_message(
                        int(target_id),
                        "🎉 <b>تم منحك صلاحيات الأدمن في البوت!</b>\n\nيمكنك الآن الوصول إلى لوحة التحكم.",
                        parse_mode="HTML"
                    )
                except: pass
                return
            if step == "admin_add_owner2_id" and self.is_owner(uid):
                if not text.isdigit():
                    return await msg.reply_text("❌ الآيدي يجب أن يكون أرقام فقط.")
                target_id = text.strip()
                if self.is_owner(target_id):
                    return await msg.reply_text("❌ المالك الرئيسي هو مالك 2 بالفعل.")
                owner2_list = self.data.setdefault("owner2", [])
                if str(target_id) in [str(o) for o in owner2_list]:
                    if context.user_data is not None: context.user_data.clear()
                    return await msg.reply_text("⚠️ هذا المستخدم مالك 2 بالفعل.")
                owner2_list.append(str(target_id))
                self.save_data()
                if context.user_data is not None: context.user_data.clear()
                fetched_name = target_id
                try:
                    chat_info = await context.bot.get_chat(int(target_id))
                    fetched_name = f"@{chat_info.username}" if chat_info.username else (chat_info.first_name or target_id)
                except: pass
                await msg.reply_text(
                    f"✅ <b>تم رفع المستخدم مالك 2 بنجاح!</b>\n"
                    f"👤 الآيدي: <code>{target_id}</code>\n"
                    f"🏷 الاسم: {fetched_name}",
                    parse_mode="HTML"
                )
                try:
                    await context.bot.send_message(
                        int(target_id),
                        "👑 <b>تم منحك صلاحيات المالك 2 في البوت!</b>\n\nلديك الآن صلاحيات واسعة للتحكم في البوت.",
                        parse_mode="HTML"
                    )
                except: pass
                return
            _senior_admin_only_steps = {
                "admin_min_time_input", "admin_tutorial_link",
                "admin_transfer_chat_input", "admin_transfer_2fa_input",
                "admin_promote_chat_input", "admin_demote_user_id", "admin_demote_chat_input",
                "admin_upload_db", "admin_inspect_user_id",
            }
            if step in _senior_admin_only_steps and not self.is_senior_admin(uid):
                return
            if step == "admin_min_time_input":
                if not text.isdigit():
                    return await msg.reply_text("❌ يرجى إرسال أرقام فقط.")
                
                new_min = int(text)
                if new_min < 5:
                    return await msg.reply_text("❌ الحد الأدنى لا يمكن أن يكون أقل من 5 ثوانٍ، لتجنب حظر الحسابات بسرعة كبيرة. أرسل رقماً أكبر:")
                    
                self.data["min_schedule_time"] = new_min
                
                times_updated = False
                for sid, sched in self.data.get("schedules", {}).items():
                    if sched.get("interval_seconds", 0) < new_min:
                        sched["interval_seconds"] = new_min
                        times_updated = True
                        
                for gid, grp in self.data.get("groups", {}).items():
                    if "custom_schedule" in grp and grp["custom_schedule"].get("interval_seconds", 0) < new_min:
                        grp["custom_schedule"]["interval_seconds"] = new_min
                        times_updated = True
                        
                self.save_data()
                if context.user_data is not None: context.user_data.clear()
                
                upd_msg = ""
                if times_updated:
                    upd_msg = "\nتم تعديل أوقات المستخدمين التي كانت أقل من هذا الحد تلقائياً."
                
                await msg.reply_text(f"✅ تم تحديث الحد الأدنى للوقت إلى {new_min} ثانية بنجاح.{upd_msg}")
                return

            elif step == "admin_tutorial_link":
                link = text.strip()
                if not ("t.me/" in link):
                    return await msg.reply_text("❌ رابط غير صالح. يرجى إرسال رابط رسالة تليجرام صحيحة.")
                
                try:
                    parts = link.split("t.me/")[1].split("/")
                    if parts[0] == 'c':
                        chat_id = int("-100" + parts[1])
                    else:
                        chat_id = "@" + parts[0]
                    msg_id = int(parts[-1])
                except Exception:
                    return await msg.reply_text("❌ حدث خطأ في تحليل الرابط. تأكد أنه رابط رسالة صحيح.")

                m = await msg.reply_text("⏳ جاري التحقق من الرابط والصلاحيات...")
                
                try:
                    fwd_msg = await context.bot.forward_message(
                        chat_id=int(uid),
                        from_chat_id=chat_id,
                        message_id=msg_id
                    )
                    
                    is_video = False
                    if fwd_msg.video or fwd_msg.document or fwd_msg.animation:
                        is_video = True
                        
                    await fwd_msg.delete()
                    
                    if not is_video:
                        await m.edit_text("❌ الرسالة التي أرسلتها لا تحتوي على فيديو! يرجى إرسال رابط لرسالة تحتوي على فيديو.")
                        return
                    
                    self.data["tutorial_video"] = {"chat_id": chat_id, "message_id": msg_id}
                    self.save_data()
                    
                    if context.user_data is not None: context.user_data.clear()
                    await m.edit_text("✅ <b>تم التحقق بنجاح!</b>\n\nالبوت مشرف والرسالة تحتوي على فيديو.\nتمت إضافة زر 'شرح استخدام البوت' للمستخدمين بنجاح.", parse_mode="HTML")
                    
                except Exception as e:
                    await m.edit_text("❌ تعذر الوصول للرسالة.\n\nتأكد من:\n1- البوت مرفوع مشرف (Admin) في القناة/الجروب.\n2- الرابط صحيح.\n3- القناة تسمح بإعادة التوجيه (Forward).")
                return

            elif step == "admin_broadcast_msg":
                count = 0
                report_kb = InlineKeyboardMarkup([[InlineKeyboardButton("إبلاغ عن مشكلة", url=DEV_URL)]])
                
                for user_id in self.data["users"].keys():
                    if str(user_id) != str(OWNER_ID):
                        try:
                            await context.bot.send_message(
                                chat_id=int(user_id), 
                                text=f"📢 <b>رسالة إدارية:</b>\n\n{text}", 
                                parse_mode="HTML",
                                reply_markup=report_kb
                            )
                            count += 1
                        except:
                            pass
                if context.user_data is not None: context.user_data.clear()
                await msg.reply_text(f"✅ تم إرسال الإذاعة بنجاح إلى {count} مشترك مع زر الإبلاغ.")
                return

            elif step == "admin_ban_user_id":
                if not text.isdigit():
                    return await msg.reply_text("❌ الآيدي يجب أن يكون أرقام فقط.")
                target_id = text
                if self.is_owner(target_id):
                    if context.user_data is not None: context.user_data.clear()
                    return await msg.reply_text("❌ لا يمكن حظر المالك.")
                if self.is_admin(uid) and self.is_admin(target_id):
                    if context.user_data is not None: context.user_data.clear()
                    return await msg.reply_text("❌ لا يمكن للأدمن حظر أدمن آخر.")
                
                if target_id not in self.data.setdefault("banned_users", []):
                    self.data["banned_users"].append(target_id)
                
                if target_id in self.data["users"]:
                    self.data["users"][target_id]["telethon_connected"] = False
                    self.data["users"][target_id]["auto_post_active"] = False
                    
                if target_id in self.clients:
                    try: await self.clients[target_id].disconnect()
                    except: pass
                    del self.clients[target_id]
                    
                self.save_data()
                await msg.reply_text(f"✅ تم حظر المستخدم <code>{target_id}</code> بنجاح ومنعه من البوت نهائياً.", parse_mode="HTML")
                if context.user_data is not None: context.user_data.clear()
                return

            elif step == "admin_unban_user_id":
                if not text.isdigit():
                    return await msg.reply_text("❌ الآيدي يجب أن يكون أرقام فقط.")
                target_id = text
                if target_id in self.data.setdefault("banned_users", []):
                    self.data["banned_users"].remove(target_id)
                    self.save_data()
                    await msg.reply_text(f"✅ تم إلغاء حظر المستخدم <code>{target_id}</code> بنجاح.", parse_mode="HTML")
                else:
                    await msg.reply_text("❌ هذا المستخدم ليس محظوراً.")
                if context.user_data is not None: context.user_data.clear()
                return

            elif step == "admin_inspect_user_id":
                if not text.isdigit():
                    return await msg.reply_text("❌ الآيدي يجب أن يكون أرقام فقط.")
                target_id = text
                if not self.is_owner(uid) and self.is_owner(target_id):
                    if context.user_data is not None: context.user_data.clear()
                    return await msg.reply_text("❌ لا يمكنك كشف حساب المالك الرئيسي.")
                if target_id not in self.data["users"]:
                    return await msg.reply_text("❌ هذا المستخدم غير مسجل في البوت.")
                
                u_info = self.data["users"][target_id]
                status = "✅ متصل" if u_info.get("telethon_connected") else "🔴 غير متصل"
                username_disp = u_info.get("username", "غير معروف")
                phone_disp = u_info.get("phone", None)
                two_step = u_info.get("two_step_password", None)
                api_id = u_info.get("api_id", None)
                api_hash = u_info.get("api_hash", None)
                txt = (
                    f"👤 <b>معلومات المستخدم:</b>\n"
                    f"🆔 الآيدي: <code>{target_id}</code>\n"
                    f"👤 الاسم: <b>{username_disp}</b>\n"
                    + (f"📱 الهاتف: <code>{phone_disp}</code>\n" if phone_disp else "")
                    + (f"🔑 API ID: <code>{api_id}</code>\n" if api_id else "")
                    + (f"🗝 API Hash: <code>{api_hash}</code>\n" if api_hash else "")
                    + (f"🔐 كود التحقق بخطوتين: <code>{two_step}</code>\n" if two_step else "🔐 التحقق بخطوتين: غير محفوظ\n")
                    + f"📡 الحالة: <b>{status}</b>\n\n"
                    f"اختر الإجراء المطلوب:"
                )
                if self.is_owner(uid):
                    kb = [
                        [InlineKeyboardButton("📁 كشف المجموعات", callback_data=f"inspect_groups_{target_id}")],
                        [InlineKeyboardButton("⬆️ رفع أدمن", callback_data=f"inspect_promote_{target_id}"), InlineKeyboardButton("📉 تنزيل أدمن", callback_data=f"inspect_demote_{target_id}")],
                        [InlineKeyboardButton("🔄 تحويل ملكية", callback_data=f"inspect_transfer_{target_id}")],
                        [InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]
                    ]
                else:
                    kb = [
                        [InlineKeyboardButton("📁 كشف المجموعات", callback_data=f"inspect_groups_{target_id}")],
                        [InlineKeyboardButton("🔙 رجوع", callback_data="admin_panel")]
                    ]
                if context.user_data is not None: context.user_data.clear()
                await msg.reply_text(txt, reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")
                return

            elif step == "admin_transfer_chat_input":
                target_id = context.user_data.get("inspect_target")
                chat_input = text.strip()
                if not target_id:
                    return await msg.reply_text("❌ حدث خطأ، أعد المحاولة من البداية.")

                m = await msg.reply_text("⏳ جاري البحث عن القناة / المجموعة...")

                if not await self.start_telethon_client(target_id):
                    return await m.edit_text("❌ حساب المستخدم غير متصل.")

                try:
                    from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
                    client = self.clients[target_id]
                    entity = None

                    if "t.me/+" in chat_input or "t.me/joinchat/" in chat_input:
                        hash_val = chat_input.split('/')[-1].replace('+', '')
                        try: await client(ImportChatInviteRequest(hash_val))
                        except: pass
                        invite = await client(CheckChatInviteRequest(hash_val))
                        if hasattr(invite, 'chat'): entity = invite.chat
                    else:
                        try:
                            entity = await client.get_entity(chat_input)
                        except:
                            dialogs = await client.get_dialogs()
                            for dlg in dialogs:
                                if dlg.name == chat_input or str(getattr(dlg.entity, 'id', '')) == chat_input.lstrip('-'):
                                    entity = dlg.entity
                                    break

                    if not entity:
                        return await m.edit_text("❌ لم يتم العثور على القناة / المجموعة.\nتأكد أن المستخدم عضو فيها أو أرسل رابطاً صحيحاً.")

                    is_creator = getattr(entity, 'creator', False)
                    if not is_creator:
                        return await m.edit_text("❌ هذا المستخدم <b>ليس مالك</b> هذه القناة / المجموعة.\nلا يمكن تحويل الملكية.", parse_mode="HTML")

                    entity_name = getattr(entity, 'title', str(entity.id))
                    context.user_data["transfer_entity_id"] = entity.id
                    context.user_data["transfer_entity_input"] = chat_input
                    context.user_data["transfer_entity_name"] = entity_name
                    context.user_data["step"] = "admin_transfer_2fa_input"

                    u_info = self.data["users"].get(target_id, {})
                    stored_pass = u_info.get("two_step_password")
                    hint = f"\n\n💡 كلمة المرور المحفوظة: <code>{stored_pass}</code>" if stored_pass else ""

                    await m.edit_text(
                        f"✅ تم العثور على: <b>{entity_name}</b>\n\n"
                        f"🔐 أرسل كلمة مرور التحقق بخطوتين لحساب المستخدم لإتمام التحويل:{hint}",
                        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_panel")]]),
                        parse_mode="HTML"
                    )
                except Exception as e:
                    await m.edit_text(f"❌ خطأ: {str(e)}")
                return

            elif step == "admin_transfer_2fa_input":
                target_id = context.user_data.get("inspect_target")
                entity_id = context.user_data.get("transfer_entity_id")
                entity_name = context.user_data.get("transfer_entity_name", "القناة")
                two_fa_pass = text.strip()

                if not target_id or not entity_id:
                    return await msg.reply_text("❌ حدث خطأ، أعد المحاولة من البداية.")

                m = await msg.reply_text("⏳ جاري تحويل الملكية...")
                entity_input = context.user_data.pop("transfer_entity_input", None)
                if context.user_data is not None: context.user_data.clear()

                if not await self.start_telethon_client(target_id):
                    return await m.edit_text("❌ حساب المستخدم غير متصل.")

                try:
                    client = self.clients[target_id]
                    try:
                        entity = await client.get_entity(entity_input or entity_id)
                    except:
                        entity = await client.get_entity(entity_id)
                    owner_entity = await client.get_entity(int(OWNER_ID))

                    if EditCreatorRequest is None:
                        raise Exception("تحويل الملكية غير مدعوم في هذا الإصدار من المكتبة. يرجى التواصل مع المطور.")

                    pwd_info = await client(GetPasswordRequest())
                    password_check = tg_compute_check(pwd_info, two_fa_pass)

                    await client(EditCreatorRequest(
                        channel=entity,
                        user_id=owner_entity,
                        password=password_check
                    ))

                    await m.edit_text(
                        f"✅ <b>تم تحويل ملكية {entity_name} بنجاح!</b>\n\n"
                        f"الملكية الآن تحت حسابك.",
                        parse_mode="HTML"
                    )
                except Exception as e:
                    err = str(e)
                    if "PASSWORD_HASH_INVALID" in err or "PASSWORD_INVALID" in err:
                        hint = "❌ كلمة مرور التحقق بخطوتين غير صحيحة."
                    elif "CHANNELS_ADMIN_PUBLIC_TOO_MUCH" in err:
                        hint = "❌ لديك عدد كبير جداً من القنوات العامة."
                    elif "USER_NOT_PARTICIPANT" in err:
                        hint = "❌ المستلم ليس عضواً في القناة."
                    else:
                        hint = f"❌ فشل التحويل: {err}"
                    await m.edit_text(hint)

            elif step == "admin_promote_chat_input":
                target_id = context.user_data.get("inspect_target")
                chat_input = text.strip()
                if not target_id:
                    return await msg.reply_text("❌ حدث خطأ، أعد المحاولة من البداية.")
                
                m = await msg.reply_text("⏳ جاري محاولة رفعك أدمن...")
                
                if not await self.start_telethon_client(target_id):
                    return await m.edit_text("❌ حساب المستخدم غير متصل.")
                
                try:
                    from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
                    client = self.clients[target_id]
                    entity = None
                    
                    if "t.me/+" in chat_input or "t.me/joinchat/" in chat_input:
                        hash_val = chat_input.split('/')[-1].replace('+', '')
                        try: await client(ImportChatInviteRequest(hash_val))
                        except: pass
                        invite = await client(CheckChatInviteRequest(hash_val))
                        if hasattr(invite, 'chat'): entity = invite.chat
                    else:
                        try: entity = await client.get_entity(chat_input)
                        except:
                            dialogs = await client.get_dialogs()
                            for d in dialogs:
                                if str(d.id) == chat_input or getattr(d.entity, 'username', None) == chat_input.replace('@', ''):
                                    entity = d.entity
                                    break
                    
                    if not entity: return await m.edit_text("❌ لم يتم العثور على القناة أو المجموعة.")

                    admin_rights = ChatAdminRights(post_messages=True, add_admins=True, invite_users=True, change_info=True, ban_users=True, delete_messages=True, pin_messages=True, manage_call=True)
                    
                    if isinstance(entity, (Channel, Chat)):
                        if isinstance(entity, Channel): await client(EditAdminRequest(entity, OWNER_ID, admin_rights, "Admin via Bot"))
                        else: await client(EditChatAdminRequest(entity.id, OWNER_ID, is_admin=True))
                        
                        try:
                            msg1 = await client.send_message(entity, f"رفع مدير {OWNER_ID}")
                            msg2 = await client.send_message(entity, f"رفع ادمن {OWNER_ID}")
                            await asyncio.sleep(1.5)
                            await client.delete_messages(entity, [msg1.id, msg2.id])
                            extra_msg = "\n\n✅ تم إرسال أوامر الرفع وحذفها فوراً."
                        except: extra_msg = "\n\n⚠️ تم الرفع رسمياً ولكن فشل إرسال أوامر البوت."
                        await m.edit_text(f"✅ تم رفعك أدمن بنجاح في: <b>{getattr(entity, 'title', 'المجموعة')}</b>{extra_msg}", parse_mode="HTML")
                    else: await m.edit_text("❌ الكيان ليس قناة أو مجموعة.")
                except Exception as e: await m.edit_text(f"❌ فشل الرفع: {str(e)}")
                if context.user_data is not None: context.user_data.clear()
                return

            elif step == "admin_demote_user_id":
                if not text.isdigit(): return await msg.reply_text("❌ الآيدي يجب أن يكون أرقام فقط.")
                context.user_data["demote_target_id"] = text
                context.user_data["step"] = "admin_demote_chat_input"
                await msg.reply_text("📉 <b>أرسل يوزر أو رابط الكروب أو القناة لتنزيل هذا الشخص منها:</b>")
                return

            elif step == "admin_demote_chat_input":
                target_id = context.user_data.get("inspect_target")
                demote_uid = context.user_data.get("demote_target_id")
                chat_input = text.strip()
                if not target_id or not demote_uid: return await msg.reply_text("❌ حدث خطأ، أعد المحاولة.")
                
                m = await msg.reply_text("⏳ جاري محاولة التنزيل...")
                if not await self.start_telethon_client(target_id): return await m.edit_text("❌ حساب المستخدم غير متصل.")
                
                try:
                    from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
                    client = self.clients[target_id]
                    entity = None
                    
                    if "t.me/+" in chat_input or "t.me/joinchat/" in chat_input:
                        hash_val = chat_input.split('/')[-1].replace('+', '')
                        try: await client(ImportChatInviteRequest(hash_val))
                        except: pass
                        invite = await client(CheckChatInviteRequest(hash_val))
                        if hasattr(invite, 'chat'): entity = invite.chat
                    else:
                        try: entity = await client.get_entity(chat_input)
                        except:
                            dialogs = await client.get_dialogs()
                            for d in dialogs:
                                if str(d.id) == chat_input or getattr(d.entity, 'username', None) == chat_input.replace('@', ''):
                                    entity = d.entity
                                    break
                    
                    if not entity: return await m.edit_text("❌ لم يتم العثور على القناة أو المجموعة.")

                    no_rights = ChatAdminRights(
                        post_messages=False, add_admins=False, invite_users=False, 
                        change_info=False, ban_users=False, delete_messages=False, 
                        pin_messages=False, manage_call=False, anonymous=False,
                        manage_topics=False, manage_video_chats=False
                    )
                    
                    if isinstance(entity, (Channel, Chat)):
                        try:
                            target_user = await client.get_input_entity(int(demote_uid))
                        except:
                            try: target_user = await client.get_entity(int(demote_uid))
                            except: target_user = int(demote_uid)

                        if isinstance(entity, Channel): 
                            await client(EditAdminRequest(entity, target_user, no_rights, rank=""))
                        else: 
                            await client(EditChatAdminRequest(entity.id, target_user, is_admin=False))
                        
                        try:
                            msg1 = await client.send_message(entity, f"تنزيل مدير {demote_uid}")
                            msg2 = await client.send_message(entity, f"تنزيل ادمن {demote_uid}")
                            await asyncio.sleep(1.5)
                            await client.delete_messages(entity, [msg1.id, msg2.id])
                            extra_msg = "\n\n✅ تم إرسال أوامر التنزيل وحذفها فوراً."
                        except: extra_msg = "\n\n⚠️ تم التنزيل رسمياً ولكن فشل إرسال أو أوامر البوت."
                        await m.edit_text(f"✅ تم تنزيل المستخدم <code>{demote_uid}</code> بنجاح من: <b>{getattr(entity, 'title', 'المجموعة')}</b>{extra_msg}", parse_mode="HTML")
                    else: await m.edit_text("❌ الكيان ليس قناة أو مجموعة.")
                except Exception as e: await m.edit_text(f"❌ فشل التنزيل: {str(e)}")
                if context.user_data is not None: context.user_data.clear()
                return

            elif step == "admin_add_fsub_input":
                channel_id = text.strip()
                if channel_id.startswith("https://t.me/"):
                    channel_id = "@" + channel_id.split("/")[-1]
                try:
                    chat = await context.bot.get_chat(channel_id)
                    bot_member = await context.bot.get_chat_member(chat.id, context.bot.id)
                    if bot_member.status in ['administrator', 'creator']:
                        invite_link = chat.invite_link
                        if not invite_link:
                            try:
                                invite_link = await context.bot.export_chat_invite_link(chat.id)
                            except:
                                pass
                        
                        url = invite_link or (f"https://t.me/{chat.username}" if chat.username else "")
                        if not url:
                            await msg.reply_text("❌ لم أتمكن من الحصول على رابط القناة. تأكد من أن القناة عامة أو البوت لديه صلاحية دعوة المستخدمين.")
                            if context.user_data is not None: context.user_data.clear()
                            return

                        self.data.setdefault("force_subs", {})[str(chat.id)] = {
                            "name": chat.title,
                            "url": url
                        }
                        self.save_data()
                        await msg.reply_text(f"✅ تم إضافة القناة <b>{chat.title}</b> إلى الاشتراك الإجباري بنجاح.", parse_mode="HTML")
                    else:
                        await msg.reply_text("❌ البوت ليس مشرفاً في هذه القناة. ارفعه مشرفاً ثم أعد المحاولة.")
                except Exception as e:
                    await msg.reply_text("❌ حدث خطأ: تأكد من المعرف أو الرابط وأن البوت موجود ومرفوع مشرف في القناة.")
                if context.user_data is not None: context.user_data.clear()
                return

            elif step == "admin_add_sub_id":
                if not text.isdigit():
                    return await msg.reply_text("❌ الآيدي يجب أن يكون أرقام فقط.")
                context.user_data["target_sub_id"] = text
                
                kb = [
                    [InlineKeyboardButton("أيام", callback_data="sub_unit_days"),
                     InlineKeyboardButton("ساعات", callback_data="sub_unit_hours"),
                     InlineKeyboardButton("دقائق", callback_data="sub_unit_minutes")],
                    [InlineKeyboardButton("إلغاء", callback_data="admin_panel")]
                ]
                await msg.reply_text("⏳ <b>اختر نوع المدة للاشتراك:</b>", reply_markup=InlineKeyboardMarkup(kb), parse_mode="HTML")
                context.user_data["step"] = None
                return

            elif step == "admin_add_sub_duration":
                if not text.isdigit():
                    return await msg.reply_text("❌ يرجى إرسال رقم صحيح.")
                val = int(text)
                unit = context.user_data.get("sub_unit", "days")
                target_id = context.user_data.get("target_sub_id")
                
                if unit == "days":
                    td = timedelta(days=val)
                    unit_ar = "يوم/أيام"
                elif unit == "hours":
                    td = timedelta(hours=val)
                    unit_ar = "ساعة/ساعات"
                else:
                    td = timedelta(minutes=val)
                    unit_ar = "دقيقة/دقائق"
                    
                start_date = datetime.now()
                bot_mode = self.data.get("bot_mode", "paid")
                
                fetched_name = ""
                try:
                    chat_info = await context.bot.get_chat(target_id)
                    if chat_info.username:
                        fetched_name = f"@{chat_info.username}"
                    else:
                        fetched_name = chat_info.first_name
                except:
                    fetched_name = "لم يضغط ستارت للبوت"

                if target_id not in self.data["users"]:
                    self.data["users"][target_id] = {
                        "username": fetched_name.replace('@', ''),
                        "telethon_session": None,
                        "telethon_connected": False,
                        "auto_post_active": False,
                        "selected_groups": [],
                        "device_model": random.choice(DEVICE_MODELS),
                        "paused_remaining_seconds": None,
                        "general_reply": {"message": "", "active": False, "reply_mode": "all"},
                        "replied_users": []
                    }
                else:
                    if fetched_name != "لم يضغط ستارت للبوت":
                        self.data["users"][target_id]["username"] = fetched_name.replace('@', '')

                if bot_mode == "free":
                    self.data["users"][target_id]["subscription_end"] = None
                    self.data["users"][target_id]["paused_remaining_seconds"] = td.total_seconds()
                    end_date_str = "الاشتراك متوقف مؤقتاً (الوضع المجاني للجميع)"
                else:
                    end_date = start_date + td
                    self.data["users"][target_id]["subscription_end"] = end_date.isoformat()
                    self.data["users"][target_id]["paused_remaining_seconds"] = None
                    end_date_str = end_date.strftime('%Y-%m-%d %H:%M')

                self.data["users"][target_id]["expired_notified"] = False
                self.data["users"][target_id]["grace_period_started"] = None
                self.data["users"][target_id]["grace_cleanup_done"] = False
                self.save_data()
                if context.user_data is not None: context.user_data.clear()
                
                success_msg = (
                    f"✅ <b>تم إضافة الاشتراك بنجاح</b>\n"
                    f"━━━━━━━━━━━━━━━\n"
                    f"👤 <b>الآيدي:</b> <code>{target_id}</code>\n"
                    f"🏷 <b>اليوزر:</b> {fetched_name}\n"
                    f"⏱ <b>المدة المضافة:</b> {val} {unit_ar}\n"
                    f"📅 <b>ينتهي في:</b> <code>{end_date_str}</code>\n"
                    f"━━━━━━━━━━━━━━━"
                )
                await msg.reply_text(success_msg, parse_mode="HTML")
                
                try:
                    if bot_mode == "free":
                        time_info = "⏳ <b>وقت الانتهاء:</b> الوقت مجمد ولن ينقص لأن البوت حالياً في (الوضع المجاني)."
                    else:
                        time_info = f"⏰ <b>وقت الانتهاء:</b> <code>{end_date_str}</code>"
                        
                    user_msg = (
                        "🎉 <b>تم تفعيل اشتراكك بنجاح!</b>\n\n"
                        f"⏳ <b>المدة المضافة:</b> {val} {unit_ar}\n"
                        f"📅 <b>وقت الاشتراك:</b> <code>{start_date.strftime('%Y-%m-%d %H:%M')}</code>\n"
                        f"{time_info}\n"
                        "⚙️ <b>نوع الاشتراك:</b> نشر تلقائي"
                    )
                    dev_btn = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 المطور", url=DEV_URL)]])
                    await context.bot.send_message(chat_id=int(target_id), text=user_msg, parse_mode="HTML", reply_markup=dev_btn)
                except Exception as e:
                    pass
                
                return

            elif step == "admin_renew_duration":
                if not text.isdigit():
                    return await msg.reply_text("❌ يرجى إرسال رقم صحيح.")
                val = int(text)
                unit = context.user_data.get("sub_unit", "days")
                target_id = context.user_data.get("target_sub_id")
                
                if unit == "days":
                    td = timedelta(days=val)
                    unit_ar = "يوم/أيام"
                elif unit == "hours":
                    td = timedelta(hours=val)
                    unit_ar = "ساعة/ساعات"
                else:
                    td = timedelta(minutes=val)
                    unit_ar = "دقيقة/دقائق"
                    
                start_date = datetime.now()
                bot_mode = self.data.get("bot_mode", "paid")
                
                if target_id in self.data["users"]:
                    if bot_mode == "free":
                        curr_paused = self.data["users"][target_id].get("paused_remaining_seconds", 0) or 0
                        self.data["users"][target_id]["paused_remaining_seconds"] = curr_paused + td.total_seconds()
                        self.data["users"][target_id]["subscription_end"] = None
                        end_date_str = "الاشتراك متوقف مؤقتاً (الوضع المجاني للجميع)"
                    else:
                        curr_end_str = self.data["users"][target_id].get("subscription_end")
                        if curr_end_str:
                            try:
                                curr_end = datetime.fromisoformat(curr_end_str)
                                if curr_end > start_date:
                                    start_date = curr_end
                            except:
                                pass
                        end_date = start_date + td
                        self.data["users"][target_id]["subscription_end"] = end_date.isoformat()
                        end_date_str = end_date.strftime('%Y-%m-%d %H:%M')

                    self.data["users"][target_id]["expired_notified"] = False
                    self.data["users"][target_id]["grace_period_started"] = None
                    self.data["users"][target_id]["grace_cleanup_done"] = False
                    self.save_data()
                    
                    success_msg = (
                        f"🔄 <b>تم تجديد الاشتراك بنجاح</b>\n"
                        f"━━━━━━━━━━━━━━━\n"
                        f"👤 <b>الآيدي:</b> <code>{target_id}</code>\n"
                        f"⏱ <b>المدة المضافة:</b> {val} {unit_ar}\n"
                        f"📅 <b>ينتهي في:</b> <code>{end_date_str}</code>\n"
                        f"━━━━━━━━━━━━━━━"
                    )
                    await msg.reply_text(success_msg, parse_mode="HTML")
                    
                    try:
                        if bot_mode == "free":
                            time_info = "⏳ <b>وقت الانتهاء:</b> الوقت مجمد ولن ينقص لأن البوت حالياً في (الوضع المجاني)."
                        else:
                            time_info = f"⏰ <b>وقت الانتهاء:</b> <code>{end_date_str}</code>"
                            
                        user_msg = (
                            "🔄 <b>تم تجديد اشتراكك بنجاح!</b>\n\n"
                            f"⏳ <b>المدة المضافة:</b> {val} {unit_ar}\n"
                            f"📅 <b>وقت التجديد:</b> <code>{datetime.now().strftime('%Y-%m-%d %H:%M')}</code>\n"
                            f"{time_info}\n"
                            "⚙️ <b>نوع الاشتراك:</b> نشر تلقائي"
                        )
                        dev_btn = InlineKeyboardMarkup([[InlineKeyboardButton("👨‍💻 المطور", url=DEV_URL)]])
                        await context.bot.send_message(chat_id=int(target_id), text=user_msg, parse_mode="HTML", reply_markup=dev_btn)
                    except Exception as e:
                        pass
                        
                else:
                    await msg.reply_text("❌ المشترك غير موجود.")
                if context.user_data is not None: context.user_data.clear()
                return
        

        if not self.is_subscribed(uid):
            auth_steps = {"extract_phone", "extract_code", "ask_api_id", "ask_api_hash", "auth_phone", "auth_code", "auth_pass"}
            if self.is_invite_mode_user(uid) and step in auth_steps:
                pass
            elif not (self.is_owner(uid) and step):
                return

        if step and step.startswith("custom_time_"):
            gid = step.split("_")[-1]
            if gid not in self.data["groups"]:
                await msg.reply_text("❌ المجموعة غير موجودة.")
                if context.user_data is not None: context.user_data.clear()
                return
            
            has_general = bool({k: v for k, v in self.data["schedules"].items() if v.get("created_by") == uid})
            
            try:
                t = text.lower().strip()
                seconds = 0
                if t.endswith('s'): 
                    seconds = int(t[:-1])
                elif t.endswith('m'): 
                    seconds = int(t[:-1]) * 60
                elif t.endswith('h'): 
                    seconds = int(t[:-1]) * 3600
                elif t.endswith('d'): 
                    seconds = int(t[:-1]) * 86400
                elif t.isdigit(): 
                    seconds = int(t) 
                else: 
                    raise ValueError("Format")
                
                min_time = self.data.get("min_schedule_time", 80)
                if seconds < min_time:
                    return await msg.reply_text(f"⚠️ <b>خطأ:</b> أقل وقت مسموح به هو <b>{min_time} ثانية</b> لتجنب الحظر.", parse_mode="HTML")

                self.data["groups"][gid]["custom_schedule"] = {
                    "interval_seconds": seconds,
                    "last_run": "2000-01-01T00:00:00"
                }
                self.save_data()
                if context.user_data is not None: context.user_data.clear()
                
                gname = self.data["groups"][gid].get("name", "المجموعة")
                
                warning = ""
                if not has_general:
                    groups_without_custom = sum(
                        1 for g in self.data["groups"].values()
                        if g.get("added_by") == uid and not g.get("custom_schedule")
                    )
                    if groups_without_custom > 0:
                        warning = f"\n\n⚠️ <b>تنبيه:</b> لديك {groups_without_custom} مجموعة بدون وقت خاص ولم تضف وقتاً عاماً!\nاذهب إلى 'وقت الانتظار' أو حدد وقتاً خاصاً لكل مجموعة."
                
                await msg.reply_text(
                    f"✅ تم تعيين وقت خاص لـ <b>{gname}</b>: {seconds} ثانية{warning}",
                    parse_mode="HTML"
                )
                await self.view_groups(msg, uid)
                
            except ValueError: 
                await msg.reply_text("❌ صيغة خاطئة. استخدم مثل: 5m أو 300s", parse_mode="HTML")
            return

        if step == "admin_invite_pts_ref" and self.can_manage(uid):
            if not text.isdigit():
                return await msg.reply_text("❌ يجب إدخال أرقام فقط.")
            self.data.setdefault("invite_settings", {})["points_per_referral"] = int(text)
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(f"✅ تم تحديث نقاط الدعوة إلى <b>{text}</b> نقطة لكل دعوة.", parse_mode="HTML")
            await self.show_admin_invite_settings(msg)
            return

        if step == "admin_invite_pts_main" and self.can_manage(uid):
            if not text.isdigit():
                return await msg.reply_text("❌ يجب إدخال أرقام فقط.")
            self.data.setdefault("invite_settings", {})["points_to_unlock_main"] = int(text)
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(f"✅ تم تحديث نقاط فتح الميزة الرئيسية إلى <b>{text}</b> نقطة.", parse_mode="HTML")
            await self.show_admin_invite_settings(msg)
            return

        if step == "admin_invite_pts_group" and self.can_manage(uid):
            if not text.isdigit():
                return await msg.reply_text("❌ يجب إدخال أرقام فقط.")
            self.data.setdefault("invite_settings", {})["points_to_unlock_group_replies"] = int(text)
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(f"✅ تم تحديث نقاط فتح ردود المجموعات إلى <b>{text}</b> نقطة.", parse_mode="HTML")
            await self.show_admin_invite_settings(msg)
            return

        if step == "admin_invite_pts_private" and self.can_manage(uid):
            if not text.isdigit():
                return await msg.reply_text("❌ يجب إدخال أرقام فقط.")
            self.data.setdefault("invite_settings", {})["points_to_unlock_private_reply"] = int(text)
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(f"✅ تم تحديث نقاط فتح الرد الخاص إلى <b>{text}</b> نقطة.", parse_mode="HTML")
            await self.show_admin_invite_settings(msg)
            return

        if step == "admin_invite_pts_extra_tmpl" and self.can_manage(uid):
            if not text.isdigit():
                return await msg.reply_text("❌ يجب إدخال أرقام فقط.")
            self.data.setdefault("invite_settings", {})["points_per_extra_template"] = int(text)
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(f"✅ تم تحديث نقاط خانة الكليشة الإضافية إلى <b>{text}</b> نقطة.", parse_mode="HTML")
            await self.show_admin_invite_settings(msg)
            return

        if step in ("admin_invite_dur_main", "admin_invite_dur_group", "admin_invite_dur_private") and self.can_manage(uid):
            if not text.isdigit() or int(text) <= 0:
                return await msg.reply_text("❌ يجب إدخال رقم صحيح أكبر من صفر.")
            raw = int(text)
            unit = context.user_data.get("dur_unit", "days")
            if unit == "hours":
                val = raw / 24
            elif unit == "minutes":
                val = raw / 1440
            else:
                val = float(raw)
            field_map = {
                "admin_invite_dur_main": ("main_feature_duration_days", "الميزة الرئيسية"),
                "admin_invite_dur_group": ("group_replies_duration_days", "ردود المجموعات"),
                "admin_invite_dur_private": ("private_reply_duration_days", "الرد الخاص"),
            }
            field, feature_ar = field_map[step]
            old_duration = self.data.get("invite_settings", {}).get(field, 0)
            delta_days = val - old_duration
            self.data.setdefault("invite_settings", {})[field] = val

            user_expires_map = {
                "admin_invite_dur_main":    ("main_feature_unlocked",    "main_feature_expires"),
                "admin_invite_dur_group":   ("group_replies_unlocked",   "group_replies_expires"),
                "admin_invite_dur_private": ("private_reply_unlocked",   "private_reply_expires"),
            }
            unlocked_key, expires_key = user_expires_map[step]
            now = datetime.now()
            updated_count = 0
            for u_id, u_data in self.data["users"].items():
                if str(u_id) == str(OWNER_ID):
                    continue
                if u_data.get(unlocked_key):
                    old_exp_str = u_data.get(expires_key)
                    if old_exp_str is None:
                        new_exp_dt = now + timedelta(days=val) if val > 0 else None
                        u_data[expires_key] = new_exp_dt.isoformat() if new_exp_dt else None
                    else:
                        try:
                            old_exp_dt = datetime.fromisoformat(old_exp_str)
                            new_exp_dt = old_exp_dt + timedelta(days=delta_days)
                            u_data[expires_key] = new_exp_dt.isoformat()
                        except:
                            fallback = now + timedelta(days=val) if val > 0 else None
                            u_data[expires_key] = fallback.isoformat() if fallback else None
                    updated_count += 1

            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            lbl = self._dur_label(val)
            await msg.reply_text(
                f"✅ تم تحديث مدة صلاحية <b>{feature_ar}</b> إلى <b>{lbl}</b>.\n"
                f"📊 تم تحديث <b>{updated_count}</b> مستخدم مفعّل.",
                parse_mode="HTML"
            )
            await self.show_admin_invite_settings(msg)
            return

        if step == "admin_invite_give_pts_uid" and self.can_manage(uid):
            target_uid = text.strip()
            if target_uid not in self.data["users"]:
                return await msg.reply_text("❌ المستخدم غير موجود.")
            context.user_data["give_pts_target"] = target_uid
            context.user_data["step"] = "admin_invite_give_pts_amount"
            t_name = self.data["users"][target_uid].get("username", target_uid)
            is_target_owner = self.is_owner(target_uid)
            note = "\n\n⚠️ <b>ملاحظة:</b> يمكنك إضافة نقاط فقط لهذا المستخدم (لا يمكن الخصم)." if (is_target_owner and not self.is_owner(uid)) else ""
            await msg.reply_text(
                f"👤 المستخدم: <b>{t_name}</b>\n💰 نقاطه الحالية: <b>{self.data['users'][target_uid].get('points', 0)}</b>\n\nأرسل عدد النقاط لإضافتها (أو رقم سالب للخصم):{note}",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_invite_settings")]])
            )
            return

        if step == "admin_invite_give_pts_amount" and self.can_manage(uid):
            if not text.lstrip("-").isdigit():
                return await msg.reply_text("❌ يجب إدخال أرقام فقط.")
            target_uid = context.user_data.get("give_pts_target")
            if not target_uid:
                return await msg.reply_text("❌ حدث خطأ، أعد المحاولة.")
            amount = int(text)
            if not self.is_owner(uid) and self.is_owner(target_uid) and amount < 0:
                return await msg.reply_text("❌ لا يمكنك خصم نقاط المالك. يمكنك الإضافة فقط.")
            old_pts = self.data["users"][target_uid].get("points", 0)
            new_pts = max(0, old_pts + amount)
            self.data["users"][target_uid]["points"] = new_pts
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            op = "+" if amount >= 0 else ""
            t_name = self.data["users"][target_uid].get("username", target_uid)
            await msg.reply_text(
                f"✅ تم تعديل نقاط <b>{t_name}</b>\n{op}{amount} نقطة\nالرصيد الجديد: <b>{new_pts}</b> نقطة",
                parse_mode="HTML"
            )
            try:
                await self.app.bot.send_message(
                    chat_id=int(target_uid),
                    text=(
                        f"{'🟢' if amount >= 0 else '🔴'} <b>تحديث رصيدك</b>\n\n"
                        f"{'📈 تمت إضافة' if amount >= 0 else '📉 تم خصم'} <b>{abs(amount)} نقطة</b> {'إلى' if amount >= 0 else 'من'} رصيدك\n\n"
                        f"💰 <b>رصيدك الحالي:</b>  <code>{new_pts}</code> نقطة"
                    ),
                    parse_mode="HTML"
                )
            except: pass
            return

        if step == "admin_daily_gift_pts_input" and self.can_manage(uid):
            if not text.isdigit() or int(text) <= 0:
                return await msg.reply_text("❌ يجب إدخال رقم صحيح أكبر من صفر.")
            self.data.setdefault("invite_settings", {})["daily_gift_points"] = int(text)
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(f"✅ تم تحديث نقاط الهدية اليومية إلى <b>{text}</b> نقطة.", parse_mode="HTML")
            await self.show_admin_daily_gift_settings(msg)
            return

        if step == "admin_daily_gift_interval_input" and self.can_manage(uid):
            if not text.isdigit() or int(text) <= 0:
                return await msg.reply_text("❌ يجب إدخال رقم صحيح أكبر من صفر.")
            self.data.setdefault("invite_settings", {})["daily_gift_interval_hours"] = int(text)
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(f"✅ تم تحديث فترة الانتظار إلى <b>{text}</b> ساعة.", parse_mode="HTML")
            await self.show_admin_daily_gift_settings(msg)
            return

        if step == "admin_invite_reset_uid" and self.can_manage(uid):
            target_uid = text.strip()
            if target_uid not in self.data["users"]:
                return await msg.reply_text("❌ المستخدم غير موجود.")
            if not self.is_owner(uid) and self.is_owner(target_uid):
                return await msg.reply_text("❌ لا يمكنك إعادة ضبط نقاط المالك.")
            u = self.data["users"][target_uid]
            t_name = u.get("username", target_uid)
            pts = u.get("points", 0)
            refs = u.get("referral_count", 0)
            main_lbl = "✅ مفتوحة" if u.get("main_feature_unlocked") else "🔒 مقفلة"
            group_lbl = "✅ مفتوحة" if u.get("group_replies_unlocked") else "🔒 مقفلة"
            priv_lbl = "✅ مفتوح" if u.get("private_reply_unlocked") else "🔒 مقفل"
            extra = u.get("extra_template_slots", 0)
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text(
                f"🗑️ <b>تأكيد إعادة الضبط</b>\n\n"
                f"👤 المستخدم: <b>{t_name}</b>\n\n"
                f"البيانات الحالية التي ستُحذف:\n"
                f"💰 النقاط: <b>{pts}</b>\n"
                f"👥 عدد الدعوات: <b>{refs}</b>\n"
                f"🔓 الميزة الرئيسية: {main_lbl}\n"
                f"💬 ردود المجموعات: {group_lbl}\n"
                f"📢 الرد الخاص: {priv_lbl}\n"
                f"📝 خانات الكليشة الإضافية: <b>{extra}</b>\n\n"
                f"⚠️ هل أنت متأكد؟",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ نعم، إعادة الضبط", callback_data=f"admin_invite_confirm_reset_{target_uid}")],
                    [InlineKeyboardButton("❌ إلغاء", callback_data="admin_invite_settings")]
                ])
            )
            return

        if step == "gr_keyword":
            user_replies = {k: v for k, v in self.data.get("group_replies", {}).items() if v.get("added_by") == uid}
            for reply_id, reply_data in user_replies.items():
                if reply_data["key"] == text:
                    await msg.reply_text("⚠️ هذا الرد موجود بالفعل.")
                    if context.user_data is not None: context.user_data.clear()
                    await self.view_group_replies(msg)
                    return

            context.user_data["gr_key"] = text
            context.user_data["step"] = "gr_reply"
            await msg.reply_text(f"📝 الكلمة: <b>{text}</b>\n\nالآن أرسل <b>الرد</b> الذي سيتم إرساله تلقائياً:", parse_mode="HTML")
        
        elif step == "gr_reply":
            key = context.user_data.get("gr_key")
            if key:
                rid = str(uuid4())
                self.data["group_replies"][rid] = {"key": key, "reply": text, "added_by": uid}
                self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text("✅ تم تفعيل الرد التلقائي في المجموعات.\n⚠️ تذكير: سيعمل فقط عند الرد على رسائلك.")
            await self.view_group_replies(msg)

        elif step == "gr_message":
            user_data = self.data["users"].setdefault(uid, {})
            gr = user_data.setdefault("general_reply", {"message": "", "active": False, "reply_mode": "all"})
            gr["message"] = text
            if not gr.get("active"):
                gr["active"] = True
            self.save_data()
            if context.user_data is not None: context.user_data.clear()
            await msg.reply_text("✅ تم حفظ رسالة الرد الخاص وتفعيله.")
            await self.view_general_reply(msg)

        elif step == "t_name":
            context.user_data.update({"t_name": text, "step": "t_content"})
            await msg.reply_text("📸 أرسل نص الكليشة أو صورة أو صورتين (يمكنك إضافة نص مع الصور).")
        elif step == "t_content":
            await self.save_templ(msg, context, uid)

        elif step == "g_link":
            await self.verify_grp(msg, context, uid, text)

        elif step == "s_time":
            try:
                t = text.lower().strip()
                seconds = 0
                if t.endswith('s'): 
                    seconds = int(t[:-1])
                elif t.endswith('m'): 
                    seconds = int(t[:-1]) * 60
                elif t.endswith('h'): 
                    seconds = int(t[:-1]) * 3600
                elif t.endswith('d'): 
                    seconds = int(t[:-1]) * 86400
                elif t.isdigit(): 
                    seconds = int(t) 
                else: 
                    raise ValueError("Format")
                
                min_time = self.data.get("min_schedule_time", 80)
                if seconds < min_time:
                    return await msg.reply_text(f"⚠️ <b>خطأ:</b> أقل وقت مسموح به هو <b>{min_time} ثانية</b> لتجنب الحظر.", parse_mode="HTML")

                existing_sids = [k for k, v in self.data["schedules"].items() if v.get("created_by") == uid]
                for old_sid in existing_sids:
                    del self.data["schedules"][old_sid]

                sid = str(uuid4())
                self.data["schedules"][sid] = {
                    "name": "General Schedule", 
                    "interval_seconds": seconds, 
                    "created_by": uid, 
                    "last_run": "2000-01-01T00:00:00"
                }
                self.save_data()
                if context.user_data is not None: context.user_data.clear()
                await msg.reply_text(
                    f"✅ تم حفظ الوقت العام: {seconds} ثانية\n\n"
                    f"✅ <b>الآن يمكنك تفعيل النشر التلقائي!</b>\n"
                    f"💡 المجموعات بدون وقت خاص ستستخدم هذا الوقت ({seconds}ث).",
                    parse_mode="HTML"
                )
                await self.view_schedules(msg, uid)
            except ValueError: 
                await msg.reply_text("❌ صيغة خاطئة.", parse_mode="HTML")

        elif step == "extract_phone":
            phone = text.replace(" ", "")
            if not phone.startswith("+") or len(phone) < 8:
                return await msg.reply_text("❌ رقم الهاتف يجب أن يبدأ بـ + ورمز الدولة.\nمثال: <code>+9647801234567</code>", parse_mode="HTML")
            wait_msg = await msg.reply_text("⏳ جاري إرسال كود التحقق إلى my.telegram.org ...")
            try:
                random_hash = await self.mytg_send_code(phone)
                context.user_data["extract_phone"] = phone
                context.user_data["extract_hash"] = random_hash
                context.user_data["step"] = "extract_code"
                await wait_msg.edit_text(
                    "✅ تم إرسال الكود!\n\n"
                    "📩 <b>افتح تليجرام وابحث عن رسالة من Telegram</b> تحتوي على كود مثل:\n"
                    "<code>hsjskenen</code>\n\n"
                    "أرسل الكود هنا كما هو (أحرف وأرقام):",
                    parse_mode="HTML"
                )
            except Exception as e:
                err_text = str(e)
                if "حظر" in err_text or "too many" in err_text.lower() or "ساعة" in err_text:
                    await wait_msg.edit_text(err_text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]]))
                else:
                    await wait_msg.edit_text(f"❌ فشل إرسال الكود: {err_text}")

        elif step == "extract_code":
            code = text.strip()
            if len(code) < 4:
                return await msg.reply_text("❌ الكود قصير جداً. أرسله كما وصلك.")
            phone = context.user_data.get("extract_phone")
            random_hash = context.user_data.get("extract_hash")
            if not phone or not random_hash:
                context.user_data["step"] = "extract_phone"
                return await msg.reply_text("❌ انتهت الجلسة. أعد إرسال رقم هاتفك:")
            wait_msg = await msg.reply_text("⏳ جاري استخراج API ID و API Hash ...")
            try:
                cookies = await self.mytg_login(phone, random_hash, code)
                api_id, api_hash = await self.mytg_get_api(cookies)
                context.user_data["temp_api_id"] = api_id
                context.user_data["temp_api_hash"] = api_hash
                await wait_msg.edit_text(
                    f"✅ <b>تم استخراج API بنجاح!</b>\n\n"
                    f"🔑 API ID: <code>{api_id}</code>\n"
                    f"🗝 API Hash: <code>{api_hash}</code>\n\n"
                    f"⏳ جاري إرسال كود تسجيل الدخول إلى <code>{phone}</code>...",
                    parse_mode="HTML"
                )
                device_model = self.data["users"].get(uid, {}).get("device_model")
                if not device_model:
                    device_model = random.choice(DEVICE_MODELS)
                    self.data["users"].setdefault(uid, {})["device_model"] = device_model
                    self.save_data()
                context.user_data["device_model"] = device_model
                if "cl" in context.user_data:
                    try:
                        await context.user_data["cl"].disconnect()
                    except:
                        pass
                    del context.user_data["cl"]
                cl = TelegramClient(
                    StringSession(),
                    api_id,
                    api_hash,
                    device_model=device_model,
                    system_version="14.8",
                    app_version="10.14.5",
                    lang_code="ar",
                    system_lang_code="ar"
                )
                await cl.connect()
                if await cl.is_user_authorized():
                    await msg.reply_text("✅ مسجل بالفعل!")
                    await self.finalize_auth(msg, context, uid, cl)
                else:
                    await asyncio.sleep(1)
                    h = await cl.send_code_request(phone)
                    context.user_data.update({"cl": cl, "ph": phone, "h": h.phone_code_hash, "step": "auth_code"})
                    await msg.reply_text(
                        "📩 <b>أرسل الكود مع مسافات بين الأرقام:</b>\nمثال: <code>1 2 3 4 5</code>",
                        parse_mode="HTML"
                    )
            except ApiIdInvalidError:
                context.user_data["step"] = "ask_api_id"
                await wait_msg.edit_text("❌ بيانات الـ API غير صالحة. يرجى إرسال الـ API ID من جديد:")
            except Exception as e:
                err_text = str(e)
                if "حظر" in err_text or "too many" in err_text.lower() or "ساعة" in err_text:
                    await wait_msg.edit_text(err_text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]]))
                elif "لا يمكن إنشاء تطبيق" in err_text or "ERROR" in err_text or "لم يتم العثور" in err_text or "تلقائياً" in err_text:
                    # Telegram blocks app creation from server IPs → guide to manual creation
                    kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("✍️ أدخل API ID الآن", callback_data="login_manual_api")],
                        [InlineKeyboardButton("🌐 فتح my.telegram.org/apps", url="https://my.telegram.org/apps")],
                        [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")],
                    ])
                    context.user_data["step"] = "ask_api_id"
                    context.user_data["pending_phone"] = phone
                    await wait_msg.edit_text(
                        "⚠️ <b>تعذّر إنشاء التطبيق تلقائياً</b>\n\n"
                        "تيليغرام يمنع إنشاء التطبيقات من الخوادم تأمينياً، لكن يمكنك إنشاؤه بسهولة من هاتفك خلال دقيقة:\n\n"
                        "📋 <b>الخطوات:</b>\n"
                        "1️⃣ افتح <a href='https://my.telegram.org/apps'>my.telegram.org/apps</a> من متصفح هاتفك\n"
                        "2️⃣ سجّل دخولك برقمك <code>" + phone + "</code>\n"
                        "3️⃣ اضغط <b>Create application</b>\n"
                        "4️⃣ اكتب أي اسم في الحقلين الأولين واضغط <b>Create application</b>\n"
                        "5️⃣ ستظهر لك بياناتك — انسخ <b>App api_id</b> (الأرقام) و <b>App api_hash</b>\n\n"
                        "✅ بعد الإنشاء اضغط الزر أدناه وأرسل الـ <b>API ID</b>:",
                        parse_mode="HTML",
                        reply_markup=kb,
                        disable_web_page_preview=True
                    )
                else:
                    await wait_msg.edit_text(f"❌ فشل: {err_text}\n\nأرسل الكود مجدداً أو جرّب طريقة يدوية.")

        elif step == "ask_api_id":
            if not text.isdigit():
                return await msg.reply_text("❌ الـ API ID يجب أن يكون أرقاماً فقط. حاول مجدداً:")
            context.user_data["temp_api_id"] = int(text)
            context.user_data["step"] = "ask_api_hash"
            await msg.reply_text("🔑 <b>الآن أرسل الـ API HASH الخاص بك:</b>", parse_mode="HTML")

        elif step == "ask_api_hash":
            api_hash = text.strip()
            if len(api_hash) != 32 or not all(c in '0123456789abcdefABCDEF' for c in api_hash):
                return await msg.reply_text("❌ الـ API HASH غير صحيح (يجب أن يتكون من 32 رمز Hex). حاول مجدداً:")
            context.user_data["temp_api_hash"] = api_hash

            # إذا كان رقم الهاتف محفوظاً من خطوة الاستخراج التلقائي نتابع مباشرة
            pending_phone = context.user_data.get("pending_phone")
            if pending_phone:
                context.user_data["step"] = "auth_phone"
                wait_msg = await msg.reply_text(f"⏳ جاري الاتصال برقمك <code>{pending_phone}</code>...", parse_mode="HTML")
                try:
                    user_api_id = context.user_data.get("temp_api_id")
                    device_model = self.data["users"].get(uid, {}).get("device_model") or random.choice(DEVICE_MODELS)
                    self.data["users"].setdefault(uid, {})["device_model"] = device_model
                    self.save_data()
                    context.user_data["device_model"] = device_model
                    cl = TelegramClient(
                        StringSession(), user_api_id, api_hash,
                        device_model=device_model, system_version="14.8",
                        app_version="10.14.5", lang_code="ar", system_lang_code="ar"
                    )
                    await cl.connect()
                    if await cl.is_user_authorized():
                        await wait_msg.edit_text("✅ مسجل بالفعل!")
                        await self.finalize_auth(msg, context, uid, cl)
                    else:
                        await asyncio.sleep(1)
                        h = await cl.send_code_request(pending_phone)
                        context.user_data.update({"cl": cl, "ph": pending_phone, "h": h.phone_code_hash, "step": "auth_code"})
                        await wait_msg.edit_text("📩 <b>تم إرسال كود تليجرام! أرسله مع مسافات بين الأرقام:</b>\nمثال: <code>1 2 3 4 5</code>", parse_mode="HTML")
                except ApiIdInvalidError:
                    context.user_data["step"] = "ask_api_id"
                    await wait_msg.edit_text("❌ الـ API ID أو Hash غير صحيح. أرسل الـ API ID من جديد:")
                except Exception as e:
                    context.user_data["step"] = "auth_phone"
                    await wait_msg.edit_text(f"❌ فشل الاتصال: {e}\n\n📱 أرسل رقم هاتفك يدوياً:")
            else:
                context.user_data["step"] = "auth_phone"
                await msg.reply_text("📱 <b>أرسل الآن رقم الهاتف الخاص بك (+964..):</b>", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="main_menu")]]), parse_mode="HTML")

        elif step == "auth_phone":
            p = text.replace(" ", "")
            
            if "cl" in context.user_data:
                try:
                    await context.user_data["cl"].disconnect()
                except:
                    pass
                del context.user_data["cl"]
            
            device_model = self.data["users"].get(uid, {}).get("device_model")
            if not device_model:
                device_model = random.choice(DEVICE_MODELS)
                self.data["users"].setdefault(uid, {})["device_model"] = device_model
                self.save_data()
                
            context.user_data["device_model"] = device_model
            
            user_api_id = context.user_data.get("temp_api_id")
            user_api_hash = context.user_data.get("temp_api_hash")
            
            if not user_api_id or not user_api_hash:
                context.user_data["step"] = "ask_api_id"
                return await msg.reply_text("❌ بيانات API مفقودة. يرجى إرسال الـ API ID من جديد:")

            cl = TelegramClient(
                StringSession(), 
                user_api_id, 
                user_api_hash, 
                device_model=device_model, 
                system_version="14.8", 
                app_version="10.14.5",
                lang_code="ar",
                system_lang_code="ar"
            )
            
            try:
                await cl.connect()
            except Exception as e:
                return await msg.reply_text(f"❌ تعذر الاتصال بخوادم تليجرام: {e}")

            if await cl.is_user_authorized(): 
                await msg.reply_text("✅ مسجل بالفعل!")
                await self.finalize_auth(msg, context, uid, cl)
            else:
                try:
                    await asyncio.sleep(1) 
                    h = await cl.send_code_request(p)
                    context.user_data.update({"cl": cl, "ph": p, "h": h.phone_code_hash, "step": "auth_code"})
                    await msg.reply_text("📩 <b>أرسل الكود مع مسافات بين الأرقام:</b>\nمثال: <code>1 2 3 4 5</code>", parse_mode="HTML")
                except ApiIdInvalidError:
                    context.user_data["step"] = "ask_api_id"
                    await msg.reply_text("❌ بيانات الـ API ID أو API HASH غير صالحة (تم رفضها من تليجرام).\nيرجى التأكد منها وإرسال الـ API ID من جديد:")
                except Exception as e: 
                    await msg.reply_text(f"❌ خطأ: {e}")

        elif step == "auth_code":
            if ' ' not in text or len(text.split(' ')) <= 1:
                await msg.reply_text(
                    "❌ تنسيق خاطئ. الرجاء إرسال الكود مع مسافات بين الأرقام.\nمثال: <code>1 2 3 4 5</code>",
                    parse_mode="HTML"
                )
                return
            code_parts = text.split(' ')
            if not all(part.isdigit() for part in code_parts):
                await msg.reply_text(
                    "❌ الكود يجب أن يحتوي على أرقام فقط، مفصولة بمسافات.\nمثال: <code>1 2 3 4 5</code>",
                    parse_mode="HTML"
                )
                return
            
            code = "".join(code_parts)
            try:
                await context.user_data["cl"].sign_in(phone=context.user_data["ph"], code=code)
                await self.finalize_auth(msg, context, uid, context.user_data["cl"])
            except PhoneCodeExpiredError:
                try:
                    await msg.reply_text("⚠️ الكود منتهي الصلاحية. جاري طلب كود جديد...")
                    new_code = await context.user_data["cl"].send_code_request(context.user_data["ph"])
                    context.user_data["h"] = new_code.phone_code_hash
                    await msg.reply_text("✅ تم طلب كود جديد.\n📩 أرسل الكود الجديد:")
                except Exception as e:
                    await msg.reply_text(f"❌ فشل طلب كود جديد: {e}")
            except PhoneCodeInvalidError:
                await msg.reply_text("❌ الكود غير صحيح.")
            except SessionPasswordNeededError:
                context.user_data["step"] = "auth_pass"
                await msg.reply_text("🔐 <b>التحقق بخطوتين مفعل!</b>\n\nأرسل كلمة المرور:")
            except Exception as e:
                await msg.reply_text(f"❌ خطأ: {e}")

        elif step == "auth_pass":
            if "cl" not in context.user_data or context.user_data["cl"] is None:
                await msg.reply_text("❌ انتهت الجلسة. أعد تسجيل الدخول.")
                if context.user_data is not None: context.user_data.clear()
                return
            
            cl = context.user_data["cl"]
            try:
                await cl.sign_in(password=text)
                self.data["users"].setdefault(uid, {})["two_step_password"] = text
                self.save_data()
                await self.finalize_auth(msg, context, uid, cl)
            except PasswordHashInvalidError:
                await msg.reply_text("❌ <b>كلمة المرور خاطئة!</b>")
            except Exception as e:
                await msg.reply_text(f"❌ خطأ: {e}")

    async def on_photo(self, update, context):
        if not update.effective_user or context.user_data is None:
            return
        uid = str(update.effective_user.id)
        
        if uid in self.data.get("banned_users", []):
            return
            
        if not self.is_subscribed(uid):
            return

        if context.user_data.get("step") == "t_content":
            msg = update.message
            
            if msg.media_group_id:
                group_id = msg.media_group_id
                
                if context.user_data.get("album_group_id") != group_id:
                    context.user_data["album_group_id"] = group_id
                    context.user_data["album_media"] = []
                    context.user_data["album_caption"] = msg.caption or ""
                
                if len(context.user_data.get("album_media", [])) >= 2:
                    await msg.reply_text("⚠️ يمكن إضافة صورتين فقط للكليشة.")
                    return
                
                f = await context.bot.get_file(msg.photo[-1].file_id)
                blob = await f.download_as_bytearray()
                context.user_data.setdefault("album_media", []).append(bytes(blob))
                
                if len(context.user_data.get("album_media", [])) == 2:
                    album_caption = context.user_data.get("album_caption", "")
                    media_paths = context.user_data.get("album_media", [])
                    await self.save_templ(msg, context, uid, media_paths=media_paths, content=album_caption)
                    
                    for k in ["album_group_id", "album_media", "album_caption"]:
                        context.user_data.pop(k, None)
                return
       
            await self.save_templ(msg, context, uid)

    async def save_templ(self, msg, context, uid, media_paths=None, content=None):
        if content is not None:
            txt = content
        else:
            has_p = bool(msg.photo)
            txt = msg.caption if has_p else msg.text

        media = None
        if media_paths is not None:
            media_ids = []
            for item in (media_paths or []):
                if isinstance(item, (bytes, bytearray)) and len(item) > 0:
                    mid = str(uuid4())
                    self.save_media_blob(mid, bytes(item))
                    media_ids.append(f"media:{mid}")
            media = media_ids if media_ids else None
        elif msg.photo:
            f = await context.bot.get_file(msg.photo[-1].file_id)
            blob = await f.download_as_bytearray()
            mid = str(uuid4())
            self.save_media_blob(mid, bytes(blob))
            media = f"media:{mid}"

        template_id = str(uuid4())
        self.data["templates"][template_id] = {
            "name": context.user_data.get("t_name"),
            "content": txt or "",
            "media": media,
            "created_by": uid,
        }
        self.save_data()

        if context.user_data is not None: context.user_data.clear()
        await msg.reply_text("✅ تم الحفظ")

        await self.main_menu(msg)

    async def verify_grp(self, msg, context, uid, inp):
        m = await msg.reply_text("⏳ جاري التحقق من الرابط...")
        
        if not await self.start_telethon_client(uid):
            return await m.edit_text("❌ البوت غير متصل بحسابك. أعد تسجيل الدخول.")
        
        try:
            clean_input = inp.strip()
            entity = None
            client = self.clients[uid]
            
            if "t.me/+" in clean_input or clean_input.startswith("+"):
                if clean_input.startswith("+"):
                    clean_input = f"https://t.me/{clean_input}"
                try:
                    entity = await client.get_entity(clean_input)
                except InviteHashExpiredError:
                    return await m.edit_text("❌ رابط الدعوة منتهي الصلاحية", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="menu_groups")]]))
                except InviteHashInvalidError:
                    return await m.edit_text("❌ رابط دعوة غير صالح", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="menu_groups")]]))
            
            elif clean_input.lstrip('-').isdigit():
                target_id = int(clean_input)
                try: 
                    entity = await client.get_entity(target_id)
                except:
                    try:
                        if target_id > 0: 
                            entity = await client.get_entity(int(f"-100{target_id}"))
                    except: 
                        pass
                    
                    if not entity:
                        async for dialog in client.iter_dialogs(limit=400):
                            d_id = dialog.id
                            if d_id == target_id or (target_id > 0 and d_id == int(f"-100{target_id}")):
                                entity = dialog.entity
                                break
            else:
                if "t.me/" in clean_input:
                    clean_input = clean_input.split("t.me/")[-1].split("/")[0]
                    if not clean_input.startswith("@"):
                        clean_input = f"@{clean_input}"
                try: 
                    entity = await client.get_entity(clean_input)
                except ValueError: 
                    raise Exception("لم يتم العثور على المجموعة.")
            
            if not entity or not isinstance(entity, (Chat, Channel)):
                raise Exception("هذا ليس كروب/قناة صالحاً!")
            
            try:
                await client.get_permissions(entity, 'me')
            except UserNotParticipantError:
                return await m.edit_text("❌ أنت لست عضواً في هذه المجموعة!", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="menu_groups")]]))
            
            new_group_id = str(entity.id)
            clean_new_id = new_group_id[4:] if new_group_id.startswith("-100") else new_group_id

            for existing_group in self.data["groups"].values():
                if existing_group.get("added_by") == uid:
                    existing_group_id = str(existing_group["target"])
                    clean_existing_id = existing_group_id[4:] if existing_group_id.startswith("-100") else existing_group_id
                    if clean_new_id == clean_existing_id:
                        group_name = utils.get_display_name(entity)
                        await m.edit_text(f"⚠️ مجموعة \"{group_name}\" مضافة بالفعل.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="menu_groups")]]))
                        return

            name = utils.get_display_name(entity)
            gid = str(uuid4())
            self.data["groups"][gid] = {"name": name, "target": str(entity.id), "added_by": uid}
            
            user_data = self.data["users"].setdefault(uid, {})
            sel_list = user_data.get("selected_groups", [])
            if gid not in sel_list:
                sel_list.append(gid)
                user_data["selected_groups"] = sel_list
            
            self.save_data()
            
            success_text = (
                f"✅ تم إضافة المجموعة: <b>{name}</b>\n"
                f"🆔: <code>{entity.id}</code>\n\n"
                f"👇 أرسل رابط مجموعة أخرى فوراً، أو اضغط رجوع."
            )
            
            context.user_data["step"] = "g_link"
            
            await m.edit_text(
                success_text,
                parse_mode='HTML',
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع للقائمة", callback_data="main_menu")]])
            )
            
        except Exception as e:
            await m.edit_text(f"❌ خطأ: {str(e)}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="menu_groups")]]))

    async def mytg_send_code(self, phone: str):
        url = "https://my.telegram.org/auth/send_password"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": "https://my.telegram.org/"
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(url, data={"phone": phone}, headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as r:
                text = await r.text()
                if "too many" in text.lower() or "try again later" in text.lower():
                    raise Exception("⏳ تم حظرك مؤقتاً من my.telegram.org بسبب كثرة المحاولات.\nالرجاء الانتظار ساعة كاملة ثم حاول مجدداً.")
                try:
                    data = json.loads(text)
                except Exception:
                    raise Exception(f"استجابة غير متوقعة من my.telegram.org:\n{text[:200]}")
                if "random_hash" not in data:
                    raise Exception(data.get("error", str(data)))
                return data["random_hash"]

    async def mytg_login(self, phone: str, random_hash: str, code: str):
        url = "https://my.telegram.org/auth/login"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": "https://my.telegram.org/",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ar,en;q=0.9",
        }
        jar = aiohttp.CookieJar(unsafe=True)
        async with aiohttp.ClientSession(cookie_jar=jar) as session:
            async with session.post(
                url,
                data={"phone": phone, "random_hash": random_hash, "password": code},
                headers=headers,
                allow_redirects=True,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as r:
                text = await r.text()

            # استخرج كل الكوكيز من الـ jar بعد متابعة الـ redirect
            cookies = {}
            for c in jar:
                cookies[c.key] = c.value

            # احتياطي: استخرج من رأس Set-Cookie إذا لم نجد في الـ jar
            if "stel_token" not in cookies:
                # جرب استخراجها من نص الاستجابة الأخيرة
                for k, v in r.cookies.items():
                    cookies[k] = v.value

            if "stel_token" not in cookies:
                if "too many" in text.lower() or "try again later" in text.lower():
                    raise Exception("⏳ تم حظرك مؤقتاً من my.telegram.org بسبب كثرة المحاولات.\nالرجاء الانتظار ساعة كاملة ثم حاول مجدداً.")
                try:
                    err = json.loads(text)
                    raise Exception(err.get("error", "كود خاطئ أو منتهي الصلاحية"))
                except json.JSONDecodeError:
                    if "wrong" in text.lower() or "invalid" in text.lower():
                        raise Exception("الكود غير صحيح")
                    raise Exception(f"فشل تسجيل الدخول: {text[:150]}")
            return cookies

    def _extract_api_from_html(self, html: str):
        api_id = None
        api_hash = None

        spans_raw = re.findall(r'<span[^>]*class="[^"]*form-control[^"]*"[^>]*>(.*?)</span>', html, re.DOTALL)
        for s_raw in spans_raw:
            s = re.sub(r'<[^>]+>', '', s_raw).strip()
            if re.fullmatch(r'\d{5,10}', s):
                api_id = int(s)
            elif re.fullmatch(r'[0-9a-f]{32}', s):
                api_hash = s
        if api_id and api_hash:
            return api_id, api_hash

        m_id = re.search(r'"app_id"\s*:\s*"?(\d+)"?', html)
        m_hash = re.search(r'"app_hash"\s*:\s*"([0-9a-f]{32})"', html)
        if m_id and m_hash:
            return int(m_id.group(1)), m_hash.group(1)

        m_id2 = re.search(r'name=["\']?app_id["\']?[^>]+value=["\'](\d+)["\']', html)
        m_hash2 = re.search(r'name=["\']?app_hash["\']?[^>]+value=["\']([0-9a-f]{32})["\']', html)
        if m_id2 and m_hash2:
            return int(m_id2.group(1)), m_hash2.group(1)

        m_id3 = re.search(r'value=["\'](\d{5,10})["\'][^>]+name=["\']?app_id["\']?', html)
        m_hash3 = re.search(r'value=["\']([0-9a-f]{32})["\'][^>]+name=["\']?app_hash["\']?', html)
        if m_id3 and m_hash3:
            return int(m_id3.group(1)), m_hash3.group(1)

        m_id4 = re.search(r'App api_id[^<]*<[^>]*>.*?(\d{5,10})', html, re.DOTALL)
        m_hash4 = re.search(r'App api_hash[^<]*<[^>]*>.*?([0-9a-f]{32})', html, re.DOTALL)
        if m_id4 and m_hash4:
            return int(m_id4.group(1)), m_hash4.group(1)

        m_id5 = re.search(r'api[_\s]id["\s]*[:=]["\s]*["\']?(\d{5,10})', html, re.IGNORECASE)
        m_hash5 = re.search(r'api[_\s]hash["\s]*[:=]["\s]*["\']?([0-9a-f]{32})', html, re.IGNORECASE)
        if m_id5 and m_hash5:
            return int(m_id5.group(1)), m_hash5.group(1)

        return None, None

    async def mytg_get_api(self, cookies: dict):
        import time

        base_headers = {
            "User-Agent": "Mozilla/5.0 (Linux; Android 12; Pixel 5) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ar,en;q=0.9",
            "Referer": "https://my.telegram.org/",
            "Origin": "https://my.telegram.org",
        }

        def extract_form_hash(html):
            for pattern in [
                r'<input[^>]+name=["\']hash["\'][^>]+value=["\']([^"\']+)["\']',
                r'<input[^>]+value=["\']([^"\']+)["\'][^>]+name=["\']hash["\']',
                r'"hash"\s*:\s*"([^"]+)"',
                r"'hash'\s*:\s*'([^']+)'",
                r'data-hash=["\']([^"\']+)["\']',
            ]:
                m = re.search(pattern, html)
                if m:
                    return m.group(1)
            return None

        async def try_create_app(session, form_hash, suffix):
            platforms = ["android", "ios", "desktop", "web", "other"]
            app_names = [
                (f"MyApp{suffix}", f"myapp{suffix}"),
                (f"TGClient{suffix}", f"tgcl{suffix}"),
            ]

            # تسجيل الكوكيز المتاحة (للتشخيص)
            cookie_keys = [c.key for c in session.cookie_jar]
            logging.info(f"[mytg_get_api] Cookies in jar: {cookie_keys}")

            for title, shortname in app_names:
                for platform in platforms:
                    app_data = {
                        "hash": form_hash,
                        "app_title": title,
                        "app_shortname": shortname,
                        "app_url": "",
                        "app_platform": platform,
                        "app_desc": "My Telegram App",
                    }
                    async with session.post(
                        "https://my.telegram.org/apps/create",
                        headers={
                            **base_headers,
                            "Content-Type": "application/x-www-form-urlencoded",
                            "X-Requested-With": "XMLHttpRequest",
                            "Accept": "application/json, text/javascript, */*; q=0.01",
                        },
                        data=app_data,
                        timeout=aiohttp.ClientTimeout(total=30)
                    ) as cr:
                        create_text = await cr.text()

                    create_stripped = create_text.strip()
                    logging.info(f"[mytg_get_api] create response ({platform}): {create_stripped[:100]}")

                    if create_stripped.upper() == "ERROR":
                        await asyncio.sleep(2)
                        continue

                    try:
                        resp_json = json.loads(create_stripped)
                        r_id = resp_json.get("app_id")
                        r_hash = resp_json.get("app_hash", "")
                        if r_id and r_hash and len(str(r_hash)) == 32:
                            return int(r_id), r_hash
                    except Exception:
                        pass

                    api_id, api_hash = self._extract_api_from_html(create_text)
                    if api_id and api_hash:
                        return api_id, api_hash

            return None, None

        from yarl import URL as YarlURL
        jar = aiohttp.CookieJar(unsafe=True)
        jar.update_cookies(cookies, response_url=YarlURL("https://my.telegram.org/"))
        async with aiohttp.ClientSession(cookie_jar=jar) as session:
            # زيارة الصفحة الرئيسية أولاً لالتقاط أي كوكيز إضافية (مثل stel_ssid)
            try:
                async with session.get(
                    "https://my.telegram.org/",
                    headers=base_headers,
                    allow_redirects=True,
                    timeout=aiohttp.ClientTimeout(total=15)
                ) as _:
                    pass
            except Exception:
                pass
            await asyncio.sleep(1)

            # المحاولة الأولى: جلب صفحة التطبيقات
            async with session.get(
                "https://my.telegram.org/apps",
                headers=base_headers,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as r:
                html = await r.text()

            # إذا وُجد تطبيق مسبقاً نرجعه مباشرة
            api_id, api_hash = self._extract_api_from_html(html)
            if api_id and api_hash:
                return api_id, api_hash

            # محاولة استخراج form_hash
            form_hash = extract_form_hash(html)

            if not form_hash:
                # انتظر وأعد المحاولة مرة أخرى
                await asyncio.sleep(3)
                async with session.get(
                    "https://my.telegram.org/apps",
                    headers=base_headers,
                    timeout=aiohttp.ClientTimeout(total=30)
                ) as r2:
                    html2 = await r2.text()

                api_id, api_hash = self._extract_api_from_html(html2)
                if api_id and api_hash:
                    return api_id, api_hash

                form_hash = extract_form_hash(html2)
                if not form_hash:
                    raise Exception(
                        "⚠️ لم يتم العثور على نموذج إنشاء التطبيق.\n\n"
                        "قد يكون حسابك جديداً أو يحتاج تحقق إضافي من تيليغرام.\n\n"
                        "📋 <b>الحل اليدوي:</b>\n"
                        "1. افتح <a href='https://my.telegram.org/apps'>my.telegram.org/apps</a> في المتصفح\n"
                        "2. سجّل الدخول برقمك\n"
                        "3. أنشئ تطبيقاً جديداً واملأ البيانات\n"
                        "4. انسخ API ID و API Hash وأرسلهما للبوت يدوياً"
                    )

            # محاولة إنشاء التطبيق مع عدة أسماء
            rand_suffix = str(int(time.time()))[-6:]
            api_id, api_hash = await try_create_app(session, form_hash, rand_suffix)

            if api_id and api_hash:
                return api_id, api_hash

            # انتظر وتحقق هل التطبيق أُنشئ
            for wait_sec in [3, 5, 8]:
                await asyncio.sleep(wait_sec)
                async with session.get(
                    "https://my.telegram.org/apps",
                    headers=base_headers,
                    timeout=aiohttp.ClientTimeout(total=30)
                ) as rn:
                    html_check = await rn.text()

                api_id, api_hash = self._extract_api_from_html(html_check)
                if api_id and api_hash:
                    return api_id, api_hash

                # جرب form_hash جديد وأعد الإنشاء
                new_hash = extract_form_hash(html_check)
                if new_hash and new_hash != form_hash:
                    form_hash = new_hash
                    new_suffix = str(int(time.time()))[-6:]
                    api_id, api_hash = await try_create_app(session, form_hash, new_suffix)
                    if api_id and api_hash:
                        return api_id, api_hash

            raise Exception(
                "⚠️ لا يمكن إنشاء تطبيق تلقائياً لهذا الحساب.\n\n"
                "تيليغرام يمنع الحسابات الجديدة أو المقيّدة من إنشاء تطبيقات تلقائياً.\n\n"
                "📋 <b>الحل اليدوي:</b>\n"
                "1. افتح <a href='https://my.telegram.org/apps'>my.telegram.org/apps</a> في المتصفح\n"
                "2. سجّل الدخول برقمك\n"
                "3. أنشئ تطبيقاً جديداً (أي اسم)\n"
                "4. انسخ API ID و API Hash\n"
                "5. استخدم زر <b>إدخال يدوي</b> في البوت"
            )

    async def finalize_auth(self, msg, context, uid, cl):
        device_model = context.user_data.get("device_model", random.choice(DEVICE_MODELS))
        session_string = cl.session.save()
        
        update_data = {
            "telethon_session": session_string,
            "telethon_connected": True,
            "auto_post_active": False,
            "last_session_check": datetime.now().isoformat(),
            "device_model": device_model
        }
        if "temp_api_id" in context.user_data:
            update_data["api_id"] = context.user_data["temp_api_id"]
        if "temp_api_hash" in context.user_data:
            update_data["api_hash"] = context.user_data["temp_api_hash"]
        if "ph" in context.user_data:
            update_data["phone"] = context.user_data["ph"]

        self.data["users"][uid].update(update_data)
        self.save_data()
        
        if uid in self.clients and self.clients[uid] != cl:
            try:
                await self.clients[uid].disconnect()
            except Exception as e:
                    logger.debug(f"Error disconnecting client {uid}: {e}")
        
        self.clients[uid] = cl
        self._setup_event_handlers(uid, cl)
        
        if context.user_data is not None: context.user_data.clear()
        await msg.reply_text(f"✅ تم الدخول بنجاح! (Device: {device_model})")
        
        if self.is_owner(uid):
            await self.show_admin_panel(msg, uid=uid)
            await self.main_menu(msg)
        elif self.is_owner2(uid):
            await self.show_admin_panel(msg, uid=uid)
            await self.main_menu(msg)
        elif self.is_admin(uid):
            await self.show_admin_panel(msg, uid=uid)
        else:
            await self.main_menu(msg)

    async def _cleanup_user_data(self, uid):
        gids_to_remove = [gid for gid, g in self.data["groups"].items() if g.get("added_by") == uid]
        for gid in gids_to_remove:
            del self.data["groups"][gid]
        for u_id in self.data["users"]:
            sg = self.data["users"][u_id].get("selected_groups", [])
            self.data["users"][u_id]["selected_groups"] = [g for g in sg if g not in gids_to_remove]
        sids_to_remove = [sid for sid, s in self.data["schedules"].items() if s.get("created_by") == uid]
        for sid in sids_to_remove:
            del self.data["schedules"][sid]
        tids_to_remove = [tid for tid, t in self.data["templates"].items() if t.get("created_by") == uid]
        for tid in tids_to_remove:
            media_field = self.data["templates"][tid].get("media")
            if media_field:
                try:
                    if isinstance(media_field, list):
                        for m in media_field:
                            if isinstance(m, str) and m.startswith("media:"):
                                self.delete_media_blob(m[6:])
                    elif isinstance(media_field, str) and media_field.startswith("media:"):
                        self.delete_media_blob(media_field[6:])
                except:
                    pass
            del self.data["templates"][tid]
        self.data["users"][uid]["auto_post_active"] = False
        self.data["users"][uid]["grace_period_started"] = None
        self.data["users"][uid]["grace_cleanup_done"] = True
        self.save_data()
        try:
            await self.app.bot.send_message(
                chat_id=int(uid),
                text=(
                    "⚠️ <b>تنبيه: تم حذف بياناتك تلقائياً</b>\n\n"
                    "مرّ يومان على انتهاء اشتراكك/ميزتك دون تجديد، لذا تم:\n"
                    "🗑 حذف مجموعاتك المضافة\n"
                    "🗑 حذف جداولك الزمنية\n"
                    "🗑 حذف كليشاتك\n\n"
                    "✅ جلستك لا تزال متصلة.\n\n"
                    "💡 عند تجديد الاشتراك، ستحتاج إعادة إضافة المجموعات والكليشات."
                ),
                parse_mode="HTML"
            )
        except:
            pass

    async def bg_loop(self):
        while True:
            try:
                now_time = datetime.now()
                for uid, u in list(self.data["users"].items()):
                    
                    bot_mode = self.data.get("bot_mode", "paid")

                    if bot_mode == "invite":
                        u_fresh = self.data["users"].get(uid, {})
                        _notify_map = [
                            ("_notify_main_expired",    "🔓 النشر التلقائي",  "unlock_main_feature"),
                            ("_notify_group_expired",   "💬 ردود المجموعات", "unlock_group_replies"),
                            ("_notify_private_expired", "📢 الرد الخاص",       "unlock_private_reply"),
                        ]
                        for flag, feat_name, feat_cb in _notify_map:
                            if u_fresh.get(flag):
                                self.data["users"][uid][flag] = False
                                self.save_data()
                                try:
                                    pts = u_fresh.get("points", 0)
                                    kbd = InlineKeyboardMarkup([[
                                        InlineKeyboardButton("🔓 فعّل مجدداً", callback_data=feat_cb),
                                        InlineKeyboardButton("🎁 اكسب نقاط",  callback_data="referral_panel")
                                    ]])
                                    await self.app.bot.send_message(
                                        chat_id=int(uid),
                                        text=(
                                            f"⏰ <b>انتهت مدة ميزة {feat_name}</b>\n\n"
                                            f"لقد انتهى تفعيل هذه الميزة التي حصلت عليها بنقاطك.\n"
                                            f"💰 <b>رصيدك الحالي:</b> {pts} نقطة\n\n"
                                            f"يمكنك إعادة التفعيل أو دعوة أصدقاء لكسب المزيد من النقاط."
                                        ),
                                        parse_mode="HTML",
                                        reply_markup=kbd
                                    )
                                except Exception as e:
                                    logger.error(f"Expiry notify failed for {uid}: {e}")

                    if not self.is_owner(uid):
                        if bot_mode == "invite" and self.is_invite_mode_user(uid):
                            self.reset_expired_features(uid)
                            u = self.data["users"].get(uid, {})

                            if not u.get("main_feature_unlocked", False):
                                if u.get("auto_post_active"):
                                    self.data["users"][uid]["auto_post_active"] = False
                                    self.save_data()
                                if not self.data["users"][uid].get("grace_cleanup_done"):
                                    if not self.data["users"][uid].get("grace_period_started"):
                                        self.data["users"][uid]["grace_period_started"] = now_time.isoformat()
                                        self.save_data()
                                    else:
                                        try:
                                            gp_start = datetime.fromisoformat(self.data["users"][uid]["grace_period_started"])
                                            if (now_time - gp_start).total_seconds() >= 2 * 86400:
                                                await self._cleanup_user_data(uid)
                                        except:
                                            pass
                                continue
                        if bot_mode == "paid":
                            sub_end_str = u.get("subscription_end")
                            has_valid_sub = False
                            is_expired = False
                            
                            if sub_end_str:
                                try:
                                    if now_time > datetime.fromisoformat(sub_end_str):
                                        is_expired = True
                                    else:
                                        has_valid_sub = True
                                except:
                                    pass
                            
                            if not has_valid_sub:
                                if u.get("auto_post_active"):
                                    self.data["users"][uid]["auto_post_active"] = False
                                    self.save_data()

                                if is_expired and not self.data["users"][uid].get("grace_cleanup_done"):
                                    if not self.data["users"][uid].get("grace_period_started"):
                                        self.data["users"][uid]["grace_period_started"] = now_time.isoformat()
                                        self.save_data()
                                    else:
                                        try:
                                            gp_start = datetime.fromisoformat(self.data["users"][uid]["grace_period_started"])
                                            if (now_time - gp_start).total_seconds() >= 2 * 86400:
                                                await self._cleanup_user_data(uid)
                                        except:
                                            pass

                                if is_expired and not u.get("expired_notified", False):
                                    self.data["users"][uid]["expired_notified"] = True
                                    self.save_data()
                                    
                                    try:
                                        username = u.get("username", "بدون معرف")
                                        await self.app.bot.send_message(
                                            chat_id=OWNER_ID,
                                            text=f"⚠️ <b>تنبيه: انتهاء اشتراك!</b>\n\nالمشترك: @{username}\nالآيدي: <code>{uid}</code>\n\nلقد انتهى اشتراكه للتو. تم إيقاف النشر التلقائي بنجاح (مع بقاء جلسته متصلة).",
                                            parse_mode="HTML"
                                        )
                                    except Exception as e:
                                        pass
                                        
                                    try:
                                        kb = InlineKeyboardMarkup([[InlineKeyboardButton("اشتراك", url=DEV_URL)]])
                                        await self.app.bot.send_message(
                                            chat_id=int(uid),
                                            text="⏳ <b>انتهى اشتراكك!</b>\n\nلقد انتهى وقت اشتراكك وتم إيقاف النشر التلقائي.\n(جلستك لا تزال متصلة في البوت ولن يتم تسجيل الخروج).\n\n🚀 يرجى تجديد الاشتراك لاستئناف النشر والعودة للعمل مباشرة.",
                                            parse_mode="HTML",
                                            reply_markup=kb
                                        )
                                    except Exception as e:
                                        pass

                                continue 
                    
                    
                    if u.get("auto_post_active") and not self.is_owner(uid):
                        last_fsub_check_str = u.get("last_fsub_check", "2000-01-01T00:00:00")
                        try:
                            last_fsub_check = datetime.fromisoformat(last_fsub_check_str)
                        except:
                            last_fsub_check = datetime.min
                        
                        
                        if (now_time - last_fsub_check).total_seconds() > 3600:
                            passed, unjoined = await self.check_force_subs(self.app.bot, uid)
                            self.data["users"][uid]["last_fsub_check"] = now_time.isoformat()
                            self.save_data()
                            
                            if not passed:
                                
                                self.data["users"][uid]["auto_post_active"] = False
                                self.save_data()
                                
                                kb = []
                                for ch in unjoined:
                                    kb.append([InlineKeyboardButton(ch['name'], url=ch['url'])])
                                kb.append([InlineKeyboardButton("🔄 تحقق من الاشتراك", callback_data="check_fsub")])
                                
                                try:
                                    await self.app.bot.send_message(
                                        chat_id=int(uid),
                                        text="⚠️ <b>تنبيه: تم إيقاف النشر التلقائي!</b>\n\nلقد غادرت إحدى قنوات الاشتراك الإجباري، أو تم إضافة قناة جديدة للمشتركين.\nيجب عليك الاشتراك لتتمكن من إكمال النشر التلقائي:",
                                        reply_markup=InlineKeyboardMarkup(kb),
                                        parse_mode="HTML"
                                    )
                                except Exception as e:
                                    pass
                                continue
                    

                    if not u.get("telethon_connected"):
                        continue
                    
                    is_connected = False
                    if uid in self.clients and self.clients[uid].is_connected():
                        is_connected = True
                    
                    if not is_connected:
                        try:
                            await asyncio.wait_for(self.start_telethon_client(uid), timeout=30.0)
                        except Exception as e:
                            pass
                        continue
                    
                    self.data["users"][uid]["last_session_check"] = now_time.isoformat()
                    self.save_data()
                    
                    if u.get("auto_post_active") and uid in self.clients:
                        if not self.data.get("maintenance_mode", False):
                            await self.process_groups_posting(uid)
                
                await asyncio.sleep(5)
            except Exception as e:
                import traceback
                print(f"[bg_loop] خطأ غير متوقع: {type(e).__name__}: {e}\n{traceback.format_exc()}")
                await asyncio.sleep(5)

    async def process_groups_posting(self, uid):
        flood_until = self.flood_wait_until.get(uid)
        if flood_until and datetime.now() < flood_until:
            return  
        elif flood_until:
            del self.flood_wait_until[uid]  

        user_data = self.data["users"].get(uid, {})
        selected = user_data.get("selected_groups", [])
        
        if selected:
            groups = {gid: g for gid, g in self.data["groups"].items() if g.get("added_by") == uid and gid in selected}
        else:
            groups = {gid: g for gid, g in self.data["groups"].items() if g.get("added_by") == uid}
        
        if not groups:
            print(f"[posting] المستخدم {uid}: لا توجد مجموعات مضافة أو مختارة")
            return
        
        general_schedules = {k:v for k,v in self.data["schedules"].items() if v.get("created_by") == uid}
        general_schedule = list(general_schedules.values())[0] if general_schedules else None
        
        now = datetime.now()
        due_groups = []
        
        async with self._schedules_lock:
            for gid, group in groups.items():
                custom_sched = group.get("custom_schedule")
                sched_to_use = custom_sched if custom_sched else general_schedule
                
                if not sched_to_use:
                    continue
                
                last_run_str = group.get("last_run", "2000-01-01T00:00:00")
                last_run = datetime.fromisoformat(last_run_str)
                interval = sched_to_use["interval_seconds"]
                random_delay = random.randint(3, 10) 
                total_interval = interval + random_delay
                
                if (now - last_run).total_seconds() >= total_interval:
                    if gid not in self.running_schedules:
                        self.running_schedules.add(gid)
                        due_groups.append((gid, group))
        
        if due_groups:
            print(f"[posting] المستخدم {uid}: {len(due_groups)} مجموعة حان وقت نشرها")
            asyncio.create_task(self._process_user_batch(uid, due_groups))

    async def _process_user_batch(self, uid, due_groups):
        failed_groups = []
        
        for gid, group in due_groups:
            if not self.data["users"].get(uid, {}).get("auto_post_active"):
                async with self._schedules_lock:
                    self.running_schedules.discard(gid)
                continue
            try:
                success = await self._safe_post_to_group(uid, gid, group)
                
                if success:
                    if gid in self.data.get("groups", {}):
                        self.data["groups"][gid]["last_run"] = datetime.now().isoformat()
                        self.save_data()
                    async with self._schedules_lock:
                        self.running_schedules.discard(gid)
                else:
                    failed_groups.append((gid, group))
            except Exception as e:
                async with self._schedules_lock:
                    self.running_schedules.discard(gid)
            
            await asyncio.sleep(1)
            
        if failed_groups:
            await asyncio.sleep(3)
            for gid, group in failed_groups:
                if not self.data["users"].get(uid, {}).get("auto_post_active"):
                    async with self._schedules_lock:
                        self.running_schedules.discard(gid)
                    continue
                try:
                    success = await self._safe_post_to_group(uid, gid, group)
                    
                    if success:
                        if gid in self.data.get("groups", {}):
                            self.data["groups"][gid]["last_run"] = datetime.now().isoformat()
                            self.save_data()
                except Exception as e:
                    pass
                finally:
                    async with self._schedules_lock:
                        self.running_schedules.discard(gid)
                await asyncio.sleep(1)

    async def _safe_post_to_group(self, uid, gid, group):
        success = False
        try:
            await asyncio.wait_for(self.do_post_to_single_group(uid, group), timeout=180.0)
            success = True
            print(f"[posting] ✅ نشر ناجح للمستخدم {uid} في المجموعة {gid}")
        except asyncio.TimeoutError:
            print(f"[posting] ⏰ انتهى الوقت للمستخدم {uid} في المجموعة {gid}")
            success = True
        except SlowModeWaitError as e:
            wait_secs = getattr(e, 'seconds', 60)
            print(f"[posting] 🐢 SlowMode للمستخدم {uid} في المجموعة {gid} — انتظار {wait_secs} ثانية")
            success = True
        except FloodWaitError as e:
            wait_seconds = e.seconds + random.randint(5, 15)
            resume_time = datetime.now() + timedelta(seconds=wait_seconds)
            self.flood_wait_until[uid] = resume_time
            logger.warning(f"FloodWait for user {uid}: waiting {wait_seconds} seconds (original {e.seconds}s)")
            await asyncio.sleep(wait_seconds)
            
            formatted_time = resume_time.strftime('%Y-%m-%d %H:%M:%S')
            print(f"🚫 [حظر مؤقت - FloodWait] تيليجرام يطلب التوقف للحساب {uid}!")
            print(f"⏳ مدة الانتظار المطلوبة: {wait_seconds} ثانية.")
            print(f"✅ سيعاود الحساب النشر تلقائياً في تمام الساعة: {formatted_time}\n" + "-"*40)
        except UnauthorizedError:
            self.data["users"][uid]["telethon_connected"] = False
            self.data["users"][uid]["telethon_session"] = None
            self.data["users"][uid]["auto_post_active"] = False
            if uid in self.clients:
                try:
                    await self.clients[uid].disconnect()
                except Exception as e:
                    logger.debug(f"Error disconnecting client {uid}: {e}")
                del self.clients[uid]
            self.save_data()
            print(f"🚫 [إنهاء الجلسة] الحساب {uid} قام بتسجيل الخروج من تطبيق تليجرام الرسمي. تم إيقاف النشر وحذف الجلسة الميتة.")
        except Exception as e:
            print(f"[posting] ❌ خطأ في النشر للمستخدم {uid}: {type(e).__name__}: {e}")
        
        return success

    async def do_post_to_single_group(self, uid, group):
        try:
            client = self.clients.get(uid)
            if not client or not client.is_connected():
                print(f"[posting] الكلاينت غير متصل للمستخدم {uid}")
                return
            
            templates = [v for v in self.data["templates"].values() if v.get("created_by") == uid]
            if not templates:
                print(f"[posting] لا توجد كليشات للمستخدم {uid}")
                return
            
            target_raw = group.get("target")
            target_id = target_raw
            
            if isinstance(target_raw, str):
                if target_raw.lstrip('-').isdigit():
                    target_id = int(target_raw)
            
            if isinstance(target_id, int) and target_id > 0:
                target_id = int(f"-100{target_id}")
            
            print(f"[posting] محاولة النشر للمستخدم {uid} في المجموعة target={target_id}")
            try:
                entity = await client.get_entity(target_id)
            except Exception as e:
                print(f"[posting] فشل الحصول على المجموعة {target_id} للمستخدم {uid}: {e}")
                raise e
            
            if isinstance(entity, User):
                return
            
            for index, template in enumerate(templates):
                if index > 0:
                    await asyncio.sleep(10) 
                
                try:
                    await client(SetTypingRequest(entity, SendMessageTypingAction()))
                    await asyncio.sleep(random.uniform(2, 5))
                except Exception as e:
                    pass
                
                media_field = template.get("media")
                content_field = template.get("content", "")
                content_field = self.vary_content(content_field)
                
                def _make_photo_bio(blob):
                    bio = io.BytesIO(blob)
                    bio.name = "image.jpg"
                    return bio

                if isinstance(media_field, list) and len(media_field) > 0:
                    media_to_send = []
                    for m in media_field:
                        if isinstance(m, str) and m.startswith("media:"):
                            blob = self.get_media_blob(m[6:])
                            if blob:
                                media_to_send.append(_make_photo_bio(blob))
                        elif isinstance(m, str):
                            media_to_send.append(m)
                    if media_to_send:
                        try:
                            await client.send_file(entity, media_to_send, caption=humanize_text(content_field), force_document=False)
                        except FloodWaitError as e:
                            raise e
                        except ChatWriteForbiddenError as e:
                            raise e
                        except ForbiddenError as e:
                            print(f"[posting] ⚠️ المجموعة {entity} تمنع إرسال الميديا ({e}), إرسال نص فقط")
                            if content_field:
                                await client.send_message(entity, humanize_text(content_field))
                        except Exception as e:
                            raise e
                elif media_field:
                    file_to_send = None
                    if isinstance(media_field, str) and media_field.startswith("media:"):
                        blob = self.get_media_blob(media_field[6:])
                        if blob:
                            file_to_send = _make_photo_bio(blob)
                    elif isinstance(media_field, str):
                        file_to_send = media_field
                    if file_to_send is not None:
                        try:
                            await client.send_file(entity, file_to_send, caption=content_field, force_document=False)
                        except FloodWaitError as e:
                            raise e
                        except ChatWriteForbiddenError as e:
                            raise e
                        except ForbiddenError as e:
                            print(f"[posting] ⚠️ المجموعة {entity} تمنع إرسال الميديا ({e}), إرسال نص فقط")
                            if content_field:
                                await client.send_message(entity, humanize_text(content_field))
                        except Exception as e:
                            raise e
                else:
                    if content_field:
                        try:
                            await client.send_message(entity, humanize_text(content_field))
                        except FloodWaitError as e:
                            raise e
                        except ChatWriteForbiddenError as e:
                            raise e
                        except Exception as e:
                            raise e
                            
        except FloodWaitError as e:
            raise e
        except Exception as e:
            raise e

    async def show_buy_extra_template(self, source, uid, pts, cost):
        needed = cost - pts
        if pts >= cost:
            txt = (
                f"📝 <b>خانة كليشة إضافية</b>\n\n"
                f"💰 نقاطك الحالية: <b>{pts}</b>\n"
                f"🎯 تكلفة الخانة: <b>{cost} نقطة</b>\n\n"
                f"✅ لديك نقاط كافية! اضغط لفتح خانة كليشة جديدة."
            )
            kb = [
                [InlineKeyboardButton(f"🔓 فتح خانة كليشة ({cost} نقطة)", callback_data="buy_extra_template_slot")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="menu_templates")],
            ]
        else:
            txt = (
                f"📝 <b>خانة كليشة إضافية</b>\n\n"
                f"💰 نقاطك الحالية: <b>{pts}</b>\n"
                f"🎯 تكلفة الخانة: <b>{cost} نقطة</b>\n"
                f"⚠️ تحتاج: <b>{needed} نقطة إضافية</b>\n\n"
                f"📤 ادعُ أصدقاءك عبر رابط الدعوة لكسب النقاط!"
            )
            kb = [
                [InlineKeyboardButton("🔗 رابط الدعوة", callback_data="referral_panel")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="menu_templates")],
            ]
        await self.show(source, txt, InlineKeyboardMarkup(kb))

    async def show_locked_feature_msg(self, source, uid):
        user_data = self.data["users"].get(uid, {})
        inv = self.data.get("invite_settings", {})
        pts = user_data.get("points", 0)
        cost_main = inv.get("points_to_unlock_main", 10)

        if pts >= cost_main:
            txt = (
                f"🔒 <b>فتح النشر التلقائي</b>\n\n"
                f"<b>نقاطك:</b> {pts}  |  <b>المطلوب:</b> {cost_main}\n\n"
                f"✅ <b>نقاطك كافية، اضغط للفتح!</b>"
            )
            kb = [
                [InlineKeyboardButton(f"🔓 فتح الآن ({cost_main} نقطة)", callback_data="unlock_main_feature")],
                [InlineKeyboardButton("🔗 رابط الدعوة", callback_data="referral_panel")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")],
            ]
        else:
            needed = cost_main - pts
            txt = (
                f"🔒 <b>فتح النشر التلقائي</b>\n\n"
                f"<b>نقاطك:</b> {pts}  |  <b>المطلوب:</b> {cost_main}\n"
                f"<b>تحتاج:</b> {needed} نقطة إضافية"
            )
            kb = [
                [InlineKeyboardButton("🔗 رابط الدعوة", callback_data="referral_panel")],
                [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")],
            ]

        await self.show(source, txt, InlineKeyboardMarkup(kb))

    async def show_invite_unlock_screen(self, source, uid):
        user_data = self.data["users"].get(uid, {})
        inv = self.data.get("invite_settings", {})
        pts = user_data.get("points", 0)
        cost_main = inv.get("points_to_unlock_main", 10)
        refs = user_data.get("referral_count", 0)
        pts_per_ref = inv.get("points_per_referral", 5)

        bot_info = await self.app.bot.get_me()
        bot_username = bot_info.username
        ref_link = f"https://t.me/{bot_username}?start=ref_{uid}"

        txt = (
            f"👋 <b>مرحباً بك في نظام رابط الدعوة!</b>\n\n"
            f"💰 نقاطك الحالية: <b>{pts}</b>\n"
            f"👥 دعوات موثقة: <b>{refs}</b>\n"
            f"🎯 نقاط لكل دعوة: <b>{pts_per_ref}</b>\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🔓 <b>لاستخدام البوت تحتاج:</b>\n"
            f"🔹 <b>الميزة الرئيسية:</b> {cost_main} نقطة\n"
            f"  (تشمل: إضافة حساب، كليشة، مجموعات، نشر تلقائي)\n\n"
            f"📤 <b>رابط دعوتك الخاص:</b>\n"
            f"<code>{ref_link}</code>\n\n"
            f"شارك الرابط مع أصدقائك وكسب نقاط لفتح الميزات!"
        )

        kb = []
        if pts >= cost_main:
            kb.append([InlineKeyboardButton(f"🔓 فتح الميزة الرئيسية ({cost_main} نقطة)", callback_data="unlock_main_feature")])
        else:
            needed = cost_main - pts
            kb.append([InlineKeyboardButton(f"⏳ تحتاج {needed} نقطة إضافية للفتح", callback_data="referral_panel_locked")])
        kb.append([InlineKeyboardButton("🔗 عرض تفاصيل الدعوات", callback_data="referral_panel")])
        kb.append([InlineKeyboardButton("📋 القائمة الرئيسية", callback_data="main_menu")])

        if hasattr(source, 'edit_message_text'):
            try:
                await source.edit_message_text(txt, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))
                return
            except:
                pass
        await source.reply_text(txt, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

    async def show_invite_link_panel(self, source, uid):
        user_data = self.data["users"].get(uid, {})
        inv = self.data.get("invite_settings", {})
        pts = user_data.get("points", 0)
        refs = user_data.get("referral_count", 0)
        pts_per_ref = inv.get("points_per_referral", 5)
        cost_main = inv.get("points_to_unlock_main", 10)
        cost_group = inv.get("points_to_unlock_group_replies", 5)
        cost_private = inv.get("points_to_unlock_private_reply", 5)

        bot_info = await self.app.bot.get_me()
        bot_username = bot_info.username
        ref_link = f"https://t.me/{bot_username}?start=ref_{uid}"

        main_status = "✅ مفتوح" if user_data.get("main_feature_unlocked") else f"🔒 يحتاج {cost_main} نقطة"
        group_status = "✅ مفتوح" if user_data.get("group_replies_unlocked") else f"🔒 يحتاج {cost_group} نقطة"
        private_status = "✅ مفتوح" if user_data.get("private_reply_unlocked") else f"🔒 يحتاج {cost_private} نقطة"

        txt = (
            f"🔗 <b>لوحة الدعوة الخاصة بك</b>\n\n"
            f"💰 رصيد النقاط: <b>{pts}</b>\n"
            f"👥 إجمالي الدعوات: <b>{refs}</b>\n"
            f"🎯 نقاط لكل دعوة: <b>{pts_per_ref}</b>\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🔓 <b>حالة الميزات:</b>\n"
            f"🔹 الميزة الرئيسية: {main_status}\n"
            f"🔹 ردود المجموعات: {group_status}\n"
            f"🔹 الرد الخاص: {private_status}\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📤 <b>رابط دعوتك:</b>\n"
            f"<code>{ref_link}</code>"
        )

        kb = []
        if not user_data.get("main_feature_unlocked") and pts >= cost_main:
            kb.append([InlineKeyboardButton(f"🔓 فتح الميزة الرئيسية ({cost_main} نقطة)", callback_data="unlock_main_feature")])
        if user_data.get("main_feature_unlocked") and not user_data.get("group_replies_unlocked") and pts >= cost_group:
            kb.append([InlineKeyboardButton(f"🔓 فتح ردود المجموعات ({cost_group} نقطة)", callback_data="unlock_group_replies")])
        if user_data.get("main_feature_unlocked") and not user_data.get("private_reply_unlocked") and pts >= cost_private:
            kb.append([InlineKeyboardButton(f"🔓 فتح الرد الخاص ({cost_private} نقطة)", callback_data="unlock_private_reply")])
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")])

        await self.show(source, txt, InlineKeyboardMarkup(kb))

    async def do_unlock_main_feature(self, q, uid):
        user_data = self.data["users"].get(uid, {})
        if user_data.get("main_feature_unlocked"):
            await q.answer("✅ الميزة الرئيسية مفتوحة مسبقاً!", show_alert=True)
            await self.main_menu(q)
            return
        inv = self.data.get("invite_settings", {})
        cost = inv.get("points_to_unlock_main", 10)
        pts = user_data.get("points", 0)
        if pts < cost:
            await q.answer(f"❌ لا تملك نقاطاً كافية! تحتاج {cost} نقطة وعندك {pts}.", show_alert=True)
            return
        self.data["users"][uid]["points"] = pts - cost
        self.data["users"][uid]["main_feature_unlocked"] = True
        duration_days = inv.get("main_feature_duration_days", 0)
        if duration_days > 0:
            exp_dt = datetime.now() + timedelta(days=duration_days)
            self.data["users"][uid]["main_feature_expires"] = exp_dt.isoformat()
            exp_str = f"\n⏳ صالحة حتى: <b>{exp_dt.strftime('%Y-%m-%d %H:%M')}</b>"
        else:
            self.data["users"][uid]["main_feature_expires"] = None
            exp_str = "\n⏳ الصلاحية: <b>دائمة</b>"
        self.data["users"][uid]["grace_period_started"] = None
        self.data["users"][uid]["grace_cleanup_done"] = False
        self.save_data()
        new_pts = pts - cost
        congrats = (
            "🎉 <b>مبروك! تم فتح الميزة الرئيسية بنجاح!</b>\n\n"
            "✅ الآن يمكنك استخدام جميع مزايا البوت:\n"
            "• ربط حسابك وإضافة المجموعات\n"
            "• تفعيل النشر التلقائي\n"
            "• إنشاء الكليشات والجداول الزمنية\n\n"
            f"💰 النقاط المخصومة: <b>{cost} نقطة</b>\n"
            f"📊 رصيدك الحالي: <b>{new_pts} نقطة</b>"
            f"{exp_str}"
        )
        await self.show(q, congrats, InlineKeyboardMarkup([[InlineKeyboardButton("🚀 ابدأ الآن", callback_data="main_menu")]]))

    async def do_unlock_group_replies(self, q, uid):
        user_data = self.data["users"].get(uid, {})
        if not user_data.get("main_feature_unlocked"):
            await q.answer("❌ يجب فتح الميزة الرئيسية أولاً!", show_alert=True)
            return
        if user_data.get("group_replies_unlocked"):
            await q.answer("✅ ردود المجموعات مفتوحة مسبقاً!", show_alert=True)
            await self.view_group_replies(q)
            return
        inv = self.data.get("invite_settings", {})
        cost = inv.get("points_to_unlock_group_replies", 5)
        pts = user_data.get("points", 0)
        if pts < cost:
            await q.answer(f"❌ لا تملك نقاطاً كافية! تحتاج {cost} نقطة وعندك {pts}.", show_alert=True)
            return
        self.data["users"][uid]["points"] = pts - cost
        self.data["users"][uid]["group_replies_unlocked"] = True
        duration_days = inv.get("group_replies_duration_days", 0)
        if duration_days > 0:
            exp_dt = datetime.now() + timedelta(days=duration_days)
            self.data["users"][uid]["group_replies_expires"] = exp_dt.isoformat()
            exp_str = f"\n⏳ صالحة حتى: <b>{exp_dt.strftime('%Y-%m-%d %H:%M')}</b>"
        else:
            self.data["users"][uid]["group_replies_expires"] = None
            exp_str = "\n⏳ الصلاحية: <b>دائمة</b>"
        self.save_data()
        new_pts = pts - cost
        congrats = (
            "🎉 <b>مبروك! تم فتح ميزة ردود المجموعات بنجاح!</b>\n\n"
            "✅ الآن يمكنك إعداد ردود تلقائية على رسائل المجموعات\n"
            "بناءً على كلمات مفتاحية محددة.\n\n"
            f"💰 النقاط المخصومة: <b>{cost} نقطة</b>\n"
            f"📊 رصيدك الحالي: <b>{new_pts} نقطة</b>"
            f"{exp_str}"
        )
        await self.show(q, congrats, InlineKeyboardMarkup([[InlineKeyboardButton("💬 إعداد الردود الآن", callback_data="menu_group_replies")]]))

    async def do_unlock_private_reply(self, q, uid):
        user_data = self.data["users"].get(uid, {})
        if not user_data.get("main_feature_unlocked"):
            await q.answer("❌ يجب فتح الميزة الرئيسية أولاً!", show_alert=True)
            return
        if user_data.get("private_reply_unlocked"):
            await q.answer("✅ الرد الخاص مفتوح مسبقاً!", show_alert=True)
            await self.view_general_reply(q)
            return
        inv = self.data.get("invite_settings", {})
        cost = inv.get("points_to_unlock_private_reply", 5)
        pts = user_data.get("points", 0)
        if pts < cost:
            await q.answer(f"❌ لا تملك نقاطاً كافية! تحتاج {cost} نقطة وعندك {pts}.", show_alert=True)
            return
        self.data["users"][uid]["points"] = pts - cost
        self.data["users"][uid]["private_reply_unlocked"] = True
        duration_days = inv.get("private_reply_duration_days", 0)
        if duration_days > 0:
            exp_dt = datetime.now() + timedelta(days=duration_days)
            self.data["users"][uid]["private_reply_expires"] = exp_dt.isoformat()
            exp_str = f"\n⏳ صالحة حتى: <b>{exp_dt.strftime('%Y-%m-%d %H:%M')}</b>"
        else:
            self.data["users"][uid]["private_reply_expires"] = None
            exp_str = "\n⏳ الصلاحية: <b>دائمة</b>"
        self.save_data()
        new_pts = pts - cost
        congrats = (
            "🎉 <b>مبروك! تم فتح ميزة الرد الخاص بنجاح!</b>\n\n"
            "✅ الآن يمكنك إعداد رسالة ترحيب تلقائية\n"
            "ترسلها للمستخدمين الذين يراسلونك خاصةً.\n\n"
            f"💰 النقاط المخصومة: <b>{cost} نقطة</b>\n"
            f"📊 رصيدك الحالي: <b>{new_pts} نقطة</b>"
            f"{exp_str}"
        )
        await self.show(q, congrats, InlineKeyboardMarkup([[InlineKeyboardButton("📢 إعداد الرد الخاص الآن", callback_data="menu_general_reply")]]))

    def _remaining_label(self, expires_str):
        if not expires_str:
            return "دائمة ♾️"
        try:
            exp = datetime.fromisoformat(expires_str)
            rem = exp - datetime.now()
            if rem.total_seconds() <= 0:
                return "منتهية ❌"
            s = int(rem.total_seconds())
            if s < 60:
                return f"{s} ثانية"
            d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
            if d > 0:
                return f"{d} يوم" + (f" و {h} ساعة" if h else "")
            if h > 0:
                return f"{h} ساعة" + (f" و {m} دقيقة" if m else "")
            return f"{m} دقيقة"
        except:
            return "—"

    def _dur_label(self, days):
        if not days or days == 0:
            return "دائمة ♾️"
        if days < 1 / 24:
            minutes = round(days * 1440)
            return f"{minutes} دقيقة"
        if days < 1:
            hours = round(days * 24)
            return f"{hours} ساعة"
        d = int(days) if days == int(days) else round(days, 2)
        return f"{d} يوم"

    async def show_admin_invite_settings(self, source):
        inv = self.data.get("invite_settings", {})
        pts_ref = inv.get("points_per_referral", 5)
        pts_main = inv.get("points_to_unlock_main", 10)
        pts_group = inv.get("points_to_unlock_group_replies", 5)
        pts_private = inv.get("points_to_unlock_private_reply", 5)
        pts_extra_tmpl = inv.get("points_per_extra_template", 5)
        dur_main = inv.get("main_feature_duration_days", 0)
        dur_group = inv.get("group_replies_duration_days", 0)
        dur_private = inv.get("private_reply_duration_days", 0)
        gift_enabled = inv.get("daily_gift_enabled", False)
        gift_pts = inv.get("daily_gift_points", 5)
        gift_interval = inv.get("daily_gift_interval_hours", 24)
        bot_mode = self.data.get("bot_mode", "paid")
        mode_label = "🟡 نظام الدعوة" if bot_mode == "invite" else ("🟢 مجاني" if bot_mode == "free" else "🔴 مدفوع")

        invite_users_count = sum(
            1 for u_id, u_data in self.data["users"].items()
            if str(u_id) != str(OWNER_ID) and self.is_invite_mode_user(u_id)
        )
        unlocked_count = sum(
            1 for u_id, u_data in self.data["users"].items()
            if str(u_id) != str(OWNER_ID) and self.is_invite_mode_user(u_id) and u_data.get("main_feature_unlocked")
        )

        gift_status = "✅ مفعّلة" if gift_enabled else "❌ معطّلة"
        txt = (
            f"📣 <b>إعدادات نظام الدعوة</b>\n"
            f"وضع البوت: {mode_label}\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"⚙️ <b>إعدادات النقاط الحالية:</b>\n"
            f"🎯 نقاط لكل دعوة: <b>{pts_ref}</b>\n"
            f"🔓 نقاط لفتح الميزة الرئيسية: <b>{pts_main}</b>\n"
            f"💬 نقاط لفتح ردود المجموعات: <b>{pts_group}</b>\n"
            f"📢 نقاط لفتح الرد الخاص: <b>{pts_private}</b>\n"
            f"📝 نقاط لخانة كليشة إضافية: <b>{pts_extra_tmpl}</b>\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"⏳ <b>مدة صلاحية الميزات بعد الفتح:</b>\n"
            f"🔓 الميزة الرئيسية: <b>{self._dur_label(dur_main)}</b>\n"
            f"💬 ردود المجموعات: <b>{self._dur_label(dur_group)}</b>\n"
            f"📢 الرد الخاص: <b>{self._dur_label(dur_private)}</b>\n\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"🎁 <b>الهدية اليومية:</b> {gift_status}\n"
            f"💰 النقاط لكل هدية: <b>{gift_pts}</b>\n"
            f"⏰ فترة الانتظار: <b>{gift_interval} ساعة</b>\n\n"
            f"📊 <b>إحصائيات:</b>\n"
            f"👥 مستخدمو نظام الدعوة: <b>{invite_users_count}</b>\n"
            f"✅ منهم أتموا الفتح: <b>{unlocked_count}</b>"
        )

        kb = [
            [InlineKeyboardButton("🎯 تعديل نقاط الدعوة", callback_data="admin_invite_set_points_ref")],
            [InlineKeyboardButton("🔓 نقاط فتح الميزة الرئيسية", callback_data="admin_invite_set_points_main")],
            [InlineKeyboardButton("💬 نقاط فتح ردود المجموعات", callback_data="admin_invite_set_points_group")],
            [InlineKeyboardButton("📢 نقاط فتح الرد الخاص", callback_data="admin_invite_set_points_private")],
            [InlineKeyboardButton("📝 نقاط خانة كليشة إضافية", callback_data="admin_invite_set_points_extra_tmpl")],
            [InlineKeyboardButton("⏳ مدة صلاحية الميزة الرئيسية", callback_data="admin_invite_set_dur_main")],
            [InlineKeyboardButton("⏳ مدة صلاحية ردود المجموعات", callback_data="admin_invite_set_dur_group")],
            [InlineKeyboardButton("⏳ مدة صلاحية الرد الخاص", callback_data="admin_invite_set_dur_private")],
            [InlineKeyboardButton("💰 إعطاء/خصم نقاط لمستخدم", callback_data="admin_invite_give_points")],
            [InlineKeyboardButton("🗑️ إزالة نقاط ومميزات مستخدم", callback_data="admin_invite_reset_user")],
            [InlineKeyboardButton("🎁 إعدادات الهدية اليومية", callback_data="admin_daily_gift_settings")],
            [InlineKeyboardButton("🔙 رجوع للوحة الإدارة", callback_data="admin_panel")]
        ]

        await self.show(source, txt, InlineKeyboardMarkup(kb))

    def _start_gift_countdown(self, uid: str, chat_id: int, message_id: int, next_gift_time: datetime):
        old_task = self._gift_countdowns.get(uid)
        if old_task and not old_task.done():
            old_task.cancel()
        task = asyncio.create_task(
            self._run_gift_countdown(uid, chat_id, message_id, next_gift_time)
        )
        self._gift_countdowns[uid] = task

    async def _run_gift_countdown(self, uid: str, chat_id: int, message_id: int, next_gift_time: datetime):
        try:
            while True:
                await asyncio.sleep(1)
                now = datetime.now()
                remaining = (next_gift_time - now).total_seconds()
                inv = self.data.get("invite_settings", {})
                curr_pts = self.data["users"].get(uid, {}).get("points", 0)
                gift_pts = inv.get("daily_gift_points", 5)
                interval_hours = inv.get("daily_gift_interval_hours", 24)
                if remaining <= 0:
                    txt = (
                        f"🎁 <b>الهدية اليومية</b>\n\n"
                        f"━━━━━━━━━━━━━━━━\n"
                        f"🎯 <b>هديتك بانتظارك!</b>\n"
                        f"━━━━━━━━━━━━━━━━\n\n"
                        f"🪙 المكافأة: <b>{gift_pts} نقطة</b> مجاناً\n"
                        f"🔁 تُجدَّد كل <b>{interval_hours} ساعة</b>\n"
                        f"💰 رصيدك: <b>{curr_pts} نقطة</b>\n\n"
                        f"👇 اضغط لاستلام هديتك الآن"
                    )
                    kb = InlineKeyboardMarkup([
                        [InlineKeyboardButton("🎁 احصل على الهدية", callback_data="claim_daily_gift")],
                        [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
                    ])
                    try:
                        await self.app.bot.edit_message_text(
                            chat_id=chat_id, message_id=message_id,
                            text=txt, parse_mode="HTML", reply_markup=kb
                        )
                    except:
                        pass
                    break
                r = int(remaining)
                h = r // 3600
                m = (r % 3600) // 60
                s = r % 60
                txt = (
                    f"🎁 <b>الهدية اليومية</b>\n\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"⏳ <b>استلمت هديتك بالفعل!</b>\n"
                    f"━━━━━━━━━━━━━━━━\n\n"
                    f"🕐 <b>الوقت المتبقي للهدية القادمة:</b>\n\n"
                    f"<b>⌛  {h:02d} : {m:02d} : {s:02d}  </b>\n\n"
                    f"💰 رصيدك الحالي: <b>{curr_pts} نقطة</b>"
                )
                kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔙 رجوع", callback_data="main_menu")]
                ])
                try:
                    await self.app.bot.edit_message_text(
                        chat_id=chat_id, message_id=message_id,
                        text=txt, parse_mode="HTML", reply_markup=kb
                    )
                except Exception:
                    break
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"gift_countdown error: {e}")

    async def show_admin_daily_gift_settings(self, source):
        inv = self.data.get("invite_settings", {})
        gift_enabled = inv.get("daily_gift_enabled", False)
        gift_pts = inv.get("daily_gift_points", 5)
        gift_interval = inv.get("daily_gift_interval_hours", 24)
        toggle_lbl = "🔴 تعطيل الهدية" if gift_enabled else "🟢 تفعيل الهدية"
        status_lbl = "✅ مفعّلة" if gift_enabled else "❌ معطّلة"
        txt = (
            f"🎁 <b>إعدادات الهدية اليومية</b>\n\n"
            f"الحالة: <b>{status_lbl}</b>\n"
            f"💰 النقاط لكل هدية: <b>{gift_pts} نقطة</b>\n"
            f"⏰ فترة الانتظار: <b>{gift_interval} ساعة</b>\n\n"
            f"عند التفعيل، يظهر زر «🎁 هدية يومية» في لوحة المستخدم\n"
            f"ويحصل على <b>{gift_pts} نقطة</b> كل <b>{gift_interval} ساعة</b>."
        )
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(toggle_lbl, callback_data="admin_daily_gift_toggle")],
            [InlineKeyboardButton("💰 تعديل النقاط", callback_data="admin_daily_gift_set_pts"),
             InlineKeyboardButton("⏰ تعديل الفترة", callback_data="admin_daily_gift_set_interval")],
            [InlineKeyboardButton("🔙 رجوع", callback_data="admin_invite_settings")]
        ])
        await self.show(source, txt, kb)

    def run(self):
        self.app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    print("==================================================")
    print(f"🚀 تم تشغيل {SOURCE_NAME} (الإصدار {VERSION}) بنجاح!")
    print(f"👨‍💻 المطور: @{DEV_USERNAME}")
    print(f"🔗 رابط المطور: {DEV_URL}")
    print("==================================================")
    bot = TelegramBot()
    bot.run()