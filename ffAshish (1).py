# ASHISH bot source code
import asyncio
import os
import sqlite3
import logging
import time
import aiohttp
import hmac
import hashlib
from datetime import datetime
from typing import Optional, List, Tuple, Dict, Any
import base64
import json
import html
import threading

from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
    InlineKeyboardMarkup,
    InlineKeyboardButton as _AiogramButton,
    CallbackQuery,
    Message,
    ErrorEvent,
    BufferedInputFile,
)

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter


_btn_cache: Dict[str, Any] = {"raw": None, "map": {}}


def _button_name_map() -> Dict[str, str]:
    raw = get_setting("button_names", "")
    if raw != _btn_cache["raw"]:
        try:
            data = json.loads(raw) if raw else {}
            _btn_cache["map"] = data if isinstance(data, dict) else {}
        except Exception:
            _btn_cache["map"] = {}
        _btn_cache["raw"] = raw
    return _btn_cache["map"]


def InlineKeyboardButton(text: str = "", **kwargs):
    """Every button in the bot goes through here, so a name the admin changed shows up everywhere."""
    return _AiogramButton(text=_button_name_map().get(text) or text, **kwargs)

# ==============================================================================
# 1. BOT CONFIGURATION & CONSTANTS
# ==============================================================================
BOT_TOKEN = os.getenv("9244046444:AAH12HWstWqazPg3EkJJ37GxRjnia1kiITo", "....").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required. Set a NEW token from BotFather.")
BOT_USERNAME = ".."
# Apna Telegram numeric ID yahan daalo (ya host ke env variable ADMIN_ID me set karo)
ADMIN_ID = int(os.getenv("7097654045", "........"))
ADMIN_CONTACT = "@ANMOLX92"

# --- Sukisu UPI Gateway (instant unique-amount payments) ---
# Only the default URL lives here. API key, expiry, min/max and on/off are set
# from the admin panel (Admin > Payment Gateway Setup) and stored in the database.
DEFAULT_SUKISU_URL = "https://t.me/STARKNETWORKCHANNEL"

# Buttons that carry a price or package name: the admin edits the template, {price}/{package} are filled in.
DYN_BUTTONS: Dict[str, Tuple[str, str]] = {
    "buy": ("Buy {package} - {price}", "🛒 Package buy button"),
    "pay_wallet": ("👛 PAY FROM WALLET — {price}", "👛 Checkout: wallet button"),
    "pay_upi": ("📱 PAY WITH UPI QR — {price}", "📱 Checkout: UPI QR button"),
}


def dyn_button_text(key: str, **values: str) -> str:
    template = get_setting(f"btnd_{key}", "") or DYN_BUTTONS[key][0]
    for name, value in values.items():
        template = template.replace("{" + name + "}", str(value))
    return template


HTTP_TIMEOUT = 25  # seconds for outgoing HTTP calls

USDT_TO_INR = 90.0
VIP_DISCOUNT_PERCENTAGE = 10.0
VIP_PRICE_INR = 1000.0

WELCOME_STICKER_ID = "CAACAgIAAxkBAAEU-WZmH_..."  # Replace with your sticker ID

FIXED_CATEGORIES = ["ANDROID NON ROOT PANEL", "ANDROID ROOT PANEL", "PC PANEL"]

# ==============================================================================
# 2. DEFAULT EMOJIS
# ==============================================================================
DEFAULT_EMOJIS = {
    "product_store": "🛒",
    "profile": "👤",
    "add_balance": "💎",
    "history": "📜",
    "support": "🆘",
    "store_title": "🛍️",
    "back": "⬅️",
    "upi": "📱",
    "tutorial": "📖",
    "telegram": "✈️",
    "whatsapp": "💬",
    "welcome": "🚀",
    "vip": "👑",
    "category_android_non_root": "📱",
    "category_android_root": "🔓",
    "category_pc": "💻",
    "grid_id": "🆔",
    "name": "📛",
    "account_level": "📊",
    "regular_user": "👤",
    "wallet": "💳",
    "current_balance": "💵",
    "global_stats": "📈",
    "total_orders": "📦",
    "total_spent": "💎",
    "joined_grid": "📅",
    "info_icon": "ℹ️",
    "check_icon": "✅",
    "checkbox_icon": "☑️",
    "shield_icon": "🔐",
    "money_icon": "🪙",
    "redeem_icon": "🎟️",
    "wallet_left": "👛",
    "wallet_right": "👛",
    "point_down": "👇",
    "binance": "🪙",
}

# Ek hi folder ke saare bots ek database share karte hain; log har bot ka alag.
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_BOT_ID = os.getenv("BOT_TOKEN", "").strip().split(":")[0] or "9142279238"
_BOT_ID = "".join(c for c in _BOT_ID if c.isdigit()) or "default"
DB_PATH = os.getenv("DB_PATH") or os.path.join(_BASE_DIR, "shared_data.db")
LOG_PATH = os.path.join(_BASE_DIR, f"bot_{_BOT_ID}.log")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.FileHandler(LOG_PATH), logging.StreamHandler()],
)
logger = logging.getLogger(__name__)

try:
    from aiogram.client.session.aiohttp import AiohttpSession

    _tg_session = AiohttpSession(limit=200, timeout=60)  # bigger pool: many users at once do not queue up
except Exception:  # older library: fall back to the default session
    _tg_session = None
bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode="HTML"),
    **({"session": _tg_session} if _tg_session is not None else {}),
)
dp = Dispatcher()

# Shared HTTP session (created on first use) – avoids opening a new TCP connection per API call
_http_session: Optional[aiohttp.ClientSession] = None


async def get_http_session() -> aiohttp.ClientSession:
    global _http_session
    if _http_session is None or _http_session.closed:
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
        _http_session = aiohttp.ClientSession(timeout=timeout)
    return _http_session


def fmt_curr(amount: float) -> str:
    return f"₹{amount:,.2f}"


def safe_float(val, default=0.0):
    """Safely convert a value to float, return default if fails."""
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


# ==============================================================================
# 3. SUKISU GATEWAY CLIENT
# ==============================================================================
sg_logger = logging.getLogger("sukisu_gateway")

# Problems the admin must know about (adminq.py sends ONE alert per code / 30 min).
ADMIN_ALERT_CODES = {
    "invalid_api_key",
    "gmail_not_connected",
    "account_suspended",
    "insufficient_credits",
    "network_error",
    "gateway_error",
    "not_configured",
}

# Friendly text shown to the customer (never the raw gateway message).
_CUSTOMER_MESSAGES = {
    "invalid_amount": "Amount sahi nahi hai. Dusra amount try karein.",
    "order_id_conflict": "Ye order already open hai. Thodi der baad try karein.",
    "slots_full": "Abhi bahut zyada payments chal rahe hain. 1 minute baad try karein.",
    "order_not_found": "Order nahi mila.",
}
_DEFAULT_CUSTOMER_MESSAGE = "UPI gateway is temporarily unavailable. Please try again later."


class GatewayError(Exception):
    def __init__(
        self, code: str = "gateway_error", message: str = "Gateway error", status: Optional[int] = None
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def customer_message(self) -> str:
        return _CUSTOMER_MESSAGES.get(self.code, _DEFAULT_CUSTOMER_MESSAGE)


class SukisuGateway:
    def __init__(self, base_url: str, api_key: str, timeout: int = 15):
        self.base_url = (base_url or "").strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._timeout = aiohttp.ClientTimeout(total=timeout)

    # ------------------------------------------------------------------
    async def _request(
        self, method: str, path: str, json_body: Optional[dict] = None, params: Optional[dict] = None
    ) -> Dict[str, Any]:
        if not self.base_url or not self._api_key:
            raise GatewayError("not_configured", "Gateway URL or API key is not set in the admin panel.")

        url = f"{self.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            session = await get_http_session()
            async with session.request(
                method, url, json=json_body, params=params, headers=headers, timeout=self._timeout
            ) as resp:
                status = resp.status
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = None
        except Exception as e:  # timeouts, DNS, connection refused, SSL ...
            sg_logger.warning("Gateway network error on %s %s: %s", method, path, type(e).__name__)
            raise GatewayError("network_error", f"Could not reach the gateway ({type(e).__name__}).")

        if status >= 400 or (isinstance(data, dict) and isinstance(data.get("error"), dict)):
            err = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), dict) else {}
            code = str(err.get("code") or "")
            message = str(err.get("message") or f"Gateway returned HTTP {status}")
            if not code:
                if status in (401, 403):
                    code = "invalid_api_key"
                elif status == 404:
                    code = "order_not_found"
                else:
                    code = "gateway_error"
            sg_logger.warning("Gateway error on %s %s: %s (HTTP %s)", method, path, code, status)
            raise GatewayError(code, message, status)

        if not isinstance(data, dict):
            raise GatewayError("gateway_error", "Gateway sent an unreadable response.", status)
        return data

    # ------------------------------------------------------------------
    async def create_order(
        self,
        amount: float,
        order_id: str,
        expires_in: int = 300,
        metadata: Optional[dict] = None,
        webhook_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            "amount": amount,
            "order_id": str(order_id)[:64],
            "expires_in": max(120, min(3600, int(expires_in))),
        }
        if metadata:
            body["metadata"] = metadata
        if webhook_url:
            body["webhook_url"] = webhook_url
        return await self._request("POST", "/orders", json_body=body)

    async def get_order(self, order_ref: str) -> Dict[str, Any]:
        """order_ref = gateway id (ord_xxx) or your own order_id."""
        res = await self._request("GET", f"/orders/{order_ref}")
        # adminq.py reads res["utr"]; if the gateway nests payment details, lift it up.
        if not res.get("utr"):
            for key in ("payment", "payment_details", "paid"):
                nested = res.get(key)
                if isinstance(nested, dict) and nested.get("utr"):
                    res["utr"] = nested["utr"]
                    break
        return res

    async def cancel_order(self, order_ref: str) -> Dict[str, Any]:
        return await self._request("POST", f"/orders/{order_ref}/cancel")

    async def account(self) -> Dict[str, Any]:
        return await self._request("GET", "/account")


# ==============================================================================
# 4. DATABASE FUNCTIONS
# ==============================================================================
# --- Fast SQLite helpers (single shared connection + settings cache) ---
_db_conn: Optional[sqlite3.Connection] = None
_settings_cache: Dict[str, str] = {}
_settings_cache_loaded = False
_db_lock = threading.RLock()


def _get_db() -> sqlite3.Connection:
    """Reuse one SQLite connection (WAL) for speed. Thread-safe enough for aiogram polling."""
    global _db_conn
    if _db_conn is None:
        _db_conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
        _db_conn.execute("PRAGMA journal_mode=WAL")
        _db_conn.execute("PRAGMA synchronous=NORMAL")
        _db_conn.execute("PRAGMA temp_store=MEMORY")
        _db_conn.execute("PRAGMA cache_size=-8000")  # ~8MB page cache
        _db_conn.execute("PRAGMA busy_timeout=10000")
        _db_conn.execute("PRAGMA mmap_size=134217728")
        _db_conn.execute("PRAGMA wal_autocheckpoint=1000")
        _db_conn.row_factory = None
    return _db_conn


def db_query(
    query: str, params: tuple = (), fetchone: bool = False, fetchall: bool = False, commit: bool = True
) -> Any:
    # Serialize access to the shared SQLite connection across async handlers.
    with _db_lock:
        conn = _get_db()
        try:
            c = conn.cursor()
            c.execute(query, params)
            if fetchone:
                res = c.fetchone()
            elif fetchall:
                res = c.fetchall()
            else:
                res = None
            if commit:
                conn.commit()
            return res
        except Exception as e:
            logger.exception("DB operation failed (%s)", type(e).__name__)
            try:
                conn.rollback()
            except Exception:
                pass
            return None


def _load_settings_cache() -> None:
    global _settings_cache, _settings_cache_loaded
    rows = db_query("SELECT key, value FROM settings", fetchall=True, commit=False) or []
    _settings_cache = {r[0]: (r[1] if r[1] is not None else "") for r in rows}
    _settings_cache_loaded = True


def get_setting(key: str, default: str = "") -> str:
    global _settings_cache_loaded
    if not _settings_cache_loaded:
        try:
            _load_settings_cache()
        except Exception:
            _settings_cache_loaded = False
    return _settings_cache.get(key) or default


def set_setting(key: str, value: str) -> None:
    db_query("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    _settings_cache[key] = value


def delete_setting(key: str) -> None:
    db_query("DELETE FROM settings WHERE key=?", (key,))
    _settings_cache.pop(key, None)


_log_buffer: List[Tuple[int, str, str, str]] = []
_log_flusher_running = False


def flush_activity_logs() -> None:
    """Write all buffered activity rows in ONE transaction."""
    global _log_buffer
    if not _log_buffer:
        return
    rows, _log_buffer = _log_buffer, []
    with _db_lock:
        try:
            conn = _get_db()
            conn.executemany(
                "INSERT INTO activity_logs (user_id, action, details, timestamp) VALUES (?, ?, ?, ?)", rows
            )
            conn.commit()
        except Exception as e:
            logger.error(f"Failed to flush activity logs: {e}")


async def activity_log_flusher() -> None:
    global _log_flusher_running
    _log_flusher_running = True
    try:
        while True:
            await asyncio.sleep(2)
            flush_activity_logs()
    finally:
        _log_flusher_running = False
        flush_activity_logs()


def log_activity(user_id: int, action: str, details: str = "") -> None:
    try:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _log_buffer.append((user_id, action, details, timestamp))
        if not _log_flusher_running or len(_log_buffer) > 200:
            flush_activity_logs()
    except Exception as e:
        logger.error(f"Failed to log activity: {e}")


def get_emoji(slot: str, default_id: str = None) -> str:
    """Return a normal Unicode emoji for the given slot (no premium/custom emojis)."""
    stored = get_setting(f"emoji_{slot}", "")
    # Prefer stored value only if it looks like a real emoji (not a numeric premium ID)
    if stored and not stored.isdigit():
        return stored
    return default_id or DEFAULT_EMOJIS.get(slot, "✨")


# ==============================================================================
# 5. TEXT TEMPLATES
# ==============================================================================
UI_TEXTS = {
    "start_menu": (
        "{store_title}<b> 𝐏𝐀𝐍𝐄𝐋 𝐒𝐓𝐎𝐑𝐄</b>{store_title}\n\n"
        "{product_store} 𝐏𝐫𝐨𝐝𝐮𝐜𝐭 𝐒𝐭𝐨𝐫𝐞  : 𝗮𝗹𝗹 𝗸𝗲𝘆𝘀 𝗣𝘂𝗿𝗰𝗵𝗮𝘀𝗲  & 𝗶𝗻𝘀𝘁𝗮𝗻𝘁𝗹𝘆 𝗱𝗲𝗹𝗶𝘃𝗲𝗿𝘆\n"
        "{profile} 𝗠𝘆 𝗽𝗿𝗼𝗳𝗶𝗹𝗲 : 𝗰𝗵𝗲𝗰𝗸 𝘆𝗼𝘂𝗿 𝗮𝗰𝗰𝗼𝘂𝗻𝘁 𝗶𝗻𝗳𝗼𝗿𝗺𝗮𝘁𝗶𝗼𝗻\n"
        "{add_balance} 𝗔𝗱𝗱 𝗯𝗮𝗹𝗮𝗻𝗰𝗲 : 𝗱𝗲𝗽𝗼𝘀𝗶𝘁𝗲 𝗯𝗮𝗹𝗮𝗻𝗰𝗲 & 𝘀𝗲𝗰𝘂𝗿𝗲 𝘀𝗲𝗿𝘃𝗶𝗰𝗲\n"
        "{history} 𝗔𝗹𝗹 𝗵𝗶𝘀𝘁𝗼𝗿𝘆 : 𝗰𝗵𝗲𝗰𝗸 𝗮𝗹𝗹 𝗽𝘂𝗿𝗰𝗵𝗮𝘀𝗲 𝗵𝗶𝘀𝘁𝗼𝗿𝘆\n"
        "{tutorial} 𝗧𝘂𝘁𝗼𝗿𝗶𝗮𝗹 : 𝘃𝗶𝗲𝘄 𝘁𝘂𝘁𝗼𝗿𝗶𝗮𝗹 & 𝘄𝗼𝗿𝗸 𝘁𝗵𝗶𝘀 𝗯𝗼𝘁\n"
        "{support} 𝗦𝘂𝗽𝗽𝗼𝗿𝘁 : 𝗯𝗼𝘁 𝗽𝗿𝗼𝗯𝗹𝗲𝗺 𝘀𝗼𝗹𝘃𝗲𝗱 𝗳𝗼𝗿 𝘀𝘂𝗽𝗽𝗼𝗿𝘁 𝗮𝗱𝗺𝗶𝗻\n"
    ),
    "vip_menu": (
        "👑✨ <b>𝓥𝓘𝓟 𝓜𝓔𝓜𝓑𝓔𝓡𝓢𝓗𝓘𝓟 𝓒𝓛𝓤𝓑</b> ✨💎\n"
        "🟨━━━━━━━━━━━━━━🟪\n"
        "<blockquote>👑 <b>𝓥𝓘𝓟 𝓑𝓔𝓝𝓔𝓕𝓘𝓣𝓢</b>\n"
        "🏷 Flat {vip_discount}% off on ALL products\n"
        "🚀 Priority Support\n"
        "🎁 Exclusive VIP-only giveaways\n"
        "♾ Lifetime access, ek baar ka payment</blockquote>\n"
        "<blockquote>💰👑 <b>𝓥𝓘𝓟 𝓟𝓡𝓘𝓒𝓔</b>  <code>₹{vip_price}</code> (Lifetime)\n"
        "🏆 <b>𝓨𝓸𝓾𝓻 𝓢𝓣𝓐𝓣𝓤𝓢</b>  {vip_status}</blockquote>"
    ),
    "shop_panels": (
        "{product_store} <b><u>SELECT PRODUCT PANEL</u></b>\n━━━━━━━━━━━━━━━━━━\n\n"
        "{point_down} <b>Choose a panel to view its packages:</b>"
    ),
    "shop_names": (
        "{product_store} <b><u>{category} PANELS</u></b>\n━━━━━━━━━━━━━━━━━━\n\n"
        "{point_down} <b>Choose a panel name:</b>"
    ),
    "shop_packages_footer": "{point_down} <b>Select package below to instantly purchase:</b>",
    "checkout": (
        "📋 <b>CHECKOUT SUMMARY</b>\n━━━━━━━━━━━━━━━━━━\n"
        "➤ 📦 <b>Product:</b> {product}\n"
        "➤ 🛒 <b>Quantity:</b> {quantity}\n"
        "➤ 💰 <b>Price:</b> {price}\n\n"
        "💰 <b>Final Total:</b> {total}\n"
        "👛 <b>Current Balance:</b> {balance}\n\n"
        "👇 <b>Pick how you want to pay:</b>\n"
        "Wallet balance se ya UPI QR scan karke — dono option neeche hain."
    ),
    "purchase_footer": "<i>For any issues or guide, tap Support or contact: {contact}</i>",
    "tutorial": (
        "{tutorial} <b><u>— TUTORIALS & GUIDE —</u></b> {tutorial}\n\n"
        "1️⃣ Navigate to <b>Product Store</b>\n"
        "2️⃣ Choose your desired Panel and Package validity.\n"
        "3️⃣ Pay with Wallet or scan the UPI QR.\n"
        "4️⃣ The Key and Installation APK link will be instantly provided."
    ),
    "support": (
        "{telegram}{whatsapp} <b><u>— PREMIUM SUPPORT CENTER —</u></b>\n\n"
        "Contact us via Telegram or WhatsApp for instant help, or open a support ticket for admin assistance."
    ),
    "add_balance_menu": (
        "{add_balance} <b>ADD BALANCE</b> {info_icon}\n\n"
        "{info_icon} Select your preferred payment method. {check_icon}\n\n"
        "┣ {upi} UPI — Fast Indian payments {checkbox_icon}\n"
        ""
        "{shield_icon} Payments are verified securely. {check_icon}"
    ),
}


# Every customer-facing text the admin can edit: key -> (label, placeholders it understands, sample values)
TEXT_META: Dict[str, Tuple[str, str, Dict[str, str]]] = {
    "start_menu": ("🏠 Start / Main menu text", "", {}),
    "shop_panels": ("🛒 Shop: select panel screen", "", {}),
    "shop_names": ("🛒 Shop: choose panel name screen", "{category}", {"category": "ANDROID PANEL"}),
    "shop_packages_footer": ("🛒 Shop: line under packages", "", {}),
    "checkout": (
        "📋 Checkout summary",
        "{product} {quantity} {price} {total} {balance}",
        {"product": "1 HOUR", "quantity": "1", "price": "₹10.00", "total": "₹10.00", "balance": "₹0.00"},
    ),
    "purchase_footer": ("✅ After purchase: help line", "{contact}", {"contact": "@support"}),
    "tutorial": ("📖 Tutorials screen", "", {}),
    "support": ("🆘 Support screen", "", {}),
    "vip_menu": ("👑 VIP menu", "{vip_discount} {vip_price} {vip_status}", {"vip_discount": "10", "vip_price": "1000", "vip_status": "Regular"}),
    "add_balance_menu": ("💰 Add Balance screen", "", {}),
}


def get_ui_text(key: str, **kwargs) -> str:
    template = get_setting(f"ui_{key}", UI_TEXTS.get(key, ""))

    emoji_map = {
        "{store_title}": get_emoji("store_title"),
        "{product_store}": get_emoji("product_store"),
        "{profile}": get_emoji("profile"),
        "{add_balance}": get_emoji("add_balance"),
        "{history}": get_emoji("history"),
        "{tutorial}": get_emoji("tutorial"),
        "{support}": get_emoji("support"),
        "{telegram}": get_emoji("telegram"),
        "{whatsapp}": get_emoji("whatsapp"),
        "{upi}": get_emoji("upi"),
        "{binance}": get_emoji("binance"),
        "{info_icon}": get_emoji("info_icon"),
        "{check_icon}": get_emoji("check_icon"),
        "{checkbox_icon}": get_emoji("checkbox_icon"),
        "{shield_icon}": get_emoji("shield_icon"),
        "{money_icon}": get_emoji("money_icon"),
        "{redeem_icon}": get_emoji("redeem_icon"),
        "{wallet_left}": get_emoji("wallet_left"),
        "{wallet_right}": get_emoji("wallet_right"),
        "{point_down}": get_emoji("point_down"),
    }
    for placeholder, emoji_tag in emoji_map.items():
        template = template.replace(placeholder, emoji_tag)

    # Plain {name} replacement: an admin typing a stray "{" can never crash the bot.
    for name, value in kwargs.items():
        template = template.replace("{" + name + "}", str(value))
    return template


# ==============================================================================
# 6. DATABASE INITIALISATION & MIGRATION
# ==============================================================================
def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, 
            phone TEXT, 
            first_name TEXT, 
            username TEXT,
            balance REAL DEFAULT 0.0, 
            account_type TEXT DEFAULT 'Regular', 
            orders_count INTEGER DEFAULT 0, 
            spent REAL DEFAULT 0.0, 
            last_spin TEXT, 
            joined_date TEXT,
            is_reseller INTEGER DEFAULT 0,   -- legacy column: kept so SELECT * positions match old databases
            reseller_since TEXT,             -- legacy column, unused
            total_saved REAL DEFAULT 0.0,
            is_banned INTEGER DEFAULT 0,
            warnings INTEGER DEFAULT 0,
            is_vip INTEGER DEFAULT 0,
            vip_since TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT, 
            category TEXT, 
            panel_name TEXT DEFAULT '',
            name TEXT, 
            price_inr REAL, 
            reseller_price REAL DEFAULT 0.0,  -- legacy column: kept for SELECT * positions, unused
            stock INTEGER, 
            apk_link TEXT, 
            validity TEXT DEFAULT 'Lifetime', 
            device_limit TEXT DEFAULT '1 Device',
            is_active INTEGER DEFAULT 1
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS product_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT, 
            product_id INTEGER, 
            key_text TEXT, 
            is_used INTEGER DEFAULT 0
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT, 
            user_id INTEGER, 
            product_name TEXT, 
            price_paid REAL, 
            delivered_key TEXT, 
            purchase_date TEXT,
            source TEXT DEFAULT 'LOCAL',
            api_order_id TEXT DEFAULT ''
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT, 
            user_id INTEGER, 
            message TEXT, 
            status TEXT DEFAULT 'Open',
            created_at TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, 
            value TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS coupons (
            code TEXT PRIMARY KEY, 
            amount REAL, 
            uses_left INTEGER
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS redeemed (
            user_id INTEGER, 
            code TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            order_id TEXT PRIMARY KEY, 
            user_id INTEGER, 
            amount_inr REAL, 
            status TEXT, 
            timestamp INTEGER,
            qr_url TEXT,
            upi_id TEXT,
            expires_at INTEGER
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS crypto_txns (
            txid TEXT PRIMARY KEY, 
            user_id INTEGER, 
            amount_usdt REAL, 
            timestamp INTEGER
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS spin_rewards (
            id INTEGER PRIMARY KEY AUTOINCREMENT, 
            amount REAL
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            action TEXT,
            details TEXT,
            timestamp TEXT
        )
    """)

    migrations = [
        "ALTER TABLE users ADD COLUMN is_vip INTEGER DEFAULT 0",
        "ALTER TABLE users ADD COLUMN vip_since TEXT",
        "ALTER TABLE products ADD COLUMN is_active INTEGER DEFAULT 1",
        "ALTER TABLE tickets ADD COLUMN created_at TEXT",
        "ALTER TABLE users ADD COLUMN is_banned INTEGER DEFAULT 0",
        "ALTER TABLE users ADD COLUMN warnings INTEGER DEFAULT 0",
        "ALTER TABLE products ADD COLUMN panel_name TEXT DEFAULT ''",
        "ALTER TABLE transactions ADD COLUMN qr_url TEXT",
        "ALTER TABLE transactions ADD COLUMN upi_id TEXT",
        "ALTER TABLE transactions ADD COLUMN expires_at INTEGER",
        "ALTER TABLE transactions ADD COLUMN exact_amount REAL",
        "ALTER TABLE transactions ADD COLUMN chat_msg_id INTEGER",
        "ALTER TABLE orders ADD COLUMN source TEXT DEFAULT 'LOCAL'",
        "ALTER TABLE transactions ADD COLUMN product_id INTEGER",
        "ALTER TABLE transactions ADD COLUMN bot_id TEXT",
    ]
    for mig in migrations:
        try:
            c.execute(mig)
        except sqlite3.OperationalError:
            pass

    # Performance indexes (IF NOT EXISTS is safe to re-run)
    for idx_sql in [
        "CREATE INDEX IF NOT EXISTS idx_products_cat_active ON products(category, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_products_panel ON products(panel_name, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_product_keys_unused ON product_keys(product_id, is_used)",
        "CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_activity_user ON activity_logs(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_tx_user_status ON transactions(user_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_tx_status ON transactions(status)",
        "CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)",
        "CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status)",
        "CREATE INDEX IF NOT EXISTS idx_activity_user ON activity_logs(user_id)",
    ]:
        try:
            c.execute(idx_sql)
        except sqlite3.OperationalError:
            pass

    default_settings = [
        ("bot_status", "ON"),
        ("how_to_video", "None"),
        ("binance_api", ""),
        ("binance_secret", ""),
        ("binance_address", ""),
        ("vip_status", "OFF"),
        ("migration_done", "0"),
        ("support_telegram", "https://t.me/YourSupport"),
        ("support_whatsapp", "https://wa.me/YourNumber"),
        ("ui_start_menu", UI_TEXTS["start_menu"]),
        ("ui_vip_menu", UI_TEXTS["vip_menu"]),
        ("ui_add_balance_menu", UI_TEXTS["add_balance_menu"]),
    ]
    for slot, emoji_id in DEFAULT_EMOJIS.items():
        default_settings.append((f"emoji_{slot}", emoji_id))

    for key, val in default_settings:
        c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, val))

    conn.commit()
    conn.close()

    # Removed feature settings are intentionally ignored by the UI.
    # Their old database values may remain, but no button or handler exposes them.


def migrate_categories() -> None:
    done = get_setting("migration_done", "0")

    # Remove legacy Ludo Spin / Download Files settings from existing databases
    db_query(
        "DELETE FROM settings WHERE key IN ('emoji_ludo_spin', 'emoji_download', 'ui_download_files', 'ui_lucky_dice_result', 'all_files_link', 'spin_status', 'daily_spin_limit', 'emoji_referral')"
    )

    if done == "1":
        return

    # Fix any corrupted price columns (one-time cleanup)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    products = c.execute("SELECT id, price_inr FROM products").fetchall()
    for prod in products:
        pid = prod[0]
        for col in ["price_inr"]:
            val = prod[1]
            if val is None or val == "":
                new_val = 0.0
            else:
                try:
                    new_val = float(val)
                except (ValueError, TypeError):
                    new_val = 0.0
            c.execute(f"UPDATE products SET {col}=? WHERE id=?", (new_val, pid))
    conn.commit()
    conn.close()
    logger.info("Fixed any non-numeric price columns.")

    logger.info("Running category migration...")

    mapping = {
        "android non root panel": "ANDROID NON ROOT PANEL",
        "android root panel": "ANDROID ROOT PANEL",
        "pc panel": "PC PANEL",
    }
    for old, new in mapping.items():
        db_query("UPDATE products SET category = ? WHERE LOWER(category) = ?", (new, old))

    db_query(
        "UPDATE products SET category = 'ANDROID NON ROOT PANEL' WHERE LOWER(category) NOT IN (?, ?, ?)",
        ("android non root panel", "android root panel", "pc panel"),
    )

    set_setting("migration_done", "1")
    logger.info("Category migration complete.")


# ==============================================================================
# 7. MIDDLEWARES & SECURITY
# ==============================================================================
_answered_callbacks: set = set()
_background_tasks: set = set()


async def _safe_callback_answer(call: CallbackQuery, *args, **kwargs) -> None:
    """Answer a callback only once (Telegram ignores a second answer, so alerts must go first)."""
    if call.id in _answered_callbacks:
        return
    _answered_callbacks.add(call.id)
    try:
        await call.answer(*args, **kwargs)
    except Exception as exc:
        logger.debug("Callback answer skipped (%s)", type(exc).__name__)


def run_in_background(coro) -> None:
    """Run slow side work (admin notifications) without making the customer wait."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def show_screen(call: CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    """Edit the current screen. A QR photo message cannot be edited into text, so send a new one."""
    if call.message.photo:
        await call.message.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


def cb(data: str) -> str:
    """Telegram rejects a whole keyboard if callback_data is over 64 bytes."""
    return data.encode("utf-8")[:64].decode("utf-8", "ignore")


_user_flag_cache: Dict[int, Tuple[float, int, bool]] = {}


def invalidate_user_cache(user_id: int) -> None:
    _user_flag_cache.pop(user_id, None)


def _user_flags(user_id: int) -> Tuple[int, bool]:
    """(is_banned, has_phone), cached for 30 seconds."""
    now = time.time()
    hit = _user_flag_cache.get(user_id)
    if hit and now - hit[0] < 30:
        return hit[1], hit[2]
    row = db_query("SELECT is_banned, phone FROM users WHERE user_id=?", (user_id,), fetchone=True)
    banned = int(row[0] or 0) if row else 0
    has_phone = bool(row and row[1])
    if len(_user_flag_cache) > 5000:
        _user_flag_cache.clear()
    _user_flag_cache[user_id] = (now, banned, has_phone)
    return banned, has_phone


class GlobalSecurityMiddleware(BaseMiddleware):
    """Security checks; deliberately no global throttle that silently drops button clicks."""

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)
        user_id = user.id
        if user_id != ADMIN_ID:
            banned_flag, has_phone = _user_flags(user_id)
            if banned_flag == 1:
                if isinstance(event, Message):
                    await event.answer(
                        "🚫 <b>ACCESS DENIED</b>\nYou have been banned from using this bot.",
                        parse_mode="HTML",
                    )
                elif isinstance(event, CallbackQuery):
                    await event.answer("🚫 Access denied.", show_alert=True)
                return
            if get_setting("bot_status", "ON") == "OFF":
                if isinstance(event, Message):
                    await event.answer(
                        "⚠️ <b>Store Maintenance</b>\nPlease check back later.", parse_mode="HTML"
                    )
                elif isinstance(event, CallbackQuery):
                    await event.answer("⚠️ Bot is currently under maintenance.", show_alert=True)
                return
            if get_setting("phone_verify", "OFF") == "ON":
                if not has_phone:
                    is_start = isinstance(event, Message) and (event.text or "").startswith("/start")
                    is_contact = isinstance(event, Message) and event.contact is not None
                    if not (is_start or is_contact):
                        if isinstance(event, Message):
                            await event.answer(
                                PHONE_VERIFY_TEXT, reply_markup=contact_kb(), parse_mode="HTML"
                            )
                        elif isinstance(event, CallbackQuery):
                            await event.answer("📱 Pehle /start karke number verify karein.", show_alert=True)
                        return
        if not isinstance(event, CallbackQuery):
            return await handler(event, data)
        try:
            return await handler(event, data)
        finally:
            # Stops the button spinner if the handler did not answer itself.
            await _safe_callback_answer(event)
            _answered_callbacks.discard(event.id)


dp.message.middleware(GlobalSecurityMiddleware())
dp.callback_query.middleware(GlobalSecurityMiddleware())


# ==============================================================================
# 8. FSM STATES
# ==============================================================================
class UserStates(StatesGroup):
    wait_for_ticket = State()
    wait_for_redeem = State()
    wait_for_crypto_txid = State()
    custom_amount_input = State()


class AdminStates(StatesGroup):
    add_prod_category = State()
    add_prod_panel_name = State()
    add_prod_name = State()
    add_prod_validity = State()
    add_prod_device_limit = State()
    add_prod_price = State()
    add_prod_apk = State()
    add_prod_keys = State()
    # Quick-add another duration under an existing panel
    add_duration_pick_panel = State()

    edit_prod_field = State()
    wait_for_new_value = State()
    wait_for_add_keys = State()
    wait_for_delete_key = State()

    broadcast_msg = State()
    add_coupon_code = State()
    add_coupon_amount = State()
    add_coupon_uses = State()

    # Payment Gateway (Sukisu) state
    wait_for_sukisu_key = State()
    wait_for_sukisu_url = State()
    wait_for_sukisu_expiry = State()
    wait_for_sukisu_minmax = State()

    # Binance states
    wait_menu_label = State()
    wait_btn_name = State()
    wait_new_category = State()
    wait_for_binance_api = State()
    wait_for_binance_secret = State()
    wait_for_binance_address = State()

    ticket_reply_msg = State()
    manage_target_user = State()
    wait_for_add_money = State()
    wait_for_minus_money = State()
    wait_for_warning = State()

    wait_for_howto_video = State()

    edit_ui_text = State()
    confirm_ban = State()

    wait_for_support_telegram = State()
    wait_for_support_whatsapp = State()
    wait_for_category_emoji = State()
    wait_for_panel_emoji_id = State()
    wait_for_emoji_slot = State()


# ==============================================================================
# 9. KEYBOARDS
# ==============================================================================
def get_category_emoji(category: str) -> str:
    # Prefer admin-set normal emoji for this category
    stored = get_setting(f"cat_emoji_{category}", "")
    if stored and not stored.isdigit():
        return stored
    slot_map = {
        "ANDROID NON ROOT PANEL": "category_android_non_root",
        "ANDROID ROOT PANEL": "category_android_root",
        "PC PANEL": "category_pc",
    }
    slot = slot_map.get(category)
    if slot:
        return get_emoji(slot)
    return "📦"


def get_panel_emoji(panel_name: str) -> str:
    stored = get_setting(f"panel_emoji_{panel_name}", "")
    # Only use stored value if it is a normal emoji (not a numeric premium ID)
    if stored and not stored.isdigit():
        return stored
    return get_emoji("product_store")


PHONE_VERIFY_TEXT = (
    "📱 <b>NUMBER VERIFICATION</b>\n━━━━━━━━━━━━━━━━━━\n"
    "Bot use karne ke liye apna number verify karein.\n"
    "Neeche <b>📱 Verify Contact</b> button dabayein."
)


def contact_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Verify Contact", request_contact=True)]],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Neeche button dabakar number verify karein",
    )


# Main menu buttons the admin can rename / show / hide: key -> (default label, callback, default ON?)
MENU_BUTTONS: Dict[str, Tuple[str, str, bool]] = {
    "shop": ("🛒 Product Store", "menu_shop", True),
    "profile": ("👤 My Profile", "menu_profile", True),
    "add_balance": ("💰 Add Balance", "menu_add_balance", False),
    "how_to": ("📖 Tutorials", "menu_how_to", True),
    "support": ("🆘 Support", "menu_support", True),
}


def menu_btn_on(key: str) -> bool:
    return get_setting(f"mb_{key}_on", "1" if MENU_BUTTONS[key][2] else "0") == "1"


def menu_btn_label(key: str) -> str:
    return get_setting(f"mb_{key}_label", "") or MENU_BUTTONS[key][0]


_cat_cache: Dict[str, Any] = {"raw": None, "list": []}


def get_categories() -> List[str]:
    """Shop categories: the admin's own list if he has edited it, otherwise the defaults."""
    raw = get_setting("categories_json", "")
    if raw != _cat_cache["raw"]:
        result = list(FIXED_CATEGORIES)
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, list):
                    result = [str(c) for c in data]
            except Exception:
                pass
        _cat_cache["raw"], _cat_cache["list"] = raw, result
    return list(_cat_cache["list"])


def save_categories(cats: List[str]) -> None:
    set_setting("categories_json", json.dumps(cats, ensure_ascii=False))


def category_on(cat: str) -> bool:
    return get_setting(f"cat_hidden_{cat}", "0") != "1"


def category_label(cat: str) -> str:
    return get_setting(f"cat_label_{cat}", "") or cat


def main_menu_kb(user_id: Optional[int] = None) -> InlineKeyboardMarkup:
    vip_system = get_setting("vip_status", "OFF")

    kb = InlineKeyboardMarkup(inline_keyboard=[])

    if menu_btn_on("shop"):
        kb.inline_keyboard.append(
            [InlineKeyboardButton(text=menu_btn_label("shop"), callback_data="menu_shop")]
        )
    # Product Store ke niche: sirf admin ko dikhne wala button
    if user_id is not None and user_id == ADMIN_ID:
        kb.inline_keyboard.append(
            [InlineKeyboardButton(text="⚙️ Admin Shop", callback_data="menu_admin_panel")]
        )
    # Remaining buttons are placed two per row; hidden ones are skipped.
    others = [
        InlineKeyboardButton(text=menu_btn_label(k), callback_data=MENU_BUTTONS[k][1])
        for k in ("profile", "add_balance", "how_to", "support")
        if menu_btn_on(k)
    ]
    for i in range(0, len(others), 2):
        kb.inline_keyboard.append(others[i : i + 2])

    extras_row = []
    if vip_system == "ON":
        extras_row.append(InlineKeyboardButton(text="👑💎 𝓥𝓘𝓟 𝓒𝓵𝓾𝓫 💎", callback_data="menu_vip_dash"))
    if extras_row:
        kb.inline_keyboard.append(extras_row)

    return kb


def back_kb(callback: str = "back_main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ BACK", callback_data=callback)]]
    )


def admin_kb() -> InlineKeyboardMarkup:
    status_val = get_setting("bot_status", "ON")
    vip_val = get_setting("vip_status", "OFF")
    pv_val = get_setting("phone_verify", "OFF")

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Bot Statistics", callback_data="admin_view_stats")],
            [InlineKeyboardButton(text="👥 User Control Panel", callback_data="admin_user_control_start")],
            [
                InlineKeyboardButton(text="➕ Add Product", callback_data="admin_add_prod"),
                InlineKeyboardButton(text="📦 Manage Products", callback_data="admin_manage_prods"),
            ],
            [
                InlineKeyboardButton(text="⏱ Add Duration / Validity", callback_data="admin_add_duration"),
                InlineKeyboardButton(text="🔑 Bulk Add Keys", callback_data="admin_bulk_keys"),
            ],
            [
                InlineKeyboardButton(text="🎟 Create Coupon", callback_data="admin_create_coupon"),
                InlineKeyboardButton(text="📢 Broadcast", callback_data="admin_broadcast_btn"),
            ],
            [
                InlineKeyboardButton(text="🎫 View Tickets", callback_data="admin_view_tickets"),
                InlineKeyboardButton(text="📹 Tutorial Video", callback_data="admin_set_video"),
            ],
            [InlineKeyboardButton(text="🎛 Edit Menu Buttons", callback_data="admin_menu_editor")],
            [InlineKeyboardButton(text="🎨 Edit All Emojis", callback_data="admin_edit_emojis")],
            [
                InlineKeyboardButton(text="⚡ Instant UPI (Sukisu)", callback_data="admin_setup_sukisu"),
            ],
            [
                InlineKeyboardButton(text="📝 Edit All Texts", callback_data="admin_texts_menu"),
                InlineKeyboardButton(text="🔘 Edit Button Names", callback_data="admin_btn_menu"),
            ],
            [
                InlineKeyboardButton(text="📞 Set Support Links", callback_data="admin_set_support_links"),
                InlineKeyboardButton(
                    text="🎨 Set Category Emojis", callback_data="admin_set_category_emojis"
                ),
            ],
            [InlineKeyboardButton(text="🖼 Set Panel Emojis", callback_data="admin_set_panel_emojis")],
            [
                InlineKeyboardButton(
                    text=f"📱 Number Verify: {pv_val} {'🟢' if pv_val == 'ON' else '🔴'}",
                    callback_data="admin_toggle_phone_verify",
                )
            ],
            [InlineKeyboardButton(text="📋 Verified Numbers List", callback_data="admin_verified_list")],
            [
                InlineKeyboardButton(
                    text=f"Bot Status: {status_val} {'🟢' if status_val == 'ON' else '🔴'}",
                    callback_data="admin_toggle_bot",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"VIP System: {vip_val} {'🟢' if vip_val == 'ON' else '🔴'}",
                    callback_data="admin_toggle_vip_sys",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Back to Main Menu", callback_data="back_main")],
        ]
    )
    return kb


def admin_back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")]]
    )


# ==============================================================================
# 10. NOTIFICATIONS
# ==============================================================================
async def send_advanced_notification(
    user_id: int,
    notif_type: str,
    amount: float,
    product: str = None,
    key: str = None,
    gateway: str = "Sukisu",
) -> None:
    user_info = db_query(
        "SELECT first_name, phone, username, is_vip FROM users WHERE user_id=?", (user_id,), fetchone=True
    )

    name = user_info[0] if user_info else "Unknown"
    phone = user_info[1] if user_info and user_info[1] else "Not Provided"
    username = f"@{user_info[2]}" if user_info and user_info[2] else "None"

    tags = []
    if user_info and user_info[3]:
        tags.append("👑 VIP")
    tag_str = " | ".join(tags) if tags else "👤 Regular"

    time_now = datetime.now().strftime("%d-%m-%Y %I:%M %p")

    if notif_type == "ORDER":
        title = "🛒 <b>NEW ORDER PROCESSED!</b> 🛒"
        details = f"📦 <b>Product:</b> {product}\n🔑 <b>Key:</b> <code>{html.escape(key or '')}</code>\n💰 <b>Amount Paid:</b> ₹{amount:.2f}\n📅 <b>Time:</b> {time_now}"
    else:
        title = "💰 <b>NEW WALLET DEPOSIT!</b> 💰"
        details = f"💵 <b>Amount Added:</b> ₹{amount:.2f}\n🧾 <b>Gateway:</b> {gateway}\n🆔 <b>Reference:</b> <code>{product}</code>\n📅 <b>Time:</b> {time_now}"

    msg = f"{title}\n━━━━━━━━━━━━━━━━━━\n👤 <b>Name:</b> {html.escape(name or 'User')}\n🆔 <b>User ID:</b> <code>{user_id}</code>\n📱 <b>Phone:</b> {phone}\n🔗 <b>Username:</b> {username}\n🏷 <b>Status:</b> {tag_str}\n━━━━━━━━━━━━━━━━━━\n{details}"
    try:
        await bot.send_message(ADMIN_ID, msg, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Failed to send admin notification: {e}")


# ==============================================================================
# 11. STOCK FULFILLMENT ENGINE
# ==============================================================================


def refund_balance(user_id: int, amount: float, savings: float = 0.0) -> None:
    """Reverse a charge: restore balance and undo spent/orders/saved counters."""
    if amount <= 0:
        return
    db_query(
        "UPDATE users SET balance = balance + ?, "
        "spent = MAX(spent - ?, 0), "
        "total_saved = MAX(total_saved - ?, 0), "
        "orders_count = MAX(orders_count - 1, 0) WHERE user_id=?",
        (amount, amount, savings, user_id),
    )
    log_activity(user_id, "BALANCE_REFUNDED", f"Refunded {amount}")


def take_local_keys(prod_id: int, quantity: int) -> List[Tuple[int, str]]:
    """
    Atomically reserve up to `quantity` unused keys from the local vault.
    Returns a list of (key_id, key_text). Marks them used and decrements stock.
    If fewer than `quantity` keys exist, it reserves whatever is available
    (caller decides whether to top-up via API or roll back).
    """
    if quantity <= 0:
        return []
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        c = conn.cursor()
        c.execute("PRAGMA busy_timeout=10000")
        c.execute("BEGIN IMMEDIATE")
        rows = c.execute(
            "SELECT id, key_text FROM product_keys " "WHERE product_id=? AND is_used=0 ORDER BY id LIMIT ?",
            (prod_id, quantity),
        ).fetchall()
        if not rows:
            conn.rollback()
            return []
        ids = [(r[0],) for r in rows]
        c.executemany("UPDATE product_keys SET is_used=1 WHERE id=?", ids)
        c.execute("UPDATE products SET stock = MAX(stock - ?, 0) WHERE id=?", (len(rows), prod_id))
        conn.commit()
        return [(r[0], r[1]) for r in rows]
    except Exception as e:
        logger.error(f"take_local_keys failed: {e}")
        conn.rollback()
        return []
    finally:
        conn.close()


def restore_local_keys(key_ids: List[int]) -> None:
    """Roll back a local reservation (used when the API top-up fails)."""
    if not key_ids:
        return
    conn = sqlite3.connect(DB_PATH, timeout=30)
    try:
        c = conn.cursor()
        c.execute("PRAGMA busy_timeout=10000")
        c.execute("BEGIN IMMEDIATE")
        c.executemany("UPDATE product_keys SET is_used=0 WHERE id=?", [(i,) for i in key_ids])
        conn.commit()
    except Exception as e:
        logger.error(f"restore_local_keys failed: {e}")
        conn.rollback()
    finally:
        conn.close()


async def fulfill_keys(prod_id: int, quantity: int = 1) -> Dict[str, Any]:
    """Reserve keys from the local vault only. Nothing is charged if this fails."""
    quantity = max(1, int(quantity))
    rows = take_local_keys(prod_id, quantity)
    if len(rows) >= quantity:
        return {"success": True, "keys": [r[1] for r in rows[:quantity]], "error": None}
    if rows:
        # Not enough keys: put back what we reserved so no stock is lost.
        restore_local_keys([r[0] for r in rows])
        db_query("UPDATE products SET stock = stock + ? WHERE id=?", (len(rows), prod_id))
    return {"success": False, "keys": [], "error": "Out of Stock / Please Contact Admin"}


# ==============================================================================
# 12. SUKISU UPI GATEWAY (instant unique-amount payments)
# ==============================================================================
SUKISU_MAX_OPEN_PER_USER = 3
SUKISU_MAX_ORDERS_PER_MINUTE = 3
SUKISU_ALERT_COOLDOWN = 1800  # one admin alert per problem code every 30 minutes
LINE = "━" * 22

_sukisu_gw: Dict[str, Any] = {"cache_key": None, "gw": None}
_sukisu_alert_last: Dict[str, float] = {}
_sukisu_order_times: Dict[int, List[float]] = {}


def sukisu_settings() -> Dict[str, Any]:
    """All Sukisu values come from the settings table (set in the admin panel)."""
    return {
        "url": get_setting("sukisu_url", DEFAULT_SUKISU_URL) or DEFAULT_SUKISU_URL,
        "key": get_setting("sukisu_api_key", ""),
        "enabled": get_setting("sukisu_enabled", "ON") == "ON",
        "expiry_min": int(safe_float(get_setting("sukisu_expiry_min", "5"), 5)),
        "min": safe_float(get_setting("sukisu_min", "1"), 1),
        "max": safe_float(get_setting("sukisu_max", "50000"), 50000),
    }


def get_sukisu_gateway() -> SukisuGateway:
    s = sukisu_settings()
    cache_key = f"{s['url']}|{s['key']}"
    if _sukisu_gw["cache_key"] != cache_key:
        _sukisu_gw["gw"] = SukisuGateway(s["url"], s["key"])
        _sukisu_gw["cache_key"] = cache_key
    return _sukisu_gw["gw"]


def mask_secret(value: str) -> str:
    """Show first 10 and last 4 characters only."""
    if not value:
        return "Not set"
    if len(value) <= 14:
        return "•" * len(value)
    return f"{value[:10]}…{value[-4:]}"


async def sukisu_admin_alert(code: str, message: str) -> None:
    """Send ONE alert per problem code to the admin, then stay quiet for 30 minutes."""
    if code not in ADMIN_ALERT_CODES:
        return
    now = time.time()
    if now - _sukisu_alert_last.get(code, 0) < SUKISU_ALERT_COOLDOWN:
        return
    _sukisu_alert_last[code] = now
    try:
        await bot.send_message(
            ADMIN_ID,
            f"⚠️ <b>Sukisu Gateway Alert</b>\n\nCode: <code>{code}</code>\n{html.escape(message)}",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning(f"Could not send Sukisu admin alert: {e}")


def _credit_once(order_id: str, user_id: int, amount: float, utr: str) -> bool:
    """Mark pending -> paid and add the balance in ONE transaction.
    Returns True only for the one call that did it, so a payment can never credit twice."""
    conn = _get_db()
    try:
        cur = conn.execute(
            "UPDATE transactions SET status='paid' WHERE order_id=? AND status='pending'",
            (order_id,),
        )
        if cur.rowcount != 1:
            conn.rollback()
            return False
        conn.execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, user_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    log_activity(
        user_id, "DEPOSIT_SUCCESS", f"Amount: {amount}, Gateway: Sukisu, Order: {order_id}, UTR: {utr}"
    )
    return True


def _mark_closed(order_id: str, new_status: str) -> bool:
    conn = _get_db()
    cur = conn.execute(
        "UPDATE transactions SET status=? WHERE order_id=? AND status='pending'",
        (new_status, order_id),
    )
    conn.commit()
    return cur.rowcount == 1


def _expired_caption(order_id: str) -> str:
    return (
        "⌛ <b>TIME IS UP</b> 💨\n"
        f"{LINE}\n"
        f"<blockquote>🆔 <b>Order</b>  <code>{order_id}</code>\n"
        "🚫 Ye payment window band ho chuki hai.\n"
        "Is QR par ab payment nahi hoga.</blockquote>\n"
        "✨ <i>Naya payment banane ke liye neeche button dabaiye.</i>"
    )


def product_back_cb(product_id: Optional[int]) -> str:
    """Back target for a product: the package list it was opened from (one step back)."""
    row = db_query("SELECT category, panel_name FROM products WHERE id=?", (product_id,), fetchone=True)
    if not row or not row[0]:
        return "menu_shop"
    category, panel = str(row[0])[:30], str(row[1] or "")[:30]
    if panel:
        return cb(f"pnl_{category}_{panel}")
    return cb(f"cat_{category}")


def _expired_kb(product_id: Optional[int] = None) -> InlineKeyboardMarkup:
    if product_id:
        # Product checkout: take the customer back to the same checkout screen.
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Create new payment", callback_data=f"buy_{product_id}")],
                [InlineKeyboardButton(text="⬅️ Back", callback_data=product_back_cb(product_id))],
            ]
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Create new payment", callback_data="gateway_inr")],
            [InlineKeyboardButton(text="⬅️ Back", callback_data="menu_add_balance")],
        ]
    )


async def _edit_order_message(user_id: int, msg_id, caption: str, kb: InlineKeyboardMarkup) -> None:
    if not msg_id:
        return
    try:
        await bot.edit_message_caption(
            chat_id=user_id, message_id=int(msg_id), caption=caption, reply_markup=kb, parse_mode="HTML"
        )
    except Exception:
        try:
            await bot.edit_message_text(
                chat_id=user_id, message_id=int(msg_id), text=caption, reply_markup=kb, parse_mode="HTML"
            )
        except Exception as e:
            logger.warning(f"Could not edit Sukisu order message for {user_id}: {e}")


async def _close_cancelled(order_id: str, user_id: int, msg_id, product_id: Optional[int] = None) -> None:
    if not _mark_closed(order_id, "cancelled"):
        return
    if product_id:
        text = "❌ <b>Payment cancelled.</b>\n<i>Dobara kharidne ke liye shop se product chuniye.</i>"
        kb = back_kb(product_back_cb(product_id))
    else:
        text = "❌ <b>Payment cancelled.</b>\n<i>Naya payment banane ke liye Add Balance dabaiye.</i>"
        kb = back_kb("menu_add_balance")
    if msg_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=int(msg_id))
        except Exception as e:
            # Delete refused: at least replace the QR caption so nobody pays on it.
            logger.warning(f"Could not delete QR for {order_id}: {e}")
            return await _edit_order_message(user_id, msg_id, text, kb)
    try:
        await bot.send_message(user_id, text, reply_markup=kb, parse_mode="HTML")
    except Exception as e:
        logger.warning(f"Could not send cancel note to {user_id}: {e}")


async def _send_paid_receipt(user_id: int, order_id: str, msg_id, amount: float, utr: str) -> None:
    if msg_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=int(msg_id))
        except Exception:
            pass
    row = db_query("SELECT balance FROM users WHERE user_id=?", (user_id,), fetchone=True)
    balance = row[0] if row else 0.0
    text = (
        "🎉 <b>PAYMENT SUCCESSFUL</b> ✅\n"
        f"{LINE}\n"
        f"<blockquote>💎 <b>Added</b>  <code>{fmt_curr(amount)}</code>\n"
        f"🧾 <b>UTR</b>  <code>{html.escape(utr)}</code>\n"
        f"🆔 <b>Order</b>  <code>{order_id}</code></blockquote>\n"
        f"<blockquote>👛 <b>New Balance</b>\n"
        f"      <code>{fmt_curr(balance)}</code></blockquote>\n"
        "🌟 <i>Thank you! Balance ab purchase ke liye ready hai.</i>"
    )
    try:
        try:
            await bot.send_message(
                user_id, text, reply_markup=back_kb(), parse_mode="HTML", message_effect_id=CONFETTI_EFFECT_ID
            )
        except Exception:
            # old library / effect not allowed: send normally so the receipt is never lost
            await bot.send_message(user_id, text, reply_markup=back_kb(), parse_mode="HTML")
    except Exception as e:
        logger.warning(f"Could not send receipt to {user_id}: {e}")
    run_in_background(
        send_advanced_notification(user_id, "DEPOSIT", amount, product=order_id, gateway="Sukisu")
    )


async def _deliver_upi_purchase(
    order_id: str, user_id: int, amount: float, utr: str, msg_id, product_id: int
) -> bool:
    """A product order was paid by QR: mark it paid ONCE, then hand over the key.
    The money is never taken twice. If no key can be given, the paid amount goes to the wallet."""
    if not _mark_closed(order_id, "paid"):
        return False  # another check already handled this payment

    if msg_id:
        try:
            await bot.delete_message(chat_id=user_id, message_id=int(msg_id))
        except Exception:
            pass

    prod = db_query(
        "SELECT name, price_inr, apk_link, device_limit, category, panel_name FROM products WHERE id=?",
        (product_id,),
        fetchone=True,
    )
    result: Dict[str, Any] = {"success": False, "error": "Product not found"}
    if prod:
        try:
            result = await fulfill_keys(product_id, 1)
        except Exception as e:
            logger.error(f"Key fulfilment crashed for {order_id}: {e}")
            result = {"success": False, "error": "internal error"}

    if not prod or not result.get("success"):
        # Paid but no key: keep the customer's money safe in the wallet.
        db_query("UPDATE users SET balance = balance + ? WHERE user_id=?", (amount, user_id))
        log_activity(
            user_id, "UPI_PURCHASE_REFUNDED_TO_WALLET", f"Order: {order_id}, Amount: {amount}, UTR: {utr}"
        )
        try:
            await bot.send_message(
                user_id,
                "⚠️ <b>Payment mil gaya, lekin key abhi stock mein nahi hai.</b>\n"
                f"{LINE}\n"
                f"💰 <b>{fmt_curr(amount)}</b> aapke wallet mein add kar diya gaya hai.\n"
                f"🧾 <b>UTR:</b> <code>{html.escape(utr)}</code>\n"
                f"Stock aate hi dobara kharidein ya contact karein: {ADMIN_CONTACT}",
                reply_markup=back_kb("menu_shop"),
                parse_mode="HTML",
            )
        except Exception as e:
            logger.warning(f"Could not send refund note to {user_id}: {e}")
        return True

    delivered_key = "\n".join(result["keys"])
    product_full_name = f"{prod[4]} - {prod[5]} ({prod[0]})"
    normal_price = safe_float(prod[1])
    savings = max(normal_price - amount, 0.0)
    try:
        db_query(
            "UPDATE users SET spent=spent+?, orders_count=orders_count+1, total_saved=total_saved+? WHERE user_id=?",
            (amount, savings, user_id),
        )
        db_query(
            "INSERT INTO orders (user_id, product_name, price_paid, delivered_key, purchase_date) VALUES (?, ?, ?, ?, ?)",
            (user_id, product_full_name, amount, delivered_key, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        log_activity(
            user_id,
            "PURCHASE_SUCCESS",
            f"Product: {product_full_name}, Paid via UPI QR: {amount}, Order: {order_id}, UTR: {utr}",
        )
    except Exception as e:
        # The key is already reserved; never lose it. Log and still deliver below.
        logger.error(f"Order bookkeeping failed for {order_id}: {e}")

    msg = (
        "✅ <b>PURCHASE SUCCESSFUL!</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>Panel:</b> {prod[4]}\n📁 <b>Panel Name:</b> {prod[5]}\n⏱ <b>Package:</b> {prod[0]}\n"
        f"💸 <b>Paid via UPI:</b> {fmt_curr(amount)}\n🧾 <b>UTR:</b> <code>{html.escape(utr)}</code>\n"
        f"📱 <b>Device Limit:</b> {prod[3]}\n━━━━━━━━━━━━━━━━━━\n"
    )
    if prod[2] and str(prod[2]).startswith("http"):
        msg += f"📥 <b>APK Link:</b> <a href='{prod[2]}'>Click Here to Download</a>\n\n"
    msg += (
        f"🔑 <b>Your Exclusive Key:</b>\n<code>{html.escape(delivered_key)}</code>\n\n"
        + get_ui_text("purchase_footer", contact=ADMIN_CONTACT)
    )
    try:
        try:
            await bot.send_message(
                user_id,
                msg,
                reply_markup=back_kb("menu_shop"),
                parse_mode="HTML",
                disable_web_page_preview=True,
                message_effect_id=CONFETTI_EFFECT_ID,
            )
        except Exception:
            await bot.send_message(
                user_id, msg, reply_markup=back_kb("menu_shop"), parse_mode="HTML", disable_web_page_preview=True
            )
    except Exception as e:
        # Key is saved in the orders table (My Orders), so it is not lost.
        logger.error(f"Could not send key to {user_id} for {order_id}: {e}")
    run_in_background(
        send_advanced_notification(user_id, "ORDER", amount, product=product_full_name, key=delivered_key)
    )
    return True


async def sync_sukisu_order(order_id: str, user_id: int) -> str:
    """Check one order against the gateway and act on the result (credit / expire / cancel).
    Returns: paid, already_paid, pending, expired, cancelled, not_found or error."""
    row = db_query(
        "SELECT amount_inr, status, expires_at, upi_id, chat_msg_id, product_id FROM transactions WHERE order_id=? AND user_id=?",
        (order_id, user_id),
        fetchone=True,
    )
    if not row:
        return "not_found"
    amount, status, expires_at, gw_id, msg_id, product_id = row
    if status == "paid":
        return "already_paid"
    if status in ("expired", "cancelled"):
        return status

    try:
        res = await get_sukisu_gateway().get_order(gw_id or order_id)
    except GatewayError as e:
        await sukisu_admin_alert(e.code, e.message)
        logger.warning(f"Sukisu status check failed for {order_id}: {e.code}")
        # An old order the gateway no longer knows must not stay "open" forever.
        if e.code == "order_not_found" and expires_at and time.time() > expires_at:
            if _mark_closed(order_id, "expired"):
                await _edit_order_message(user_id, msg_id, _expired_caption(order_id), _expired_kb(product_id))
            return "expired"
        return "error"

    # Ownership check: the gateway echoes back the metadata we sent when creating the order.
    meta_uid = (res.get("metadata") or {}).get("user_id")
    if meta_uid is not None and str(meta_uid) != str(user_id):
        logger.error(f"Sukisu order {order_id}: metadata user mismatch, ignored.")
        return "error"

    gw_status = str(res.get("status", "")).lower()

    if gw_status == "paid":
        utr = str(res.get("utr") or "N/A")
        if product_id:
            # Product checkout by QR: deliver the key instead of topping up the wallet.
            if not await _deliver_upi_purchase(order_id, user_id, amount, utr, msg_id, product_id):
                return "already_paid"
            return "paid"
        if not _credit_once(order_id, user_id, amount, utr):
            return "already_paid"
        await _send_paid_receipt(user_id, order_id, msg_id, amount, utr)
        return "paid"

    if gw_status == "cancelled":
        await _close_cancelled(order_id, user_id, msg_id, product_id)
        return "cancelled"

    if gw_status == "expired":
        if _mark_closed(order_id, gw_status):
            await _edit_order_message(user_id, msg_id, _expired_caption(order_id), _expired_kb(product_id))
        return gw_status

    if expires_at and time.time() > expires_at:
        if _mark_closed(order_id, "expired"):
            await _edit_order_message(user_id, msg_id, _expired_caption(order_id), _expired_kb(product_id))
        return "expired"

    return "pending"


async def auto_verify_task() -> None:
    """Background watcher: checks every open Sukisu order about every 3 seconds.
    Open orders live in the database, so this resumes automatically after a restart."""
    while True:
        await asyncio.sleep(3)
        try:
            if not sukisu_settings()["key"]:
                continue
            rows = db_query(
                "SELECT order_id, user_id FROM transactions "
                "WHERE status='pending' AND order_id LIKE 'SUK%' AND upi_id IS NOT NULL AND upi_id != '' "
                "AND bot_id=?",
                (_BOT_ID,),
                fetchall=True,
            )
            # Check up to 5 orders at the same time so one slow reply does not delay the rest.
            limit = asyncio.Semaphore(5)

            async def check(order_id: str, user_id: int) -> None:
                async with limit:
                    await sync_sukisu_order(order_id, user_id)

            results = await asyncio.gather(*(check(o, u) for o, u in rows or []), return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    logger.error(f"Sukisu order check failed: {result!r}")
        except Exception as e:
            logger.error(f"Sukisu auto-verify loop error: {e}")


# ==============================================================================
# 13. ONBOARDING & START
# ==============================================================================
@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    # A placeholder ID ("...") would only waste one failed request on every /start.
    if WELCOME_STICKER_ID and not WELCOME_STICKER_ID.endswith("..."):
        try:
            await message.answer_sticker(WELCOME_STICKER_ID)
        except Exception:
            pass

    args = message.text.split()
    if len(args) > 1 and args[1].startswith("v_"):
        order_id = args[1].split("v_")[1]
        msg = await message.answer(
            "🔄 <b>Verifying your payment securely...</b>\n<i>Connecting to gateway...</i>", parse_mode="HTML"
        )
        await run_payment_verification(message.from_user.id, order_id, msg)
        return

    user = db_query("SELECT phone FROM users WHERE user_id=?", (message.from_user.id,), fetchone=True)
    current_username = message.from_user.username or ""
    db_query("UPDATE users SET username=? WHERE user_id=?", (current_username, message.from_user.id))

    if not user or not user[0]:
        db_query(
            "INSERT OR IGNORE INTO users (user_id, first_name, username, joined_date) VALUES (?, ?, ?, ?)",
            (
                message.from_user.id,
                message.from_user.first_name,
                current_username,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        log_activity(message.from_user.id, "ACCOUNT_CREATED")

    log_activity(message.from_user.id, "CMD_START")
    if message.from_user.id != ADMIN_ID and get_setting("phone_verify", "OFF") == "ON":
        row = db_query("SELECT phone FROM users WHERE user_id=?", (message.from_user.id,), fetchone=True)
        if not (row and row[0]):
            return await message.answer(PHONE_VERIFY_TEXT, reply_markup=contact_kb(), parse_mode="HTML")
    await send_main_menu(message)


@dp.message(Command("myid"))
async def show_my_id(message: Message):
    await message.answer(
        f"🆔 Your Telegram ID: <code>{message.from_user.id}</code>\n\nIse <code>ADMIN_ID</code> me daalo, phir /admin kaam karega."
    )


@dp.message(Command("admin"))
async def admin_panel(message: Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        logger.warning(f"/admin denied for {message.from_user.id} (ADMIN_ID configured = {ADMIN_ID})")
        return await message.answer(
            f"🚫 Aap admin nahi hain.\n🆔 Aapka Telegram ID: <code>{message.from_user.id}</code>\n\n"
            "Ye ID code ki <code>ADMIN_ID</code> se match honi chahiye.",
            parse_mode="HTML",
        )
    await state.clear()
    await message.answer(
        "⚙️ <b>Advanced Admin Terminal</b>\n<i>Authorized Access Granted.</i>",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )


@dp.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext):
    await state.clear()
    if message.from_user.id == ADMIN_ID:
        return await message.answer("❌ Cancelled.", reply_markup=admin_kb())
    await send_main_menu(message)


@dp.message(F.contact)
async def handle_contact_verify(message: Message, state: FSMContext):
    uid = message.from_user.id
    try:
        c = message.contact
        # Sirf apna khud ka number (forward kiya hua dusre ka contact reject)
        if c.user_id is not None and c.user_id != uid:
            return await message.answer(
                "❌ Sirf <b>apna khud ka</b> number verify ho sakta hai.\nNeeche button se bhejein.",
                reply_markup=contact_kb(),
                parse_mode="HTML",
            )
        digits = "".join(ch for ch in (c.phone_number or "") if ch.isdigit())
        if len(digits) < 8:
            return await message.answer(
                "❌ Number sahi nahi hai. Dobara try karein.", reply_markup=contact_kb(), parse_mode="HTML"
            )
        phone = f"+{digits}"
        # Ek number = ek account
        dup = db_query(
            "SELECT user_id FROM users WHERE REPLACE(phone,'+','')=? AND user_id!=?",
            (digits, uid),
            fetchone=True,
        )
        if dup:
            log_activity(uid, "PHONE_VERIFY_DUPLICATE", phone)
            return await message.answer(
                "🚫 Ye number kisi aur account se already verified hai.", reply_markup=ReplyKeyboardRemove()
            )
        db_query(
            "INSERT OR IGNORE INTO users (user_id, first_name, username, joined_date) VALUES (?, ?, ?, ?)",
            (
                uid,
                message.from_user.first_name,
                message.from_user.username or "",
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        db_query("UPDATE users SET phone=? WHERE user_id=?", (phone, uid))
        invalidate_user_cache(uid)
        saved = db_query("SELECT phone FROM users WHERE user_id=?", (uid,), fetchone=True, commit=False)
        if not (saved and saved[0]):
            raise RuntimeError("phone DB me save nahi hua")
        log_activity(uid, "PHONE_VERIFIED", phone)
        await message.answer(
            "✅ <b>Number verified!</b>", reply_markup=ReplyKeyboardRemove(), parse_mode="HTML"
        )
        try:
            await send_main_menu(message)
        except Exception as e:
            logger.error(f"Main menu after verify failed: {e}")
            await message.answer("✅ Verify ho gaya. Menu ke liye /start dabayein.")
    except Exception as e:
        logger.exception("Phone verify error")
        try:
            await message.answer("⚠️ Verification me error aaya. /start dabakar dobara try karein.")
            await bot.send_message(
                ADMIN_ID,
                f"⚠️ Verify error | user <code>{uid}</code>\n<code>{html.escape(str(e))}</code>",
                parse_mode="HTML",
            )
        except Exception:
            pass


async def send_main_menu(ctx: Any):
    text = get_ui_text("start_menu")
    kb = main_menu_kb(ctx.from_user.id)
    if isinstance(ctx, Message):
        await ctx.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await show_screen(ctx, text, kb)


@dp.callback_query(F.data == "back_main")
async def back_main(call: CallbackQuery, state: FSMContext):
    await state.clear()
    log_activity(call.from_user.id, "RETURN_MAIN_MENU")
    await send_main_menu(call)


# ==============================================================================
# 14. ADD BALANCE
# ==============================================================================
@dp.callback_query(F.data == "menu_add_balance")
async def select_gateway_menu(call: CallbackQuery):
    log_activity(call.from_user.id, "VIEW_ADD_BALANCE")
    text = get_ui_text("add_balance_menu")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📱 UPI PAY", callback_data="gateway_inr")],
            [InlineKeyboardButton(text="⬅️ BACK", callback_data="back_main")],
        ]
    )
    await show_screen(call, text, kb)


# ==============================================================================
# 15. SUKISU UPI PAYMENT FLOW
# ==============================================================================
@dp.callback_query(F.data == "gateway_inr")
async def add_balance_inr(call: CallbackQuery):
    if not sukisu_settings()["enabled"]:
        return await show_screen(
            call, "⏸ <b>Payments are paused</b>\n\nUPI deposit abhi band hai.", back_kb("menu_add_balance")
        )
    text = f"💵 <b>— UPI DEPOSIT —</b> 💵\n\nSelect amount to deposit:"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="₹1", callback_data="pay_1"),
                InlineKeyboardButton(text="₹10", callback_data="pay_10"),
            ],
            [
                InlineKeyboardButton(text="₹25", callback_data="pay_25"),
                InlineKeyboardButton(text="₹50", callback_data="pay_50"),
            ],
            [
                InlineKeyboardButton(text="₹70", callback_data="pay_70"),
                InlineKeyboardButton(text="₹100", callback_data="pay_100"),
            ],
            [InlineKeyboardButton(text="✏️ Custom Amount", callback_data="custom_deposit_keypad")],
            [InlineKeyboardButton(text="⬅️ Back", callback_data="menu_add_balance")],
        ]
    )
    await show_screen(call, text, kb)


@dp.callback_query(F.data == "custom_deposit_keypad")
async def show_custom_keypad(call: CallbackQuery, state: FSMContext):
    await state.set_state(UserStates.custom_amount_input)
    await state.update_data(amount_str="0")
    await show_keypad(call.message)


async def show_keypad(message: Message, amount_str: str = "0"):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="      1      ", callback_data="kp_1"),
                InlineKeyboardButton(text="      2      ", callback_data="kp_2"),
                InlineKeyboardButton(text="      3      ", callback_data="kp_3"),
            ],
            [
                InlineKeyboardButton(text="      4      ", callback_data="kp_4"),
                InlineKeyboardButton(text="      5      ", callback_data="kp_5"),
                InlineKeyboardButton(text="      6      ", callback_data="kp_6"),
            ],
            [
                InlineKeyboardButton(text="      7      ", callback_data="kp_7"),
                InlineKeyboardButton(text="      8      ", callback_data="kp_8"),
                InlineKeyboardButton(text="      9      ", callback_data="kp_9"),
            ],
            [
                InlineKeyboardButton(text="    ⌫    ", callback_data="kp_backspace"),
                InlineKeyboardButton(text="      0      ", callback_data="kp_0"),
                InlineKeyboardButton(text="    C    ", callback_data="kp_clear"),
            ],
            [InlineKeyboardButton(text=f"✅ Confirm (₹{amount_str})", callback_data="kp_confirm")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="gateway_inr")],
        ]
    )
    text = f"💵 <b>Enter Amount (₹):</b>\n\nCurrent: ₹{amount_str}"
    await message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("kp_"), UserStates.custom_amount_input)
async def keypad_handler(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    amount_str = data.get("amount_str", "0")
    action = call.data.split("_")[1]
    if action == "confirm":
        if amount_str == "0":
            await _safe_callback_answer(call, "Amount cannot be zero.", show_alert=True)
            return
        try:
            amount = float(amount_str)
            if amount < 1:
                await _safe_callback_answer(call, "Minimum deposit is ₹1.", show_alert=True)
                return
            await state.clear()
            await _safe_callback_answer(call)
            await call.message.edit_text("⏳ <b>Creating Payment Order...</b>", parse_mode="HTML")
            await generate_sukisu_order(call.from_user.id, amount, call.message)
        except ValueError:
            await _safe_callback_answer(call, "Invalid amount.", show_alert=True)
        return
    if action == "backspace":
        if len(amount_str) > 1:
            amount_str = amount_str[:-1]
        else:
            amount_str = "0"
    elif action == "clear":
        amount_str = "0"
    else:
        if amount_str == "0":
            amount_str = action
        else:
            amount_str += action
        if len(amount_str) > 6:
            amount_str = amount_str[:6]
    await state.update_data(amount_str=amount_str)
    await show_keypad(call.message, amount_str)
    await _safe_callback_answer(
        call,
    )


@dp.callback_query(F.data.startswith("pay_"))
async def process_sukisu_payment_callback(call: CallbackQuery):
    inr_amount = float(call.data.split("_")[1])
    await _safe_callback_answer(call)
    await call.message.edit_text("⏳ <b>Creating Payment Order...</b>", parse_mode="HTML")
    await generate_sukisu_order(call.from_user.id, inr_amount, call.message)


CONFETTI_EFFECT_ID = "5046509860389126442"  # Telegram full-screen 🎉 confetti message effect (private chats)

_LOADING_FRAMES = [
    "🔐 <b>Secure payment bana rahe hain</b>\n{line}\n<blockquote>▰▱▱▱▱  Gateway se connect ho raha hai…</blockquote>",
    "⚡ <b>Secure payment bana rahe hain</b>\n{line}\n<blockquote>▰▰▰▱▱  Unique amount generate ho raha hai…</blockquote>",
    "💎 <b>Secure payment bana rahe hain</b>\n{line}\n<blockquote>▰▰▰▰▰  QR ready ho raha hai…</blockquote>",
]


async def _sukisu_loading_anim(message_obj: Message) -> None:
    """Show an indeterminate progress animation without flooding Telegram edits."""
    i = 0
    try:
        while True:
            frame = _LOADING_FRAMES[i % len(_LOADING_FRAMES)].format(line=LINE)
            try:
                await message_obj.edit_text(frame, parse_mode="HTML")
            except Exception as exc:
                logger.debug("Loading animation edit skipped (%s)", type(exc).__name__)
            i += 1
            await asyncio.sleep(1.5)
    except asyncio.CancelledError:
        # Expected when the gateway order is ready or the request is cancelled.
        return


async def generate_sukisu_order(
    user_id: int, inr_amount: float, message_obj: Message, product_id: Optional[int] = None
) -> None:
    """Create a Sukisu order and show the QR with the exact unique amount.
    With product_id the QR is for buying that product: the key is delivered after payment."""
    s = sukisu_settings()
    back = back_kb(f"buy_{product_id}" if product_id else "gateway_inr")

    if not s["enabled"]:
        return await message_obj.edit_text(
            "⏸ <b>Payments are paused</b>\n\nAdmin ne UPI deposit abhi band kiya hai. Thodi der baad try karein.",
            reply_markup=back,
            parse_mode="HTML",
        )
    if not s["key"]:
        return await message_obj.edit_text(
            "⚠️ Payment Gateway is currently offline. Admin needs to set the API Key.",
            reply_markup=back,
            parse_mode="HTML",
        )
    if inr_amount < s["min"] or inr_amount > s["max"]:
        return await message_obj.edit_text(
            f"❌ Amount {fmt_curr(s['min'])} se {fmt_curr(s['max'])} ke beech hona chahiye.",
            reply_markup=back,
            parse_mode="HTML",
        )

    open_count = db_query(
        "SELECT COUNT(*) FROM transactions WHERE user_id=? AND status='pending'", (user_id,), fetchone=True
    )[0]
    if open_count >= SUKISU_MAX_OPEN_PER_USER:
        return await message_obj.edit_text(
            f"❌ Aapke {open_count} payments pehle se open hain. Pehle unhe complete ya cancel karein.",
            reply_markup=back,
            parse_mode="HTML",
        )

    now = time.time()
    recent = [t for t in _sukisu_order_times.get(user_id, []) if now - t < 60]
    if len(recent) >= SUKISU_MAX_ORDERS_PER_MINUTE:
        _sukisu_order_times[user_id] = recent
        return await message_obj.edit_text(
            "⏳ Thoda ruk kar naya payment banaiye (1 minute mein bahut zyada requests).",
            reply_markup=back,
            parse_mode="HTML",
        )
    recent.append(now)
    _sukisu_order_times[user_id] = recent

    order_id = f"SUK{user_id}{int(now * 1000)}"
    anim = asyncio.create_task(_sukisu_loading_anim(message_obj))
    try:
        res = await get_sukisu_gateway().create_order(
            amount=inr_amount,
            order_id=order_id,
            expires_in=s["expiry_min"] * 60,
            metadata={"user_id": user_id},
        )
    except GatewayError as e:
        anim.cancel()
        await asyncio.gather(anim, return_exceptions=True)
        await sukisu_admin_alert(e.code, e.message)
        log_activity(user_id, "SUKISU_ORDER_FAILED", f"Code: {e.code}, Amount: {inr_amount}")
        return await message_obj.edit_text(f"❌ {e.customer_message()}", reply_markup=back, parse_mode="HTML")
    except BaseException:
        anim.cancel()
        await asyncio.gather(anim, return_exceptions=True)
        raise

    anim.cancel()
    await asyncio.gather(anim, return_exceptions=True)

    gw_id = str(res.get("id") or "")
    exact_amount = safe_float(res.get("amount"), 0.0)
    if not gw_id or exact_amount <= 0:
        return await message_obj.edit_text(
            "❌ Payment order create nahi ho paya. Thodi der baad try karein.",
            reply_markup=back,
            parse_mode="HTML",
        )

    expires_ts = int(now + s["expiry_min"] * 60)
    expires_str = datetime.fromtimestamp(expires_ts).strftime("%d-%m-%Y %H:%M:%S")

    db_query(
        "INSERT INTO transactions (order_id, user_id, amount_inr, status, timestamp, qr_url, upi_id, expires_at, exact_amount, product_id, bot_id) "
        "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
        (
            order_id,
            user_id,
            inr_amount,
            int(now),
            res.get("qr_png_url") or "",
            gw_id,
            expires_ts,
            exact_amount,
            product_id,
            _BOT_ID,
        ),
    )
    log_activity(
        user_id, "SUKISU_ORDER_CREATED", f"Asked: {inr_amount}, Exact: {exact_amount}, Order: {order_id}"
    )

    title_line = "🛒 <b>PRODUCT PAYMENT (QR)</b> ⚡\n" if product_id else "💎 <b>PREMIUM UPI PAYMENT</b> ⚡\n"
    after_pay = (
        "3️⃣ Payment milte hi aapki key 🔑 apne-aap yahin mil jayegi"
        if product_id
        else "3️⃣ Payment milte hi balance 🔄 apne-aap add ho jayega"
    )
    caption = (
        title_line +
        f"{LINE}\n"
        "<blockquote>"
        "💰 <b>Pay Exactly</b>\n"
        f"      <code>₹{exact_amount:.2f}</code>\n\n"
        f"🆔 <b>Order</b>  <code>{order_id}</code>\n"
        f"⏳ <b>Valid till</b>  <code>{expires_str}</code>"
        "</blockquote>\n"
        "🚨 <b>Pay exactly this amount, including paise.</b>\n"
        f"{LINE}\n"
        "<blockquote expandable>"
        "📲 <b>How to pay</b>\n"
        "1️⃣ QR ko kisi bhi UPI app se scan karein\n"
        "2️⃣ Upar likha exact amount (paise ke saath) bhejein\n"
        f"{after_pay}"
        "</blockquote>\n"
        "✨ <i>Instant • Secure • Auto-verified</i>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Check Status", callback_data=f"verify_{order_id}"),
                InlineKeyboardButton(text="❌ Cancel", callback_data=f"sukisu_cancel_{order_id}"),
            ],
            [InlineKeyboardButton(text="⬅️ Back", callback_data=product_back_cb(product_id) if product_id else "menu_add_balance")],
        ]
    )

    photo = _qr_photo(res)
    try:
        await message_obj.delete()
    except Exception:
        pass
    try:
        if photo is not None:
            sent = await bot.send_photo(
                chat_id=user_id, photo=photo, caption=caption, reply_markup=kb, parse_mode="HTML"
            )
        else:
            sent = await bot.send_message(chat_id=user_id, text=caption, reply_markup=kb, parse_mode="HTML")
        db_query("UPDATE transactions SET chat_msg_id=? WHERE order_id=?", (sent.message_id, order_id))
    except Exception as e:
        # The customer never saw the QR, so cancel the order on the gateway too.
        logger.error(f"Could not send QR for {order_id}: {e}")
        try:
            await get_sukisu_gateway().cancel_order(gw_id)
        except GatewayError:
            pass
        _mark_closed(order_id, "cancelled")


def _qr_photo(res: Dict[str, Any]) -> Any:
    """Use qr_png_url if given, otherwise decode qr_base64 (or the data: URI in qr_image)."""
    if res.get("qr_png_url"):
        return res["qr_png_url"]
    raw_b64 = res.get("qr_base64") or ""
    if not raw_b64 and str(res.get("qr_image", "")).startswith("data:image"):
        raw_b64 = str(res["qr_image"]).split(",", 1)[-1]
    if not raw_b64:
        return None
    try:
        return BufferedInputFile(base64.b64decode(raw_b64), filename="qr.png")
    except Exception:
        return None


@dp.callback_query(F.data.startswith("sukisu_cancel_"))
async def sukisu_cancel_callback(call: CallbackQuery):
    order_id = call.data.split("sukisu_cancel_", 1)[1]
    row = db_query(
        "SELECT status, upi_id, product_id FROM transactions WHERE order_id=? AND user_id=?",
        (order_id, call.from_user.id),
        fetchone=True,
    )
    if not row:
        return await _safe_callback_answer(call, "Order not found.", show_alert=True)
    if row[0] != "pending":
        return await _safe_callback_answer(call, "Ye order ab open nahi hai.", show_alert=True)
    try:
        await get_sukisu_gateway().cancel_order(row[1])
    except GatewayError as e:
        await sukisu_admin_alert(e.code, e.message)
        # The gateway may refuse because the payment just came in, so re-check first.
        status = await sync_sukisu_order(order_id, call.from_user.id)
        if status == "paid":
            return await _safe_callback_answer(
                call, "Payment ho chuka hai. Balance add kar diya gaya hai.", show_alert=True
            )
        return await _safe_callback_answer(call, e.customer_message(), show_alert=True)

    await _close_cancelled(order_id, call.from_user.id, call.message.message_id, row[2])
    await _safe_callback_answer(call, "Order cancelled.")


async def run_payment_verification(user_id: int, order_id: str, reply_target: Any) -> None:
    """Used by the Check Status button and the /start v_ link."""
    status = await sync_sukisu_order(order_id, user_id)
    texts = {
        "paid": ("✅ Payment mil gaya! Balance add ho gaya.", False),
        "already_paid": ("✅ Ye payment pehle hi wallet mein add ho chuka hai.", True),
        "pending": ("⏳ Payment abhi nahi mila. Pay karne ke thodi der baad dobara check karein.", True),
        "expired": ("⏳ Time khatam ho gaya. Naya payment banaiye.", True),
        "cancelled": ("❌ Ye order cancel ho chuka hai.", True),
        "not_found": ("❌ Invalid order ID.", True),
        "error": ("⚠️ Gateway abhi reach nahi ho raha. Thodi der baad try karein.", True),
    }
    text, alert = texts.get(status, texts["error"])
    if isinstance(reply_target, CallbackQuery):
        await _safe_callback_answer(reply_target, text, show_alert=alert)
    else:
        await reply_target.answer(text)


@dp.callback_query(F.data.startswith("verify_"))
async def manual_verify_callback(call: CallbackQuery):
    order_id = call.data.split("_", 1)[1]
    await run_payment_verification(call.from_user.id, order_id, call)


# ==============================================================================
# 16. BINANCE CRYPTO PAYMENT
# ==============================================================================
@dp.callback_query(F.data == "gateway_crypto")
async def add_balance_crypto(call: CallbackQuery, state: FSMContext):
    address_check = db_query("SELECT value FROM settings WHERE key='binance_address'", fetchone=True)
    if not address_check or not address_check[0]:
        return await call.message.edit_text(
            "⚠️ Binance Gateway is currently offline. Admin has not set a deposit address.",
            reply_markup=back_kb("menu_add_balance"),
            parse_mode="HTML",
        )
    deposit_address = address_check[0]
    msg = f"🪙 <b>— BINANCE USDT DEPOSIT —</b> 🪙\n\n💵 <b>Exchange Rate:</b> 1 USDT = ₹{USDT_TO_INR}\n⚠️ <b>Network:</b> Please send via <b>TRC20</b> or <b>BEP20</b>.\n\n👇 <b>Send your USDT to this exact address:</b>\n<code>{deposit_address}</code>\n\n━━━━━━━━━━━━━━━━━━\n✅ <b>After sending the USDT, reply to this message with your exact TxID (Transaction Hash) to instantly claim your balance.</b>"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel", callback_data="menu_add_balance")]]
    )
    await call.message.edit_text(msg, reply_markup=kb, parse_mode="HTML")
    await state.set_state(UserStates.wait_for_crypto_txid)


def _claim_crypto(txid: str, user_id: int, usdt: float, inr: float) -> bool:
    """Record the TxID and add the balance in ONE transaction."""
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO crypto_txns (txid, user_id, amount_usdt, timestamp) VALUES (?, ?, ?, ?)",
            (txid, user_id, usdt, int(time.time())),
        )
        conn.execute("UPDATE users SET balance = balance + ? WHERE user_id=?", (inr, user_id))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        return False


@dp.message(UserStates.wait_for_crypto_txid, F.text)
async def process_crypto_txid(m: Message, state: FSMContext):
    txid = m.text.strip()
    user_id = m.from_user.id
    if len(txid) < 10:
        return await m.answer("❌ That doesn't look like a valid TxID. Please try again.")
    if db_query("SELECT txid FROM crypto_txns WHERE txid=?", (txid,), fetchone=True):
        return await m.answer(
            "⚠️ This Transaction ID has already been claimed in the system!",
            reply_markup=back_kb("menu_add_balance"),
            parse_mode="HTML",
        )
    api_key_check = db_query("SELECT value FROM settings WHERE key='binance_api'", fetchone=True)
    secret_key_check = db_query("SELECT value FROM settings WHERE key='binance_secret'", fetchone=True)
    if not api_key_check or not secret_key_check:
        return await m.answer(
            "⚠️ Binance API is missing on the server. Contact Support.",
            reply_markup=back_kb("menu_add_balance"),
            parse_mode="HTML",
        )
    await m.answer(
        "🔄 <b>Verifying your TxID with Binance Blockchain...</b>\n<i>This may take up to 30 seconds...</i>",
        parse_mode="HTML",
    )
    api_key = api_key_check[0]
    secret_key = secret_key_check[0]
    timestamp = int(time.time() * 1000)
    query_string = f"timestamp={timestamp}"
    signature = hmac.new(secret_key.encode("utf-8"), query_string.encode("utf-8"), hashlib.sha256).hexdigest()
    headers = {"X-MBX-APIKEY": api_key}
    url = f"https://api.binance.com/sapi/v1/capital/deposit/hisrec?{query_string}&signature={signature}"
    back = back_kb("menu_add_balance")
    try:
        session = await get_http_session()
        async with session.get(url, headers=headers) as resp:
            status = resp.status
            history = await resp.json(content_type=None) if status == 200 else []
    except Exception as e:
        logger.error(f"Binance check failed: {type(e).__name__}")
        return await m.answer("⚠️ <b>Connection Error.</b> Thodi der baad try karein.", reply_markup=back)
    if status != 200:
        return await m.answer(f"⚠️ <b>Binance Server Error:</b> HTTP {status}.", reply_markup=back)

    deposit = next((d for d in history if d.get("txId") == txid and d.get("status") == 1), None)
    if deposit is None:
        return await m.answer(
            "❌ <b>TxID Not Found or Still Pending!</b>\nMake sure the transaction is fully confirmed. Try again in 5 mins.",
            reply_markup=back,
        )

    usdt_amount = float(deposit.get("amount"))
    inr_amount = usdt_amount * USDT_TO_INR
    await state.clear()
    if not _claim_crypto(txid, user_id, usdt_amount, inr_amount):
        return await m.answer(
            "⚠️ This Transaction ID has already been claimed in the system!", reply_markup=back
        )
    log_activity(user_id, "CRYPTO_DEPOSIT", f"TxID: {txid}, Amount: {inr_amount}")
    run_in_background(
        send_advanced_notification(user_id, "DEPOSIT", inr_amount, product=txid, gateway="Binance Crypto")
    )
    await m.answer(
        f"🎉 <b>CRYPTO DEPOSIT SUCCESSFUL!</b>\n\n✅ We safely received <b>{usdt_amount} USDT</b>.\n"
        f"💰 <b>{fmt_curr(inr_amount)}</b> has been added to your balance!",
        reply_markup=main_menu_kb(user_id),
    )


# ==============================================================================
# 17. SHOP & PURCHASE
# ==============================================================================
@dp.callback_query(F.data == "menu_shop")
async def view_shop_panels(call: CallbackQuery):
    log_activity(call.from_user.id, "VIEW_SHOP")
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    text = get_ui_text("shop_panels")
    for cat in get_categories():
        if not category_on(cat):
            continue
        kb.inline_keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"{get_category_emoji(cat)} {category_label(cat)}", callback_data=f"cat_{cat[:30]}"
                )
            ]
        )
    kb.inline_keyboard.append([InlineKeyboardButton(text="⬅️ BACK", callback_data="back_main")])
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("cat_"))
async def view_panel_names(call: CallbackQuery):
    category = call.data.split("cat_", 1)[1]
    panel_names = db_query(
        "SELECT DISTINCT panel_name FROM products WHERE category LIKE ? AND is_active=1 AND panel_name != ''",
        (category + "%",),
        fetchall=True,
    )
    if not panel_names:
        prods = db_query(
            "SELECT id, name, price_inr, stock, validity, device_limit FROM products WHERE category LIKE ? AND is_active=1",
            (category + "%",),
            fetchall=True,
        )
        if not prods:
            return await _safe_callback_answer(
                call, "❌ No products available in this category yet.", show_alert=True
            )
        await show_products_for_panel(call, prods, category)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    text = get_ui_text("shop_names", category=category_label(category).upper() if category in get_categories() else category.upper())
    for pn in panel_names:
        panel = pn[0]
        pe = get_panel_emoji(panel)
        kb.inline_keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"{pe} {panel}", callback_data=cb(f"pnl_{category[:30]}_{panel[:30]}")
                )
            ]
        )
    kb.inline_keyboard.append([InlineKeyboardButton(text="⬅️ BACK TO PANELS", callback_data="menu_shop")])
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("pnl_"))
async def view_products_for_panel(call: CallbackQuery):
    parts = call.data.split("pnl_", 1)[1].split("_", 1)
    if len(parts) != 2:
        return await _safe_callback_answer(call, "Invalid selection.", show_alert=True)
    category, panel_name = parts[0], parts[1]
    prods = db_query(
        "SELECT id, name, price_inr, stock, validity, device_limit FROM products WHERE category LIKE ? AND panel_name LIKE ? AND is_active=1",
        (category + "%", panel_name + "%"),
        fetchall=True,
    )
    if not prods:
        return await _safe_callback_answer(call, "No products found for this panel.", show_alert=True)
    await show_products_for_panel(call, prods, f"{category} - {panel_name}", back_cb=cb(f"cat_{category}"))


async def show_products_for_panel(
    call: CallbackQuery, prods: List[Tuple], header: str, back_cb: str = "menu_shop"
):
    user = db_query("SELECT is_vip FROM users WHERE user_id=?", (call.from_user.id,), fetchone=True)
    is_vip = bool(user[0]) if user else False
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    text = f"{get_emoji('product_store')} <b><u>{header.upper()} PACKAGES</u></b>\n━━━━━━━━━━━━━━━━━━\n\n"
    for p in prods:
        prod_id, package_name, normal_price, stock, validity, device = p[:6]
        stock = stock or 0
        normal_price = safe_float(normal_price)
        display_price = (
            normal_price - (normal_price * (VIP_DISCOUNT_PERCENTAGE / 100)) if is_vip else normal_price
        )
        stock_status = "✅ In Stock" if stock > 0 else "❌ Out of Stock"
        text += f"{get_emoji('product_store')} ⏱ <b>Validity: {package_name}</b>\n"
        if is_vip:
            text += f"💰 Regular Price: <s>{fmt_curr(normal_price)}</s>\n"
            text += f"👑 <b>VIP Price: {fmt_curr(display_price)}</b>\n"
        else:
            text += f"💰 Price: {fmt_curr(normal_price)}\n"
        text += f"📱 Limit: {device} | 📦 {stock_status}\n\n"
        if stock > 0:
            kb.inline_keyboard.append(
                [
                    InlineKeyboardButton(
                        text=dyn_button_text("buy", package=package_name, price=fmt_curr(display_price)),
                        callback_data=f"buy_{prod_id}",
                    )
                ]
            )
        else:
            kb.inline_keyboard.append(
                [
                    InlineKeyboardButton(
                        text=f"❌ {package_name} (Out of Stock)", callback_data="ignore_stock_click"
                    )
                ]
            )
    text += get_ui_text("shop_packages_footer")
    kb.inline_keyboard.append([InlineKeyboardButton(text="⬅️ BACK TO PANELS", callback_data=back_cb)])
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data == "ignore_stock_click")
async def ignore_stock_click(call: CallbackQuery):
    await _safe_callback_answer(
        call,
        "⚠️ This duration is completely Out of Stock! Admins have been notified to refill.",
        show_alert=True,
    )


def _checkout_price(prod_id: int, user_id: int):
    """Return (product_row, user_row, normal_price, final_price) or None. VIP discount included."""
    prod = db_query("SELECT name, price_inr, stock, validity FROM products WHERE id=?", (prod_id,), fetchone=True)
    user = db_query("SELECT balance, is_vip FROM users WHERE user_id=?", (user_id,), fetchone=True)
    if not prod or not user:
        return None
    normal_price = safe_float(prod[1])
    final_price = normal_price - (normal_price * (VIP_DISCOUNT_PERCENTAGE / 100)) if user[1] else normal_price
    return prod, user, normal_price, round(final_price, 2)


@dp.callback_query(F.data.startswith("buy_"))
async def process_buy(call: CallbackQuery, state: FSMContext):
    """Checkout summary: the customer picks wallet or UPI QR."""
    prod_id = int(call.data.split("_")[1])
    data = _checkout_price(prod_id, call.from_user.id)
    if not data:
        return await _safe_callback_answer(call, "❌ Product ya user profile nahi mila. /start karein.", show_alert=True)
    prod, user, normal_price, final_price = data
    if (prod[2] or 0) <= 0:
        return await _safe_callback_answer(call, "❌ Ye product abhi out of stock hai.", show_alert=True)
    await _safe_callback_answer(call)

    balance = safe_float(user[0])
    s = sukisu_settings()
    price_txt = fmt_curr(final_price) + (
        f"  <s>{fmt_curr(normal_price)}</s> 👑 VIP" if final_price < normal_price else ""
    )
    text = get_ui_text(
        "checkout",
        product=html.escape(str(prod[0])),
        quantity="1",
        price=price_txt,
        total=fmt_curr(final_price),
        balance=fmt_curr(balance),
    )
    # Both payment options are always shown together: Wallet and UPI QR.
    rows = [
        [InlineKeyboardButton(
                text=dyn_button_text("pay_wallet", price=fmt_curr(final_price)), callback_data=f"ckw_{prod_id}"
            )]
    ]
    rows.append(
        [InlineKeyboardButton(
            text=dyn_button_text("pay_upi", price=fmt_curr(final_price)), callback_data=f"cku_{prod_id}"
        )]
    )
    rows.append([InlineKeyboardButton(text="⬅️ BACK", callback_data=product_back_cb(prod_id))])
    await show_screen(call, text, InlineKeyboardMarkup(inline_keyboard=rows))


@dp.callback_query(F.data.startswith("ckw_"))
async def checkout_pay_wallet(call: CallbackQuery):
    prod_id = int(call.data.split("_")[1])
    data = _checkout_price(prod_id, call.from_user.id)
    if not data:
        return await _safe_callback_answer(call, "❌ Product ya user profile nahi mila.", show_alert=True)
    if safe_float(data[1][0]) < data[3]:
        return await _safe_callback_answer(
            call,
            f"❌ Wallet balance kam hai (zarurat {fmt_curr(data[3])}).\nUPI QR se payment kar sakte ho.",
            show_alert=True,
        )
    await _safe_callback_answer(call)
    await finalize_purchase(call.message, call.from_user.id, prod_id)


@dp.callback_query(F.data.startswith("cku_"))
async def checkout_pay_upi_qr(call: CallbackQuery):
    """Create a QR for the exact product price. The key is delivered automatically after payment."""
    prod_id = int(call.data.split("_")[1])
    data = _checkout_price(prod_id, call.from_user.id)
    if not data:
        return await _safe_callback_answer(call, "❌ Product ya user profile nahi mila.", show_alert=True)
    if (data[0][2] or 0) <= 0:
        return await _safe_callback_answer(call, "❌ Ye product abhi out of stock hai.", show_alert=True)
    s_cfg = sukisu_settings()
    if not (s_cfg["enabled"] and s_cfg["key"]):
        return await _safe_callback_answer(
            call, "❌ UPI payment abhi band hai. Wallet se pay karein ya admin se contact karein.", show_alert=True
        )
    if not s_cfg["min"] <= data[3] <= s_cfg["max"]:
        return await _safe_callback_answer(
            call,
            f"❌ UPI payment sirf {fmt_curr(s_cfg['min'])} se {fmt_curr(s_cfg['max'])} tak hota hai.",
            show_alert=True,
        )
    await _safe_callback_answer(call)
    await call.message.edit_text("⏳ <b>Creating Payment Order...</b>", parse_mode="HTML")
    await generate_sukisu_order(call.from_user.id, data[3], call.message, product_id=prod_id)


async def finalize_purchase(target_message: Message, user_id: int, prod_id: int):
    """Secure a key FIRST from the local vault, then deduct balance.
    If fulfilment fails, the user is NOT charged."""
    prod = db_query(
        "SELECT name, price_inr, stock, apk_link, validity, device_limit, category, panel_name "
        "FROM products WHERE id=?",
        (prod_id,),
        fetchone=True,
    )
    user = db_query("SELECT balance, is_vip FROM users WHERE user_id=?", (user_id,), fetchone=True)
    if not prod or not user:
        return await target_message.edit_text(
            "❌ Critical Error: Product/User not found.", reply_markup=back_kb("menu_shop"), parse_mode="HTML"
        )

    normal_price = safe_float(prod[1])
    is_vip = bool(user[1])
    final_price = normal_price - (normal_price * (VIP_DISCOUNT_PERCENTAGE / 100)) if is_vip else normal_price
    savings = normal_price - final_price
    if user[0] < final_price:
        return await target_message.edit_text(
            f"❌ <b>Insufficient Balance!</b>\nYou need {fmt_curr(final_price)}.",
            reply_markup=back_kb("menu_shop"),
            parse_mode="HTML",
        )

    # ---- Keys are secured BEFORE any balance deduction ----
    result = await fulfill_keys(prod_id, 1)
    if not result.get("success"):
        log_activity(user_id, "PURCHASE_FAILED", f"Product ID {prod_id}: {result.get('error')}")
        fail_msg = (
            "❌ <b>Stock currently unavailable. Amount refunded.</b>\n━━━━━━━━━━━━━━━━━━\n"
            "We could not secure a license key right now.\n\n"
            f"📦 <b>Package:</b> {prod[0]}\n"
            f"⚠️ <b>Reason:</b> {result.get('error')}\n\n"
            f"💳 <b>Your balance is safe:</b> {fmt_curr(user[0])} (no amount was deducted)\n"
            f"Please try again later or contact: {ADMIN_CONTACT}"
        )
        return await target_message.edit_text(fail_msg, reply_markup=back_kb("menu_shop"), parse_mode="HTML")

    delivered_key = "\n".join(result["keys"])
    product_full_name = f"{prod[6]} - {prod[7]} ({prod[0]})"

    # ---- Deduct balance only after successful fulfilment ----
    charged = False
    try:
        db_query(
            "UPDATE users SET balance=balance-?, spent=spent+?, orders_count=orders_count+1, total_saved=total_saved+? WHERE user_id=?",
            (final_price, final_price, savings, user_id),
        )
        charged = True
        db_query(
            "INSERT INTO orders (user_id, product_name, price_paid, delivered_key, purchase_date) VALUES (?, ?, ?, ?, ?)",
            (
                user_id,
                product_full_name,
                final_price,
                delivered_key,
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
        log_activity(user_id, "PURCHASE_SUCCESS", f"Product: {product_full_name}, Paid: {final_price}")
        run_in_background(
            send_advanced_notification(
                user_id, "ORDER", final_price, product=product_full_name, key=delivered_key
            )
        )
    except Exception as e:
        logger.error(f"Post-payment failure for user {user_id}: {e}")
        if charged:
            refund_balance(user_id, final_price, savings)
        return await target_message.edit_text(
            "❌ <b>Stock currently unavailable. Amount refunded.</b>\n"
            f"Your balance has been restored. Please contact: {ADMIN_CONTACT}",
            reply_markup=back_kb("menu_shop"),
            parse_mode="HTML",
        )

    msg = (
        f"✅ <b>PURCHASE SUCCESSFUL!</b>\n━━━━━━━━━━━━━━━━━━\n"
        f"📦 <b>Panel:</b> {prod[6]}\n📁 <b>Panel Name:</b> {prod[7]}\n⏱ <b>Package:</b> {prod[0]}\n"
        f"💸 <b>Amount Deducted:</b> {fmt_curr(final_price)}\n📱 <b>Device Limit:</b> {prod[5]}\n━━━━━━━━━━━━━━━━━━\n"
    )
    if prod[3] and prod[3].startswith("http"):
        msg += f"📥 <b>APK Link:</b> <a href='{prod[3]}'>Click Here to Download</a>\n\n"
    msg += f"🔑 <b>Your Exclusive Key:</b>\n<code>{html.escape(delivered_key)}</code>\n\n" + get_ui_text(
        "purchase_footer", contact=ADMIN_CONTACT
    )
    await target_message.edit_text(
        msg, reply_markup=back_kb("menu_shop"), disable_web_page_preview=True, parse_mode="HTML"
    )


# ==============================================================================
# 18. PROFILE, VIP, ORDERS, SUPPORT
# ==============================================================================


@dp.callback_query(F.data == "menu_vip_dash")
async def vip_dashboard(call: CallbackQuery):
    u = db_query(
        "SELECT balance, is_vip, vip_since FROM users WHERE user_id=?", (call.from_user.id,), fetchone=True
    )
    is_vip = bool(u[1])
    status_str = "👑 𝓐𝓬𝓽𝓲𝓿𝓮 𝓛𝓲𝓯𝓮𝓽𝓲𝓶𝓮 ✅" if is_vip else "🔒 𝓝𝓸𝓽 𝓢𝓾𝓫𝓼𝓬𝓻𝓲𝓫𝓮𝓭"
    text = get_ui_text(
        "vip_menu",
        vip_status=status_str,
        vip_discount=f"{VIP_DISCOUNT_PERCENTAGE:g}",
        vip_price=f"{VIP_PRICE_INR:,.2f}",
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    if is_vip:
        text += (
            f"\n<blockquote>📅 <b>𝓜𝓮𝓶𝓫𝓮𝓻 𝓢𝓲𝓷𝓬𝓮</b>  <code>{u[2]}</code></blockquote>\n"
            f"🌟 <i>Enjoy your permanent {VIP_DISCOUNT_PERCENTAGE:g}% discount!</i>"
        )
    else:
        text += f"\n<blockquote>👛 <b>𝓨𝓸𝓾𝓻 𝓑𝓪𝓵𝓪𝓷𝓬𝓮</b>  <code>{fmt_curr(u[0])}</code></blockquote>\n"
        if u[0] >= VIP_PRICE_INR:
            kb.inline_keyboard.append(
                [
                    InlineKeyboardButton(
                        text=f"👑 𝓖𝓮𝓽 𝓥𝓘𝓟 {fmt_curr(VIP_PRICE_INR)}", callback_data="execute_vip_upgrade"
                    )
                ]
            )
        else:
            kb.inline_keyboard.append(
                [
                    InlineKeyboardButton(
                        text=f"🔒 Need {fmt_curr(VIP_PRICE_INR)} to Upgrade",
                        callback_data="ignore_stock_click",
                    )
                ]
            )
            if menu_btn_on("add_balance"):
                kb.inline_keyboard.append(
                    [InlineKeyboardButton(text="💳 Add Balance Now", callback_data="menu_add_balance")]
                )
    kb.inline_keyboard.append([InlineKeyboardButton(text="⬅️ BACK", callback_data="back_main")])
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data == "execute_vip_upgrade")
async def execute_vip_upgrade(call: CallbackQuery):
    u = db_query("SELECT balance, is_vip FROM users WHERE user_id=?", (call.from_user.id,), fetchone=True)
    if u[1]:
        return await _safe_callback_answer(call, "⚠️ You are already a VIP Member!", show_alert=True)
    if u[0] < VIP_PRICE_INR:
        return await _safe_callback_answer(
            call, f"❌ Your balance dropped below {VIP_PRICE_INR}.", show_alert=True
        )
    new_balance = u[0] - VIP_PRICE_INR
    now_date = datetime.now().strftime("%Y-%m-%d")
    db_query(
        "UPDATE users SET balance=?, is_vip=1, vip_since=? WHERE user_id=?",
        (new_balance, now_date, call.from_user.id),
    )
    log_activity(call.from_user.id, "UPGRADED_VIP")
    try:
        await bot.send_message(
            ADMIN_ID,
            f"👑 <b>NEW VIP UPGRADE</b>\n👤 User ID: <code>{call.from_user.id}</code>",
            parse_mode="HTML",
        )
    except:
        pass
    await _safe_callback_answer(call, "👑🎉 Upgrade Successful! You are now a VIP Member.", show_alert=True)
    await vip_dashboard(call)


@dp.callback_query(F.data == "menu_orders")
async def my_orders(call: CallbackQuery):
    orders = db_query(
        "SELECT product_name, delivered_key, purchase_date, price_paid FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (call.from_user.id,),
        fetchall=True,
    )
    if not orders:
        return await call.message.edit_text(
            "🧾 You haven't made any purchases yet. Your vault is empty.",
            reply_markup=back_kb(),
            parse_mode="HTML",
        )
    text = "🧾 <b><u>— YOUR RECENT ORDERS (LAST 10) —</u></b> 🧾\n\n"
    for o in orders:
        text += f"📦 <b>{o[0]}</b> ({fmt_curr(o[3])})\n🔑 <code>{html.escape(o[1] or '')}</code>\n📅 <i>{o[2]}</i>\n━━━━━━━━━━━━━━━━\n"
    await call.message.edit_text(text, reply_markup=back_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "menu_profile")
async def show_profile(call: CallbackQuery):
    u = db_query(
        "SELECT user_id, first_name, account_type, balance, orders_count, spent, joined_date, is_vip FROM users WHERE user_id=?",
        (call.from_user.id,),
        fetchone=True,
    )
    acc_type_display = []
    if u[7]:
        acc_type_display.append(f"{get_emoji('vip')} VIP")
    type_str = (
        " | ".join(acc_type_display) if acc_type_display else f"{get_emoji('regular_user')} Regular User"
    )
    text = (
        f"{get_emoji('grid_id')} <b><u>— YOUR SECURE PROFILE —</u></b> {get_emoji('grid_id')}\n\n"
        f"{get_emoji('grid_id')} <b>Grid ID:</b> <code>{u[0]}</code>\n"
        f"{get_emoji('name')} <b>Name:</b> {html.escape(u[1] or 'User')}\n"
        f"{get_emoji('account_level')} <b>Account Level:</b> {type_str}\n\n"
        f"{get_emoji('wallet_left')} <b>— Wallet —</b> {get_emoji('wallet_right')}\n"
        f"{get_emoji('wallet_left')} <b>Current Balance:</b> {fmt_curr(u[3])} {get_emoji('wallet_right')}\n\n"
        f"{get_emoji('global_stats')} <b>— Global Statistics —</b>\n"
        f"{get_emoji('total_orders')} <b>Total Orders:</b> {u[4]}\n"
        f"{get_emoji('total_spent')} <b>Total Spent:</b> {fmt_curr(u[5])}\n"
    )
    text += f"{get_emoji('joined_grid')} <b>Joined Grid:</b> {u[6]}\n\n"

    # Purchase history is shown directly inside Profile.
    orders = db_query(
        "SELECT delivered_key FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (call.from_user.id,),
        fetchall=True,
    )
    text += "🧾 <b><u>— PURCHASE HISTORY —</u></b> 🧾\n\n"
    if orders:
        for o in orders:
            text += f"🔑 <code>{html.escape(o[0] or '')}</code>\n"
    else:
        text += "📭 <i>No purchases yet.</i>\n"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎟️ Redeem Promo Code", callback_data="redeem_coupon")],
            [InlineKeyboardButton(text="⬅️ BACK", callback_data="back_main")],
        ]
    )
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data == "redeem_coupon")
async def redeem_coupon_start(call: CallbackQuery, state: FSMContext):
    await call.message.edit_text(
        "🎟 <b>Please enter your VIP / Promo redeem code below:</b>",
        reply_markup=back_kb("menu_profile"),
        parse_mode="HTML",
    )
    await state.set_state(UserStates.wait_for_redeem)


@dp.message(UserStates.wait_for_redeem, F.text)
async def process_redeem(m: Message, state: FSMContext):
    code = m.text.strip().upper()
    user_id = m.from_user.id
    if db_query("SELECT * FROM redeemed WHERE user_id=? AND code=?", (user_id, code), fetchone=True):
        await m.answer(
            "❌ Anti-Fraud Alert: You already redeemed this unique code!",
            reply_markup=main_menu_kb(m.from_user.id),
            parse_mode="HTML",
        )
        await state.clear()
        return
    coupon = db_query("SELECT amount, uses_left FROM coupons WHERE code=?", (code,), fetchone=True)
    if not coupon:
        await m.answer(
            "❌ Invalid or Expired Code!", reply_markup=main_menu_kb(m.from_user.id), parse_mode="HTML"
        )
    elif coupon[1] <= 0:
        await m.answer(
            "❌ This code's usage limit has been fully claimed by other users.",
            reply_markup=main_menu_kb(m.from_user.id),
            parse_mode="HTML",
        )
    else:
        db_query("UPDATE users SET balance = balance + ? WHERE user_id=?", (coupon[0], user_id))
        db_query("UPDATE coupons SET uses_left = uses_left - 1 WHERE code=?", (code,))
        db_query("INSERT INTO redeemed (user_id, code) VALUES (?, ?)", (user_id, code))
        log_activity(user_id, "PROMO_REDEEMED", f"Code: {code}, Amount: {coupon[0]}")
        await m.answer(
            f"🎉 <b>Success!</b>\nSafely added {fmt_curr(coupon[0])} to your balance!",
            reply_markup=main_menu_kb(m.from_user.id),
            parse_mode="HTML",
        )
        try:
            user_info = db_query("SELECT first_name FROM users WHERE user_id=?", (user_id,), fetchone=True)
            uname = user_info[0] if user_info else "Unknown User"
            await bot.send_message(
                ADMIN_ID,
                f"🎟 <b>PROMO CODE REDEEMED!</b>\n👤 User: {html.escape(uname or 'User')} (<code>{user_id}</code>)\n🔖 Code: <b>{code}</b>\n💵 Amount: {fmt_curr(coupon[0])}",
                parse_mode="HTML",
            )
        except Exception:
            pass
    await state.clear()


@dp.callback_query(F.data == "menu_how_to")
async def tutorial_system(call: CallbackQuery):
    video_link_query = db_query("SELECT value FROM settings WHERE key='how_to_video'", fetchone=True)
    video_link = video_link_query[0] if video_link_query and video_link_query[0] != "None" else None
    text = get_ui_text("tutorial")
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    if video_link:
        kb.inline_keyboard.append([InlineKeyboardButton(text="📖 Watch Full Video Tutorial", url=video_link)])
    kb.inline_keyboard.append([InlineKeyboardButton(text="⬅️ BACK", callback_data="back_main")])
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data == "menu_support")
async def support_center(call: CallbackQuery):
    telegram_link = get_setting("support_telegram", "https://t.me/YourSupport")
    whatsapp_link = get_setting("support_whatsapp", "https://wa.me/YourNumber")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✈️ Contact on Telegram", url=telegram_link)],
            [InlineKeyboardButton(text="💬 Contact on WhatsApp", url=whatsapp_link)],
            [
                InlineKeyboardButton(text="🎫 Open New Ticket", callback_data="open_ticket"),
                InlineKeyboardButton(text="📋 My Open Tickets", callback_data="my_tickets"),
            ],
            [InlineKeyboardButton(text="⬅️ BACK", callback_data="back_main")],
        ]
    )
    await call.message.edit_text(
        get_ui_text("support"),
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "my_tickets")
async def view_my_tickets(call: CallbackQuery):
    tickets = db_query(
        "SELECT id, message, status, created_at FROM tickets WHERE user_id=? ORDER BY id DESC LIMIT 5",
        (call.from_user.id,),
        fetchall=True,
    )
    if not tickets:
        return await call.message.edit_text(
            "📋 You do not have any active or previous support tickets.",
            reply_markup=back_kb("menu_support"),
            parse_mode="HTML",
        )
    text = "📋 <b><u>— Your Recent Tickets —</u></b> 📋\n\n"
    for t in tickets:
        status_icon = "🟢" if t[2] == "Open" else "🔴"
        text += f"🎫 <b>Ticket #{t[0]}</b> | Status: {status_icon} <b>{t[2]}</b>\n📅 <i>{t[3]}</i>\n📝 <i>{html.escape((t[1] or '')[:80])}...</i>\n\n"
    await call.message.edit_text(text, reply_markup=back_kb("menu_support"), parse_mode="HTML")


@dp.callback_query(F.data == "open_ticket")
async def open_ticket_start(call: CallbackQuery, state: FSMContext):
    await call.message.edit_text(
        "📝 <b>Please type your issue/message below in detail:</b>",
        reply_markup=back_kb("menu_support"),
        parse_mode="HTML",
    )
    await state.set_state(UserStates.wait_for_ticket)


@dp.message(UserStates.wait_for_ticket, F.text)
async def process_ticket(m: Message, state: FSMContext):
    db_query(
        "INSERT INTO tickets (user_id, message, created_at) VALUES (?, ?, ?)",
        (m.from_user.id, m.text, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    await m.answer(
        "✅ <b>Ticket Submitted Successfully!</b> Admins will reply soon.",
        reply_markup=main_menu_kb(m.from_user.id),
        parse_mode="HTML",
    )
    try:
        await bot.send_message(
            ADMIN_ID,
            f"🚨 <b>NEW SUPPORT TICKET</b>\nFrom: <code>{m.from_user.id}</code>\nMsg: {html.escape(m.text)}",
            parse_mode="HTML",
        )
    except:
        pass
    log_activity(m.from_user.id, "OPENED_TICKET")
    await state.clear()


# ==============================================================================
# 19. ADMIN PANEL
# ==============================================================================
@dp.callback_query(F.data == "menu_admin_panel")
async def open_admin_from_menu(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return await _safe_callback_answer(call, "Access denied.", show_alert=True)
    await state.clear()
    await call.message.edit_text(
        "⚙️ <b>Advanced Admin Terminal</b>\n<i>Authorized Access Granted.</i>",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "admin_panel_back")
async def back_to_admin(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.clear()
    await call.message.edit_text(
        "⚙️ <b>Advanced Admin Terminal</b>\n<i>Authorized Access Granted.</i>",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "admin_toggle_vip_sys")
async def toggle_vip_sys(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    res = db_query("SELECT value FROM settings WHERE key='vip_status'", fetchone=True)
    current = res[0] if res else "OFF"
    new_status = "ON" if current == "OFF" else "OFF"
    set_setting("vip_status", new_status)
    await call.message.edit_reply_markup(reply_markup=admin_kb())


@dp.callback_query(F.data == "admin_toggle_phone_verify")
async def toggle_phone_verify(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    new_status = "OFF" if get_setting("phone_verify", "OFF") == "ON" else "ON"
    set_setting("phone_verify", new_status)
    log_activity(call.from_user.id, "ADMIN_PHONE_VERIFY_TOGGLE", new_status)
    await _safe_callback_answer(call, f"Number Verify {new_status}", show_alert=False)
    await call.message.edit_reply_markup(reply_markup=admin_kb())


VLIST_PER_PAGE = 10


def _verified_users() -> list:
    return (
        db_query(
            "SELECT user_id, first_name, username, phone, joined_date FROM users "
            "WHERE phone IS NOT NULL AND phone != '' ORDER BY joined_date DESC",
            fetchall=True,
            commit=False,
        )
        or []
    )


async def _render_verified_list(call: CallbackQuery, page: int):
    rows = _verified_users()
    total_users = (db_query("SELECT COUNT(*) FROM users", fetchone=True, commit=False) or [0])[0]
    pages = max(1, (len(rows) + VLIST_PER_PAGE - 1) // VLIST_PER_PAGE)
    page = max(0, min(page, pages - 1))
    chunk = rows[page * VLIST_PER_PAGE : (page + 1) * VLIST_PER_PAGE]

    lines = [
        f"📋 <b>VERIFIED NUMBERS</b>\n✅ Verified: <b>{len(rows)}</b> / {total_users} users"
        f"  |  Verify System: <b>{get_setting('phone_verify', 'OFF')}</b>\n━━━━━━━━━━━━━━━━━━"
    ]
    if not chunk:
        lines.append("Abhi kisi ne number verify nahi kiya.")
    for i, (uid, name, uname, phone, joined) in enumerate(chunk, start=page * VLIST_PER_PAGE + 1):
        uname_txt = f"@{html.escape(uname)}" if uname else "—"
        lines.append(
            f"<b>{i}.</b> {html.escape(name or 'User')} ({uname_txt})\n"
            f"    📱 <code>{html.escape(phone)}</code>  🆔 <code>{uid}</code>"
        )
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Prev", callback_data=f"admin_vlist_p_{page - 1}"))
    nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="admin_vlist_noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="Next ➡️", callback_data=f"admin_vlist_p_{page + 1}"))
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            nav,
            [InlineKeyboardButton(text="📥 Download Full List (TXT)", callback_data="admin_vlist_dl")],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )
    try:
        await call.message.edit_text("\n".join(lines), reply_markup=kb, parse_mode="HTML")
    except Exception as e:
        logger.debug(f"verified list edit skipped: {e}")


@dp.callback_query(F.data == "admin_verified_list")
async def admin_verified_list(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    await _safe_callback_answer(
        call,
    )
    await _render_verified_list(call, 0)


@dp.callback_query(F.data.startswith("admin_vlist_p_"))
async def admin_verified_list_page(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    await _safe_callback_answer(
        call,
    )
    try:
        page = int(call.data.rsplit("_", 1)[1])
    except ValueError:
        page = 0
    await _render_verified_list(call, page)


@dp.callback_query(F.data == "admin_vlist_noop")
async def admin_verified_list_noop(call: CallbackQuery):
    await _safe_callback_answer(
        call,
    )


@dp.callback_query(F.data == "admin_vlist_dl")
async def admin_verified_list_download(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    rows = _verified_users()
    if not rows:
        return await _safe_callback_answer(call, "Koi verified user nahi hai.", show_alert=True)
    await _safe_callback_answer(
        call,
    )
    out = [f"VERIFIED NUMBERS - {datetime.now().strftime('%Y-%m-%d %H:%M')} | Total: {len(rows)}", "=" * 50]
    for uid, name, uname, phone, joined in rows:
        out.append(
            f"UID: {uid} | NAME: {name or '-'} | USERNAME: {('@' + uname) if uname else '-'} | PHONE: {phone} | JOINED: {joined or '-'}"
        )
    doc = BufferedInputFile(
        "\n".join(out).encode("utf-8"), filename=f"verified_{datetime.now().strftime('%Y%m%d_%H%M')}.txt"
    )
    await call.message.answer_document(doc, caption=f"📋 {len(rows)} verified users")


@dp.callback_query(F.data == "admin_user_control_start")
async def admin_user_control_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📋 Download Full User List", callback_data="admin_download_userlist"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )
    await call.message.edit_text(
        "💻 <b>User Control Terminal</b>\n\n✏️ Enter the <b>User ID</b> or <b>@Username</b> you want to investigate or manage:\n\n👇 <b>OR</b> download the full user CSV format list:",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.manage_target_user)


@dp.callback_query(F.data == "admin_download_userlist")
async def admin_download_userlist(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    users = db_query(
        "SELECT username, user_id, phone, balance, orders_count, is_vip FROM users", fetchall=True
    )
    if not users:
        return await _safe_callback_answer(call, "❌ No users found in the database.", show_alert=True)
    file_content = "FULL DATABASE DUMP\n" + "=" * 100 + "\n"
    for u in users:
        uname = u[0] if u[0] else "No_Username"
        uid = u[1]
        phone = u[2] if u[2] else "No_Phone"
        bal = u[3]
        orders = u[4]
        vip_status = "YES" if u[5] else "NO"
        file_content += f"UID: {uid} | UNAME: {uname} | PHONE: {phone} | BAL: ₹{bal:.2f} | BUY: {orders} | VIP: {vip_status}\n"
    doc = BufferedInputFile(
        file_content.encode("utf-8"), filename=f"DB_{datetime.now().strftime('%Y%m%d')}.txt"
    )
    await call.message.answer_document(
        document=doc, caption="📋 <b>Database export complete.</b>", parse_mode="HTML"
    )
    await _safe_callback_answer(
        call,
    )


@dp.message(AdminStates.manage_target_user, F.text)
async def process_user_lookup(m: Message, state: FSMContext):
    target = m.text.strip().lstrip("@")
    loader_msg = await m.answer("🔎 Searching...")
    await show_user_card(loader_msg, target, state)


async def show_user_card(loader_msg: Message, target: str, state: FSMContext):
    user_q = db_query(
        "SELECT user_id, first_name, username, balance, orders_count, spent, joined_date, is_banned, warnings, is_vip FROM users WHERE user_id=? OR username=? COLLATE NOCASE",
        (target, target),
        fetchone=True,
    )
    if not user_q:
        return await loader_msg.edit_text(
            "❌ Target not found in the grid. Check ID/Username syntax.",
            reply_markup=admin_back_kb(),
            parse_mode="HTML",
        )
    u_id, u_name, u_user, bal, orders, spent, joined, is_banned, warnings, is_vip = user_q
    await state.update_data(target_u_id=u_id)
    status_emoji = "🔴 BANNED" if is_banned else "🟢 ACTIVE"
    tags = []
    if is_vip:
        tags.append("👑 VIP")
    type_str = " | ".join(tags) if tags else "👤 Regular"
    text = f"🛡 <b><u>USER CONTROL TERMINAL</u></b> 🛡\n━━━━━━━━━━━━━━━━━━\n📛 <b>Name:</b> {html.escape(u_name or 'User')} (@{u_user})\n🆔 <b>ID:</b> <code>{u_id}</code>\n📊 <b>Status:</b> {status_emoji}\n🔰 <b>Type:</b> {type_str}\n⚠️ <b>Warnings Issued:</b> {warnings}\n━━━━━━━━━━━━━━━━━━\n💰 <b>Wallet Balance:</b> {fmt_curr(bal)}\n📦 <b>Orders:</b> {orders} | 💸 <b>Total Spent:</b> {fmt_curr(spent)}\n📅 <b>Joined:</b> {joined}"
    ban_btn_text = "Unban ✅" if is_banned else "Ban 🚫"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Add Funds ➕", callback_data=f"usrctrl_add_{u_id}"),
                InlineKeyboardButton(text="Minus Funds ➖", callback_data=f"usrctrl_min_{u_id}"),
            ],
            [
                InlineKeyboardButton(text=ban_btn_text, callback_data=f"usrctrl_ban_{u_id}"),
                InlineKeyboardButton(text="Warn User ⚠️", callback_data=f"usrctrl_warn_{u_id}"),
            ],
            [
                InlineKeyboardButton(
                    text="Give VIP 👑" if not is_vip else "Remove VIP 🚫", callback_data=f"usrctrl_vip_{u_id}"
                )
            ],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )
    await loader_msg.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("usrctrl_"))
async def handle_user_actions(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    action = call.data.split("_")[1]
    u_id = int(call.data.split("_")[2])
    await state.update_data(target_u_id=u_id)
    if action == "ban":
        current_status = db_query("SELECT is_banned FROM users WHERE user_id=?", (u_id,), fetchone=True)[0]
        if current_status == 0:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="✅ Yes, Ban", callback_data=f"confirm_ban_{u_id}"),
                        InlineKeyboardButton(text="❌ Cancel", callback_data="admin_user_control_start"),
                    ]
                ]
            )
            await call.message.edit_text(
                f"⚠️ Are you sure you want to <b>BAN</b> user <code>{u_id}</code>?",
                reply_markup=kb,
                parse_mode="HTML",
            )
            await state.set_state(AdminStates.confirm_ban)
        else:
            db_query("UPDATE users SET is_banned=0 WHERE user_id=?", (u_id,))
            invalidate_user_cache(u_id)
            await _safe_callback_answer(call, "✅ User unbanned successfully!", show_alert=True)
            await show_user_card(call.message, str(u_id), state)
    elif action == "vip":
        current_status = db_query("SELECT is_vip FROM users WHERE user_id=?", (u_id,), fetchone=True)[0]
        if current_status == 1:
            db_query("UPDATE users SET is_vip=0 WHERE user_id=?", (u_id,))
            await _safe_callback_answer(call, "✅ VIP Removed!", show_alert=True)
        else:
            db_query(
                "UPDATE users SET is_vip=1, vip_since=? WHERE user_id=?",
                (datetime.now().strftime("%Y-%m-%d"), u_id),
            )
            await _safe_callback_answer(call, "✅ VIP Granted!", show_alert=True)
        await show_user_card(call.message, str(u_id), state)
    elif action == "add":
        await call.message.edit_text(
            "💰 Enter the amount to <b>ADD</b> to this user's wallet:",
            reply_markup=admin_back_kb(),
            parse_mode="HTML",
        )
        await state.set_state(AdminStates.wait_for_add_money)
    elif action == "min":
        await call.message.edit_text(
            "💸 Enter the amount to <b>DEDUCT</b> from this user's wallet:",
            reply_markup=admin_back_kb(),
            parse_mode="HTML",
        )
        await state.set_state(AdminStates.wait_for_minus_money)
    elif action == "warn":
        await call.message.edit_text(
            "⚠️ Type the strict warning message you want to send directly to this user:",
            reply_markup=admin_back_kb(),
            parse_mode="HTML",
        )
        await state.set_state(AdminStates.wait_for_warning)


@dp.callback_query(F.data.startswith("confirm_ban_"))
async def confirm_ban(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    u_id = int(call.data.split("_")[2])
    db_query("UPDATE users SET is_banned=1 WHERE user_id=?", (u_id,))
    invalidate_user_cache(u_id)
    await _safe_callback_answer(call, "🔴 User has been banned!", show_alert=True)
    await state.clear()
    await show_user_card(call.message, str(u_id), state)


@dp.message(AdminStates.wait_for_add_money, F.text)
async def exec_add_money(m: Message, state: FSMContext):
    try:
        amt = float(m.text)
        data = await state.get_data()
        u_id = data["target_u_id"]
        db_query("UPDATE users SET balance = balance + ? WHERE user_id=?", (amt, u_id))
        await m.answer(
            f"✅ Successfully added {fmt_curr(amt)} to target <code>{u_id}</code>.",
            reply_markup=admin_kb(),
            parse_mode="HTML",
        )
        try:
            await bot.send_message(
                u_id,
                f"💰 <b>Wallet Top-up!</b>\nAdmin has manually added {fmt_curr(amt)} to your wallet.",
                parse_mode="HTML",
            )
        except:
            pass
        await state.clear()
    except ValueError:
        await m.answer("❌ Critical Error: Input must be a valid number.", reply_markup=admin_back_kb())


@dp.message(AdminStates.wait_for_minus_money, F.text)
async def exec_minus_money(m: Message, state: FSMContext):
    try:
        amt = float(m.text)
        data = await state.get_data()
        u_id = data["target_u_id"]
        db_query("UPDATE users SET balance = balance - ? WHERE user_id=?", (amt, u_id))
        await m.answer(
            f"✅ Successfully deducted {fmt_curr(amt)} from target <code>{u_id}</code>.",
            reply_markup=admin_kb(),
            parse_mode="HTML",
        )
        await state.clear()
    except ValueError:
        await m.answer("❌ Critical Error: Input must be a valid number.", reply_markup=admin_back_kb())


@dp.message(AdminStates.wait_for_warning, F.text)
async def exec_warn_user(m: Message, state: FSMContext):
    data = await state.get_data()
    u_id = data["target_u_id"]
    warn_text = m.text
    db_query("UPDATE users SET warnings = warnings + 1 WHERE user_id=?", (u_id,))
    await m.answer(
        f"✅ Official warning dispatched to <code>{u_id}</code>.", reply_markup=admin_kb(), parse_mode="HTML"
    )
    try:
        await bot.send_message(
            u_id,
            f"⚠️ <b>OFFICIAL WARNING FROM SYSTEM ADMIN:</b>\n\n{warn_text}\n\n<i>Subsequent infractions may lead to an automated grid ban.</i>",
            parse_mode="HTML",
        )
    except:
        pass
    await state.clear()


# ==============================================================================
# 20. ADMIN STATISTICS
# ==============================================================================
@dp.callback_query(F.data == "admin_view_stats")
async def admin_dashboard_stats(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    t_users = db_query("SELECT COUNT(*) FROM users", fetchone=True)[0]
    t_vip = db_query("SELECT COUNT(*) FROM users WHERE is_vip=1", fetchone=True)[0]
    t_prods = db_query("SELECT COUNT(*) FROM products", fetchone=True)[0]
    t_keys = db_query("SELECT COUNT(*) FROM product_keys WHERE is_used=0", fetchone=True)[0]
    t_rev = db_query("SELECT SUM(spent) FROM users", fetchone=True)[0] or 0.0
    today_str = datetime.now().strftime("%Y-%m-%d")
    msg = f"📊 <b><u>GRID INTELLIGENCE DASHBOARD</u></b> 📊\n━━━━━━━━━━━━━━━━━━\n👥 <b>Total Grid Users:</b> {t_users}\n👑 <b>Elite VIP Members:</b> {t_vip}\n━━━━━━━━━━━━━━━━━━\n📦 <b>Active Products:</b> {t_prods}\n🔑 <b>Unused Keys in Vault:</b> {t_keys}\n💰 <b>Total Gross Revenue:</b> {fmt_curr(t_rev)}\n━━━━━━━━━━━━━━━━━━"
    await call.message.edit_text(msg, reply_markup=admin_back_kb(), parse_mode="HTML")


# ==============================================================================
# 21. ADMIN PRODUCT MANAGEMENT
# ==============================================================================


# ----- Quick: Add Duration / Validity to an EXISTING panel -----
@dp.callback_query(F.data == "admin_add_duration")
async def admin_add_duration_start(call: CallbackQuery, state: FSMContext):
    """Pick category → existing panel → then only the new package fields."""
    if call.from_user.id != ADMIN_ID:
        return
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for cat in get_categories():
        kb.inline_keyboard.append(
            [InlineKeyboardButton(text=f"{get_category_emoji(cat)} {cat}", callback_data=f"adddur_cat_{cat}")]
        )
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")]
    )
    await call.message.edit_text(
        "⏱ <b>Add Duration / Validity</b>\n\n"
        "Existing panel pe naya package (1 Day, 1 Month, etc.) add karo.\n"
        "<b>Step 1:</b> Category choose karo:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("adddur_cat_"))
async def add_duration_category(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    category = call.data.split("adddur_cat_", 1)[1]
    await state.update_data(cat=category)
    panels = db_query(
        "SELECT DISTINCT panel_name FROM products WHERE category LIKE ? AND panel_name != '' ORDER BY panel_name",
        (category + "%",),
        fetchall=True,
    )
    if not panels:
        return await call.message.edit_text(
            f"❌ Is category me koi panel nahi mila.\nPehle <b>Add Product</b> se naya panel banao.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="➕ Add Product", callback_data="admin_add_prod")],
                    [InlineKeyboardButton(text="⬅️ Back", callback_data="admin_add_duration")],
                ]
            ),
            parse_mode="HTML",
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for p in panels:
        panel = p[0]
        # Show how many durations already exist
        cnt = db_query(
            "SELECT COUNT(*) FROM products WHERE category LIKE ? AND panel_name LIKE ?",
            (category + "%", panel + "%"),
            fetchone=True,
        )
        n = cnt[0] if cnt else 0
        kb.inline_keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"{get_panel_emoji(panel)} {panel} ({n} durations)",
                    callback_data=cb(f"adddur_pnl|{category[:30]}|{panel[:40]}"),
                )
            ]
        )
    kb.inline_keyboard.append([InlineKeyboardButton(text="⬅️ Back", callback_data="admin_add_duration")])
    await call.message.edit_text(
        f"⏱ <b>Add Duration</b>\nCategory: <b>{category}</b>\n\n"
        f"<b>Step 2:</b> Panel choose karo (existing durations count dikh raha hai):",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await _safe_callback_answer(
        call,
    )


@dp.callback_query(F.data.startswith("adddur_pnl|"))
async def add_duration_panel_picked(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    parts = call.data.split("|", 2)
    if len(parts) < 3:
        return await _safe_callback_answer(call, "Invalid selection.", show_alert=True)
    category, panel = parts[1], parts[2]
    # Prefill APK from an existing package of this panel (if any)
    row = db_query(
        "SELECT apk_link, device_limit FROM products WHERE category LIKE ? AND panel_name LIKE ? LIMIT 1",
        (category + "%", panel + "%"),
        fetchone=True,
    )
    apk = row[0] if row and row[0] else ""
    device = row[1] if row and row[1] else "1 Device"
    await state.update_data(cat=category, panel_name=panel, apk=apk, device_limit=device)
    # List existing durations for clarity
    existing = (
        db_query(
            "SELECT name, price_inr, stock FROM products WHERE category LIKE ? AND panel_name LIKE ? ORDER BY id",
            (category + "%", panel + "%"),
            fetchall=True,
        )
        or []
    )
    lines = (
        "\n".join([f"• {e[0]} — {fmt_curr(safe_float(e[1]))} (stock {e[2]})" for e in existing])
        or "• (none yet)"
    )
    await call.message.edit_text(
        f"⏱ <b>Add Duration → {panel}</b>\n"
        f"Category: <b>{category}</b>\n\n"
        f"<b>Existing packages:</b>\n{lines}\n\n"
        f"<b>Step 3:</b> Naye package ka <b>DURATION NAME</b> bhejo\n"
        f"(e.g. <code>1 Day</code>, <code>7 Days</code>, <code>1 Month</code>):",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.add_prod_name)
    await _safe_callback_answer(
        call,
    )


@dp.callback_query(F.data.startswith("add_more_dur|"))
async def add_more_duration_same_panel(call: CallbackQuery, state: FSMContext):
    """After saving one package – instantly start another duration on same panel."""
    if call.from_user.id != ADMIN_ID:
        return
    parts = call.data.split("|", 2)
    if len(parts) < 3:
        return await _safe_callback_answer(call, "Invalid data.", show_alert=True)
    category, panel = parts[1], parts[2]
    data = await state.get_data()
    apk = data.get("apk") or ""
    if not apk:
        row = db_query(
            "SELECT apk_link FROM products WHERE category LIKE ? AND panel_name LIKE ? LIMIT 1",
            (category + "%", panel + "%"),
            fetchone=True,
        )
        apk = row[0] if row and row[0] else ""
    await state.clear()
    await state.update_data(cat=category, panel_name=panel, apk=apk)
    existing = (
        db_query(
            "SELECT name, price_inr, stock FROM products WHERE category LIKE ? AND panel_name LIKE ? ORDER BY id",
            (category + "%", panel + "%"),
            fetchall=True,
        )
        or []
    )
    lines = (
        "\n".join([f"• {e[0]} — {fmt_curr(safe_float(e[1]))} (stock {e[2]})" for e in existing])
        or "• (none yet)"
    )
    await call.message.edit_text(
        f"⏱ <b>Add Another Duration → {panel}</b>\n"
        f"Category: <b>{category}</b>\n\n"
        f"<b>Existing packages:</b>\n{lines}\n\n"
        f"Naye package ka <b>DURATION NAME</b> bhejo\n"
        f"(e.g. <code>1 Day</code>, <code>7 Days</code>, <code>1 Month</code>):",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.add_prod_name)
    await _safe_callback_answer(
        call,
    )


@dp.callback_query(F.data == "admin_add_prod")
async def add_prod_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for cat in get_categories():
        kb.inline_keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"{get_category_emoji(cat)} {cat}", callback_data=f"addprod_cat_{cat}"
                )
            ]
        )
    kb.inline_keyboard.append([InlineKeyboardButton(text="❌ Cancel", callback_data="admin_panel_back")])
    await call.message.edit_text(
        "<b>Step 1:</b> Choose the <b>Category</b> for this product:", reply_markup=kb, parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("addprod_cat_"))
async def add_prod_category_selected(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    category = call.data.split("addprod_cat_", 1)[1]
    await state.update_data(cat=category)
    await call.message.edit_text(
        f"<b>Step 2:</b> Enter <b>PANEL NAME</b>\n(e.g., 'MST PANEL', 'DRIP PANEL'):",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.add_prod_panel_name)


@dp.message(AdminStates.add_prod_panel_name, F.text)
async def add_prod_panel_name(m: Message, state: FSMContext):
    await state.update_data(panel_name=m.text)
    await m.answer(
        "<b>Step 3:</b> Enter <b>PACKAGE DURATION/DATE NAME</b>\n(e.g., '7 Days', '1 Month'):",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )
    await state.set_state(AdminStates.add_prod_name)


@dp.message(AdminStates.add_prod_name, F.text)
async def add_prod_name(m: Message, state: FSMContext):
    # Package duration name is the only user-facing validity label.
    # Auto-fill DB fields so we no longer ask separate Validity / Device Limit steps.
    name = (m.text or "").strip()
    await state.update_data(
        name=name,
        validity=name,  # display validity = package name
        device_limit="1 Device",  # fixed default (editable later from Manage Products)
    )
    await m.answer("💰 Enter standard **User Price** in Rupees (₹) (e.g., 500):", parse_mode="HTML", reply_markup=admin_back_kb())
    await state.set_state(AdminStates.add_prod_price)


async def _ask_product_keys(message: Message, state: FSMContext) -> None:
    await message.answer(
        "📥 <b>Vault Injection Phase</b>\n\n"
        "Paste all the license <b>Keys</b> exactly as formatted (1 key per newline).\n\n"
        "No keys yet? Send <code>none</code> or <code>skip</code> to save the package without stock.",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )
    await state.set_state(AdminStates.add_prod_keys)


async def _prompt_apk_or_skip(message_or_call, state: FSMContext):
    """If APK already known for this panel, allow keeping it with one tap."""
    data = await state.get_data()
    existing_apk = (data.get("apk") or "").strip()
    if existing_apk:
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Keep same APK link", callback_data="keep_existing_apk")],
                [InlineKeyboardButton(text="✏️ Enter different APK / none", callback_data="enter_new_apk")],
            ]
        )
        text = (
            f"🔗 <b>APK / Payload link</b>\n\n"
            f"Is panel pe pehle se link hai:\n<code>{existing_apk[:120]}</code>\n\n"
            f"Same rakhna hai ya naya enter karna hai?"
        )
        if hasattr(message_or_call, "message"):
            await message_or_call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        else:
            await message_or_call.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        tip = "🔗 Enter direct APK/Payload Download Link (or type 'none' to omit):"
        if hasattr(message_or_call, "message"):
            await message_or_call.message.edit_text(tip, reply_markup=admin_back_kb(), parse_mode="HTML")
        else:
            await message_or_call.answer(tip, parse_mode="HTML", reply_markup=admin_back_kb())
        await state.set_state(AdminStates.add_prod_apk)


@dp.message(AdminStates.add_prod_price, F.text)
async def add_prod_price(m: Message, state: FSMContext):
    try:
        await state.update_data(price=float(m.text))
    except ValueError:
        return await m.answer("❌ Invalid input datatype! Must be numerical.", reply_markup=admin_back_kb())
    await _prompt_apk_or_skip(m, state)


@dp.callback_query(F.data == "keep_existing_apk")
async def keep_existing_apk(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await _ask_product_keys(call.message, state)
    await _safe_callback_answer(
        call,
    )


@dp.callback_query(F.data == "enter_new_apk")
async def enter_new_apk(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await call.message.edit_text(
        "🔗 Enter direct APK/Payload Download Link (or type <code>none</code> to omit):",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.add_prod_apk)
    await _safe_callback_answer(
        call,
    )


@dp.message(AdminStates.add_prod_apk, F.text)
async def add_prod_apk(m: Message, state: FSMContext):
    await state.update_data(apk="" if m.text.lower() == "none" else m.text)
    await _ask_product_keys(m, state)


def _persist_new_product(data: Dict[str, Any], keys: List[str]) -> int:
    """Insert a new product + its local keys. Returns the new product id."""
    stock = len(keys)
    conn = _get_db()
    try:
        c = conn.cursor()
        c.execute(
            "INSERT INTO products (category, panel_name, name, price_inr, stock, apk_link, validity, device_limit) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                data["cat"],
                data["panel_name"],
                data["name"],
                data["price"],
                stock,
                data.get("apk") or "",
                data.get("validity") or data.get("name") or "Lifetime",
                data.get("device_limit") or "1 Device",
            ),
        )
        prod_id = c.lastrowid
        for k in keys:
            c.execute("INSERT INTO product_keys (product_id, key_text) VALUES (?, ?)", (prod_id, k))
        conn.commit()
        return prod_id
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        logger.error(f"_persist_new_product failed: {e}")
        raise


def _new_product_success_text(data: Dict[str, Any], stock: int) -> str:
    return (
        "✅ <b>Data Deployment Successful!</b>\n\n"
        f"📦 Panel '{data['cat']}' -> Panel Name '{data['panel_name']}' -> Package '{data['name']}'\n"
        f"🔒 Vault Stock: {stock} Keys injected.\n"
        f"💰 User Price: {fmt_curr(data['price'])}\n\n"
        "<i>Same panel pe aur duration add karne ke liye neeche button use karo.</i>"
    )


def _after_product_save_kb(data: Dict[str, Any]) -> InlineKeyboardMarkup:
    """Keyboard shown after saving a package – quick path to add another duration."""
    cat = data.get("cat", "")
    panel = data.get("panel_name", "")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"⏱ Add Another Duration → {panel}",
                    callback_data=cb(f"add_more_dur|{cat[:30]}|{panel[:40]}"),
                )
            ],
            [InlineKeyboardButton(text="➕ New Product (full)", callback_data="admin_add_prod")],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )


@dp.message(AdminStates.add_prod_keys, F.text)
async def add_prod_keys(m: Message, state: FSMContext):
    raw = (m.text or "").strip()
    skip_words = {"none", "skip", "no", "0", "-"}
    if not raw or raw.lower() in skip_words:
        keys = []
    else:
        keys = [k.strip() for k in raw.split("\n") if k.strip()]
    data = await state.get_data()
    try:
        _persist_new_product(data, keys)
    except Exception as e:
        return await m.answer(f"❌ Failed to save product: {e}", reply_markup=admin_kb(), parse_mode="HTML")
    await m.answer(
        _new_product_success_text(data, len(keys)),
        reply_markup=_after_product_save_kb(data),
        parse_mode="HTML",
    )
    await state.set_state(None)
    await state.update_data(
        cat=data.get("cat"),
        panel_name=data.get("panel_name"),
        apk=data.get("apk", ""),
        name=None,
        validity=None,
        device_limit=None,
        price=None,
    )


@dp.callback_query(F.data == "admin_manage_prods")
async def admin_manage_prods(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    prods = db_query(
        "SELECT id, name, category, panel_name, stock, is_active FROM products ORDER BY category, panel_name",
        fetchall=True,
    )
    if not prods:
        return await call.message.edit_text(
            "📦 Store Database is completely empty.", reply_markup=admin_back_kb(), parse_mode="HTML"
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for p in prods:
        status_dot = "🟢" if p[5] else "🔴"
        panel_name = p[3] if p[3] is not None else ""
        kb.inline_keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"{status_dot} [{p[2]}] {panel_name} - {p[1]} (Stock: {p[4]})",
                    callback_data=f"admin_view_p_{p[0]}",
                )
            ]
        )
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")]
    )
    await call.message.edit_text(
        "📦 <b>Database Editor: Select Node to modify</b>", reply_markup=kb, parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("admin_view_p_"))
async def admin_view_product(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    await render_product(call, int(call.data.split("_")[3]))


async def render_product(call: CallbackQuery, p_id: int):
    try:
        prod = db_query("SELECT * FROM products WHERE id=?", (p_id,), fetchone=True)
        if not prod:
            return await _safe_callback_answer(call, "❌ Architecture fault: Node lost!", show_alert=True)
        panel_name = prod[2] if prod[2] is not None else ""
        price_inr = safe_float(prod[4])
        text = f"📦 <b><u>NODE DEEP DIVE DETAILS</u></b>\n━━━━━━━━━━━━━━━━━━\n<b>ID:</b> <code>{prod[0]}</code>\n<b>Panel Group:</b> {prod[1]}\n<b>Panel Name:</b> {panel_name}\n<b>Package Date/Time:</b> {prod[3]}\n<b>Standard Price:</b> {fmt_curr(price_inr)}\n<b>Vault Stock:</b> {prod[6]}\n<b>Payload Link:</b> {prod[7] if prod[7] else 'None'}\n<b>Time Config:</b> {prod[8]}\n<b>HWID Limit:</b> {prod[9]}\n<b>Visibility:</b> {'Active' if prod[10] else 'Hidden'}\n━━━━━━━━━━━━━━━━━━"
        toggle_btn_text = "Hide Product 👁‍🗨" if prod[10] else "Unhide Product 👁"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Edit Panel Group 🏷️", callback_data=f"edit_p_{p_id}_cat"),
                    InlineKeyboardButton(
                        text="Edit Panel Name 🏷️", callback_data=f"edit_p_{p_id}_panel_name"
                    ),
                ],
                [InlineKeyboardButton(text="Edit Package Name ✏️", callback_data=f"edit_p_{p_id}_name")],
                [InlineKeyboardButton(text="Edit Price 💰", callback_data=f"edit_p_{p_id}_price")],
                [
                    InlineKeyboardButton(text="Edit Validity ⏳", callback_data=f"edit_p_{p_id}_validity"),
                    InlineKeyboardButton(text="Edit Device 📱", callback_data=f"edit_p_{p_id}_device"),
                ],
                [
                    InlineKeyboardButton(text="Edit APK Link 🔗", callback_data=f"edit_p_{p_id}_apk"),
                    InlineKeyboardButton(text="Add Keys ➕", callback_data=f"edit_p_{p_id}_keys"),
                ],
                [
                    InlineKeyboardButton(text="Delete Key 🗑", callback_data=f"delkey_p_{p_id}"),
                    InlineKeyboardButton(text=toggle_btn_text, callback_data=f"toggle_p_{p_id}"),
                ],
                [
                    InlineKeyboardButton(
                        text=f"⏱ Add Duration to {panel_name or 'Panel'}",
                        callback_data=cb(f"add_more_dur|{(prod[1] or '')[:30]}|{(panel_name or '')[:40]}"),
                    )
                ],
                [
                    InlineKeyboardButton(text="Nuke Full Node 🗑", callback_data=f"delete_p_{p_id}"),
                    InlineKeyboardButton(text="⬅️ BACK", callback_data="admin_manage_prods"),
                ],
            ]
        )
        await call.message.edit_text(text, reply_markup=kb, disable_web_page_preview=True, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error in admin_view_product: {e}")
        await call.message.edit_text(
            f"❌ Error loading product: {str(e)}", reply_markup=admin_back_kb(), parse_mode="HTML"
        )


@dp.callback_query(F.data.startswith("toggle_p_"))
async def admin_toggle_product(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    p_id = int(call.data.split("_")[2])
    current = db_query("SELECT is_active FROM products WHERE id=?", (p_id,), fetchone=True)[0]
    new_val = 0 if current == 1 else 1
    db_query("UPDATE products SET is_active=? WHERE id=?", (new_val, p_id))
    await _safe_callback_answer(call, "Visibility updated successfully!", show_alert=True)
    await render_product(call, p_id)


# ==============================================================================
# 22. EDIT PRODUCT FIELDS
# ==============================================================================
@dp.callback_query(F.data.startswith("edit_p_"))
async def start_edit_product(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    # Use split with maxsplit=3 to keep field name intact (may contain underscores)
    parts = call.data.split("_", 3)
    if len(parts) < 4:
        return await _safe_callback_answer(call, "Invalid callback data.", show_alert=True)
    p_id = int(parts[2])
    field = parts[3]
    await state.update_data(edit_p_id=p_id, edit_field=field)
    if field == "keys":
        await call.message.edit_text(
            "📥 <b>Vault Injection</b>\nPaste the <b>NEW KEYS</b> to append to the stock (1 key per line):",
            reply_markup=admin_back_kb(),
            parse_mode="HTML",
        )
        await state.set_state(AdminStates.wait_for_add_keys)
    else:
        field_name_map = {
            "cat": "New Panel Group/Category Name",
            "panel_name": "New Panel Name",
            "name": "New Package/Date Name",
            "price": "New Standard Price in ₹",
            "validity": "New Time Validity String",
            "device": "New HWID Limit String",
            "apk": 'New Payload Link (or type "none")',
        }
        await call.message.edit_text(
            f"✏️ Input the required data for: <b>{field_name_map.get(field, field)}</b>",
            reply_markup=admin_back_kb(),
            parse_mode="HTML",
        )
        await state.set_state(AdminStates.wait_for_new_value)


@dp.message(AdminStates.wait_for_new_value, F.text)
async def process_edit_value(m: Message, state: FSMContext):
    data = await state.get_data()
    p_id = data["edit_p_id"]
    field = data["edit_field"]
    new_val = m.text.strip()

    # Convert price fields to float, others remain strings
    if field == "price":
        try:
            new_val = float(new_val)
        except ValueError:
            return await m.answer("❌ Invalid number format. Please enter a valid price (e.g., 500).", reply_markup=admin_back_kb())
    elif field == "apk":
        new_val = "" if new_val.lower() == "none" else new_val
    # For panel_name, cat, name, validity, device, duration – keep as string

    db_col_map = {
        "cat": "category",
        "panel_name": "panel_name",
        "name": "name",
        "price": "price_inr",
        "validity": "validity",
        "device": "device_limit",
        "apk": "apk_link",
    }
    db_query(f"UPDATE products SET {db_col_map[field]}=? WHERE id=?", (new_val, p_id))
    await m.answer("✅ <b>Node updated gracefully!</b>", reply_markup=admin_kb(), parse_mode="HTML")
    await state.clear()


@dp.message(AdminStates.wait_for_add_keys, F.text)
async def process_add_keys(m: Message, state: FSMContext):
    data = await state.get_data()
    p_id = data["edit_p_id"]
    keys = [k.strip() for k in m.text.strip().split("\n") if k.strip()]
    if len(keys) == 0:
        return await m.answer(
            "❌ Protocol breach: Zero valid keys found.", reply_markup=admin_kb(), parse_mode="HTML"
        )
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    for k in keys:
        c.execute("INSERT INTO product_keys (product_id, key_text) VALUES (?, ?)", (p_id, k))
    c.execute("UPDATE products SET stock = stock + ? WHERE id=?", (len(keys), p_id))
    conn.commit()
    conn.close()
    await m.answer(
        f"✅ <b>Vault Secure!</b> {len(keys)} new keys appended and encrypted.",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )
    await state.clear()


# ==============================================================================
# 23. BULK KEY VAULT INGESTION (dedicated admin menu)
# ==============================================================================
@dp.callback_query(F.data == "admin_bulk_keys")
async def admin_bulk_keys(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    prods = db_query(
        "SELECT id, name, category, panel_name, stock FROM products ORDER BY category, panel_name",
        fetchall=True,
    )
    if not prods:
        return await call.message.edit_text(
            "📦 No products exist yet. Add a product first.", reply_markup=admin_back_kb(), parse_mode="HTML"
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for p in prods:
        kb.inline_keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"[{p[2]}] {p[3]} - {p[1]} (Stock: {p[4]})", callback_data=f"bulkkeys_p_{p[0]}"
                )
            ]
        )
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")]
    )
    await call.message.edit_text(
        "🔑 <b>Bulk Key Vault Ingestion</b>\nSelect a product to inject keys into:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("bulkkeys_p_"))
async def admin_bulk_keys_select(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    p_id = int(call.data.split("_")[2])
    prod = db_query("SELECT name, category, panel_name FROM products WHERE id=?", (p_id,), fetchone=True)
    if not prod:
        return await _safe_callback_answer(call, "Product not found.", show_alert=True)
    await state.update_data(edit_p_id=p_id)
    await state.set_state(AdminStates.wait_for_add_keys)
    await call.message.edit_text(
        f"🔑 <b>Bulk Ingestion → {prod[1]} / {prod[2]} / {prod[0]}</b>\n\n"
        "Paste the keys now (1 key per newline). They will be appended to the vault:",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await _safe_callback_answer(
        call,
    )


@dp.callback_query(F.data.startswith("delete_p_"))
async def admin_delete_product(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    p_id = int(call.data.split("_")[2])
    db_query("DELETE FROM products WHERE id=?", (p_id,))
    db_query("DELETE FROM product_keys WHERE product_id=?", (p_id,))
    await _safe_callback_answer(call, "☢️ Nuclear wipe successful! Node and vault deleted.", show_alert=True)
    await admin_manage_prods(call)


@dp.callback_query(F.data.startswith("delkey_p_"))
async def admin_delete_key_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    p_id = int(call.data.split("_")[2])
    await state.update_data(del_p_id=p_id)
    await call.message.edit_text(
        "🗑 Send the <b>exact string match</b> of the key you wish to purge from the vault:",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_delete_key)


@dp.message(AdminStates.wait_for_delete_key, F.text)
async def process_delete_key(m: Message, state: FSMContext):
    data = await state.get_data()
    p_id = data["del_p_id"]
    key_to_delete = m.text.strip()
    key_data = db_query(
        "SELECT id, is_used FROM product_keys WHERE product_id=? AND key_text=?",
        (p_id, key_to_delete),
        fetchone=True,
    )
    if not key_data:
        return await m.answer(
            "❌ Key not found. Check logs and try again.", reply_markup=admin_back_kb(), parse_mode="HTML"
        )
    if key_data[1] == 1:
        return await m.answer(
            "⚠️ Action Blocked: This key has already been dispatched to a user.",
            reply_markup=admin_back_kb(),
            parse_mode="HTML",
        )
    db_query("DELETE FROM product_keys WHERE id=?", (key_data[0],))
    db_query("UPDATE products SET stock = stock - 1 WHERE id=?", (p_id,))
    await m.answer(
        f"✅ Key <code>{key_to_delete}</code> securely purged from vault.\n📦 Database indices updated.",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )
    await state.clear()


# ==============================================================================
# 24. ADMIN TICKETS, BROADCAST, COUPONS
# ==============================================================================
@dp.callback_query(F.data == "admin_view_tickets")
async def admin_view_tickets(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    tickets = db_query(
        "SELECT id, user_id, message, created_at FROM tickets WHERE status='Open' LIMIT 1", fetchall=True
    )
    if not tickets:
        return await _safe_callback_answer(call, "✅ Zero pending issues. Grid is clean!", show_alert=True)
    t = tickets[0]
    text = f"🎫 <b><u>ACTIVE TICKET #{t[0]}</u></b>\n👤 <b>Origin UID:</b> <code>{t[1]}</code>\n📅 <b>Timestamp:</b> {t[3]}\n\n📝 <b>Payload:</b>\n{html.escape(t[2] or '')}"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💬 Formulate Reply", callback_data=f"reply_ticket_{t[0]}_{t[1]}")],
            [InlineKeyboardButton(text="❌ Force Close Ticket", callback_data=f"close_ticket_{t[0]}")],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("close_ticket_"))
async def close_ticket(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    ticket_id = call.data.split("_")[2]
    db_query("UPDATE tickets SET status='Closed' WHERE id=?", (ticket_id,))
    await _safe_callback_answer(call, "✅ Status set to Closed.", show_alert=True)
    await admin_view_tickets(call)


@dp.callback_query(F.data.startswith("reply_ticket_"))
async def reply_ticket_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    data = call.data.split("_")
    ticket_id, user_id = data[2], data[3]
    await state.update_data(ticket_id=ticket_id, user_id=user_id)
    await call.message.edit_text(
        f"💬 Formulating reply for node <code>{user_id}</code>.\n\nType your message payload:",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.ticket_reply_msg)


@dp.message(AdminStates.ticket_reply_msg, F.text)
async def send_ticket_reply(m: Message, state: FSMContext):
    data = await state.get_data()
    try:
        await bot.send_message(
            data["user_id"],
            f"📞 <b>Admin Reply (Ref #{data['ticket_id']}):</b>\n\n{m.text}",
            parse_mode="HTML",
        )
        db_query("UPDATE tickets SET status='Closed' WHERE id=?", (data["ticket_id"],))
        await m.answer(
            "✅ Payload delivered and connection closed successfully.",
            reply_markup=admin_kb(),
            parse_mode="HTML",
        )
    except Exception as e:
        await m.answer(f"❌ Transmission Error: {e}", reply_markup=admin_kb(), parse_mode="HTML")
    await state.clear()


@dp.callback_query(F.data == "admin_broadcast_btn")
async def admin_broadcast_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await call.message.edit_text(
        "📢 <b>Mass Broadcast Protocol</b>\n\nSend the rich message payload you wish to transmit globally across the grid:",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.broadcast_msg)


@dp.message(AdminStates.broadcast_msg)
async def admin_broadcast_send(message: Message, state: FSMContext):
    # Clear first: otherwise anything typed while sending was broadcast too.
    await state.clear()
    users = db_query("SELECT user_id FROM users", fetchall=True) or []
    sent, failed = 0, 0
    status = await message.answer(f"⏳ Broadcast started for {len(users)} users...")
    for (user_id,) in users:
        for attempt in range(2):
            try:
                await message.send_copy(chat_id=user_id)
                sent += 1
            except TelegramRetryAfter as e:
                if attempt == 0:
                    await asyncio.sleep(e.retry_after)
                    continue
                failed += 1
            except Exception:
                failed += 1
            break
        await asyncio.sleep(0.05)
    await status.edit_text(
        f"✅ <b>Broadcast Complete!</b>\n\n🟢 Sent: {sent}\n🔴 Failed/blocked: {failed}",
        reply_markup=admin_kb(),
    )


@dp.callback_query(F.data == "admin_create_coupon")
async def admin_create_coupon_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await call.message.edit_text(
        "🎟 Enter a highly secure alphanumeric sequence for the Promo Code:",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.add_coupon_code)


@dp.message(AdminStates.add_coupon_code, F.text)
async def admin_coupon_code(m: Message, state: FSMContext):
    await state.update_data(code=m.text.strip().upper())
    await m.answer("💰 Enter the monetary reward payload in <b>RUPEES (₹)</b>:", parse_mode="HTML", reply_markup=admin_back_kb())
    await state.set_state(AdminStates.add_coupon_amount)


@dp.message(AdminStates.add_coupon_amount, F.text)
async def admin_coupon_amount(m: Message, state: FSMContext):
    try:
        await state.update_data(amount=float(m.text))
        await m.answer("👥 Enter the exact maximum threshold uses for this code:", parse_mode="HTML", reply_markup=admin_back_kb())
        await state.set_state(AdminStates.add_coupon_uses)
    except ValueError:
        await m.answer("❌ Non-numerical data detected. Aborting.", reply_markup=admin_back_kb())


@dp.message(AdminStates.add_coupon_uses, F.text)
async def admin_coupon_uses(m: Message, state: FSMContext):
    try:
        uses = int(m.text)
        data = await state.get_data()
        db_query(
            "INSERT OR REPLACE INTO coupons (code, amount, uses_left) VALUES (?, ?, ?)",
            (data["code"], data["amount"], uses),
        )
        await m.answer(
            f"✅ Protocol <b>{data['code']}</b> encoded!\nReward Vector: {fmt_curr(data['amount'])}\nThreshold Limit: {uses} executions.",
            reply_markup=admin_kb(),
            parse_mode="HTML",
        )
        await state.clear()
    except ValueError:
        await m.answer("❌ Non-numerical data detected. Aborting.", reply_markup=admin_back_kb())


@dp.callback_query(F.data == "admin_toggle_bot")
async def toggle_bot(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    res = db_query("SELECT value FROM settings WHERE key='bot_status'", fetchone=True)
    current = res[0] if res else "ON"
    new_status = "OFF" if current == "ON" else "ON"
    set_setting("bot_status", new_status)
    await call.message.edit_reply_markup(reply_markup=admin_kb())


@dp.callback_query(F.data == "admin_set_video")
async def admin_set_video_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await call.message.edit_text(
        "📹 Input direct streaming / YouTube Link for Tutorial system:\n<i>(Or type 'None' to clear registry):</i>",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_howto_video)


@dp.message(AdminStates.wait_for_howto_video, F.text)
async def exec_set_video(m: Message, state: FSMContext):
    link = m.text.strip()
    set_setting("how_to_video", link)
    await m.answer("✅ Routing complete. Video linked.", reply_markup=admin_kb(), parse_mode="HTML")
    await state.clear()


@dp.callback_query(F.data == "admin_edit_emojis")
async def admin_edit_emojis(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    rows = db_query("SELECT key, value FROM settings WHERE key LIKE 'emoji_%' ORDER BY key", fetchall=True)
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for row in rows:
        key = row[0]
        slot = key.replace("emoji_", "")
        current_id = row[1] if row[1] else "Not set"
        kb.inline_keyboard.append(
            [InlineKeyboardButton(text=f"{slot} (ID: {current_id})", callback_data=f"edit_emoji_{slot}")]
        )
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")]
    )
    await call.message.edit_text(
        "🎨 <b>Edit All Emojis</b>\nChoose an emoji slot to change its ID:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("edit_emoji_"))
async def admin_edit_emoji_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    slot = call.data.split("edit_emoji_", 1)[1]
    await state.update_data(emoji_slot=slot)
    current = get_setting(f"emoji_{slot}", "Not set")
    await call.message.edit_text(
        f"✏️ Enter new emoji ID for <b>{slot}</b>:\nCurrent: {current}\n(Leave empty to reset to default)",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_emoji_slot)


@dp.message(AdminStates.wait_for_emoji_slot, F.text)
async def save_emoji_slot(m: Message, state: FSMContext):
    data = await state.get_data()
    slot = data["emoji_slot"]
    new_id = m.text.strip()
    if new_id == "":
        delete_setting(f"emoji_{slot}")
        await m.answer(f"✅ Reset emoji for '{slot}' to default.", reply_markup=admin_kb(), parse_mode="HTML")
    else:
        # Accept normal Unicode emojis only (reject pure numeric premium IDs)
        if new_id.isdigit():
            await m.answer(
                "❌ Premium/custom emoji IDs are disabled. Send a normal emoji character (e.g. 🛒).",
                reply_markup=admin_kb(),
                parse_mode="HTML",
            )
            return
        set_setting(f"emoji_{slot}", new_id)
        await m.answer(
            f"✅ Emoji for '{slot}' updated to {new_id}.", reply_markup=admin_kb(), parse_mode="HTML"
        )
    await state.clear()


@dp.callback_query(F.data == "admin_edit_ui_menu")
async def admin_edit_ui_menu(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Edit Start Menu Text", callback_data="edit_ui_start")],
            [InlineKeyboardButton(text="Edit VIP Menu Text", callback_data="edit_ui_vip")],
            [InlineKeyboardButton(text="Edit Add Balance Text", callback_data="edit_ui_add_balance")],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )
    await call.message.edit_text(
        "✏️ <b>Edit User Interface Texts</b>\nSelect which text you want to modify:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("edit_ui_"))
async def admin_edit_ui_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    short = call.data.split("edit_ui_", 1)[1]
    ui_key = {"start": "start_menu", "vip": "vip_menu", "add_balance": "add_balance_menu"}[short]
    await state.update_data(ui_key=ui_key)
    current_text = get_ui_text(ui_key)
    await call.message.edit_text(
        f"📝 Send the new text for <b>{ui_key.upper()}</b> menu.\n\nCurrent text:\n{current_text}",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.edit_ui_text)


@dp.message(AdminStates.edit_ui_text, F.text)
async def admin_save_ui_text(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    data = await state.get_data()
    ui_key = data["ui_key"]
    new_text = m.text or ""
    sample = TEXT_META.get(ui_key, ("", "", {}))[2]
    old = get_setting(f"ui_{ui_key}", "")
    set_setting(f"ui_{ui_key}", new_text)
    try:
        # Preview exactly what customers will see; broken HTML must never go live.
        await m.answer(get_ui_text(ui_key, **sample))
    except TelegramBadRequest:
        if old:
            set_setting(f"ui_{ui_key}", old)
        else:
            delete_setting(f"ui_{ui_key}")
        return await m.answer(
            "❌ HTML tags galat hain. Text theek karke dobara bhejiye.",
            parse_mode=None,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ Back", callback_data="admin_texts_menu")]]
            ),
        )
    await state.clear()
    await m.answer(
        "✅ Text save ho gaya (upar preview hai).",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📝 More texts", callback_data="admin_texts_menu")],
                [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
            ]
        ),
    )


@dp.callback_query(F.data == "admin_set_support_links")
async def admin_set_support_links(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📞 Set Telegram Link", callback_data="admin_set_telegram")],
            [InlineKeyboardButton(text="📱 Set WhatsApp Link", callback_data="admin_set_whatsapp")],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )
    await call.message.edit_text(
        "📌 <b>Support Contact Links</b>\nSet the URLs for Telegram and WhatsApp support:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "admin_set_telegram")
async def admin_set_telegram(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await call.message.edit_text(
        "✈️ Enter the Telegram contact URL (e.g., https://t.me/YourSupport):",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_support_telegram)


@dp.message(AdminStates.wait_for_support_telegram, F.text)
async def save_telegram_link(m: Message, state: FSMContext):
    link = m.text.strip()
    set_setting("support_telegram", link)
    await m.answer("✅ Telegram support link updated!", reply_markup=admin_kb(), parse_mode="HTML")
    await state.clear()


@dp.callback_query(F.data == "admin_set_whatsapp")
async def admin_set_whatsapp(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await call.message.edit_text(
        "📱 Enter the WhatsApp contact URL (e.g., https://wa.me/1234567890):",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_support_whatsapp)


@dp.message(AdminStates.wait_for_support_whatsapp, F.text)
async def save_whatsapp_link(m: Message, state: FSMContext):
    link = m.text.strip()
    set_setting("support_whatsapp", link)
    await m.answer("✅ WhatsApp support link updated!", reply_markup=admin_kb(), parse_mode="HTML")
    await state.clear()


@dp.callback_query(F.data == "admin_set_category_emojis")
async def admin_set_category_emojis(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for cat in get_categories():
        current = get_setting(f"cat_emoji_{cat}", "Not set")
        kb.inline_keyboard.append(
            [InlineKeyboardButton(text=f"{cat} (ID: {current})", callback_data=f"set_cat_emoji_{cat}")]
        )
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")]
    )
    await call.message.edit_text(
        "🎨 <b>Set Category Emojis</b>\nChoose a category to set its custom emoji ID:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("set_cat_emoji_"))
async def admin_set_category_emoji_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    category = call.data.split("set_cat_emoji_", 1)[1]
    await state.update_data(cat_emoji_category=category)
    await call.message.edit_text(
        f"🎨 Enter the emoji ID for <b>{category}</b>:\n(Leave empty to reset to default)",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_category_emoji)


@dp.message(AdminStates.wait_for_category_emoji, F.text)
async def save_category_emoji(m: Message, state: FSMContext):
    data = await state.get_data()
    category = data["cat_emoji_category"]
    emoji_id = m.text.strip()
    if emoji_id == "":
        delete_setting(f"cat_emoji_{category}")
        await m.answer(
            f"✅ Reset emoji for {category} to default.", reply_markup=admin_kb(), parse_mode="HTML"
        )
    else:
        if emoji_id.isdigit():
            await m.answer(
                "❌ Premium/custom emoji IDs are disabled. Send a normal emoji character.",
                reply_markup=admin_kb(),
                parse_mode="HTML",
            )
            return
        set_setting(f"cat_emoji_{category}", emoji_id)
        await m.answer(
            f"✅ Emoji set for {category} successfully!", reply_markup=admin_kb(), parse_mode="HTML"
        )
    await state.clear()


@dp.callback_query(F.data == "admin_set_panel_emojis")
async def admin_set_panel_emojis(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    panels = db_query(
        "SELECT DISTINCT panel_name FROM products WHERE panel_name != '' ORDER BY panel_name", fetchall=True
    )
    if not panels:
        await call.message.edit_text(
            "No panel names found in products.", reply_markup=admin_back_kb(), parse_mode="HTML"
        )
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[])
    for p in panels:
        panel = p[0]
        current = get_setting(f"panel_emoji_{panel}", "Not set")
        kb.inline_keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"{panel} (ID: {current})", callback_data=cb(f"set_panel_emoji_{panel}")
                )
            ]
        )
    kb.inline_keyboard.append(
        [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")]
    )
    await call.message.edit_text(
        "🖼 <b>Set Panel Emojis</b>\nChoose a panel name to set its custom emoji ID:",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("set_panel_emoji_"))
async def admin_set_panel_emoji_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    short_name = call.data.split("set_panel_emoji_", 1)[1]
    row = db_query(
        "SELECT panel_name FROM products WHERE substr(panel_name, 1, ?) = ? LIMIT 1",
        (len(short_name), short_name),
        fetchone=True,
    )
    panel_name = row[0] if row else short_name
    await state.update_data(panel_emoji_name=panel_name)
    await call.message.edit_text(
        f"🎨 Enter the emoji ID for panel <b>{panel_name}</b>:\n(Leave empty to reset to default)",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_panel_emoji_id)


@dp.message(AdminStates.wait_for_panel_emoji_id, F.text)
async def save_panel_emoji(m: Message, state: FSMContext):
    data = await state.get_data()
    panel_name = data["panel_emoji_name"]
    emoji_id = m.text.strip()
    if emoji_id == "":
        delete_setting(f"panel_emoji_{panel_name}")
        await m.answer(
            f"✅ Reset emoji for panel '{panel_name}'.", reply_markup=admin_kb(), parse_mode="HTML"
        )
    else:
        if emoji_id.isdigit():
            await m.answer(
                "❌ Premium/custom emoji IDs are disabled. Send a normal emoji character.",
                reply_markup=admin_kb(),
                parse_mode="HTML",
            )
            return
        set_setting(f"panel_emoji_{panel_name}", emoji_id)
        await m.answer(f"✅ Emoji set for panel '{panel_name}'!", reply_markup=admin_kb(), parse_mode="HTML")
    await state.clear()


# ==============================================================================
# 25. ADMIN INSTANT UPI (SUKISU) SETTINGS
# ==============================================================================
def _sukisu_menu_text() -> str:
    s = sukisu_settings()

    def tag(key: str) -> str:
        return "(panel)" if get_setting(key, "") else "(default)"

    state = "ON ✅" if s["enabled"] else "OFF ⏸"
    return (
        "⚡ <b>SETTINGS &gt; INSTANT UPI</b> 💎\n"
        f"{LINE}\n"
        f"<blockquote>🌐 Gateway URL: <code>{html.escape(s['url'])}</code> {tag('sukisu_url')}\n"
        f"🔑 API Key: <code>{mask_secret(s['key'])}</code> {tag('sukisu_api_key')}\n"
        f"⏳ Expiry: <code>{s['expiry_min']} min</code> {tag('sukisu_expiry_min')}\n"
        f"💵 Min / Max: <code>{fmt_curr(s['min'])} / {fmt_curr(s['max'])}</code> {tag('sukisu_min')}\n"
        f"🔘 Payments: <b>{state}</b></blockquote>\n"
        "<i>Secrets masked. Key bhejne ke baad aapka message delete ho jayega.</i>"
    )


def _sukisu_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔑 Set API Key", callback_data="admin_sukisu_key"),
                InlineKeyboardButton(text="🌐 Set Gateway URL", callback_data="admin_sukisu_url"),
            ],
            [
                InlineKeyboardButton(text="⏳ Set Expiry", callback_data="admin_sukisu_expiry"),
                InlineKeyboardButton(text="💵 Set Min / Max", callback_data="admin_sukisu_minmax"),
            ],
            [
                InlineKeyboardButton(text="🔘 Payments ON / OFF", callback_data="admin_sukisu_toggle"),
                InlineKeyboardButton(text="🧪 Test Connection", callback_data="admin_sukisu_test"),
            ],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )


async def _show_sukisu_menu(target: Message, extra: str = "") -> None:
    prefix = f"{extra}\n\n" if extra else ""
    await target.answer(prefix + _sukisu_menu_text(), reply_markup=_sukisu_menu_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_setup_sukisu")
async def sukisu_menu(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.clear()
    await call.message.edit_text(_sukisu_menu_text(), reply_markup=_sukisu_menu_kb(), parse_mode="HTML")


async def _ask_sukisu_value(call: CallbackQuery, state: FSMContext, prompt: str, st: State) -> None:
    await call.message.edit_text(
        prompt + "\n<i>(Type /cancel to abort)</i>", reply_markup=admin_back_kb(), parse_mode="HTML"
    )
    await state.set_state(st)


@dp.callback_query(F.data == "admin_sukisu_key")
async def sukisu_key_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await _ask_sukisu_value(
        call, state, "🔑 Naya <b>Sukisu API Key</b> bhejiye:", AdminStates.wait_for_sukisu_key
    )


@dp.message(AdminStates.wait_for_sukisu_key, F.text)
async def sukisu_key_save(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    try:
        await m.delete()
    except Exception:
        pass
    key = (m.text or "").strip()
    if len(key) < 8:
        return await m.answer("❌ Invalid API key. Dobara bhejiye.", parse_mode="HTML", reply_markup=admin_back_kb())
    set_setting("sukisu_api_key", key)
    log_activity(m.from_user.id, "ADMIN_SUKISU_KEY_CHANGED", f"Key: {mask_secret(key)}")
    await state.clear()
    await _show_sukisu_menu(m, "✅ API key saved.")


@dp.callback_query(F.data == "admin_sukisu_url")
async def sukisu_url_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await _ask_sukisu_value(
        call,
        state,
        "🌐 Gateway URL bhejiye (example: <code>https://sukiuspanelshop.vipsite.in/v1</code>):",
        AdminStates.wait_for_sukisu_url,
    )


@dp.message(AdminStates.wait_for_sukisu_url, F.text)
async def sukisu_url_save(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    url = (m.text or "").strip().rstrip("/")
    if not url.startswith("https://"):
        return await m.answer("❌ URL https:// se shuru hona chahiye. Dobara bhejiye.", parse_mode="HTML", reply_markup=admin_back_kb())
    set_setting("sukisu_url", url)
    await state.clear()
    await _show_sukisu_menu(m, "✅ Gateway URL saved.")


@dp.callback_query(F.data == "admin_sukisu_expiry")
async def sukisu_expiry_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await _ask_sukisu_value(
        call,
        state,
        "⏳ Order expiry <b>minutes</b> mein bhejiye (2 se 60 ke beech):",
        AdminStates.wait_for_sukisu_expiry,
    )


@dp.message(AdminStates.wait_for_sukisu_expiry, F.text)
async def sukisu_expiry_save(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    try:
        minutes = int((m.text or "").strip())
    except ValueError:
        return await m.answer("❌ Sirf number bhejiye (2 se 60).", parse_mode="HTML", reply_markup=admin_back_kb())
    if not 2 <= minutes <= 60:
        return await m.answer("❌ Expiry 2 se 60 minutes ke beech honi chahiye.", parse_mode="HTML", reply_markup=admin_back_kb())
    set_setting("sukisu_expiry_min", str(minutes))
    await state.clear()
    await _show_sukisu_menu(m, f"✅ Expiry set to {minutes} min.")


@dp.callback_query(F.data == "admin_sukisu_minmax")
async def sukisu_minmax_prompt(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await _ask_sukisu_value(
        call,
        state,
        "💵 Min aur Max amount bhejiye, space se alag karke.\nExample: <code>10 50000</code>",
        AdminStates.wait_for_sukisu_minmax,
    )


@dp.message(AdminStates.wait_for_sukisu_minmax, F.text)
async def sukisu_minmax_save(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    parts = (m.text or "").split()
    try:
        low, high = float(parts[0]), float(parts[1])
    except (IndexError, ValueError):
        return await m.answer("❌ Format: <code>10 50000</code>", parse_mode="HTML", reply_markup=admin_back_kb())
    if low < 1 or high <= low or high > 1000000:
        return await m.answer(
            "❌ Min 1 se bada, aur Max Min se bada (1 lakh tak) hona chahiye.", parse_mode="HTML",
            reply_markup=admin_back_kb(),
        )
    set_setting("sukisu_min", str(low))
    set_setting("sukisu_max", str(high))
    await state.clear()
    await _show_sukisu_menu(m, f"✅ Min {fmt_curr(low)} / Max {fmt_curr(high)} saved.")


@dp.callback_query(F.data == "admin_sukisu_toggle")
async def sukisu_toggle(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    new_value = "OFF" if sukisu_settings()["enabled"] else "ON"
    set_setting("sukisu_enabled", new_value)
    log_activity(call.from_user.id, "ADMIN_SUKISU_TOGGLE", f"Payments {new_value}")
    await call.message.edit_text(_sukisu_menu_text(), reply_markup=_sukisu_menu_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_sukisu_test")
async def sukisu_test_connection(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    if not sukisu_settings()["key"]:
        return await _safe_callback_answer(call, "Pehle API key set karein.", show_alert=True)
    try:
        await get_sukisu_gateway().account()
        verdict = "✅ <b>Connected.</b> API key sahi hai aur account active hai."
    except GatewayError as e:
        verdict = {
            "invalid_api_key": "❌ <b>Wrong API key.</b>",
            "gmail_not_connected": "⚠️ <b>Gmail connected nahi hai.</b> Gateway dashboard mein Gmail connect karein.",
            "account_suspended": "🚫 <b>Account suspended hai.</b>",
            "network_error": "⚠️ <b>Gateway reach nahi ho raha.</b> URL ya internet check karein.",
        }.get(e.code, f"❌ <b>Gateway error:</b> {html.escape(e.message)}")
        await sukisu_admin_alert(e.code, e.message)
    await call.message.edit_text(
        f"{verdict}\n\n{_sukisu_menu_text()}", reply_markup=_sukisu_menu_kb(), parse_mode="HTML"
    )


# ==============================================================================
# 25b. ADMIN MENU EDITOR (rename / show / hide main menu buttons and panel categories)
# ==============================================================================
def _menu_editor_view() -> Tuple[str, InlineKeyboardMarkup]:
    text = (
        "🎛 <b>MENU EDITOR</b>\n━━━━━━━━━━━━━━━━━━\n"
        "✅/🚫 dabakar button dikhao ya chhupao.\n"
        "✏️ naam badlo, 🗑 category delete karo (sirf tab jab usme product na ho).\n\n"
        "<b>Main menu buttons</b>"
    )
    rows = []
    for key in MENU_BUTTONS:
        on = menu_btn_on(key)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{'✅' if on else '🚫'} {menu_btn_label(key)}"[:60], callback_data=f"mbt_{key}"
                ),
                InlineKeyboardButton(text="✏️ Rename", callback_data=f"mbr_{key}"),
            ]
        )
    rows.append([InlineKeyboardButton(text="— Product panels (Shop) —", callback_data="mb_noop")])
    for i, cat in enumerate(get_categories()):
        on = category_on(cat)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{'✅' if on else '🚫'} {category_label(cat)}"[:60], callback_data=f"cgt_{i}"
                ),
                InlineKeyboardButton(text="✏️", callback_data=f"cgr_{i}"),
                InlineKeyboardButton(text="🗑", callback_data=f"cgd_{i}"),
            ]
        )
    rows.append([InlineKeyboardButton(text="➕ Add new panel category", callback_data="cg_add")])
    rows.append([InlineKeyboardButton(text="♻️ Reset to default", callback_data="mb_reset")])
    rows.append([InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_menu_editor(target: Any, note: str = "") -> None:
    text, kb = _menu_editor_view()
    if note:
        text = f"{note}\n\n{text}"
    if isinstance(target, CallbackQuery):
        await target.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    else:
        await target.answer(text, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data == "admin_menu_editor")
async def admin_menu_editor(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.clear()
    await _safe_callback_answer(call)
    await _show_menu_editor(call)


@dp.callback_query(F.data == "mb_noop")
async def mb_noop(call: CallbackQuery):
    await _safe_callback_answer(call)


@dp.callback_query(F.data.startswith("mbt_"))
async def mb_toggle(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    key = call.data.split("_", 1)[1]
    if key not in MENU_BUTTONS:
        return await _safe_callback_answer(call)
    if key == "shop" and menu_btn_on("shop"):
        return await _safe_callback_answer(call, "Product Store hide nahi ho sakta.", show_alert=True)
    set_setting(f"mb_{key}_on", "0" if menu_btn_on(key) else "1")
    await _safe_callback_answer(call)
    await _show_menu_editor(call)


@dp.callback_query(F.data.startswith("cgt_"))
async def cat_toggle(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    try:
        cat = get_categories()[int(call.data.split("_", 1)[1])]
    except (ValueError, IndexError):
        return await _safe_callback_answer(call)
    set_setting(f"cat_hidden_{cat}", "1" if category_on(cat) else "0")
    await _safe_callback_answer(call)
    await _show_menu_editor(call)


@dp.callback_query(F.data.startswith("mbr_") | F.data.startswith("cgr_"))
async def menu_rename_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    kind, ident = call.data.split("_", 1)
    if kind == "mbr" and ident not in MENU_BUTTONS:
        return await _safe_callback_answer(call)
    if kind == "cgr":
        try:
            get_categories()[int(ident)]
        except (ValueError, IndexError):
            return await _safe_callback_answer(call)
    await state.set_state(AdminStates.wait_menu_label)
    await state.update_data(kind=kind, ident=ident)
    await _safe_callback_answer(call)
    await call.message.edit_text(
        "✏️ <b>Naya naam bhejiye</b> (emoji ke saath bhi chalega, max 30 akshar).\n"
        "Default naam wapas lane ke liye <code>-</code> bhejiye.\n<i>/cancel se wapas.</i>",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )


@dp.message(AdminStates.wait_menu_label, F.text)
async def menu_rename_save(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    if (m.text or "").strip().lower() == "/cancel":
        await state.clear()
        return await _show_menu_editor(m, "❌ Cancelled.")
    data = await state.get_data()
    label = (m.text or "").strip()
    if len(label) > 30:
        return await m.answer("❌ Naam 30 akshar se chhota rakhiye.", reply_markup=admin_back_kb())
    key = f"mb_{data['ident']}_label" if data.get("kind") == "mbr" else None
    if data.get("kind") == "cgr":
        key = f"cat_label_{get_categories()[int(data['ident'])]}"
    if key:
        if label == "-":
            delete_setting(key)
        else:
            set_setting(key, label)
    await state.clear()
    await _show_menu_editor(m, "✅ Naam save ho gaya.")


@dp.callback_query(F.data == "cg_add")
async def cat_add_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.set_state(AdminStates.wait_new_category)
    await _safe_callback_answer(call)
    await call.message.edit_text(
        "➕ <b>Nayi panel category ka naam bhejiye</b>\n"
        "Example: <code>IOS PANEL</code>\n(max 25 akshar, bina underscore ke)\n<i>/cancel se wapas.</i>",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )


@dp.message(AdminStates.wait_new_category, F.text)
async def cat_add_save(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    if (m.text or "").strip().lower() == "/cancel":
        await state.clear()
        return await _show_menu_editor(m, "❌ Cancelled.")
    name = " ".join((m.text or "").replace("_", " ").split()).upper()
    cats = get_categories()
    if not name or len(name) > 25:
        return await m.answer("❌ Naam 1 se 25 akshar ke beech rakhiye.", reply_markup=admin_back_kb())
    if any(c.startswith(name) or name.startswith(c) for c in cats):
        return await m.answer("❌ Is naam se milti-julti category pehle se hai. Alag naam dijiye.", reply_markup=admin_back_kb())
    cats.append(name)
    save_categories(cats)
    log_activity(m.from_user.id, "ADMIN_CATEGORY_ADDED", name)
    await state.clear()
    await _show_menu_editor(m, f"✅ <b>{html.escape(name)}</b> add ho gayi.")


@dp.callback_query(F.data.startswith("cgd_"))
async def cat_delete(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    cats = get_categories()
    try:
        cat = cats[int(call.data.split("_", 1)[1])]
    except (ValueError, IndexError):
        return await _safe_callback_answer(call)
    used = db_query("SELECT COUNT(*) FROM products WHERE category=?", (cat,), fetchone=True)
    if used and used[0]:
        return await _safe_callback_answer(
            call,
            f"Is category mein {used[0]} product hain. Pehle unhe hatao, ya category ko 🚫 hide kar do.",
            show_alert=True,
        )
    cats.remove(cat)
    save_categories(cats)
    delete_setting(f"cat_hidden_{cat}")
    delete_setting(f"cat_label_{cat}")
    log_activity(call.from_user.id, "ADMIN_CATEGORY_DELETED", cat)
    await _safe_callback_answer(call, "Category delete ho gayi.")
    await _show_menu_editor(call)


@dp.callback_query(F.data == "mb_reset")
async def mb_reset(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    for key in MENU_BUTTONS:
        delete_setting(f"mb_{key}_on")
        delete_setting(f"mb_{key}_label")
    for cat in get_categories():
        delete_setting(f"cat_hidden_{cat}")
        delete_setting(f"cat_label_{cat}")
    delete_setting("categories_json")
    await _safe_callback_answer(call, "Default par wapas.")
    await _show_menu_editor(call)


# ==============================================================================
# 25d. ADMIN BUTTON-NAME EDITOR (rename any button in the bot)
# ==============================================================================
BTN_GROUPS: Dict[str, Tuple[str, List[str]]] = {
    "c": ("👥 Customer buttons", ['⚙️ Admin Shop', '👑💎 𝓥𝓘𝓟 𝓒𝓵𝓾𝓫 💎', '⬅️ BACK', '🔄 Create new payment', '⬅️ Back', '📱 UPI PAY', '✏️ Custom Amount', '❌ Cancel', '🔄 Check Status', '⬅️ BACK TO PANELS', '💳 Add Balance Now', '🎟️ Redeem Promo Code', '📖 Watch Full Video Tutorial', '✈️ Contact on Telegram', '💬 Contact on WhatsApp', '🎫 Open New Ticket', '📋 My Open Tickets']),
    "a": ("⚙️ Admin buttons", ['📊 Bot Statistics', '👥 User Control Panel', '➕ Add Product', '📦 Manage Products', '⏱ Add Duration / Validity', '🔑 Bulk Add Keys', '🎟 Create Coupon', '📢 Broadcast', '🎫 View Tickets', '📹 Tutorial Video', '🎛 Edit Menu Buttons', '🎨 Edit All Emojis', '⚡ Instant UPI (Sukisu)', '📝 Edit All Texts', '🔘 Edit Button Names', '📞 Set Support Links', '🎨 Set Category Emojis', '🖼 Set Panel Emojis', '📋 Verified Numbers List', '⬅️ Back to Admin', '⬅️ Prev', 'Next ➡️', '📥 Download Full List (TXT)', '📋 Download Full User List', 'Add Funds ➕', 'Minus Funds ➖', 'Warn User ⚠️', '✅ Yes, Ban', '✅ Keep same APK link', '✏️ Enter different APK / none', '➕ New Product (full)', 'Edit Panel Group 🏷️', 'Edit Panel Name 🏷️', 'Edit Package Name ✏️', 'Edit Price 💰', 'Edit Validity ⏳', 'Edit Device 📱', 'Edit APK Link 🔗', 'Add Keys ➕', 'Delete Key 🗑', 'Nuke Full Node 🗑', '💬 Formulate Reply', '❌ Force Close Ticket', '📞 Set Telegram Link', '📱 Set WhatsApp Link', '🔑 Set API Key', '🌐 Set Gateway URL', '⏳ Set Expiry', '💵 Set Min / Max', '🔘 Payments ON / OFF', '🧪 Test Connection', '➕ Add new panel category', '♻️ Reset to default', '📝 More texts']),
}
BTN_PAGE = 8


def _btn_list(group: str) -> List[str]:
    if group == "d":
        return list(DYN_BUTTONS.keys())
    return BTN_GROUPS[group][1]


def _btn_current(group: str, idx: int) -> Tuple[str, str]:
    """(default, current) text for one editable button."""
    if group == "d":
        key = _btn_list("d")[idx]
        return DYN_BUTTONS[key][0], get_setting(f"btnd_{key}", "") or DYN_BUTTONS[key][0]
    default = _btn_list(group)[idx]
    return default, _button_name_map().get(default) or default


@dp.callback_query(F.data == "admin_btn_menu")
async def admin_btn_menu(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.clear()
    await _safe_callback_answer(call)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛒 Buy / Pay buttons (with price)", callback_data="bnl_d_0")],
            [InlineKeyboardButton(text="👥 Customer buttons", callback_data="bnl_c_0")],
            [InlineKeyboardButton(text="⚙️ Admin buttons", callback_data="bnl_a_0")],
            [InlineKeyboardButton(text="🎛 Main menu & panels", callback_data="admin_menu_editor")],
            [InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
        ]
    )
    await call.message.edit_text(
        "🔘 <b>EDIT BUTTON NAMES</b>\n━━━━━━━━━━━━━━━━━━\n"
        "Kisi bhi button ka naam badal sakte ho. Ek naam badalne se wo naam bot mein jahan-jahan "
        "wo button aata hai wahan badal jaata hai.\n\n"
        "Main menu ke buttons (Product Store, Profile...) aur shop ke panels ke liye 🎛 wala option hai.",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("bnl_"))
async def admin_btn_list(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.clear()
    try:
        _, group, page_s = call.data.split("_")
        page = int(page_s)
        items = _btn_list(group)
    except (ValueError, KeyError):
        return await _safe_callback_answer(call)
    total_pages = max(1, (len(items) + BTN_PAGE - 1) // BTN_PAGE)
    page = min(max(page, 0), total_pages - 1)
    rows = []
    for i in range(page * BTN_PAGE, min(len(items), (page + 1) * BTN_PAGE)):
        default, current = _btn_current(group, i)
        mark = "✏️ " if current != default else ""
        rows.append([_AiogramButton(text=f"{mark}{current}"[:60], callback_data=f"bne_{group}_{i}")])
    nav = []
    if page > 0:
        nav.append(_AiogramButton(text="⬅️ Prev", callback_data=f"bnl_{group}_{page - 1}"))
    if page < total_pages - 1:
        nav.append(_AiogramButton(text="Next ➡️", callback_data=f"bnl_{group}_{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([_AiogramButton(text="⬅️ Back", callback_data="admin_btn_menu")])
    title = "🛒 Buy / Pay buttons" if group == "d" else BTN_GROUPS[group][0]
    await _safe_callback_answer(call)
    await call.message.edit_text(
        f"🔘 <b>{title}</b>  (page {page + 1}/{total_pages})\nJis button ka naam badalna hai use dabaiye:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("bne_"))
async def admin_btn_edit(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    try:
        _, group, idx_s = call.data.split("_")
        idx = int(idx_s)
        default, current = _btn_current(group, idx)
    except (ValueError, KeyError, IndexError):
        return await _safe_callback_answer(call)
    await state.set_state(AdminStates.wait_btn_name)
    await state.update_data(group=group, idx=idx)
    extra = "\nVariables: <code>{price}</code>" + (" <code>{package}</code>" if group == "d" and idx == 0 else "") if group == "d" else ""
    await _safe_callback_answer(call)
    await call.message.edit_text(
        f"✏️ <b>Button ka naya naam bhejiye</b>\n\nAbhi: <code>{html.escape(current)}</code>\n"
        f"Default: <code>{html.escape(default)}</code>{extra}\n\n"
        "Emoji ke saath bhi chalega (max 40 akshar). Default wapas lane ke liye <code>-</code> bhejiye.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[_AiogramButton(text="⬅️ Back", callback_data=f"bnl_{group}_{idx // BTN_PAGE}")]]
        ),
        parse_mode="HTML",
    )


@dp.message(AdminStates.wait_btn_name, F.text)
async def admin_btn_save(m: Message, state: FSMContext):
    if m.from_user.id != ADMIN_ID:
        return
    data = await state.get_data()
    group, idx = data.get("group"), data.get("idx")
    new = (m.text or "").strip()
    if not new or len(new) > 40:
        return await m.answer("❌ Naam 1 se 40 akshar ke beech rakhiye.", reply_markup=admin_back_kb())
    try:
        default, _ = _btn_current(group, idx)
    except (KeyError, IndexError, TypeError):
        await state.clear()
        return await m.answer("❌ Kuch gadbad hui, dobara try karein.", reply_markup=admin_back_kb())
    if group == "d":
        key = _btn_list("d")[idx]
        if new == "-":
            delete_setting(f"btnd_{key}")
        else:
            set_setting(f"btnd_{key}", new)
    else:
        names = dict(_button_name_map())
        if new == "-" or new == default:
            names.pop(default, None)
        else:
            names[default] = new
        set_setting("button_names", json.dumps(names, ensure_ascii=False))
    await state.clear()
    await m.answer(
        "✅ Button ka naam save ho gaya.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [_AiogramButton(text="⬅️ Wapas list", callback_data=f"bnl_{group}_{idx // BTN_PAGE}")],
                [_AiogramButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")],
            ]
        ),
    )


# ==============================================================================
# 25c. ADMIN TEXT EDITOR (every customer-facing text can be changed)
# ==============================================================================
def _text_keys() -> List[str]:
    return list(TEXT_META.keys())


@dp.callback_query(F.data == "admin_texts_menu")
async def admin_texts_menu(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await state.clear()
    rows = []
    for i, key in enumerate(_text_keys()):
        edited = "✏️ " if get_setting(f"ui_{key}", "") else ""
        rows.append([InlineKeyboardButton(text=f"{edited}{TEXT_META[key][0]}", callback_data=f"txm_{i}")])
    rows.append([InlineKeyboardButton(text="⬅️ Back to Admin", callback_data="admin_panel_back")])
    await _safe_callback_answer(call)
    await call.message.edit_text(
        "📝 <b>EDIT ALL TEXTS</b>\n━━━━━━━━━━━━━━━━━━\n"
        "Jo text badalna hai woh chuniye. ✏️ ka matlab aapne use pehle badla hua hai.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )


def _text_key_from(call_data: str) -> Optional[str]:
    try:
        return _text_keys()[int(call_data.split("_", 1)[1])]
    except (ValueError, IndexError):
        return None


@dp.callback_query(F.data.startswith("txm_"))
async def admin_text_view(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    key = _text_key_from(call.data)
    if not key:
        return await _safe_callback_answer(call)
    await state.clear()
    idx = _text_keys().index(key)
    label, placeholders, _ = TEXT_META[key]
    raw = get_setting(f"ui_{key}", UI_TEXTS.get(key, ""))
    hint = f"\n\n🔧 <b>Variables:</b> <code>{html.escape(placeholders)}</code>" if placeholders else ""
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✏️ Edit this text", callback_data=f"txe_{idx}")],
            [InlineKeyboardButton(text="♻️ Reset to default", callback_data=f"txr_{idx}")],
            [InlineKeyboardButton(text="⬅️ Back", callback_data="admin_texts_menu")],
        ]
    )
    await _safe_callback_answer(call)
    await call.message.edit_text(
        f"📝 <b>{html.escape(label)}</b>\n\n<b>Current text:</b>\n<pre>{html.escape(raw)}</pre>{hint}",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("txe_"))
async def admin_text_edit(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    key = _text_key_from(call.data)
    if not key:
        return await _safe_callback_answer(call)
    await state.set_state(AdminStates.edit_ui_text)
    await state.update_data(ui_key=key, back_idx=_text_keys().index(key))
    placeholders = TEXT_META[key][1]
    await _safe_callback_answer(call)
    await call.message.edit_text(
        "✏️ <b>Naya text bhejiye.</b>\nHTML chalta hai: <code>&lt;b&gt;bold&lt;/b&gt;</code>, "
        "<code>&lt;i&gt;italic&lt;/i&gt;</code>, <code>&lt;code&gt;..&lt;/code&gt;</code>.\n"
        + (f"Variables jaisa hai waisa rakhna: <code>{html.escape(placeholders)}</code>\n" if placeholders else "")
        + "<i>Rukne ke liye Back dabaiye.</i>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Back", callback_data="admin_texts_menu")]]
        ),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("txr_"))
async def admin_text_reset(call: CallbackQuery):
    if call.from_user.id != ADMIN_ID:
        return
    key = _text_key_from(call.data)
    if not key:
        return await _safe_callback_answer(call)
    delete_setting(f"ui_{key}")
    await _safe_callback_answer(call, "Default text wapas aa gaya.")
    rows = [[InlineKeyboardButton(text="⬅️ Back", callback_data="admin_texts_menu")]]
    await call.message.edit_text(
        f"♻️ <b>{html.escape(TEXT_META[key][0])}</b> default par wapas.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )


# ==============================================================================
# 26. ADMIN BINANCE SETUP
# ==============================================================================
@dp.callback_query(F.data == "admin_setup_binance")
async def setup_binance_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != ADMIN_ID:
        return
    await call.message.edit_text(
        "🪙 <b>CRYPTO NODE INIT: Step 1/3</b>\nInput Master <b>Binance API Key</b>:\n<i>(Type /cancel to halt protocol)</i>",
        reply_markup=admin_back_kb(),
        parse_mode="HTML",
    )
    await state.set_state(AdminStates.wait_for_binance_api)


@dp.message(AdminStates.wait_for_binance_api, F.text)
async def setup_binance_api(m: Message, state: FSMContext):
    set_setting("binance_api", m.text.strip())
    await m.answer(
        "🪙 <b>CRYPTO NODE INIT: Step 2/3</b>\nNow inject the highly secure <b>Binance Secret Key</b>:",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )
    await state.set_state(AdminStates.wait_for_binance_secret)


@dp.message(AdminStates.wait_for_binance_secret, F.text)
async def setup_binance_secret(m: Message, state: FSMContext):
    set_setting("binance_secret", m.text.strip())
    await m.answer(
        "🪙 <b>CRYPTO NODE INIT: Step 3/3</b>\nFinal variable: Set the public <b>USDT Deposit Address (TRC20/BEP20)</b>\nUsers will broadcast to this ledger:",
        parse_mode="HTML",
        reply_markup=admin_back_kb(),
    )
    await state.set_state(AdminStates.wait_for_binance_address)


@dp.message(AdminStates.wait_for_binance_address, F.text)
async def setup_binance_address(m: Message, state: FSMContext):
    set_setting("binance_address", m.text.strip())
    await m.answer(
        "✅ <b>Blockchain node synchronized.</b> Crypto gateway is fully armed.",
        reply_markup=admin_kb(),
        parse_mode="HTML",
    )
    await state.clear()


# ==============================================================================
# 27. FALLBACKS & ERROR HANDLING (keep these last)
# ==============================================================================
@dp.callback_query()
async def unknown_button(call: CallbackQuery):
    # Old buttons (for example after a restart) used to keep spinning.
    await _safe_callback_answer(call, "Ye button purana ho gaya hai. /start dabayein.", show_alert=True)


@dp.message()
async def unexpected_message(message: Message, state: FSMContext):
    if await state.get_state():
        await message.answer("✏️ Sirf text bhejiye, ya /cancel dabayein.")


@dp.errors()
async def on_error(event: ErrorEvent):
    error = event.exception
    if isinstance(error, TelegramBadRequest) and "message is not modified" in str(error):
        return True  # same button tapped twice: nothing to do
    logger.error("Handler failed: %r", error, exc_info=error)
    update = event.update
    target = update.message or (update.callback_query.message if update.callback_query else None)
    if target:
        try:
            await target.answer("⚠️ Kuch gadbad hui. /start dabakar dobara try karein.")
        except Exception:
            pass
    return True


# ==============================================================================
# 28. BOOTSTRAPPING & MAIN
# ==============================================================================
async def _run_auto_verify_safely() -> None:
    while True:
        try:
            await auto_verify_task()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Payment verifier crashed; restarting in 5 seconds")
            await asyncio.sleep(5)


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Configure it in the hosting environment.")
    init_db()
    logger.info("ADMIN_ID loaded = %s", ADMIN_ID)
    logger.info("Initializing DB structure...")
    migrate_categories()
    try:
        _load_settings_cache()
        logger.info("Settings cache loaded (%s keys).", len(_settings_cache))
    except Exception:
        logger.exception("Settings cache warm-up failed")

    verifier_task = asyncio.create_task(_run_auto_verify_safely(), name="payment-verifier")
    log_task = asyncio.create_task(activity_log_flusher(), name="activity-log-flusher")
    retry_delay = 2
    try:
        while True:
            try:
                logger.info("Starting Telegram polling...")
                await dp.start_polling(bot, polling_timeout=30, close_bot_session=False)
                break  # normal stop (Ctrl+C / host restart)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Telegram polling failed; reconnecting in %s seconds", retry_delay)
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 60)
    finally:
        verifier_task.cancel()
        log_task.cancel()
        await asyncio.gather(verifier_task, log_task, return_exceptions=True)
        flush_activity_logs()
        global _http_session, _db_conn
        if _http_session and not _http_session.closed:
            await _http_session.close()
        with _db_lock:
            if _db_conn is not None:
                try:
                    _db_conn.close()
                except Exception:
                    logger.exception("Database close failed")
                _db_conn = None
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("System shutting down gracefully. Goodbye.")
