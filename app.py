# -*- coding: utf-8 -*-
"""
Telegram 多账号多群抢红包与多模态 AI 签到管理系统
- 支持 Telegram 原生 QR 扫码登录与 2FA 认证
- 支持多用户注册与管理员权限体系 (超级管理员 TG ID: 0)
- 全局共享 AI 视觉识图中枢 (后台可视化配置与即时测试)
- 多账号独立抢红包规则配置 (支持多群、多 Bot、自定义按钮关键词与发言设置)
- 保留管理员原有的 emospg 专属抢红包逻辑与群内快捷遥控指令
"""

import sys
import os

# 确保在 Windows GBK 控制台或极简容器下 print Emoji 不会触发 UnicodeEncodeError
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

import asyncio
import json
import copy
import tempfile
import re
import datetime
import random
import time
import base64
import socket
import hashlib
import secrets
import uuid
import logging
from logging.handlers import TimedRotatingFileHandler

class TelethonNoiseFilter(logging.Filter):
    """过滤 Telethon 底层已知的 Channel 更新过期死循环与网络瞬断日志，避免控制台刷屏"""
    def filter(self, record):
        msg = str(record.getMessage() or "")
        if "PersistentTimestampOutdatedError" in msg or "Persistent timestamp outdated" in msg:
            return False
        if "Server closed the connection: 0 bytes read on a total of 8 expected bytes" in msg:
            return False
        if "GetChannelDifferenceRequest" in msg and "internal issues" in msg:
            return False
        return True

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
_noise_filter = TelethonNoiseFilter()
for _h in logging.getLogger().handlers:
    _h.addFilter(_noise_filter)
_telethon_logger = logging.getLogger("telethon")
_telethon_logger.setLevel(logging.WARNING)
_telethon_logger.addFilter(_noise_filter)
logging.getLogger("telethon.client.users").addFilter(_noise_filter)
logging.getLogger("telethon.client.updates").addFilter(_noise_filter)

# Dependencies are installed from the pinned requirements before startup.
import aiohttp
from aiohttp import web
from telethon import TelegramClient, events, errors, Button
from telethon.tl.functions.messages import GetBotCallbackAnswerRequest
from telethon.tl.types import MessageMediaWebPage, MessageMediaGame, MessageMediaUnsupported, MessageMediaPhoto, MessageMediaDocument, User
from grab_engine import GrabConfigCache, identifiers
from grab_review import GrabReview, require_notification_bot
from grab_workflow import WorkflowEngine, preview_match
from monitor_policy import validate_sources, task_sources, reference
from button_forward import UnknownButtonForwarder, extract_topic_id, RECORD_TYPE
from manual_submit import ManualSubmitHandler
from at_analyze import AtAnalyzeHandler
from quiz_solver import ask_ai as ask_grab_ai
from workflow_policy import DEFAULTS as WORKFLOW_DEFAULTS, WORD_SEEDS, validate_workflow
from storage import read_json as strict_read_json, write_json as atomic_write_json
from task_policy import Forbidden, account_for, task_for, validate_task, validate_rules, bridge_rules, seed_word_defaults, migrate_task_from_rule, AttemptLimiter
from reply_policy import validate_reply_rules, validate_reply_templates
from personal_reply import PersonalReplyEngine

AUTH_LIMITER = AttemptLimiter()

# ==================== 自动加载 .env 文件 ====================
if os.path.exists(".env"):
    try:
        with open(".env", "r", encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ[_k.strip()] = _v.strip()
    except Exception as e:
        print(f"加载 .env 文件失败: {e}")

# ==================== 全局常量与凭据 ====================
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
PHONE_NUMBER = os.environ["PHONE_NUMBER"]
TWO_STEP_PASSWORD = os.getenv("TWO_STEP_PASSWORD", "")

SUPER_ADMIN_ID = int(os.environ["SUPER_ADMIN_ID"])
# Ignore legacy recipient overrides: management diagnostics belong to this deployment's owner.
REVIEW_ADMIN_ID = SUPER_ADMIN_ID
NOTIFY_BOT_TOKEN = os.environ["NOTIFY_BOT_TOKEN"]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
try:
    _ABC1_LOG_DIR = os.environ.get("ABC1_LOG_DIR", BASE_DIR)
    os.makedirs(_ABC1_LOG_DIR, exist_ok=True)
    _ABC1_LOG_FILE = os.path.join(_ABC1_LOG_DIR, os.environ.get("ABC1_LOG_FILE", "app.log"))
    _file_handler = TimedRotatingFileHandler(
        _ABC1_LOG_FILE, when="midnight", interval=1, backupCount=1,
        encoding="utf-8", delay=True, utc=True)
    _file_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    _file_handler.addFilter(_noise_filter)
    logging.getLogger().addHandler(_file_handler)

    class _LogWriter:
        """Mirror stdout/stderr into the rotating daily log without losing console output."""
        def __init__(self, logger, level, original):
            self.logger, self.level, self.original = logger, level, original
            self.buffer = ""
        def write(self, text):
            if text:
                self.original.write(text)
                self.original.flush()
                self.buffer += text
                while "\n" in self.buffer:
                    line, self.buffer = self.buffer.split("\n", 1)
                    if line.strip():
                        self.logger.log(self.level, line)
        def flush(self):
            if self.buffer.strip():
                self.logger.log(self.level, self.buffer)
                self.buffer = ""
            self.original.flush()
        def __getattr__(self, name):
            return getattr(self.original, name)

    sys.stdout = _LogWriter(logging.getLogger("stdout"), logging.INFO, sys.__stdout__)
    sys.stderr = _LogWriter(logging.getLogger("stderr"), logging.WARNING, sys.__stderr__)
    print(f"应用日志已启用，当前文件 {_ABC1_LOG_FILE}，按 UTC 午夜轮转并保留上一日")
except Exception as _abc1_log_error:
    print(f"应用日志文件初始化失败，继续仅控制台输出: {_abc1_log_error}")
DATA_DIR = os.path.join(BASE_DIR, "data")
SESSIONS_DIR = os.path.join(BASE_DIR, "sessions")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(SESSIONS_DIR, exist_ok=True)

USERS_FILE = os.path.join(DATA_DIR, "users.json")
ACCOUNTS_FILE = os.path.join(DATA_DIR, "accounts.json")
GRAB_RULES_FILE = os.path.join(DATA_DIR, "grab_rules.json")
SYSTEM_CONFIG_FILE = os.path.join(DATA_DIR, "system_config.json")
CUSTOM_TASKS_FILE = os.path.join(DATA_DIR, "custom_tasks.json")
WORD_BANK_FILE = os.path.join(DATA_DIR, "word_bank.json")
PERSONAL_REPLY_STATE_FILE = os.path.join(DATA_DIR, "personal_reply_state.json")
SIGN_TOPIC_NOTIFIER = None  # 由账号事件绑定时注入 UnknownButtonForwarder.send_sign_notice

FALLBACK_HITOKOTO = [
    "行而不辍，未来可期", "星光不问赶路人", "岁月静好，现世安稳", 
    "追光的人终会光芒万丈", "万物皆有裂痕，那是光照进来的地方", 
    "热爱可抵岁月漫长", "不忘初心，方得始终", "心之所向，素履以往",
    "心怀浪漫宇宙，也珍惜人间日常", "所有的美好都在路上"
]

def get_beijing_time():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) + datetime.timedelta(hours=8)

def extract_tg_identifiers(raw_text):
    """
    通用 TG 标识归一化提取器：
    支持多群/多Bot（逗号、换行分隔）
    支持各种输入格式自适应：
    - https://t.me/emospg -> emospg
    - t.me/emospg -> emospg
    - https://t.me/c/1234567890/123 -> 1234567890, -1001234567890
    - @kadssvip_bot -> kadssvip_bot
    - -1001234567890 -> -1001234567890, 1234567890
    - 1234567890 -> -1001234567890, 1234567890
    """
    return identifiers(raw_text)

def clean_single_tg_target(target):
    """用于自动化签到等单目标调用的实体清洗"""
    if not target:
        return ""
    # Use the same strict parser as monitored groups and personal targets;
    # this also accepts t.me/c/<channel-id>/<message-id>, @user and both
    # plain and -100-prefixed numeric group IDs without fuzzy matching.
    try:
        normalized = reference(str(target).strip(), bot=False)
        return int(normalized) if re.fullmatch(r'-?\d+', normalized) else normalized
    except ValueError:
        return ""

# ==================== 统一数据管理引擎 ====================
class DataManager:
    @staticmethod
    def read_json(path, default):
        return strict_read_json(path, default)

    @staticmethod
    def write_json(path, data):
        return atomic_write_json(path, data)

# ==================== 密码安全与认证模块 ====================
class AuthManager:
    active_tokens = {}  # token -> {"username": str, "role": str, "tg_id": int, "expires": float}

    @staticmethod
    def hash_password(password, salt=None):
        if not salt:
            salt = secrets.token_hex(16)
        # OWASP's scrypt N=2^15, r=8, p=3 profile; no extra password package.
        pwd_hash = "scrypt$" + hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"),
                                             n=32768, r=8, p=3, maxmem=128 * 1024 * 1024).hex()
        return pwd_hash, salt

    @classmethod
    def init_users(cls):
        users = DataManager.read_json(USERS_FILE, [])
        admin_exists = any(u.get("role") == "admin" or str(u.get("tg_id")) == str(SUPER_ADMIN_ID) for u in users)
        if not admin_exists:
            pwd_hash, salt = cls.hash_password(os.environ["ABC1_INITIAL_ADMIN_PASSWORD"])
            admin_user = {
                "id": "u_admin",
                "username": os.environ["ABC1_INITIAL_ADMIN_USERNAME"],
                "password_hash": pwd_hash,
                "salt": salt,
                "role": "admin",
                "tg_id": SUPER_ADMIN_ID,
                "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            users.append(admin_user)
            DataManager.write_json(USERS_FILE, users)
            print("超级管理员初始化完成；身份值不输出到日志")

    @classmethod
    def register(cls, username, password, tg_id=None):
        users = DataManager.read_json(USERS_FILE, [])
        username = username.strip()
        if not 2 <= len(username) <= 64 or not 10 <= len(password) <= 256:
            return False, "用户名须为 2–64 位，密码须为 10–256 位"
        if any(u.get("username").lower() == username.lower() for u in users):
            return False, "用户名已存在"
        
        parsed_tg_id = None
        if tg_id:
            try:
                parsed_tg_id = int(str(tg_id).strip())
            except Exception:
                pass

        # 唯一性硬校验：任何 Telegram 数字 ID 全站唯一，绝对不允许重复绑定！
        if parsed_tg_id is not None:
            existing_user = next((u for u in users if u.get("tg_id") == parsed_tg_id), None)
            if existing_user:
                return False, f"该 Telegram ID ({parsed_tg_id}) 已被账号【{existing_user.get('username')}】绑定，不可重复绑定！"

        # Public registration never grants administrator privileges from self-reported identity.
        role = "user"

        pwd_hash, salt = cls.hash_password(password)
        new_user = {
            "id": f"u_{secrets.token_hex(6)}",
            "username": username,
            "password_hash": pwd_hash,
            "salt": salt,
            "role": role,
            "tg_id": parsed_tg_id,
            "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        users.append(new_user)
        DataManager.write_json(USERS_FILE, users)
        return True, new_user

    @classmethod
    def login(cls, username, password):
        users = DataManager.read_json(USERS_FILE, [])
        username = username.strip()
        user = next((u for u in users if u.get("username").lower() == username.lower()), None)
        if not user:
            return False, "用户不存在"
        
        stored_hash = str(user.get("password_hash", ""))
        salt = user.get("salt")
        if not isinstance(salt, str) or not salt:
            return False, "密码错误"
        legacy = re.fullmatch(r"[0-9a-f]{64}", stored_hash) is not None
        if legacy:
            test_hash = hashlib.sha256((password + salt).encode("utf-8")).hexdigest()
        elif stored_hash.startswith("scrypt$"):
            test_hash, _ = cls.hash_password(password, salt)
        else:
            return False, "密码错误"
        if not secrets.compare_digest(test_hash, stored_hash):
            return False, "密码错误"
        if legacy:
            user["password_hash"], user["salt"] = cls.hash_password(password)
            DataManager.write_json(USERS_FILE, users)
        
        cls.active_tokens = {key: info for key, info in cls.active_tokens.items() if info.get("expires", 0) > time.time()}
        if len(cls.active_tokens) >= 5000:
            return False, "登录请求繁忙"
        token = secrets.token_hex(24)
        expires = time.time() + 86400 * 7
        cls.active_tokens[token] = {
            "username": user.get("username"),
            "role": user.get("role", "user"),
            "tg_id": user.get("tg_id"),
            "expires": expires
        }
        return True, {
            "token": token,
            "username": user.get("username"),
            "role": user.get("role", "user"),
            "tg_id": user.get("tg_id")
        }

    @classmethod
    def authenticate_request(cls, request):
        auth_header = request.headers.get("Authorization", "")
        token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
        if not re.fullmatch(r"[0-9a-f]{48}", token):
            return None
        
        info = cls.active_tokens.get(token)
        if not info:
            return None
        if time.time() > info.get("expires", 0):
            cls.active_tokens.pop(token, None)
            return None
        current = next((u for u in DataManager.read_json(USERS_FILE, []) if u.get("username") == info.get("username")), None)
        if not current:
            cls.active_tokens.pop(token, None)
            return None
        return {**info, "role": current.get("role", "user"), "tg_id": current.get("tg_id")}

# 初始化系统用户
AuthManager.init_users()

# ==================== 全局配置中枢与多账号规则初始化 ====================

# --- 未识别按钮分析转发：Telegram 专属操作（聊天解析 / 话题创建），注入给 UnknownButtonForwarder ---
def _forum_request(name):
    """兼容 telethon 1.36（channels）与 1.44（messages）的论坛请求类位置。"""
    try:
        import telethon.tl.functions.channels as ch
        cls = getattr(ch, name, None)
        if cls is not None:
            return cls
    except Exception:
        pass
    import telethon.tl.functions.messages as ms
    return getattr(ms, name)


async def ub_resolve_chat(bot, ref):
    """把用户填的群引用（纯数字 / @用户名 / -100…）解析成可用 peer；裸数字优先 -100 超群。"""
    s = str(ref).strip()
    candidates = []
    if s.lstrip('-').isdigit():
        value = int(s)
        if not s.startswith('-'):
            candidates = [int('-100' + str(value)), value]   # 论坛超群几乎都是 -100…
        else:
            candidates = [value]
    else:
        candidates = [s]
    last = None
    for cand in candidates:
        try:
            entity = await bot.get_entity(cand)
            return entity
        except Exception as exc:
            last = exc
    if last is not None:
        raise last
    raise ValueError('unknown_button_forward.chat_ref 无法解析为群组，请检查机器人是否在该群')


async def ub_find_topic_id(bot, chat_entity, title):
    """名称只用于首次发现；重名或查询失败必须报错，不能当成不存在再创建。"""
    GetForumTopicsRequest = _forum_request("GetForumTopicsRequest")
    res = await bot(GetForumTopicsRequest(chat_entity, str(title).strip(), 0, 0, 100))
    matches = [getattr(t, 'id', None) for t in (getattr(res, 'topics', None) or [])
               if str(getattr(t, 'title', '')).strip() == str(title).strip() and getattr(t, 'id', None)]
    if len(matches) > 1:
        raise RuntimeError('topic_name_ambiguous: 请配置目标话题 ID')
    if getattr(res, 'count', 0) > len(getattr(res, 'topics', None) or []):
        raise RuntimeError('topic_lookup_incomplete: 请配置目标话题 ID')
    if matches:
        return matches[0]
    return None


async def ub_create_topic(bot, chat_entity, title):
    """定位/创建论坛话题，返回 message_thread_id（幂等，先找后建）。"""
    CreateForumTopicRequest = _forum_request("CreateForumTopicRequest")
    existing = await ub_find_topic_id(bot, chat_entity, title)
    if existing:
        return existing
    result = await bot(CreateForumTopicRequest(chat_entity, str(title)[:100]))
    topic_id = extract_topic_id(result)
    if not topic_id:
        raise RuntimeError('创建话题未返回 thread id（result=%s）；请确认群已开启论坛且机器人有管理话题权限'
                           % type(result).__name__)
    return topic_id


def ub_rpc_client(preferred=None):
    """话题查询/创建需 user 权限（bot 调 GetForumTopics 会被 BotMethodInvalid 拒绝）。
    优先用传入的账号 client，否则取任一在线账号 client；都不在线返回 None。"""
    if preferred is not None:
        return preferred
    for _cid, cl in (MultiAccountManager.active_clients or {}).items():
        try:
            if cl and cl.is_connected():
                return cl
        except Exception:
            continue
    return None


def ub_resolve_chat_via(bot=None):
    """注入给 manual handler 的 resolve_chat：强制用账号 client 解析，
    避免 bot 视角 entity 的 access_hash 传给账号 RPC 导致 ChannelInvalidError。"""
    async def _resolve(_client, ref):
        rpc = ub_rpc_client()
        return await ub_resolve_chat(rpc or _client, ref)
    return _resolve


def ub_create_topic_via(preferred=None, bot=None, lookup_only=False):
    """查询失败不创建、不切换身份重试；peer 在执行 RPC 的同一客户端解析。"""
    async def _create(_client, entity, title):
        rpc = ub_rpc_client(preferred) or _client or bot
        from telethon import utils
        peer = await ub_resolve_chat(rpc, utils.get_peer_id(entity))
        if lookup_only:
            return await ub_find_topic_id(rpc, peer, title)
        return await ub_create_topic(rpc, peer, title)
    return _create


def ub_config_getter():
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    return cfg.get('unknown_button_forward', {}) if isinstance(cfg, dict) else {}


def _at_analyze_config():
    """@分析 relay config, with the admin id injected for sender authorization."""
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    at = cfg.get('at_analyze', {}) if isinstance(cfg, dict) else {}
    at = dict(at) if isinstance(at, dict) else {}
    at.setdefault('admin_tg_id', SUPER_ADMIN_ID)
    return at


def monitor_sources_getter():
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    if 'monitor_sources' in cfg:
        return cfg['monitor_sources'] if isinstance(cfg['monitor_sources'], list) else []
    return None  # Until explicitly saved, keep account/task-local legacy filtering.


def personal_reply_rules_getter():
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    value = cfg.get('personal_replies', []) if isinstance(cfg, dict) else []
    return value if isinstance(value, list) else []


def personal_reply_templates_getter():
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    value = cfg.get('personal_reply_templates', []) if isinstance(cfg, dict) else []
    return value if isinstance(value, list) else []


# Group-dialog list is read on demand and cached briefly per account; Telegram
# only allows group enumeration through a user (not bot) client.
DIALOG_CACHE_TTL = 60.0
_dialog_cache = {}   # account_id -> {'ts': float, 'groups': [...]}


async def handle_personal_reply_dialogs(request):
    """List the selected account's Telegram groups so admins never hand-copy IDs."""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({'error': '未授权'}, status=401)
    if user.get('role') != 'admin':
        return web.json_response({'error': '仅管理员可获取群聊列表'}, status=403)
    account_id = str(request.query.get('account_id') or '').strip()
    if not account_id:
        return web.json_response({'error': '请先选择个人账号'}, status=400)
    client = MultiAccountManager.active_clients.get(account_id)
    if not client or not client.is_connected():
        return web.json_response({'error': '该账号当前未连接，请先启动账号'}, status=503)
    query = str(request.query.get('q') or '').strip().casefold()
    cache = _dialog_cache.get(account_id)
    now = time.monotonic()
    if not cache or now - cache['ts'] > DIALOG_CACHE_TTL:
        try:
            async def collect():
                groups = []
                async for dialog in client.iter_dialogs(limit=500):
                    if not getattr(dialog, 'is_group', False):
                        continue
                    groups.append({'chat_id': str(getattr(dialog, 'id', '')),
                                   'name': str(getattr(dialog, 'name', '') or '(无名称)'),
                                   'members': getattr(getattr(dialog, 'entity', None), 'participants_count', None)})
                return groups
            groups = await asyncio.wait_for(collect(), 30)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not cache:
                return web.json_response({'error': f'拉取群列表失败：{type(exc).__name__}'}, status=502)
            groups = cache['groups']  # serve the last good snapshot on a transient failure
        else:
            cache = {'ts': now, 'groups': groups}
            _dialog_cache[account_id] = cache
    watched = set()
    for rule in personal_reply_rules_getter():
        watched.update(identifiers(rule['chat']))
    results = []
    for group in cache['groups']:
        gid = str(group['chat_id'])
        if query and query not in group['name'].casefold() and query not in gid:
            continue
        results.append({**group, 'watched': bool(identifiers(gid) & watched)})
    results.sort(key=lambda row: (not row['watched'], -(row['members'] or 0), row['name']))
    return web.json_response({'groups': results, 'cached': bool(cache and now - cache['ts'] <= DIALOG_CACHE_TTL)})


async def handle_personal_reply_templates(request):
    """Named reusable reply presets, shared across accounts (admin only)."""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({'error': '未授权'}, status=401)
    if user.get('role') != 'admin':
        return web.json_response({'error': '仅管理员可管理回复模板'}, status=403)
    if request.method == 'GET':
        try:
            templates = validate_reply_templates(personal_reply_templates_getter())
        except (ValueError, TypeError) as exc:
            return web.json_response({'error': f'已保存的回复模板无效，已禁止覆盖：{type(exc).__name__}'}, status=500)
        return web.json_response({'templates': templates})
    try:
        data = await request.json()
        if not isinstance(data, dict) or set(data) != {'templates'}:
            raise ValueError('请求须仅包含 templates')
        templates = validate_reply_templates(data['templates'])
    except (ValueError, TypeError) as exc:
        return web.json_response({'error': f'回复模板无效：{exc}'}, status=400)
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    cfg['personal_reply_templates'] = templates
    DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    return web.json_response({'status': 'ok', 'templates': templates,
                              'message': '回复模板已保存，可在新规则中一键套用'})


async def handle_personal_replies(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({'error': '未授权'}, status=401)
    if user.get('role') != 'admin':
        return web.json_response({'error': '仅管理员可管理个人回复'}, status=403)
    if request.method == 'GET':
        try:
            rules = validate_reply_rules(personal_reply_rules_getter())
        except (ValueError, TypeError) as exc:
            return web.json_response({'error': f'已保存的个人回复配置无效，已禁止覆盖：{type(exc).__name__}'}, status=500)
        engine = MultiAccountManager.personal_reply_engine
        recent = engine.recent(20) if engine is not None else []
        interactions = engine.interactions(50) if engine is not None else []
        listeners = engine.listener_status() if engine is not None else {}
        accounts = [{'account_id': account_id, 'connected': client.is_connected(),
                     'handler_bound': account_id in MultiAccountManager.grab_handlers,
                     **listeners.get(account_id, {})}
                    for account_id, client in MultiAccountManager.active_clients.items()]
        return web.json_response({'rules': rules, 'timezone': 'Asia/Shanghai', 'default_daily_limit': 10,
                                  'default_delete_after': 0, 'recent': recent,
                                  'interactions': interactions, 'accounts': accounts})
    try:
        data = await request.json()
        if not isinstance(data, dict) or set(data) != {'rules'}:
            raise ValueError('请求须仅包含 rules')
        rules = validate_reply_rules(data['rules'])
        account_ids = {str(a.get('id')) for a in DataManager.read_json(ACCOUNTS_FILE, [])}
        if any(row['account_id'] not in account_ids for row in rules):
            raise ValueError('个人回复规则绑定了不存在的账号')
    except (ValueError, TypeError) as exc:
        return web.json_response({'error': f'个人回复配置无效：{exc}'}, status=400)
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    cfg['personal_replies'] = rules
    DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    return web.json_response({'status': 'ok', 'rules': rules,
                              'message': '个人回复规则已保存，使用绑定的个人账号热生效；每日次数按北京时间计算'})


def _flood_seconds(exc):
    """Telethon FloodWaitError exposes `.seconds`; duck-typed to avoid a hard import."""
    if type(exc).__name__ not in {'FloodWaitError', 'SlowModeWaitError'}:
        return None
    try:
        return max(1, int(getattr(exc, 'seconds', 0) or 0))
    except (TypeError, ValueError):
        return 1


async def resolve_cleanup_chat(client, chat):
    """Group-only resolution; never send numeric strings down the phone-number path."""
    normalized = reference(chat, bot=False)
    if normalized.lstrip('-').isdigit():
        value = int(normalized)
        candidates = [value] if value < 0 else [-int('100' + normalized), -value]
    else:
        candidates = [normalized]
    for candidate in candidates:
        try:
            peer = await asyncio.wait_for(client.get_input_entity(candidate), 5)
        except ValueError:
            continue
        if getattr(peer, 'channel_id', None) is not None or getattr(peer, 'chat_id', None) is not None:
            return peer
        raise ValueError('清理目标必须是群组，不能是个人私聊')
    raise ValueError('无法解析群组：请检查该账号的群组访问权限或使用群组链接')


async def delete_messages_with_retries(client, peer, message_ids, attempts=3):
    """Delete a bounded chunk and return a truthful result for the admin API."""
    errors = []
    for attempt in range(1, attempts + 1):
        try:
            await asyncio.wait_for(client.delete_messages(peer, message_ids), 15)
            return {'status': 'deleted', 'count': len(message_ids), 'attempts': attempt, 'errors': errors}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            reason = type(exc).__name__
            errors.append(reason)
            logging.getLogger('history_cleanup').warning(
                '账号群消息清理失败 count=%s attempt=%s reason=%s',
                len(message_ids), attempt, reason)
            seconds = _flood_seconds(exc)
            if seconds is not None:
                # Retrying a flood wait immediately only prolongs the limit.
                return {'status': 'flood_wait', 'count': 0, 'attempts': attempt,
                        'retry_after': seconds, 'errors': errors}
            if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
                return {'status': 'uncertain', 'count': 0, 'attempts': attempt, 'errors': errors}
            if attempt < attempts:
                await asyncio.sleep(0.5 * attempt)
    return {'status': 'failed', 'count': 0, 'attempts': attempts, 'errors': errors}


async def clean_account_chat_history(client, chat, account_tg_id):
    """Search only self, stream chunks, and bound each explicit request to 500 messages/25s."""
    peer = await resolve_cleanup_chat(client, chat)
    results, pending = [], []
    matched = 0
    stage, retry_after, scan_error = 'complete', 0, None
    async def process():
        nonlocal matched, stage, retry_after, pending
        # Telegram filters by sender server-side, avoiding every other member's history.
        async for message in client.iter_messages(peer, from_user='me', limit=501, wait_time=1):
            sender_id = getattr(message, 'sender_id', None)
            if not (getattr(message, 'out', False) or sender_id == account_tg_id):
                continue
            if getattr(message, 'id', None) is None:
                continue
            if matched >= 500:
                stage = 'limit'
                break
            matched += 1
            pending.append(int(message.id))
            if len(pending) == 100:
                chunk = await delete_messages_with_retries(client, peer, pending)
                results.append(chunk)
                pending = []
                if chunk['status'] != 'deleted':
                    stage = 'delete'
                    retry_after = chunk.get('retry_after', 0)
                    break
        if pending and stage in {'complete', 'limit'}:
            chunk = await delete_messages_with_retries(client, peer, pending)
            results.append(chunk)
            if chunk['status'] != 'deleted':
                stage = 'delete'
                retry_after = chunk.get('retry_after', 0)
    try:
        # wait_for also supports the existing Python 3.10 deployment family.
        await asyncio.wait_for(process(), 25)
    except Exception as exc:
        retry_after = _flood_seconds(exc) or 0
        stage = 'timeout' if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) else 'scan'
        scan_error = type(exc).__name__
        logging.getLogger('history_cleanup').warning('账号群消息清理暂停 stage=%s reason=%s', stage, scan_error)
    failed = [row for row in results if row['status'] != 'deleted']
    return {'chat': str(chat), 'matched': matched, 'deleted': sum(row['count'] for row in results),
            'failed': len(failed) + int(scan_error is not None), 'retry_after': retry_after,
            'stage': stage, 'complete': stage == 'complete', 'scan_error': scan_error, 'chunks': results}


async def handle_clean_account_chat(request):
    user = AuthManager.authenticate_request(request)
    if not user or user.get('role') != 'admin':
        return web.json_response({'error': '仅管理员可清理账号群内发言'}, status=403)
    locked = False
    lock = None
    try:
        data = await request.json()
        if not isinstance(data, dict) or set(data) != {'account_id', 'chat', 'confirm'} or data.get('confirm') is not True:
            raise ValueError('必须明确勾选 confirm，并提供 account_id 与 chat')
        account_id = str(data['account_id']).strip()
        chat = reference(data['chat'], bot=False)
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        account = next((row for row in accounts if str(row.get('id')) == account_id), None)
        if not account:
            raise ValueError('账号不存在')
        client = MultiAccountManager.active_clients.get(account_id)
        if not client or not client.is_connected():
            raise ValueError('账号当前未连接')
        tg_id = account.get('tg_id')
        if tg_id is None:
            me = await asyncio.wait_for(client.get_me(), 5)
            tg_id = getattr(me, 'id', None)
        if tg_id is None:
            raise ValueError('无法确认账号自身 ID，已停止清理')
        lock = MultiAccountManager.get_account_lock('history-cleanup:' + account_id)
        if lock.locked():
            return web.json_response({'error': '该账号已有清理请求正在执行，请勿重复点击'}, status=409)
        await lock.acquire()
        locked = True
        result = await clean_account_chat_history(client, chat, int(tg_id))
        status = 200 if not result['failed'] else 502
        result['status'] = 'ok' if result['complete'] else ('incomplete' if not result['failed'] else 'partial_failure')
        if result.get('retry_after'):
            result['message'] = (f'Telegram 限流：匹配 {result["matched"]} 条，本次仅成功撤回 '
                                 f'{result["deleted"]} 条；需等待约 {result["retry_after"]} 秒后再试，'
                                 f'未宣称全部清理成功')
        elif result['complete']:
            result['message'] = f'本次检索完成，成功撤回 {result["deleted"]} 条自身发言（以账号可见历史为准）'
        elif not result['failed']:
            result['message'] = f'本次已撤回 {result["deleted"]} 条，达到单次 500 条上限；仍有历史未处理，需再次明确点击继续'
        elif result['stage'] == 'timeout':
            result['message'] = f'达到单次 25 秒处理上限，已确认撤回 {result["deleted"]} 条；在途撤回结果可能不确定，未宣称全部清理成功'
        elif any(row.get('status') == 'uncertain' for row in result.get('chunks', [])):
            result['message'] = f'已确认撤回 {result["deleted"]} 条，其余在途撤回结果不确定，未自动重试或宣称全部清理成功'
        else:
            result['message'] = '部分消息撤回失败，未宣称全部清理成功；请根据失败原因重试'
        return web.json_response(result, status=status)
    except (ValueError, TypeError) as exc:
        return web.json_response({'error': str(exc)}, status=400)
    except Exception as exc:
        seconds = _flood_seconds(exc)
        logging.getLogger('history_cleanup').error('账号群消息清理异常: %s', type(exc).__name__)
        if seconds is not None:
            return web.json_response({'error': f'Telegram 限流，请等待约 {seconds} 秒后再试（本次未删除任何消息）',
                                      'retry_after': seconds},
                                     status=502)
        return web.json_response({'error': f'清理失败：{type(exc).__name__}'}, status=502)
    finally:
        if locked:
            lock.release()


async def handle_monitor_sources(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({'error': '未授权'}, status=401)
    if user.get('role') != 'admin':
        return web.json_response({'error': '仅管理员可管理监控来源'}, status=403)
    if request.method == 'GET':
        cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
        sources = monitor_sources_getter()
        if sources is None:
            sources = task_sources(DataManager.read_json(CUSTOM_TASKS_FILE, []))
        return web.json_response({'sources': sources, 'legacy': 'monitor_sources' not in cfg})
    try:
        data = await request.json()
        if not isinstance(data, dict) or set(data) != {'sources'}:
            raise ValueError('请求须仅包含 sources')
        sources = validate_sources(data['sources'])
    except (ValueError, TypeError):
        return web.json_response({'error': '监控配置无效：每组填一个群与至少一个机器人，不允许重复群；最多100组'}, status=400)
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    cfg['monitor_sources'] = sources
    DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    return web.json_response({'status': 'ok', 'sources': sources, 'message': '监控来源已保存，群组与机器人逐组匹配（热生效）'})


async def ub_persist(resolved):
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    fwd = cfg.get('unknown_button_forward')
    if not isinstance(fwd, dict):
        fwd = {}
        cfg['unknown_button_forward'] = fwd
    stored = dict(fwd.get('resolved') or {})
    stored.update(resolved)
    fwd['resolved'] = stored
    DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)


async def probe_forum_topics(bot=None):
    """启动时用账号客户端（user 权限）列出本项目目标群真实话题，落盘供核实/下拉，不阻塞启动。"""
    try:
        rpc = ub_rpc_client()
        if rpc is None:
            print("⚠ 话题探测跳过：无在线账号客户端（bot 无话题查询权限）")
            return
        cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
        refs = set()
        for key in ("unknown_button_forward", "manual_submit"):
            sec = cfg.get(key)
            if isinstance(sec, dict) and str(sec.get("chat_ref") or '').strip():
                refs.add(str(sec.get("chat_ref")).strip())
        if not refs:
            return
        out = {}
        for ref in refs:
            try:
                entity = await asyncio.wait_for(ub_resolve_chat(rpc, ref), timeout=15)
                GetForumTopicsRequest = _forum_request("GetForumTopicsRequest")
                res = await rpc(GetForumTopicsRequest(entity, None, 0, 0, 100))
                out[ref] = [{"id": getattr(t, 'id', None), "title": str(getattr(t, 'title', ''))}
                            for t in (getattr(res, 'topics', None) or []) if getattr(t, 'id', None)]
            except Exception as exc:
                out[ref] = {"error": type(exc).__name__ + ': ' + str(exc)[:120]}
        path = os.path.join(DATA_DIR, "forum_topics.json")
        fd, tmp = tempfile.mkstemp(dir=DATA_DIR, prefix='.ftopics.')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump(out, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        print("✅ 已探测目标群真实话题并写入 data/forum_topics.json（%d 个群）" % len(out))
    except Exception as exc:
        print("⚠ 话题探测失败（不影响启动）: %s" % type(exc).__name__)


def init_system_config():
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    changed = False

    # 平滑兼容旧版根目录下的 sign_config.json
    legacy_sign_config = os.path.join(BASE_DIR, "sign_config.json")
    if os.path.exists(legacy_sign_config):
        try:
            with open(legacy_sign_config, "r", encoding="utf-8") as f:
                old_c = json.load(f)
                for k in ["ai_vision_api_base", "ai_vision_api_key", "ai_vision_model", "ai_vision_timeout"]:
                    if k in old_c and k not in cfg:
                        cfg[k] = old_c[k]
                        changed = True
        except Exception:
            pass

    if "ai_vision_api_base" not in cfg:
        cfg["ai_vision_api_base"] = os.getenv("AI_VISION_API_BASE", "https://apihub.agnes-ai.com/v1")
        changed = True
    if "ai_vision_api_key" not in cfg:
        cfg["ai_vision_api_key"] = os.getenv("AI_VISION_API_KEY", os.getenv("ABC1_AI_API_KEY", ""))
        changed = True
    if "ai_vision_model" not in cfg:
        cfg["ai_vision_model"] = os.getenv("AI_VISION_MODEL", "agnes-2.0-flash")
        changed = True
    if "ai_vision_timeout" not in cfg:
        cfg["ai_vision_timeout"] = 15
        changed = True
    # Forwarding is opt-in and requires an operator-supplied destination.
    fwd = cfg.get("unknown_button_forward")
    if not isinstance(fwd, dict):
        fwd = {}
        cfg["unknown_button_forward"] = fwd
    fwd_defaults = {"enabled": False, "chat_ref": "", "packet_topic_name": "红包",
                    "nonpacket_topic_name": "非红包", "dedup": True, "max_per_hour": 20,
                    "auto_create": True, "resolved": {}}
    for key, value in fwd_defaults.items():
        if key not in fwd:
            fwd[key] = value
            changed = True
    # 手动提交：群内“回复消息 + @提交”→ 通知机器人分析并发到指定话题。
    msub = cfg.get("manual_submit")
    if not isinstance(msub, dict):
        msub = {}
        cfg["manual_submit"] = msub
    msub_defaults = {"enabled": False, "chat_ref": "", "topic_name": "手动提交",
                     "max_per_hour": 60, "records_file": os.path.join(DATA_DIR, "manual_submit_records.json")}
    for key, value in msub_defaults.items():
        if key not in msub:
            msub[key] = value
            changed = True
    # @分析：回复消息 + @分析 -> 管理员账号把机读 JSON 转发到广告机器人记录群。
    at = cfg.get("at_analyze")
    if not isinstance(at, dict):
        at = {}
        cfg["at_analyze"] = at
    at_defaults = {"enabled": False, "target": "", "account": "",
                   "max_per_hour": 60}
    for key, value in at_defaults.items():
        if key not in at:
            at[key] = value
            changed = True
    # Existing installations must explicitly reconfigure forwarding once after
    # this security upgrade. Clear cached peers so no old destination survives.
    if cfg.get("security_revision") != 1:
        for section, target in ((fwd, "chat_ref"), (msub, "chat_ref"), (at, "target")):
            section["enabled"] = False
            section[target] = ""
        fwd["resolved"] = {}
        for key in ("packet_topic_id", "nonpacket_topic_id", "error_topic_id", "sign_topic_id"):
            fwd.pop(key, None)
        cfg["security_revision"] = 1
        changed = True
    if changed:
        DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    return cfg

def init_default_accounts():
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    # New installations use QR login. Legacy session import requires explicit opt-in;
    # a leftover SQLite file must never recreate a removed placeholder account.
    has_admin_account = any(a.get("id") == "acc_admin_primary" for a in accounts)
    session_file_name = "docker_tg_session"
    legacy_session_path = os.path.join(BASE_DIR, f"{session_file_name}.session")
    
    if (not has_admin_account and os.getenv("ABC1_IMPORT_LEGACY_PRIMARY_ACCOUNT", "false").lower() == "true"
            and os.path.isfile(legacy_session_path)):
        admin_acc = {
            "id": "acc_admin_primary",
            "owner": "admin",
            "name": "管理员主账号 (emospg专属)",
            "phone": PHONE_NUMBER,
            "tg_id": SUPER_ADMIN_ID,
            "session_file": session_file_name,
            "is_active": True,
            "is_primary": True,
            "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
        accounts.insert(0, admin_acc)
        DataManager.write_json(ACCOUNTS_FILE, accounts)
        has_admin_account = True
        print("✅ 已无缝注册管理员默认主账号 (docker_tg_session)")

    # 平滑继承旧版根目录 custom_tasks.json
    legacy_tasks_file = os.path.join(BASE_DIR, "custom_tasks.json")
    if os.path.exists(legacy_tasks_file) and not os.path.exists(CUSTOM_TASKS_FILE):
        try:
            with open(legacy_tasks_file, "r", encoding="utf-8") as f:
                old_tasks = json.load(f)
                for t in old_tasks:
                    if not t.get("account_id"):
                        t["account_id"] = "acc_admin_primary"
                DataManager.write_json(CUSTOM_TASKS_FILE, old_tasks)
                print(f"✅ 已平滑继承旧版 {len(old_tasks)} 个签到任务至多账号中枢")
        except Exception as e:
            print(f"继承旧版签到任务异常: {e}")

    # 初始化抢红包规则
    rules = DataManager.read_json(GRAB_RULES_FILE, {})
    rules_changed = False
    if has_admin_account and "acc_admin_primary" not in rules:
        # 优先读取旧版 sign_config.json 中的抢红包设定
        old_words = ["1", "哈哈", "6", "摸鱼", "滴滴", "抢"]
        old_pre_speak = False
        old_auto_delete = False
        old_delete_delay = 0
        legacy_cfg_path = os.path.join(BASE_DIR, "sign_config.json")
        if os.path.exists(legacy_cfg_path):
            try:
                with open(legacy_cfg_path, "r", encoding="utf-8") as f:
                    _sc = json.load(f)
                    if _sc.get("trigger_words"): old_words = _sc.get("trigger_words")
                    old_pre_speak = _sc.get("enable_pre_speak", False)
                    old_auto_delete = _sc.get("enable_auto_delete", False)
                    old_delete_delay = _sc.get("delete_delay", 0)
            except Exception:
                pass

        rules["acc_admin_primary"] = {
            "account_id": "acc_admin_primary",
            "enable_repeat": False,
            "target_chats": ["emospg"],
            "target_bots": ["emospg_bot"],
            "button_keywords": ["开", "领", "抢", "红包", "点击领取"],
            "trigger_words": old_words,
            "enable_pre_speak": old_pre_speak,
            "enable_auto_delete": old_auto_delete,
            "delete_delay": old_delete_delay
        }
        rules_changed = True
    # 词表配置迁移：为每个账号规则补齐可配置词表（默认初值=原内置词，后台可改可清空）。
    migrated = False
    for _acc, _rule in rules.items():
        before = json.dumps(_rule, sort_keys=True) if isinstance(_rule, dict) else None
        if isinstance(_rule, dict):
            seed_word_defaults(_rule)
        if isinstance(_rule, dict) and json.dumps(_rule, sort_keys=True) != before:
            migrated = True
    if migrated or rules_changed:
        DataManager.write_json(GRAB_RULES_FILE, rules)
    # 各任务各自设置：把账号规则中各红包任务缺少的配置补进任务自身（只补缺失，不覆盖任务显式值；幂等）。
    task_rules = DataManager.read_json(GRAB_RULES_FILE, {})
    tasks_now = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    tasks_migrated = False
    for t in tasks_now:
        if isinstance(t, dict) and t.get("type", "sign") == "grab":
            before = json.dumps(t, sort_keys=True, ensure_ascii=False)
            migrate_task_from_rule(t, task_rules.get(t.get("account_id"), {}))
            if json.dumps(t, sort_keys=True, ensure_ascii=False) != before:
                tasks_migrated = True
    if tasks_migrated:
        DataManager.write_json(CUSTOM_TASKS_FILE, tasks_now)


def init_default_tasks():
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    # 兼容老签到任务，若无 type 则赋予 sign
    for t in tasks:
        if "type" not in t:
            t["type"] = "sign"
        if not t.get("owner"):
            t["owner"] = "admin"

    # 移除旧的“emos 专属抢红包”默认任务（用户已改用普通抢红包任务）；幂等
    before = len(tasks)
    tasks = [t for t in tasks if t.get("id") != "task_emos_grab"]
    if len(tasks) != before:
        print("✅ 已移除旧的 emos 专属抢红包默认任务")
    DataManager.write_json(CUSTOM_TASKS_FILE, tasks)

init_system_config()
init_default_accounts()
init_default_tasks()

# ==================== 全局多模态 AI 视觉与一言引擎 ====================
async def fetch_hitokoto():
    urls = [
        "https://v1.hitokoto.cn/?c=a&c=b&c=c&c=d&c=h&c=i",
        "https://international.v1.hitokoto.cn/?c=a&c=b&c=c&c=d&c=h&c=i"
    ]
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'application/json'
        }
        async with aiohttp.ClientSession(headers=headers) as session:
            for url in urls:
                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=3)) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            word = (data.get('hitokoto') or '').strip().replace("\n", " ").replace("\r", "")
                            if len(word) > 10:
                                word = word[:10]
                            if word:
                                return word
                except Exception:
                    continue
    except Exception:
        pass
    return random.choice(FALLBACK_HITOKOTO)

async def call_ai_vision(image_bytes, options, caption="", custom_prompt=""):
    """所有账号共享全局 AI 视觉中枢配置"""
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    api_base = (cfg.get("ai_vision_api_base") or os.getenv("AI_VISION_API_BASE", "https://apihub.agnes-ai.com/v1")).rstrip("/")
    api_key = (cfg.get("ai_vision_api_key") or os.getenv("AI_VISION_API_KEY", "")).strip()
    model = (cfg.get("ai_vision_model") or os.getenv("AI_VISION_MODEL", "agnes-2.0-flash")).strip()
    timeout_sec = int(cfg.get("ai_vision_timeout", 15))
    
    if not api_key:
        raise ValueError("管理员未在后台配置全局 AI 视觉 API Key！请通知管理员在后台完成配置。")
        
    base64_img = base64.b64encode(image_bytes).decode('utf-8')
    url = f"{api_base}/chat/completions"
    
    prompt_text = (
        "你是一个高精度的验证码与图像识别助手。请仔细观察图片中的核心事物/场景/服装/物品，并从以下给定的候选项列表中，挑选出与图中事物最匹配的一项。\n\n"
    )
    if caption:
        prompt_text += f"【机器人题目说明】: {caption}\n"
    if custom_prompt:
        prompt_text += f"【自定义补充指令】: {custom_prompt}\n"
        
    prompt_text += (
        f"【候选项列表】: {json.dumps(options, ensure_ascii=False)}\n\n"
        "【严格输出要求】: 必须且只能输出【候选项列表】中的某一个完整选项文本！严禁输出任何多余字符、标点符号、解释、理由或思考过程！"
    )
    
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/jpeg;base64,{base64_img}"
                        }
                    }
                ]
            }
        ],
        "max_tokens": 500,
        "temperature": 0.1
    }
    
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=timeout_sec)) as resp:
            if resp.status == 200:
                res_json = await resp.json()
                msg = res_json.get("choices", [{}])[0].get("message", {})
                content = (msg.get("content") or "").strip()
                if not content and "reasoning_content" in msg:
                    reasoning = msg.get("reasoning_content") or ""
                    for opt in options:
                        if opt in reasoning:
                            content = opt
                            break
                return content
            else:
                err_text = await resp.text()
                raise ValueError(f"AI API 请求失败 (HTTP {resp.status}): {err_text}")

# ==================== 多账号 Telethon 客户端与抢红包引擎 ====================
class MultiAccountManager:
    active_clients = {}     # acc_id -> TelegramClient
    grab_handlers = {}      # acc_id -> handler_func
    qr_sessions = {}        # qr_session_id -> dict
    background_tasks = set() # 保持后台强引用，杜绝 Python 3.14 GC 销毁
    account_locks = {}      # acc_id -> asyncio.Lock()
    target_locks = {}       # f"{acc_id}:{target}" -> asyncio.Lock()，相同 Bot 防串台锁
    bot_client = None
    grab_engine = None
    personal_reply_engine = None

    @classmethod
    def get_account_lock(cls, acc_id):
        if acc_id not in cls.account_locks:
            cls.account_locks[acc_id] = asyncio.Lock()
        return cls.account_locks[acc_id]

    @classmethod
    def get_target_lock(cls, acc_id, target):
        key = f"{acc_id}:{str(target or '').strip().lower()}"
        if key not in cls.target_locks:
            cls.target_locks[key] = asyncio.Lock()
        return cls.target_locks[key]

    @classmethod
    def spawn_task(cls, coro):
        task = asyncio.create_task(coro)
        cls.background_tasks.add(task)
        task.add_done_callback(cls.background_tasks.discard)
        return task

    @classmethod
    def get_session_path(cls, session_file):
        if not session_file:
            return os.path.join(BASE_DIR, "default_tg_session")
        if session_file.startswith("sessions/") or session_file.startswith("sessions\\"):
            return os.path.join(BASE_DIR, session_file)
        if os.path.exists(os.path.join(SESSIONS_DIR, f"{session_file}.session")):
            return os.path.join(SESSIONS_DIR, session_file)
        return os.path.join(BASE_DIR, session_file)

    @classmethod
    async def start_all_accounts(cls):
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        for acc in accounts:
            if acc.get("is_active", True):
                try:
                    await cls.start_single_account(acc.get("id"))
                except Exception as e:
                    print(f"启动账号 [{acc.get('name')}] 异常: {e}")

    @classmethod
    async def start_single_account(cls, acc_id):
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        acc = next((a for a in accounts if a.get("id") == acc_id), None)
        if not acc:
            return False, "未找到该账号"
        
        # 如果已经存在运行中的 client，先安全停止
        await cls.stop_single_account(acc_id)
        
        session_path = cls.get_session_path(acc.get("session_file"))
        print(f"[{get_beijing_time()}] 🚀 正在启动账号客户端 [{acc.get('name')}] (路径: {session_path})...")
        try:
            client = TelegramClient(
                session_path,
                API_ID,
                API_HASH,
                catch_up=False,               # 绝不盲目拉取过期历史 Channel 差异，根治 PersistentTimestampOutdatedError
                sequential_updates=True,      # 按时序分发更新，杜绝并发更新导致 pts 错乱
                flood_sleep_threshold=0,      # Let the engine honor server-requested cooldowns.
                connection_retries=5,         # Watchdog can retry later; startup is bounded.
                retry_delay=3,                # 重连间隔 3 秒
                auto_reconnect=True,
                timeout=15,
                request_retries=0             # Do not blindly replay a mutation after uncertainty.
            )
            await client.connect()
            if not await client.is_user_authorized():
                print(f"[{get_beijing_time()}] ⚠️ 账号 [{acc.get('name')}] 未授权或 Session 已失效")
                await client.disconnect()
                return False, "Session 未授权或已失效"
            
            me = await client.get_me()
            acc["tg_id"] = me.id
            acc["phone"] = getattr(me, "phone", "") or acc.get("phone", "")
            acc["username"] = getattr(me, "username", "") or acc.get("username", "")
            acc["first_name"] = getattr(me, "first_name", "") or ""
            acc["name"] = " ".join(part for part in (
                acc["first_name"] or "TG账号",
                f"(@{acc['username']})" if acc.get("username") else "",
                f"({me.id})",
            ) if part)
            DataManager.write_json(ACCOUNTS_FILE, accounts)

            cls.active_clients[acc_id] = client
            cls.bind_account_events(acc_id, client)
            print(f"[{get_beijing_time()}] ✅ 账号客户端 [{acc.get('name')}] (ID: {me.id}) 启动成功并上线")
            return True, "启动成功"
        except Exception as e:
            print(f"[{get_beijing_time()}] ❌ 账号 [{acc.get('name')}] 启动异常: {e}")
            return False, str(e)

    @classmethod
    async def stop_single_account(cls, acc_id):
        if cls.personal_reply_engine:
            await cls.personal_reply_engine.close_account(acc_id)
        if cls.grab_engine:
            await cls.grab_engine.close_account(acc_id)
        client = cls.active_clients.pop(acc_id, None)
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass
        cls.grab_handlers.pop(acc_id, None)

    @classmethod
    def bind_account_events(cls, acc_id, client):
        """Bind the tested engine once; snapshots hot-reload after atomic config writes."""
        if cls.grab_engine is None:
            from packet_actions import PacketActions
            action_keys=PacketActions(os.path.join(DATA_DIR,'grab_action_keys.json'))
            post_keys=PacketActions(os.path.join(DATA_DIR,'grab_post_action_keys.json'))
            cache = GrabConfigCache(CUSTOM_TASKS_FILE, GRAB_RULES_FILE, DataManager.read_json)
            ub_records = os.path.join(DATA_DIR, "unknown_button_records.json")
            udforwarder = UnknownButtonForwarder(ub_config_getter, lambda: cls.bot_client,
                                                  resolve_chat=ub_resolve_chat_via(), create_topic=ub_create_topic_via(),
                                                  find_topic=ub_create_topic_via(lookup_only=True),
                                                  persist=ub_persist, records_file=ub_records)
            globals()['SIGN_TOPIC_NOTIFIER'] = udforwarder.send_sign_notice
            review = GrabReview(REVIEW_ADMIN_ID, report_client=lambda: cls.bot_client,
                                error_notice=udforwarder.send_error_notice)
            cls.grab_engine = WorkflowEngine(cache.read, send_grab_notice, cls.handle_admin_quick_commands, GetBotCallbackAnswerRequest, review=review, solve=answer_grab_quiz,
                                             forwarder=udforwarder, topic_notice=udforwarder.send_notice,
                                             monitor_sources=monitor_sources_getter, actions=action_keys, post_actions=post_keys, wins=get_participation_history())
            cls.grab_engine.manual_submit = ManualSubmitHandler(
                lambda: DataManager.read_json(SYSTEM_CONFIG_FILE, {}).get("manual_submit", {}),
                lambda: cls.bot_client, resolve_chat=ub_resolve_chat_via(), resolve_topic=ub_create_topic_via(),
                submit_getter=cache.read)
            cls.grab_engine.at_analyze = AtAnalyzeHandler(
                lambda: _at_analyze_config(),
                lambda: cls.active_clients.get("acc_admin_primary") or client,
                account_id="acc_admin_primary")
            cls.grab_engine.journal.version = get_app_version()
        if cls.personal_reply_engine is None:
            cls.personal_reply_engine = PersonalReplyEngine(personal_reply_rules_getter, PERSONAL_REPLY_STATE_FILE)
        cls.personal_reply_engine.open_account(acc_id)
        # Keep the account identity explicit for deletion audit records. This
        # attribute is local-only metadata, not a Telegram credential.
        try:
            client._abc1_account_id = acc_id
        except Exception:
            pass
        @client.on(events.NewMessage())
        @client.on(events.MessageEdited())
        @client.on(events.MessageDeleted())
        async def account_message_dispatcher(event):
            accounts = DataManager.read_json(ACCOUNTS_FILE, [])
            account = next((a for a in accounts if a.get("id") == acc_id), {})
            message = getattr(event, 'message', None)
            if message is not None and not getattr(message, 'out', False):
                try:
                    me = await client.get_me()
                    get_participation_history().observe_draw(acc_id, getattr(me, 'id', None), message)
                    from sign_links import trusted_sender
                    if await trusted_sender(client, message):
                        history = get_sign_history()
                        for task in DataManager.read_json(CUSTOM_TASKS_FILE, []):
                            if task.get('type', 'sign') == 'sign' and task.get('account_id') == acc_id:
                                history.observe_receipt(task, message)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logging.getLogger(__name__).warning('Receipt association: %s', type(exc).__name__)
            msub = getattr(cls.grab_engine, "manual_submit", None) if cls.grab_engine else None
            atan = getattr(cls.grab_engine, "at_analyze", None) if cls.grab_engine else None
            if atan is not None:
                try:
                    if await atan.handle(acc_id, client, event):
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logging.getLogger('at_analyze').warning('dispatcher error: %s', type(exc).__name__)
            if cls.personal_reply_engine is not None:
                try:
                    await cls.personal_reply_engine.handle_event(acc_id, client, event)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logging.getLogger('personal_reply').warning('dispatcher error: %s', type(exc).__name__)
            if msub is not None:
                try:
                    if await msub.handle(acc_id, client, event):
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logging.getLogger('manual_submit').warning('dispatcher manual-submit error: %s', type(exc).__name__)
            await cls.grab_engine.handle(acc_id, client, event, account_name=account.get("name") or acc_id)

        cls.grab_handlers[acc_id] = account_message_dispatcher
        cls.grab_engine.register_account(acc_id, client)

    @classmethod
    async def handle_admin_quick_commands(cls, acc_id, event):
        if event.sender_id != SUPER_ADMIN_ID and not getattr(event.message, 'out', False):
            return
        cmd = (event.message.message or "").strip().lstrip("@")
        if cmd in {"开启抢红包", "关闭抢红包", "一键开启", "一键关闭"}:
            await event.reply("抢红包总开关已取消，请在 Web 自动化任务中心逐条启停任务。本指令未修改任何开关。")
            return
        changes = {
            "开启复读": {"enable_repeat": True}, "关闭复读": {"enable_repeat": False},
            "发言": {"enable_pre_speak": True}, "开启发言": {"enable_pre_speak": True}, "关闭发言": {"enable_pre_speak": False},
            "撤回": {"enable_auto_delete": True}, "开启撤回": {"enable_auto_delete": True}, "关闭撤回": {"enable_auto_delete": False},
        }.get(cmd)
        if changes is not None:
            update_account_rules(acc_id, changes)
            await event.reply("设置已保存，已同步到本账号抢红包执行策略。")

    @classmethod
    async def send_notification(cls, message):
        try:
            bot = await require_notification_bot(cls.bot_client)
            await bot.send_message(SUPER_ADMIN_ID, message)
        except Exception as e:
            print(f"发送通知机器人消息失败，未回退个人账号: {type(e).__name__}")

    # ==================== Telethon 原生 QR 码扫码登录 ====================
    @classmethod
    async def create_qr_session(cls, username):
        session_id = f"qr_{uuid.uuid4().hex[:12]}"
        tmp_session_file = os.path.join(SESSIONS_DIR, f"{session_id}.session")
        client = TelegramClient(tmp_session_file, API_ID, API_HASH)
        await client.connect()
        
        qr_login = await client.qr_login()
        item = {
            "session_id": session_id,
            "username": username,
            "client": client,
            "qr_login": qr_login,
            "url": qr_login.url,
            "status": "waiting",
            "expires_at": time.time() + 55,
            "error": None
        }
        cls.qr_sessions[session_id] = item

        # 后台异步等待扫码确认
        async def wait_qr_flow():
            try:
                user = await qr_login.wait(timeout=55)
                item["status"] = "success"
                item["tg_user"] = user
                await cls.finalize_qr_login(session_id)
            except errors.SessionPasswordNeededError:
                item["status"] = "need_2fa"
                print(f"[{get_beijing_time()}] 🔐 扫码账号需要输入 2FA 两步验证密码")
            except asyncio.TimeoutError:
                item["status"] = "expired"
                await client.disconnect()
            except Exception as e:
                item["status"] = "error"
                item["error"] = str(e)
                await client.disconnect()

        item["task"] = asyncio.create_task(wait_qr_flow())
        return session_id, qr_login.url, 55

    @classmethod
    async def check_qr_session(cls, session_id):
        item = cls.qr_sessions.get(session_id)
        if not item:
            return {"status": "expired", "message": "扫码会话已过期，请重新获取"}
        if item["status"] == "waiting" and time.time() > item["expires_at"]:
            item["status"] = "expired"
        return {
            "status": item["status"],
            "url": item.get("url"),
            "error": item.get("error")
        }

    @classmethod
    async def submit_qr_2fa(cls, session_id, password):
        item = cls.qr_sessions.get(session_id)
        if not item:
            return False, "会话已过期"
        if item["status"] != "need_2fa":
            return False, "当前会话无需 2FA 或状态异常"
        
        client = item["client"]
        try:
            await client.sign_in(password=password)
            item["status"] = "success"
            await cls.finalize_qr_login(session_id)
            return True, "2FA 验证成功，账号已绑定"
        except Exception as e:
            return False, f"2FA 验证失败: {str(e)}"

    @classmethod
    async def finalize_qr_login(cls, session_id):
        item = cls.qr_sessions.get(session_id)
        if not item:
            return
        client = item["client"]
        me = await client.get_me()
        user_name = item["username"]
        
        # 将临时 session 转正为稳定 session 文件并持久化写入磁盘
        acc_id = f"acc_{me.id}"
        stable_session_name = f"sessions/user_{acc_id}"
        
        # 1. 断开临时 client 确保 SQLite 缓存全部刷盘
        try:
            await client.disconnect()
        except Exception:
            pass

        # 2. 将临时 session 物理文件复制转移至永久目标路径
        target_stable_file = os.path.join(SESSIONS_DIR, f"user_{acc_id}.session")
        candidate_sources = [
            os.path.join(SESSIONS_DIR, f"{session_id}.session"),
            os.path.join(SESSIONS_DIR, f"{session_id}"),
            os.path.join(SESSIONS_DIR, f"{session_id}.session.session")
        ]
        
        for c_src in candidate_sources:
            if os.path.exists(c_src):
                try:
                    import shutil
                    shutil.copy2(c_src, target_stable_file)
                    print(f"[{get_beijing_time()}] 💾 已成功将临时授权 Session 持久化复制至: {target_stable_file}")
                    # 同步复制 journal 缓存如果存在
                    if os.path.exists(c_src + "-journal"):
                        try: shutil.copy2(c_src + "-journal", target_stable_file + "-journal")
                        except Exception: pass
                    break
                except Exception as e:
                    print(f"[{get_beijing_time()}] 持久化复制 Session 异常: {e}")

        # 3. 使用正式稳定的 session_file 启动正式常驻客户端
        try:
            stable_session_path = os.path.join(SESSIONS_DIR, f"user_{acc_id}")
            perm_client = TelegramClient(stable_session_path, API_ID, API_HASH)
            await perm_client.connect()
            if await perm_client.is_user_authorized():
                cls.active_clients[acc_id] = perm_client
                cls.bind_account_events(acc_id, perm_client)
                print(f"[{get_beijing_time()}] ✅ 账号 [{user_name}] ({me.first_name}) 持久化常驻客户端启动成功并已上线！")
            else:
                print(f"[{get_beijing_time()}] ⚠️ 持久化客户端授权未就绪，保留原内存连接")
                await perm_client.disconnect()
                await client.connect()
                cls.active_clients[acc_id] = client
                cls.bind_account_events(acc_id, client)
        except Exception as e:
            print(f"[{get_beijing_time()}] 启动正式持久化客户端异常: {e}")
            cls.active_clients[acc_id] = client
            cls.bind_account_events(acc_id, client)
        
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        existing = next((a for a in accounts if a.get("id") == acc_id), None)
        if existing:
            existing["owner"] = user_name
            existing["name"] = f"{me.first_name or 'TG账号'} ({me.id})"
            existing["phone"] = getattr(me, "phone", "") or ""
            existing["tg_id"] = me.id
            existing["username"] = getattr(me, "username", "") or ""
            existing["session_file"] = stable_session_name
            existing["is_active"] = True
        else:
            new_acc = {
                "id": acc_id,
                "owner": user_name,
                "name": f"{me.first_name or 'TG账号'} ({me.id})",
                "phone": getattr(me, "phone", "") or "",
                "tg_id": me.id,
                "username": getattr(me, "username", "") or "",
                "session_file": stable_session_name,
                "is_active": True,
                "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            accounts.append(new_acc)
        DataManager.write_json(ACCOUNTS_FILE, accounts)

        # 初始化专属抢红包规则
        rules = DataManager.read_json(GRAB_RULES_FILE, {})
        if acc_id not in rules:
            rules[acc_id] = {
                "account_id": acc_id,
                "enable_repeat": False,
                "target_chats": [],
                "target_bots": [],
                "button_keywords": ["开", "领", "抢", "红包", "点击领取"],
                "trigger_words": ["1", "抢", "滴滴"],
                "enable_pre_speak": False,
                "enable_auto_delete": False,
                "delete_delay": 0
            }
            seed_word_defaults(rules[acc_id])
            DataManager.write_json(GRAB_RULES_FILE, rules)

        print(f"[{get_beijing_time()}] 🎉 用户 [{user_name}] 成功通过扫码绑定账号: {me.first_name} (ID: {me.id})")

# ==================== 管理员 Telegram 机器人专属交互面板 (emos 专属) ====================
async def answer_grab_quiz(question, task):
    config = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    return await ask_grab_ai(question, task, config, aiohttp)


async def send_grab_notice(message, parse_mode=None):
    bot = await require_notification_bot(MultiAccountManager.bot_client)
    await asyncio.wait_for(bot.send_message(
        REVIEW_ADMIN_ID, message, parse_mode=parse_mode, link_preview=False), timeout=10)


def get_app_version():
    try:
        with open(os.path.join(BASE_DIR, 'VERSION'), encoding='utf-8') as handle:
            return handle.read(40).strip()
    except OSError:
        return 'unknown'


def format_duration(seconds):
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    res = []
    if h > 0: res.append(f"{h}时")
    if m > 0 or h > 0: res.append(f"{m}分")
    res.append(f"{s}秒")
    return "".join(res)

def get_admin_rules():
    rules_map = DataManager.read_json(GRAB_RULES_FILE, {})
    rules = rules_map.get("acc_admin_primary")
    if not rules:
        rules = {
            "account_id": "acc_admin_primary",
            "enable_repeat": False,
            "target_chats": ["emospg"],
            "target_bots": ["emospg_bot"],
            "button_keywords": ["开", "领", "抢", "红包", "点击领取"],
            "trigger_words": ["1", "哈哈", "6", "摸鱼", "滴滴", "抢"],
            "enable_pre_speak": False,
            "enable_auto_delete": False,
            "delete_delay": 0,
            "sleep_enable": False,
            "sleep_start": "02:00",
            "sleep_end": "08:00",
            "enable_sign": False,
            "sign_time": "08:30",
            "enable_delay": True,
            "delay_min": 60,
            "delay_max": 300,
            "sign_mode": "hitokoto"
        }
        seed_word_defaults(rules)
    return {key: value for key, value in rules.items() if key != "enable_grab"}

def update_account_rules(account_id, updates):
    updates = validate_rules(updates)
    rules_map = DataManager.read_json(GRAB_RULES_FILE, {})
    rules = dict(rules_map.get(account_id, {}))
    rules.pop("enable_grab", None)
    seed_word_defaults(rules)
    rules.update(updates)
    rules_map[account_id] = rules
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    DataManager.write_json(CUSTOM_TASKS_FILE, bridge_rules(tasks, account_id, updates))
    DataManager.write_json(GRAB_RULES_FILE, rules_map)
    return rules


def update_admin_rules(updates):
    return update_account_rules("acc_admin_primary", updates)

def private_sign_notices():
    prefs = DataManager.read_json(os.path.join(DATA_DIR, 'sign_notice.json'), {})
    return prefs.get('recipient') == SUPER_ADMIN_ID and prefs.get('enabled') is True


def sign_notice_status():
    if private_sign_notices():
        return '本人私聊'
    topic = ub_config_getter()
    if topic.get('enabled') and str(topic.get('chat_ref') or '').strip():
        return '群话题'
    return '未配置'


async def sign_notice_menu(panel, event, data):
    """Change the current administrator's delivery preference from this private chat."""
    back = [Button.inline('返回主菜单', b'menu_main')]
    enabled = private_sign_notices()
    verb = '关闭' if enabled else '开启'
    if data.startswith('notice:confirm:'):
        key = data.split(':', 2)[2]
        pending = panel.pending.get(key, {})
        if (pending.get('action') != 'notice' or pending['expires'] <= panel.clock()
                or pending['generation'] != panel.editor_generation or pending['chat'] != event.chat_id
                or pending['message'] != event.message_id or pending['enabled'] == enabled):
            await event.answer('确认已失效，请重新打开签到通知', alert=True)
            return
        panel.pending.pop(key)
        DataManager.write_json(os.path.join(DATA_DIR, 'sign_notice.json'),
                               {'recipient':SUPER_ADMIN_ID, 'enabled':pending['enabled']})
        await event.answer('签到通知已更新')
    else:
        await event.answer()
    panel.cancel_editing()
    if data == 'notice:toggle':
        key = panel.ticket(event, {'action':'notice', 'enabled':not enabled, 'generation':panel.editor_generation})
        detail = ('关闭后按网页设置的群话题投递。未配置话题时，可在最近记录查看状态。' if enabled else
                  '此后本人任务的签到结果和关联回执只发到当前私聊。设置立即生效，从下次执行开始通知。')
        rows = [[Button.inline('确认' + verb, 'notice:confirm:' + key)], [Button.inline('取消', b'notice:menu')]]
        await panel.edit(event, f'确认{verb}私聊签到通知？\n\n{detail}', rows)
        return
    verb = '关闭' if private_sign_notices() else '开启'
    text = f'🔔 签到通知 · {sign_notice_status()}\n\n本人私聊仅接收你名下任务的结果。群话题可在网页的通知与分析中设置。'
    await panel.edit(event, text, [[Button.inline(verb + '私聊通知', b'notice:toggle')], back])


def get_settings_markup():
    url = os.getenv('ABC1_WEB_URL', '').strip()
    web = Button.url('🌐 网页后台', url) if url else Button.inline('🌐 后台访问方式', b'menu_web_admin')
    return [
        [Button.inline('📅 今日签到', b'tp:today:0'), Button.inline('⏳ 待开奖', b'tp:wins:all:1:0:pending')],
        [Button.inline('🔎 需关注', b'tp:attention:0'), Button.inline('📋 已参与记录', b'tp:wins:all:1:0')],
        [Button.inline('签到任务', b'tp:list:sign:0'), Button.inline('抢红包任务', b'tp:list:grab:0')],
        [Button.inline('＋ 新增签到', b'tp:new:sign'), Button.inline('＋ 新增抢红包', b'tp:new:grab')],
        [Button.inline('🔔 签到通知', b'notice:menu'), web],
        [Button.inline('账号状态', b'view_all_settings'), Button.inline('使用说明', b'view_usage_help')],
        [Button.inline('🔄 刷新面板', b'menu_main')],
    ]


def get_panel_text(panel_type='main'):
    from sign_history import account_online, task_overview
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    clients = MultiAccountManager.active_clients
    online = sum(account_online(account, clients) for account in accounts)
    account_summary = f'账号：{len(accounts)} 个 · 在线 {online} 个'
    if panel_type == 'accounts':
        lines = ['👤 账号状态', account_summary, '']
        for acc in accounts[:30]:
            name = str(acc.get('name') or acc['id']).replace('\n', ' ')[:40]
            status = '在线' if account_online(acc, clients) else '离线'
            if acc.get('is_active', True) is not True:
                status = '已停用'
            count = sum(t.get('account_id') == acc['id'] for t in tasks)
            lines.append(f'{name} · {status} · {count} 条任务')
        lines.append('\n账号接入与重连可在网页后台操作。')
        return '\n'.join(lines)

    overview = task_overview(tasks, accounts, clients, get_sign_history(), get_participation_history())
    def task_status(kind):
        group = [task for task in tasks if task.get('type', 'sign') == kind]
        return len(group), sum(task.get('enabled', True) is True for task in group)
    grabs, grabs_enabled = task_status('grab')
    signs, signs_enabled = task_status('sign')
    return (
        f'📌 任务概览 · {overview["as_of"][5:10]} 北京时间\n\n'
        f'今日签到 · {overview["today_count"]}/{signs} 条有执行记录\n'
        f'待开奖 {overview["pending_count"]} 条 · 需关注 {overview["attention_count"]} 条\n\n'
        f'{account_summary}\n'
        f'签到：{signs} 条 · 启用 {signs_enabled} 条\n'
        f'抢红包：{grabs} 条 · 启用 {grabs_enabled} 条\n'
        f'签到通知 · {sign_notice_status()}'
    )


_BOT_TASK_PANEL = None
_SIGN_HISTORY = None
_PARTICIPATION_HISTORY = None


def get_participation_history():
    global _PARTICIPATION_HISTORY
    if _PARTICIPATION_HISTORY is None:
        from participation_history import ParticipationHistory
        _PARTICIPATION_HISTORY=ParticipationHistory(os.path.join(DATA_DIR,'grab_participations.json'))
    return _PARTICIPATION_HISTORY


def get_sign_history():
    global _SIGN_HISTORY
    if _SIGN_HISTORY is None:
        from sign_history import RunHistory
        _SIGN_HISTORY = RunHistory(os.path.join(DATA_DIR,'sign_runs.json'))
    return _SIGN_HISTORY


def get_bot_task_panel():
    global _BOT_TASK_PANEL
    if _BOT_TASK_PANEL is None:
        from bot_task_panel import TaskPanel
        from grab_editor import quiz_ai_state
        _BOT_TASK_PANEL = TaskPanel(
            admin_id=SUPER_ADMIN_ID, tasks_file=CUSTOM_TASKS_FILE, accounts_file=ACCOUNTS_FILE,
            read=DataManager.read_json, write=DataManager.write_json,
            clients=lambda: MultiAccountManager.active_clients, execute=execute_custom_task,
            target_lock=MultiAccountManager.get_target_lock, spawn=MultiAccountManager.spawn_task,
            history=get_sign_history(), wins=get_participation_history(), web_url=os.getenv('ABC1_WEB_URL','').strip(),
            quiz_ai=lambda:quiz_ai_state(DataManager.read_json(SYSTEM_CONFIG_FILE,{})),
            grab_rules=lambda account_id:DataManager.read_json(GRAB_RULES_FILE,{}).get(account_id,{}),
            grab_history=lambda task: MultiAccountManager.grab_engine.journal.query([task],limit=5)
                if MultiAccountManager.grab_engine else [])
    return _BOT_TASK_PANEL


async def handle_bot_private_message(event):
    if event.sender_id != SUPER_ADMIN_ID or event.chat_id != SUPER_ADMIN_ID:
        return
    panel=get_bot_task_panel()
    if await panel.handle_input_message(event):
        return
    text=str(getattr(event,'raw_text','') or '').strip()
    if text in {'设置','⚙️','/start','/settings'}:
        panel.cancel_editing()
        await event.respond(get_panel_text(), buttons=get_settings_markup(), parse_mode=None, link_preview=False)
    elif re.match(r'^/时间(?:\s|$)',text):
        await panel.handle_time_message(event)


async def handle_control_panel_callback(event):
    if event.sender_id != SUPER_ADMIN_ID or event.chat_id != SUPER_ADMIN_ID:
        return
    panel = get_bot_task_panel()
    data = event.data.decode('utf-8', errors='replace')
    if data.startswith('tp:'):
        await panel.handle(event)
        return
    if data.startswith('notice:'):
        await sign_notice_menu(panel, event, data)
        return
    panel.cancel_editing()
    if data == 'view_usage_help':
        text = (
            '📖 使用说明\n\n'
            '今日签到按北京时间统计，每条任务每天计一次。结果请以目标机器人的回执为准。\n\n'
            '需关注会列出账号离线、时间异常、执行失败或结果未确认的任务。\n\n'
            '待开奖可回填已中奖、未中奖，也可以改回待确认。\n\n'
            '从任务列表进入详情，查看最近记录或编辑设置。新增任务先预览，再选择启用或停用。\n\n'
            '立即签到经确认会真实发消息或点击。红包匹配试算只检查输入的文字。'
        )
    elif data == 'menu_web_admin':
        port = int(os.getenv('PORT', os.getenv('SERVER_PORT', os.getenv('WEB_PORT', 20224))))
        url = os.getenv('ABC1_WEB_URL', '').strip()
        text = url or f'建立 SSH 端口转发后访问 http://127.0.0.1:{port}/'
    else:
        text = get_panel_text('accounts' if data == 'view_all_settings' else 'main')
    if data in {'menu_main', 'view_all_settings', 'menu_web_admin', 'view_usage_help'}:
        await event.answer()
    else:
        await event.answer('此旧版按钮已停用，请使用下方新菜单。', alert=True)
    await panel.edit(event, text, get_settings_markup())


async def send_tg_notification(message, target_user_id=None, media=None, *, sign_result=False):
    """Send each sign result through one selected channel, without replay on timeout."""
    try:
        bot = await require_notification_bot(MultiAccountManager.bot_client)
    except Exception as exc:
        print(f"[{get_beijing_time()}] 通知机器人不可用，未回退个人账号: {type(exc).__name__}")
        return
    if sign_result:
        sign_notifier = globals().get('SIGN_TOPIC_NOTIFIER')
        try:
            if str(target_user_id) == str(SUPER_ADMIN_ID) and private_sign_notices():
                text = message.encode('utf-16-le')[:8000].decode('utf-16-le', errors='ignore')
                await asyncio.wait_for(bot.send_message(SUPER_ADMIN_ID, text, parse_mode=None, link_preview=False), 12)
                return
            delivered = sign_notifier is not None and await asyncio.wait_for(sign_notifier(message), 12)
            if not delivered:
                print(f"[{get_beijing_time()}] 签到话题未配置或投递未确认；未回退私聊")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[{get_beijing_time()}] 签到通知投递未确认: {type(exc).__name__}")
        return
    
    send_targets = set()
    if target_user_id:
        try:
            send_targets.add(int(target_user_id))
        except:
            pass
    send_targets.add(SUPER_ADMIN_ID)
    
    for uid in send_targets:
        sent = False
        if media:
            try:
                await bot.send_message(uid, message, file=media)
                sent = True
            except Exception as me:
                print(f"[{get_beijing_time()}] 附带媒体推送至 {uid} 失败 ({me})，立即优雅降级为纯文本推送...")
        
        if not sent:
            try:
                await bot.send_message(uid, message)
            except Exception as e:
                print(f"[{get_beijing_time()}] 发送 TG 通知至 {uid} 失败: {e}")

# ==================== 自定义签到任务与多模态执行引擎 ====================
async def _click_sign_button(client, button, target, message_id, progress):
    raw=getattr(button,'button',button)
    if getattr(raw,'url',None):raise ValueError('此动作不自动打开外部链接')
    click=getattr(button,'click',None)
    if callable(click):
        progress.attempt()
        result=await click()
    else:
        data=getattr(button,'data',None) or (raw.get('data') if isinstance(raw,dict) else getattr(raw,'data',None))
        if not isinstance(data,bytes):raise ValueError('按钮无可用回调')
        peer=await client.get_input_entity(target)
        progress.attempt()
        result=await client(GetBotCallbackAnswerRequest(peer=peer,msg_id=message_id,data=data))
    progress.returned(message_id)
    progress.callback_message = (target, message_id)
    return result


async def _execute_custom_task_actions(client, task, is_test=False, progress=None):
    from sign_history import Progress
    progress=progress or Progress()
    # Telegram server message timestamps have second precision. Require a direct reply too.
    run_started = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    target = clean_single_tg_target(task.get("target"))
    mode_text = "【⚡ 手动签到】" if is_test else "【🚀 定时触发】"
    print(f"[{get_beijing_time()}] {mode_text} 开始执行任务: {task.get('name')} -> {target}")
    
    logs = []
    toast_messages = []
    
    def record_log(msg):
        logs.append(msg)
        print(f"[{get_beijing_time()}] 📌 [{task.get('name')}] {msg}")

    try:
        for idx, action in enumerate(task.get("actions", []), start=1):
            atype = action.get("type")
            content = action.get("content", "")
            if atype == "click_button" and content.strip().lower() in ["{{ai}}", "ai", "ai识图", "ai:"]:
                atype = "ai_vision_button"
            
            if atype == "send_command":
                progress.attempt()
                sent=await client.send_message(target, content)
                progress.returned(getattr(sent,'id',None))
                progress.sent_message = sent
                progress.chat_id = getattr(sent, 'chat_id', None)
                record_log(f"动作{idx}: 已发送命令「{content}」至 {target}")
                await asyncio.sleep(1)
            elif atype == "cmd_hitokoto":
                word = await fetch_hitokoto()
                full_cmd = f"{content} {word}".strip()
                progress.attempt()
                sent=await client.send_message(target, full_cmd)
                progress.returned(getattr(sent,'id',None))
                progress.sent_message = sent
                progress.chat_id = getattr(sent, 'chat_id', None)
                record_log(f"动作{idx}: 已发送一言命令「{full_cmd}」至 {target}")
                await asyncio.sleep(1)
            elif atype == "wait":
                ms = int(content) if content.isdigit() else 1000
                record_log(f"动作{idx}: 等待 {ms} 毫秒")
                await asyncio.sleep(ms / 1000.0)
            elif atype == "click_button":
                target_kw = content.strip().lower()
                record_log(f"动作{idx}: 检索并点击包含「{content}」的按钮")
                found = False
                matched_btn_text = ""
                
                for attempt in range(1, 6):
                    attempted_before=progress.attempted
                    try:
                        messages = await client.get_messages(target, limit=8)
                        for msg in messages:
                            all_buttons = getattr(msg, 'buttons', None)
                            if all_buttons:
                                for row in all_buttons:
                                    for btn in row:
                                        # 安全提取按钮文本，彻底杜绝 NoneType.get 异常
                                        btn_text = getattr(btn, 'text', None)
                                        if not btn_text:
                                             sub_b = getattr(btn, 'button', None)
                                             if isinstance(sub_b, dict):
                                                 btn_text = sub_b.get('text', '')
                                             elif sub_b is not None:
                                                 btn_text = getattr(sub_b, 'text', '')
                                        btn_text = str(btn_text or '')
                                        cleaned_btn = btn_text.strip().lower()
                                        if target_kw and target_kw in cleaned_btn:
                                            matched_btn_text = btn_text
                                            click_res=await _click_sign_button(client,btn,target,msg.id,progress)
                                            if click_res and getattr(click_res,'message',None):toast_messages.append(click_res.message)
                                            found=True
                                            break
                                    if found: break
                            if found: break
                    except Exception as e:
                        record_log(f"动作{idx} 尝试{attempt}异常: {e}")
                        if progress.attempted>attempted_before:
                            progress.problem(type(e).__name__)
                            raise
                    if found:
                        break
                    await asyncio.sleep(1.5)
                
                if found:
                    record_log(f"动作{idx}: ✅ 成功识别并点击按钮「{matched_btn_text}」")
                else:
                    progress.problem('ButtonNotFound')
                    record_log(f"动作{idx}: ❌ 未在最近消息中找到匹配「{content}」的按钮")
            elif atype == "group_chat_points":
                # 💬 群聊自动刷积分高级动作
                messages_text = action.get("messages", "") or action.get("content", "")
                msgs_list = [m.strip() for m in str(messages_text).split("\n") if m.strip()]
                if not msgs_list:
                    msgs_list = ["签到", "打卡", "摸鱼", "早上好"]
                    
                repeat_count = int(action.get("repeat_count", 1) or 1)
                interval = max(1, int(action.get("interval", 5) or 5))
                message_mode = action.get("message_mode", "random")
                random_at = bool(action.get("random_at", False))
                auto_delete = bool(action.get("auto_delete", False))
                delete_delay = int(action.get("delete_delay", 0) if action.get("delete_delay") is not None else 0)
                
                participants = []
                if random_at:
                    try:
                        participants = await client.get_participants(target, limit=200)
                        me = await client.get_me()
                        participants = [p for p in participants if getattr(p, 'bot', False) == False and getattr(p, 'id', None) != getattr(me, 'id', 0)]
                    except Exception as e:
                        record_log(f"拉取群成员异常: {e}")
                
                record_log(f"动作{idx}: 💬 启动群聊刷积分 (共 {repeat_count} 次发言)")
                for i in range(repeat_count):
                    if message_mode == "sequential":
                        final_msg = msgs_list[i % len(msgs_list)]
                    else:
                        final_msg = random.choice(msgs_list)
                        
                    if random_at and participants:
                        random_user = random.choice(participants)
                        if getattr(random_user, 'username', None):
                            final_msg += f" @{random_user.username}"
                        else:
                            name = getattr(random_user, 'first_name', '') or "朋友"
                            final_msg += f" [{name}](tg://user?id={random_user.id})"
                    
                    try:
                        progress.attempt()
                        sent_msg = await client.send_message(target, final_msg)
                        progress.returned(getattr(sent_msg,'id',None))
                        progress.sent_message = sent_msg
                        progress.chat_id = getattr(sent_msg, 'chat_id', None)
                        record_log(f"动作{idx}-{i+1}: 发送「{final_msg}」至 {target}")
                        if auto_delete and sent_msg:
                            async def delete_later(t_target, m_id, d_sec):
                                if d_sec > 0:
                                    await asyncio.sleep(d_sec)
                                try: await client.delete_messages(t_target, [m_id])
                                except: pass
                            asyncio.create_task(delete_later(target, sent_msg.id, delete_delay))
                    except Exception as e:
                        record_log(f"动作{idx}-{i+1}: 发送失败: {e}")
                        progress.problem(type(e).__name__)
                        raise
                        
                    if i < repeat_count - 1:
                        await asyncio.sleep(interval)
            elif atype == "ai_vision_button":
                custom_prompt = content.strip()
                record_log(f"动作{idx}: 🤖 启动全局 AI 视觉识图选择按钮")
                found = False
                matched_btn_text = ""
                ai_answer = ""
                
                for attempt in range(1, 3):
                    attempted_before=progress.attempted
                    try:
                        messages = await client.get_messages(target, limit=5)
                        for msg in messages:
                            if not getattr(msg, "media", None) or not getattr(msg, "buttons", None):
                                continue
                            
                            all_options = []
                            btn_map = {}
                            for row in msg.buttons:
                                for btn in row:
                                    b_txt = (getattr(btn, "text", "") or "").strip()
                                    if b_txt:
                                        all_options.append(b_txt)
                                        btn_map[b_txt] = btn
                            
                            if not all_options:
                                continue
                            
                            # 直接内存下载图片，零磁盘写入
                            img_bytes = await client.download_media(msg.media, file=bytes)
                            caption = getattr(msg, "message", "") or ""
                            record_log(f"动作{idx}: 候选项 [{', '.join(all_options)}]，调用 AI 识别中...")
                            
                            ai_answer = await call_ai_vision(img_bytes, all_options, caption, custom_prompt)
                            record_log(f"动作{idx}: AI 返回判断结果: 「{ai_answer}」")
                            
                            # 匹配最佳按钮并点击
                            target_btn = None
                            if ai_answer in btn_map:
                                target_btn = btn_map[ai_answer]
                            else:
                                for opt_text, b_obj in btn_map.items():
                                    if opt_text in ai_answer or ai_answer in opt_text:
                                        target_btn = b_obj
                                        break
                            
                            if target_btn:
                                matched_btn_text = getattr(target_btn, "text", "")
                                click_res=await _click_sign_button(client,target_btn,target,msg.id,progress)
                                if click_res and getattr(click_res,'message',None):toast_messages.append(click_res.message)
                                found=True
                                break
                        if found: break
                    except Exception as e:
                        record_log(f"AI 识图执行异常: {e}")
                        if progress.attempted>attempted_before:
                            progress.problem(type(e).__name__)
                            raise
                    if found: break
                    await asyncio.sleep(2)
                
                if found:
                    record_log(f"动作{idx}: ✅ AI 识图成功！点击最佳选项「{matched_btn_text}」")
                else:
                    progress.problem('ButtonNotFound')
                    record_log(f"动作{idx}: ❌ 未能完成 AI 识图点击选项")

        # 精准甄别业务回执与多模态回执媒体
        receipt_text = ""
        receipt_message = None
        receipt_candidates = []
        reply_media = None
        try:
            await asyncio.sleep(2)
            recent_msgs = await client.get_messages(target, limit=6)
            for m in recent_msgs:
                t = (m.message or "").strip()
                when=getattr(m,'date',None)
                if (not when or when<run_started or when>datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=3) or getattr(m,'out',False)
                        or getattr(m,'reply_to_msg_id',None) not in progress.message_ids):
                    continue
                if t:
                    receipt_text = t
                    receipt_message = m
                    receipt_candidates.append(m)
                    if getattr(m, 'media', None) and not isinstance(m.media, (MessageMediaWebPage, MessageMediaGame, MessageMediaUnsupported)):
                        try:
                            reply_media = await client.download_media(m.media, file=bytes)
                        except Exception:
                            reply_media = None
        except Exception:
            pass

        from sign_receipt import classify_receipt, safe_excerpt
        from sign_links import message_link, trusted_sender
        evidence = {'result':'unknown', 'points':None, 'streak':None}
        evidence_text = ''
        trusted_receipts = []
        for candidate in reversed(receipt_candidates):
            if await trusted_sender(client, candidate):
                trusted_receipts.append(candidate)
        if trusted_receipts:
            receipt_message = trusted_receipts[-1]
            evidence_text = '\n'.join(candidate.message for candidate in trusted_receipts)
            progress.chat_id = getattr(receipt_message, 'chat_id', None)
        elif toast_messages and getattr(progress, 'callback_message', None):
            # Callback answers are supplied by the bot attached to this message.
            _, original_id = progress.callback_message
            try:
                original = await client.get_messages(target, ids=original_id)
                if await trusted_sender(client, original):
                    evidence_text = '\n'.join(toast_messages)
            except Exception:
                pass
        if evidence_text:
            evidence = classify_receipt(task, evidence_text)
        progress.evidence = {**evidence, 'excerpt':safe_excerpt(evidence_text),
                             'message_url':message_link(target, getattr(progress, 'sent_message', None)),
                             'receipt_url':message_link(target, receipt_message)}
        progress.has_receipt = bool(receipt_text or toast_messages)
        print(f"[{get_beijing_time()}] 🏁 {mode_text} 任务 [{task.get('name')}] 执行结束 | 收到回执: {progress.has_receipt}")
        
        # 🔔 发送 Telegram 通知 (原汁原味自然排版)
        target_display = str(target) if target else "未知对象"
        if target_display and not target_display.startswith("@") and not target_display.lstrip("-").isdigit():
            target_display = f"@{target_display}"

        result_label = {'success':'签到成功', 'already':'今日已签', 'failed':'签到失败', 'unknown':'结果待核对'}[evidence['result']]
        notify_msg = f"📨 任务【{task.get('name')}】({target_display}) {result_label}。"
        if receipt_text:
            notify_msg += f"\n\n{receipt_text}"
        elif toast_messages:
            notify_msg += f"\n\n【弹窗提示】" + "\n".join(toast_messages)
        else:
            notify_msg += "\n\n*(未检测到机器人文本回复)*"

        owner_name = task.get("owner", "admin")
        owner_tg_id = None
        try:
            users = DataManager.read_json(USERS_FILE, [])
            u_obj = next((u for u in users if u.get("username") == owner_name), None)
            if u_obj and u_obj.get("tg_id"):
                owner_tg_id = u_obj.get("tg_id")
        except:
            pass
        
        await send_tg_notification(notify_msg, target_user_id=owner_tg_id, media=reply_media, sign_result=True)

        return {
            "status": "ok",
            "task_name": task.get("name"),
            "target": target,
            "logs": logs,
            "toast": toast_messages,
            "receipt": receipt_text
        }
    except Exception as e:
        progress.problem(type(e).__name__)
        print(f"[{get_beijing_time()}] ❌ {mode_text} 任务 [{task.get('name')}] 执行异常: {e}")
        target_display = str(target) if target else "未知对象"
        if target_display and not target_display.startswith("@") and not target_display.lstrip("-").isdigit():
            target_display = f"@{target_display}"
        err_notify = f"❌ 任务【{task.get('name')}】({target_display}) 执行异常: {e}"
        owner_name = task.get("owner", "admin")
        owner_tg_id = None
        try:
            users = DataManager.read_json(USERS_FILE, [])
            u_obj = next((u for u in users if u.get("username") == owner_name), None)
            if u_obj and u_obj.get("tg_id"):
                owner_tg_id = u_obj.get("tg_id")
        except:
            pass
        await send_tg_notification(err_notify, target_user_id=owner_tg_id, sign_result=True)
        return {"status": "error", "error": str(e), "logs": logs}

async def execute_custom_task(client, task, is_test=False, run_id=None, makeup_key=None):
    from sign_history import Progress
    history=get_sign_history()
    run_id=run_id or history.begin(task,'manual' if is_test else 'scheduled', makeup_key=makeup_key)
    history.start(run_id)
    progress=Progress()
    progress.before_attempt = lambda: history.before_attempt(run_id)
    try:
        result=await _execute_custom_task_actions(client,task,is_test=is_test,progress=progress)
    except asyncio.CancelledError:
        history.finish_state(run_id,'interrupted','ServiceRestarted')
        raise
    except Exception as exc:
        progress.problem(type(exc).__name__)
        result={'status':'error','error':type(exc).__name__,'logs':[]}
    state=history.finish(run_id,progress)
    result['run_state']=state
    result['run_id']=run_id
    result['sign_result'] = getattr(progress, 'evidence', {}).get('result', 'unknown')
    return result


async def dispatch_scheduled_sign(task, launch_idx=0, planned_for=None):
    history=get_sign_history()
    if planned_for and history.was_planned(task['id'],planned_for):return
    try:
        run_id=history.begin(task,'scheduled',planned_for=planned_for,state='queued')
    except ValueError:
        return
    try:
        if launch_idx:await asyncio.sleep(launch_idx*0.2)
        # Wait in the queue so client, account and task are checked after the delay.
        delay_min = int(task.get('delay_min', 0))
        delay_max = int(task.get('delay_max', 0))
        if delay_max > 0 and 0 <= delay_min <= delay_max:
            await asyncio.sleep(random.randint(delay_min, delay_max))
        account_id=task.get('account_id')
        target=clean_single_tg_target(task.get('target'))
        client=None
        for _ in range(6):
            client=MultiAccountManager.active_clients.get(account_id)
            if client and client.is_connected():break
            await asyncio.sleep(5)
        if not client or not client.is_connected():
            history.finish_state(run_id,'failed','AccountOffline');return
        async with MultiAccountManager.get_target_lock(account_id,target):
            current=next((t for t in DataManager.read_json(CUSTOM_TASKS_FILE,[]) if t.get('id')==task['id']),None)
            if not current or current.get('enabled',True) is not True:
                history.finish_state(run_id,'cancelled','TaskDisabled');return
            if current!=task:
                history.finish_state(run_id,'cancelled','TaskChanged');return
            account=next((a for a in DataManager.read_json(ACCOUNTS_FILE,[]) if a.get('id')==account_id),None)
            if not account or account.get('is_active',True) is not True:
                history.finish_state(run_id,'failed','AccountOffline');return
            if MultiAccountManager.active_clients.get(account_id) is not client or not client.is_connected():
                history.finish_state(run_id,'failed','AccountOffline');return
            await execute_custom_task(client,current,is_test=False,run_id=run_id)
            await asyncio.sleep(0.5)
    except asyncio.CancelledError:
        history.finish_state(run_id,'interrupted','ServiceRestarted')
        raise
    except Exception as exc:
        history.finish_state(run_id,'unconfirmed',type(exc).__name__)
        logging.getLogger(__name__).warning('Scheduled sign execution unconfirmed: %s',type(exc).__name__)


# ==================== 定时任务后台调度循环 ====================
async def background_scheduler():
    """高精度、零遗漏、防重复的定时任务调度引擎 (3秒高频微轮询 + 单账号串行平滑排队)"""
    print(f"[{get_beijing_time()}] ⏰ 高精度定时调度器引擎已就绪 (轮询精度: 3秒，自动防重防漏)")
    triggered_jobs = set()
    last_cleanup_day = ""
    
    while True:
        try:
            now = get_beijing_time()
            now_hm = now.strftime("%H:%M")
            today_str = now.strftime("%Y-%m-%d")
            
            # 跨天清理历史触发记录，杜绝内存持续增长
            if today_str != last_cleanup_day:
                triggered_jobs.clear()
                last_cleanup_day = today_str
            
            tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
            for notice in get_sign_history().check_missed(tasks):
                owner = next((u for u in DataManager.read_json(USERS_FILE, [])
                              if u.get('username') == notice['owner']), {})
                await send_tg_notification(f"⚠️ 签到任务【{notice['name']}】{notice['reason']}。请在任务详情核对后确认补签。",
                                           target_user_id=owner.get('tg_id'), sign_result=True)
            matched_now_tasks = []
            for task in tasks:
                if task.get('type','sign')!='sign':continue
                if not task.get("enabled", True):
                    continue
                cron_time = task.get("cron_time")
                if not cron_time:
                    continue
                
                # 规范化比对 (如 8:00 自动规范化为 08:00)
                norm_cron = cron_time.strip()
                if len(norm_cron) == 4 and norm_cron[1] == ':':
                    norm_cron = f"0{norm_cron}"
                
                if norm_cron == now_hm:
                    task_id = str(task.get("id") or task.get("name"))
                    job_key = f"{task_id}:{today_str} {now_hm}"
                    
                    if job_key not in triggered_jobs and not get_sign_history().was_planned(task['id'],f'{today_str} {now_hm}'):
                        triggered_jobs.add(job_key)
                        matched_now_tasks.append(task)
            
            # 同时命中的同时间任务全部并发一起启动！
            if matched_now_tasks:
                for idx, task in enumerate(matched_now_tasks):
                    MultiAccountManager.spawn_task(dispatch_scheduled_sign(copy.deepcopy(task),idx,f'{today_str} {now_hm}'))
            
            # 精确控制 3 秒微轮询休眠，绝无错过整分钟窗口的死角
            await asyncio.sleep(3)
        except Exception as e:
            print(f"[{get_beijing_time()}] ❌ 定时调度器主循环异常: {e}")
            await asyncio.sleep(5)

# ==================== 多账号保活看门狗 (Watchdog) ====================
async def account_watchdog():
    """每 60 秒轮询检测所有已启用的账号客户端活性，掉线自动静默重连"""
    print(f"[{get_beijing_time()}] 🐶 多账号自动保活看门狗 (Watchdog) 已就绪 (巡检周期: 60秒)")
    while True:
        try:
            await asyncio.sleep(60) # 缩短为 60 秒巡检一次，极速感知断线
            accounts = DataManager.read_json(ACCOUNTS_FILE, [])
            for acc in accounts:
                if not acc.get("is_active", True):
                    continue
                acc_id = acc.get("id")
                client = MultiAccountManager.active_clients.get(acc_id)
                need_reconnect = False
                if not client:
                    need_reconnect = True
                else:
                    try:
                        if not client.is_connected() or not await client.is_user_authorized():
                            need_reconnect = True
                    except Exception:
                        need_reconnect = True
                
                if need_reconnect:
                    print(f"[{get_beijing_time()}] 🐶 看门狗 Watchdog: 发现账号 [{acc.get('name')}] 离线，正在全自动静默重连...")
                    try:
                        ok, msg = await MultiAccountManager.start_single_account(acc_id)
                        if ok:
                            print(f"[{get_beijing_time()}] 🐶 看门狗 Watchdog: 账号 [{acc.get('name')}] 静默重连成功并已恢复在线！")
                        else:
                            print(f"[{get_beijing_time()}] 🐶 看门狗 Watchdog: 账号 [{acc.get('name')}] 重连未成功: {msg}")
                    except Exception as e:
                        print(f"[{get_beijing_time()}] 🐶 看门狗 Watchdog: 账号 [{acc.get('name')}] 重连异常: {e}")
        except Exception as loop_e:
            print(f"[{get_beijing_time()}] 🐶 看门狗巡检循环异常: {loop_e}")
            await asyncio.sleep(30)

# ==================== 自动化历史聊天清理引擎 ====================
async def clean_account_bot_history(client, days=1, *, account_id=None, confirmed=False):
    """Clean only this account's enabled sign-task Bots after explicit consent."""
    result = {"deleted": {}, "errors": {}}
    if confirmed is not True:
        return result
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("清理天数须为 1–365 整数")
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    account = next((a for a in accounts if a.get("id") == account_id), None)
    if (not account or account.get("is_active", True) is not True
            or not account.get("owner")
            or MultiAccountManager.active_clients.get(account_id) is not client):
        raise ValueError("清理账号与在线客户端不匹配")
    now = datetime.datetime.now(datetime.timezone.utc)
    cutoff_time = now - datetime.timedelta(days=days)
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    bot_targets = set()
    for t in tasks:
        if (not isinstance(t, dict) or t.get("account_id") != account_id
                or t.get("owner") != account["owner"]
                or t.get("enabled", True) is not True or t.get("type", "sign") != "sign"):
            continue
        tgt = clean_single_tg_target(t.get("target"))
        if tgt:
            bot_targets.add(tgt)
    for bot in sorted(bot_targets, key=str):
        target_key = str(bot).lstrip("@")
        try:
            peer = await asyncio.wait_for(client.get_entity(bot), timeout=15)
            if not isinstance(peer, User) or peer.bot is not True:
                continue
            old_msg_ids = []
            async for msg in client.iter_messages(peer, offset_date=cutoff_time, limit=300):
                if msg.date < cutoff_time:
                    old_msg_ids.append(msg.id)
            for i in range(0, len(old_msg_ids), 100):
                chunk = old_msg_ids[i:i+100]
                # Local history only; never revoke the other participant's copy.
                await asyncio.wait_for(client.delete_messages(peer, chunk, revoke=False), timeout=20)
                result["deleted"][target_key] = result["deleted"].get(target_key, 0) + len(chunk)
        except Exception as exc:
            result["errors"][target_key] = type(exc).__name__
            logging.getLogger(__name__).warning("Bot history cleanup unconfirmed for account %s: %s",
                                                account_id, type(exc).__name__)
            # Do not retry a possibly completed mutation or continue a FloodWait.
            if isinstance(exc, errors.FloodWaitError):
                break
    return result

async def auto_history_cleaner_loop():
    """Opt-in per-account cleanup; an empty allowlist performs no deletions."""
    last_clean_day = ""
    while True:
        try:
            now = get_beijing_time()
            today_str = now.strftime("%Y-%m-%d")
            allowed = {x.strip() for x in os.getenv("ABC1_AUTO_CLEAN_HISTORY_ACCOUNTS", "").split(",") if x.strip()}
            if allowed and now.hour == 4 and now.minute < 5 and today_str != last_clean_day:
                last_clean_day = today_str
                for acc_id, client in list(MultiAccountManager.active_clients.items()):
                    try:
                        if acc_id in allowed and client and client.is_connected():
                            await clean_account_bot_history(client, days=1, account_id=acc_id, confirmed=True)
                    except Exception as exc:
                        logging.getLogger(__name__).warning("Automatic Bot history cleanup failed: %s", type(exc).__name__)
            await asyncio.sleep(60)
        except Exception as exc:
            logging.getLogger(__name__).warning("Automatic Bot history cleanup loop failed: %s", type(exc).__name__)
            await asyncio.sleep(60)

async def handle_clean_history(request):
    """手动立即触发清理历史聊天 API"""
    user = AuthManager.authenticate_request(request)
    if not user or user.get("role") != "admin":
        return web.json_response({"error": "仅管理员可清理历史"}, status=403)
    try:
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"error": "请求体无效"}, status=400)
        if not isinstance(data, dict) or data.get("confirm") is not True:
            return web.json_response({"error": "必须明确确认清理操作"}, status=400)
        days = data.get("days", 1)
        if type(days) is not int or not 1 <= days <= 365:
            return web.json_response({"error": "清理天数须为 1–365 整数"}, status=400)
        total_cleared = 0
        details = {}
        failures = {}
        for acc_id, client in list(MultiAccountManager.active_clients.items()):
            if client and client.is_connected():
                try:
                    stats = await clean_account_bot_history(client, days=days, account_id=acc_id, confirmed=True)
                    details[acc_id] = stats
                    total_cleared += sum(stats["deleted"].values())
                    if stats["errors"]:
                        failures[acc_id] = stats["errors"]
                except ValueError:
                    failures[acc_id] = {"account": "账号或客户端校验失败"}
        return web.json_response({
            "status": "partial" if failures else "ok",
            "message": f"已处理 {days} 天前的 Bot 历史记录 {total_cleared} 条" + ("；部分操作未确认，请检查详情" if failures else ""),
            "total": total_cleared,
            "details": details,
            "errors": failures,
        })
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)
async def handle_register(request):
    if os.getenv("ABC1_ALLOW_REGISTRATION", "false").lower() != "true":
        return web.json_response({"error": "公开注册未启用"}, status=403)
    if not AUTH_LIMITER.allow(("register", request.remote), 10, 900):
        return web.json_response({"error": "注册请求过于频繁"}, status=429)
    try:
        data = await request.json()
        username = data.get("username", "").strip()
        password = data.get("password", "").strip()
        tg_id = data.get("tg_id")
        ok, res = AuthManager.register(username, password, tg_id)
        if not ok:
            return web.json_response({"error": res}, status=400)
        return web.json_response({"status": "ok", "message": "注册成功，请登录"})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_login(request):
    try:
        data = await request.json()
        username = data.get("username", "").strip()
        password = data.get("password", "").strip()
        if not all((AUTH_LIMITER.allow(("login-global",), 300, 60), AUTH_LIMITER.allow(("login-ip", request.remote), 60, 60), AUTH_LIMITER.allow(("login-name", username[:64].casefold()), 8, 300))):
            return web.json_response({"error": "登录尝试过于频繁"}, status=429)
        if len(username) > 64 or len(password) > 256:
            return web.json_response({"error": "用户名或密码错误"}, status=401)
        ok, res = AuthManager.login(username, password)
        if not ok:
            return web.json_response({"error": "用户名或密码错误"}, status=401)
        return web.json_response({"status": "ok", "data": res})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_me(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    return web.json_response({"status": "ok", "user": user})

async def handle_get_accounts(request):
    from sign_history import account_online
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    # 普通用户仅返回自己的账号，超级管理员返回全部
    if user.get("role") != "admin":
        accounts = [a for a in accounts if a.get("owner") == user.get("username")]
    
    # 附带当前客户端在线状态
    for a in accounts:
        a["is_online"] = account_online(a, MultiAccountManager.active_clients)
    return web.json_response({"status": "ok", "accounts": accounts})

async def handle_qr_start(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        session_id, url, expires = await MultiAccountManager.create_qr_session(user.get("username"))
        return web.json_response({"status": "ok", "session_id": session_id, "url": url, "expires_in": expires})
    except Exception as e:
        return web.json_response({"error": f"生成扫码失败: {str(e)}"}, status=500)

async def handle_qr_check(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        session_id = data.get("session_id")
        res = await MultiAccountManager.check_qr_session(session_id)
        return web.json_response({"status": "ok", "result": res})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_qr_2fa(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        session_id = data.get("session_id")
        password = data.get("password")
        ok, msg = await MultiAccountManager.submit_qr_2fa(session_id, password)
        if not ok:
            return web.json_response({"error": msg}, status=400)
        return web.json_response({"status": "ok", "message": msg})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_toggle_account(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        acc_id = data.get("account_id")
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        acc = next((a for a in accounts if a.get("id") == acc_id), None)
        if not acc:
            return web.json_response({"error": "找不到账号"}, status=404)
        if user.get("role") != "admin" and acc.get("owner") != user.get("username"):
            return web.json_response({"error": "无权操作该账号"}, status=403)
        
        acc["is_active"] = not acc.get("is_active", True)
        DataManager.write_json(ACCOUNTS_FILE, accounts)
        
        if acc["is_active"]:
            ok, msg = await MultiAccountManager.start_single_account(acc_id)
            if not ok:
                return web.json_response({"status": "warn", "is_active": True, "message": f"已设为启用，但连接告警: {msg}"})
        else:
            await MultiAccountManager.stop_single_account(acc_id)
        return web.json_response({"status": "ok", "is_active": acc["is_active"]})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_reconnect_account(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        acc_id = data.get("account_id")
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        acc = next((a for a in accounts if a.get("id") == acc_id), None)
        if not acc:
            return web.json_response({"error": "找不到账号"}, status=404)
        if user.get("role") != "admin" and acc.get("owner") != user.get("username"):
            return web.json_response({"error": "无权操作该账号"}, status=403)
        
        ok, msg = await MultiAccountManager.start_single_account(acc_id)
        if not ok:
            return web.json_response({"error": f"重连失败: {msg}"}, status=500)
        return web.json_response({"status": "ok", "message": f"账号 [{acc.get('name')}] 重连成功并已上线！"})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_save_rules(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        acc_id = data.get("account_id")
        if not acc_id:
            return web.json_response({"error": "缺少 account_id"}, status=400)
        
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        acc = next((a for a in accounts if a.get("id") == acc_id), None)
        if not acc:
            return web.json_response({"error": "账号不存在"}, status=404)
        account_for(user, accounts, acc_id)
        if "enable_grab" in data:
            return web.json_response({"error": "账号抢红包总开关已取消，本次未保存。请刷新页面，在自动化任务中心逐条启停；任务状态未改变。"}, status=400)
        update_account_rules(acc_id, validate_rules(data))
        return web.json_response({"status": "ok", "message": "规则保存成功，已即时热生效"})
    except Forbidden:
        return web.json_response({"error": "无权操作该账号"}, status=403)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception:
        return web.json_response({"error": "规则保存未完成，请重新读取配置确认状态"}, status=500)

async def handle_get_tasks(request):
    from sign_history import task_overview
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    acc_id = request.query.get("account_id")
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    visible = []
    for task in tasks:
        if acc_id and task.get("account_id") != acc_id:
            continue
        try:
            task_for(user, accounts, task)
        except (Forbidden, ValueError):
            continue
        visible.append(task)
    allowed = None
    if user.get('role') != 'admin' or acc_id:
        allowed = {(t['id'], t.get('account_id'), t.get('owner') or 'admin')
                   for t in visible if t.get('type') == 'grab'}
    overview = task_overview(visible, accounts, MultiAccountManager.active_clients,
                             get_sign_history(), get_participation_history(), allowed=allowed)
    if user.get('role') == 'admin':
        overview['sign_notice'] = sign_notice_status()
    return web.json_response({'status':'ok', 'tasks':visible, 'version':get_app_version(),
                              'workflow_defaults':WORKFLOW_DEFAULTS, 'overview':overview})


def participation_scope(user,task_id=None):
    if user.get('role')=='admin':return None
    accounts=DataManager.read_json(ACCOUNTS_FILE,[]);tasks=DataManager.read_json(CUSTOM_TASKS_FILE,[]);allowed=set()
    for task in tasks:
        if task.get('type')!='grab':continue
        try:task_for(user,accounts,task)
        except (Forbidden,ValueError):continue
        allowed.add((task['id'],task.get('account_id'),task.get('owner') or 'admin'))
    if task_id and not any(key[0]==task_id for key in allowed):raise Forbidden('无权查看该任务记录')
    return allowed

async def handle_update_participation(request):
    user=AuthManager.authenticate_request(request)
    if not user:return web.json_response({'error':'未授权'},status=401)
    try:
        data=await request.json()
        if not isinstance(data,dict):raise ValueError('回填数据无效')
        allowed=participation_scope(user)
        get_participation_history().update(data.get('id'),data.get('outcome'),data.get('revision'),allowed)
        return web.json_response({'status':'ok'})
    except (Forbidden,ValueError) as exc:return web.json_response({'error':str(exc)},status=400)
    except Exception:return web.json_response({'error':'回填未确认，请刷新记录'},status=500)

async def handle_get_participations(request):
    user=AuthManager.authenticate_request(request)
    if not user:return web.json_response({'error':'未授权'},status=401)
    try:
        page=int(request.query.get('page','1'))
        snapshot=request.query.get('snapshot')
        snapshot=int(snapshot) if snapshot is not None else None
        task_id=request.query.get('task_id') or None
        allowed=participation_scope(user,task_id)
        data=get_participation_history().page(task_id=task_id,allowed=allowed,page=page,snapshot=snapshot,
                                              outcome=request.query.get('outcome') or None,
                                              chat_id=int(request.query['chat_id']) if request.query.get('chat_id') else None,
                                              date=request.query.get('date') or None,
                                              executions=request.query.get('executions') == '1')
        return web.json_response({'status':'ok',**data,'version':get_app_version(),'retention_days':90})
    except Forbidden:return web.json_response({'error':'无权查看该任务记录'},status=403)
    except ValueError as exc:return web.json_response({'error':str(exc)},status=400)
    except Exception:return web.json_response({'error':'参与记录暂不可用，未修改记录'},status=500)


async def handle_get_task_logs(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        # Old clients may send limit; fixed page size cannot be overridden.
        limit = int(request.query.get('limit','10'))
        if not 1<=limit<=200:raise ValueError('记录条数参数无效；每页固定10条')
        page=int(request.query.get('page','1'))
        if not 1<=page<=100000:raise ValueError('页码必须为正整数')
        snapshot=request.query.get('snapshot')
        snapshot=int(snapshot) if snapshot is not None else None
        instance=request.query.get('instance')
        task_id = request.query.get('task_id')
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
        visible = []
        for task in tasks:
            if task_id and str(task.get('id')) != task_id:
                continue
            try:
                task_for(user, accounts, task)
            except (Forbidden, ValueError):
                if task_id:
                    return web.json_response({"error": "无权查看该任务记录"}, status=403)
                continue
            visible.append(task)
        if task_id and not visible:
            return web.json_response({"error": "任务不存在"}, status=404)
        engine = MultiAccountManager.grab_engine
        entry_id=request.query.get('entry_id')
        if entry_id:
            row=engine.journal.detail(visible,entry_id) if engine else None
            if row is None:return web.json_response({'error':'记录已过期、被清理或服务已重启，请刷新列表'},status=404)
            return web.json_response({'status':'ok','entry':row,'version':get_app_version(),
                                      'privacy':'详情仅含受限操作元信息，不含正文、私聊题目答案或凭据'})
        data=engine.journal.page(visible,page,snapshot,instance) if engine else {
            'entries':[],'pagination':{'page':1,'per_page':10,'total':0,'total_pages':1,'has_prev':False,'has_next':False,'snapshot':0,'instance':''}}
        allowed = {task['id']: task for task in visible}
        active = []
        if engine:
            for job in list(engine.jobs.values()):
                task = allowed.get(job.task.get('id'))
                if task and task.get('account_id') == job.key[0] and task.get('owner') == job.task.get('owner'):
                    active.append({'task_id': task['id'], 'task_name': task.get('name', task['id']),
                                   'chat_id': job.key[1], 'message_id': job.key[2],
                                   'state': job.state, 'attempt': job.attempts})
        return web.json_response({'status': 'ok', **data, 'active': active,
                                  'version': get_app_version(), 'storage': 'bounded-memory',
                                  'privacy': '不保存完整群聊、私聊题目或答案；重启后记录清空'})
    except ValueError as exc:
        return web.json_response({'error': str(exc)}, status=400)

async def handle_save_tasks(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    if user.get("role") != "admin":
        return web.json_response({"error": "批量替换任务仅限管理员"}, status=403)
    try:
        data = await request.json()
        if not isinstance(data, list) or len(data) > 2000:
            raise ValueError("任务列表无效或超过上限")
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        normalized, ids = [], set()
        for task in data:
            account = task_for(user, accounts, task)
            item = validate_task(task, account)
            if not item.get("id") or item["id"] in ids:
                raise ValueError("任务 ID 缺失或重复")
            ids.add(item["id"])
            normalized.append(item)
        existing = DataManager.read_json(CUSTOM_TASKS_FILE, [])
        if any(t.get("id") == "task_emos_grab" for t in existing) and "task_emos_grab" not in ids:
            raise ValueError("批量保存不能删除受保护任务")
        DataManager.write_json(CUSTOM_TASKS_FILE, normalized)
        return web.json_response({"status": "ok", "message": "任务列表保存成功"})
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception:
        return web.json_response({"error": "任务保存失败"}, status=500)

async def handle_add_button_keywords(request):
    """试算框“添加到词库”：把按钮文字并入指定抢红包任务的 button_keywords，原子写回。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "请求体无效"}, status=400)
    task_id = data.get("task_id")
    keywords = data.get("keywords")
    if not task_id or not isinstance(keywords, list):
        return web.json_response({"error": "缺少 task_id 或 keywords"}, status=400)
    clean = [str(k).strip()[:100] for k in keywords if str(k).strip()][:100]
    if not clean:
        return web.json_response({"error": "没有可添加的按钮文字"}, status=400)
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    idx = next((i for i, t in enumerate(tasks) if str(t.get("id")) == str(task_id)), -1)
    if idx < 0:
        return web.json_response({"error": "任务不存在"}, status=404)
    try:
        task_for(user, accounts, tasks[idx])
    except Forbidden:
        return web.json_response({"error": "无权修改该任务"}, status=403)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    task = dict(tasks[idx])
    if task.get("type") != "grab":
        return web.json_response({"error": "仅抢红包任务可加按钮关键词"}, status=400)
    current = task.get("button_keywords")
    current = list(current) if isinstance(current, list) else []
    added = 0
    for kw in clean:
        if kw not in current:
            current.append(kw)
            added += 1
    task["button_keywords"] = current
    # 只校验本次改动的字段：关键词必须是非空字符串列表，整任务重校验会误伤历史遗留配置项
    if not isinstance(current, list) or any(not isinstance(k, str) or not k.strip() for k in current):
        return web.json_response({"error": "关键词格式无效"}, status=400)
    tasks[idx] = task
    DataManager.write_json(CUSTOM_TASKS_FILE, tasks)
    return web.json_response({"status": "ok", "message": "已加入 %d 个按钮关键词（已保存）" % added,
                              "button_keywords": current})


async def handle_preview_task(request):
    """匹配试算：按当前表单的任务+账号配置，纯预测给定正文/按钮的识别结果，不发任何消息。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "请求体无效"}, status=400)
    task = data.get("task")
    if not isinstance(task, dict):
        return web.json_response({"error": "缺少任务数据"}, status=400)
    account_id = task.get("account_id") or data.get("account_id")
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    account = next((a for a in accounts if a.get("id") == account_id), None)
    if not account:
        return web.json_response({"error": "账号不存在"}, status=404)
    try:
        account_for(user, accounts, account_id)
    except Forbidden:
        return web.json_response({"error": "无权查看该账号规则"}, status=403)
    task["type"] = task.get("type") or "grab"
    task["account_id"] = account_id
    text = data.get("text") or ""
    buttons = data.get("buttons") or []
    if not isinstance(text, str):
        text = str(text)
    if not isinstance(buttons, list):
        buttons = [buttons]
    try:
        if "workflow" in task and isinstance(task["workflow"], dict):
            task["workflow"] = validate_workflow(task["workflow"])
        result = preview_match(text, buttons, task, DataManager.read_json(GRAB_RULES_FILE, {}).get(account_id, {}))
    except ValueError as e:
        return web.json_response({"error": "配置无效：" + str(e)}, status=400)
    return web.json_response({"status": "ok", "result": result})


WORD_BANK_CATEGORIES = ('packet', 'non_packet', 'ignored')


def _clean_bank_words(value):
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        word = str(item).strip()[:100]
        if word and word not in out:
            out.append(word)
    return out[:500]


def word_bank_get():
    """三类词库统一读取：红包词/非红包词在 word_bank.json，忽略词沿用 system_config（兼容话题按钮写入）。"""
    data = DataManager.read_json(WORD_BANK_FILE, {})
    if not isinstance(data, dict):
        data = {}
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    fwd = cfg.get('unknown_button_forward') if isinstance(cfg, dict) else None
    ignored = fwd.get('ignored_buttons') if isinstance(fwd, dict) else None
    return {
        'packet': _clean_bank_words(data.get('packet')),
        'non_packet': _clean_bank_words(data.get('non_packet')),
        'ignored': _clean_bank_words(ignored),
    }


def word_bank_update(category, add=None, remove=None):
    """增量更新一类词库；忽略词写回 system_config，其它写 word_bank.json。返回更新后的词表。"""
    if category not in WORD_BANK_CATEGORIES:
        raise ValueError('词库类别无效')
    bank = word_bank_get()
    words = list(bank[category])
    for word in _clean_bank_words(remove):
        if word in words:
            words.remove(word)
    for word in _clean_bank_words(add):
        if word not in words:
            words.append(word)
    words = _clean_bank_words(words)
    if category == 'ignored':
        cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
        if not isinstance(cfg, dict):
            cfg = {}
        fwd = cfg.get('unknown_button_forward')
        if not isinstance(fwd, dict):
            fwd = {}
            cfg['unknown_button_forward'] = fwd
        fwd['ignored_buttons'] = words
        DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    else:
        data = DataManager.read_json(WORD_BANK_FILE, {})
        if not isinstance(data, dict):
            data = {}
        data[category] = words
        DataManager.write_json(WORD_BANK_FILE, data)
    return words


async def handle_get_word_bank(request):
    """全局词库（读）：红包词 / 非红包词 / 忽略词。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    return web.json_response({"status": "ok", "bank": word_bank_get()})


async def handle_save_word_bank(request):
    """全局词库（写）：category + add/remove 增量更新。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "请求体无效"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "请求体无效"}, status=400)
    try:
        words = word_bank_update(data.get('category'), data.get('add'), data.get('remove'))
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({"status": "ok", "message": "词库已保存（热生效）", "words": words, "bank": word_bank_get()})


async def handle_get_unknown_button_forward(request):
    """未识别按钮分析转发配置（读）。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    fwd = ub_config_getter()
    fwd = dict(fwd) if isinstance(fwd, dict) else {}
    fwd.setdefault("enabled", False)
    fwd.setdefault("chat_ref", "")
    entry = (fwd.get('resolved') or {}).get(str(fwd.get('chat_ref') or '').strip(), {})
    topics = entry.get('topics') or {}
    for role, default in (('packet', '红包'), ('nonpacket', '非红包'), ('error', '错误通知'), ('sign', '签到通知')):
        if not fwd.get(role + '_topic_id'):
            fwd[role + '_topic_id'] = topics.get(str(fwd.get(role + '_topic_name') or default))
    fwd.pop("resolved", None)
    return web.json_response({"status": "ok", "config": fwd})


async def handle_save_unknown_button_forward(request):
    """未识别按钮分析转发配置（写，仅管理员）。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    if user.get("role") != "admin":
        return web.json_response({"error": "仅管理员可修改"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "请求体无效"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "请求体无效"}, status=400)
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    fwd = cfg.get("unknown_button_forward")
    if not isinstance(fwd, dict):
        fwd = {}
        cfg["unknown_button_forward"] = fwd
    if "enabled" in data:
        if type(data["enabled"]) is not bool:
            return web.json_response({"error": "enabled 须为布尔值"}, status=400)
        fwd["enabled"] = data["enabled"]
    for key in ("chat_ref", "packet_topic_name", "nonpacket_topic_name", "error_topic_name", "sign_topic_name"):
        if key in data:
            fwd[key] = str(data[key])[:200]
    for role in ('packet', 'nonpacket', 'error', 'sign'):
        key = role + '_topic_id'
        if key not in data:
            continue
        value = data[key]
        if value is None or value == '':
            fwd.pop(key, None)
        elif isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).isdigit() or not 1 <= int(value) <= 2147483647:
            return web.json_response({'error': key + ' 须为正整数话题 ID'}, status=400)
        else:
            fwd[key] = int(value)
    if "dedup" in data:
        fwd["dedup"] = bool(data["dedup"])
    if "auto_create" in data:
        fwd["auto_create"] = bool(data["auto_create"])
    if "max_per_hour" in data:
        value = data["max_per_hour"]
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 1000:
            return web.json_response({"error": "max_per_hour 须为 0–1000 的整数（0=不限）"}, status=400)
        fwd["max_per_hour"] = value
    if "ignored_buttons" in data:
        value = data["ignored_buttons"]
        if isinstance(value, list):
            fwd["ignored_buttons"] = [str(x).strip()[:100] for x in value if str(x).strip()][:500]
    if fwd.get("enabled") and not str(fwd.get("chat_ref") or "").strip():
        return web.json_response({"error": "启用转发前必须指定目标群"}, status=400)
    DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    return web.json_response({"status": "ok", "message": "未识别按钮分析转发配置已保存（热生效，无需重启）"})


async def handle_get_manual_submit(request):
    """手动提交配置（读）。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    m = cfg.get("manual_submit", {})
    m = dict(m) if isinstance(m, dict) else {}
    m.pop("records_file", None)
    return web.json_response({"status": "ok", "config": m})


async def handle_save_manual_submit(request):
    """手动提交配置（写，仅管理员）。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    if user.get("role") != "admin":
        return web.json_response({"error": "仅管理员可修改"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "请求体无效"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "请求体无效"}, status=400)
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    m = cfg.get("manual_submit")
    if not isinstance(m, dict):
        m = {}
        cfg["manual_submit"] = m
    if "enabled" in data:
        if type(data["enabled"]) is not bool:
            return web.json_response({"error": "enabled 须为布尔值"}, status=400)
        m["enabled"] = data["enabled"]
    for key in ("chat_ref", "topic_name"):
        if key in data:
            m[key] = str(data[key])[:200]
    if "max_per_hour" in data:
        v = data["max_per_hour"]
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 1000:
            return web.json_response({"error": "max_per_hour 须为 0–1000 整数"}, status=400)
        m["max_per_hour"] = v
    if m.get("enabled") and not str(m.get("chat_ref") or "").strip():
        return web.json_response({"error": "启用手动提交前必须指定目标群"}, status=400)
    DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    return web.json_response({"status": "ok", "message": "手动提交配置已保存（热生效）"})


async def handle_get_at_analyze(request):
    """@分析 转发配置（读）。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    at = _at_analyze_config()
    return web.json_response({"status": "ok", "config": at})


async def handle_save_at_analyze(request):
    """@分析 转发配置（写，仅管理员）。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    if user.get("role") != "admin":
        return web.json_response({"error": "仅管理员可修改"}, status=403)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "请求体无效"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"error": "请求体无效"}, status=400)
    from at_analyze import normalize_target
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    at = cfg.get("at_analyze")
    if not isinstance(at, dict):
        at = {}
        cfg["at_analyze"] = at
    if "enabled" in data:
        if type(data["enabled"]) is not bool:
            return web.json_response({"error": "enabled 须为布尔值"}, status=400)
        at["enabled"] = data["enabled"]
    if "target" in data:
        value = str(data["target"]).strip()[:200]
        if value and normalize_target(value) is None:
            return web.json_response({"error": "target 须为 @用户名 / t.me 链接 / 数字群 ID"}, status=400)
        at["target"] = value
    if "account" in data:
        at["account"] = str(data["account"])[:100]
    if "max_per_hour" in data:
        v = data["max_per_hour"]
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 1000:
            return web.json_response({"error": "max_per_hour 须为 0–1000 整数"}, status=400)
        at["max_per_hour"] = v
    if at.get("enabled") and not str(at.get("target") or "").strip():
        return web.json_response({"error": "启用分析转发前必须指定目标群"}, status=400)
    DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
    return web.json_response({"status": "ok", "message": "@分析 转发配置已保存（热生效）"})


async def handle_list_forum_topics(request):
    """用通知机器人列出目标群的真实话题（管理员），供核实与下拉选择。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    if user.get("role") != "admin":
        return web.json_response({"error": "仅管理员可查询群话题"}, status=403)
    ref = request.query.get('chat_ref') or ''
    if not ref:
        cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
        m = cfg.get("manual_submit", {}) if isinstance(cfg, dict) else {}
        ref = (m.get("chat_ref") if isinstance(m, dict) else '') or ''
    ref = str(ref).strip()
    if not ref:
        return web.json_response({"error": "请先指定目标群"}, status=400)
    rpc = ub_rpc_client()
    if rpc is None:
        return web.json_response({"error": "无可用账号客户端（话题查询需 user 权限，bot 不可用）"}, status=503)
    try:
        entity = await asyncio.wait_for(ub_resolve_chat(rpc, ref), timeout=15)
        GetForumTopicsRequest = _forum_request("GetForumTopicsRequest")
        res = await rpc(GetForumTopicsRequest(entity, None, 0, 0, 100))
        topics = [{"id": getattr(t, 'id', None), "title": str(getattr(t, 'title', ''))}
                  for t in (getattr(res, 'topics', None) or []) if getattr(t, 'id', None)]
        return web.json_response({"status": "ok", "chat_ref": ref, "topics": topics})
    except Exception as exc:
        return web.json_response({"error": type(exc).__name__ + ': ' + str(exc)[:200]}, status=502)


async def handle_test_unknown_button_forward(request):
    """管理员自检：用合成消息跑一遍话题投递链路，返回可诊断结果。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    if user.get("role") != "admin":
        return web.json_response({"error": "仅管理员可测试"}, status=403)
    engine = MultiAccountManager.grab_engine
    forwarder = getattr(engine, "forwarder", None) if engine else None
    if forwarder is None or not getattr(forwarder, "selftest", None):
        return web.json_response({"error": "引擎未就绪"}, status=503)
    try:
        result = await forwarder.selftest()
    except Exception as exc:
        result = {'status': 'error', 'reason': type(exc).__name__ + ': ' + str(exc)[:200]}
    return web.json_response(result)


async def handle_preview_topic_messages(request):
    """试算自动填入源：拉取“红包/非红包”话题里已记录的分析消息，倒序（最新在上）。"""
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        limit = int(request.query.get("limit", "5"))
    except ValueError:
        limit = 5
    limit = max(1, min(limit, 200))
    engine = MultiAccountManager.grab_engine
    forwarder = getattr(engine, "forwarder", None) if engine else None
    if forwarder is None:
        return web.json_response({"status": "ok", "records": [], "note": "引擎未就绪或转发未启用，暂无已记录消息"})
    try:
        records = await forwarder.fetch_records(limit=limit) if forwarder else []
    except Exception:
        records = []
    # 合并手动提交记录（“@提交”），按 ts 倒序统一展示
    try:
        msub_cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {}).get("manual_submit", {})
        mfile = msub_cfg.get("records_file") if isinstance(msub_cfg, dict) else None
        if mfile and os.path.exists(mfile):
            with open(mfile, 'r', encoding='utf-8') as fh:
                mrecords = json.load(fh)
            if isinstance(mrecords, list):
                records = list(records) + [r for r in mrecords if isinstance(r, dict) and r.get('record') == RECORD_TYPE]
    except Exception:
        pass
    records.sort(key=lambda d: (d.get('ts') or 0, d.get('message_id') or 0), reverse=True)
    records = records[:limit]
    slim = []
    for rec in records:
        slim.append({
            "record_id": "%s-%s-%s" % (rec.get('source', 'auto'), rec.get('chat_id'), rec.get('message_id')),
            "source": rec.get('source', 'auto'),
            "packet": bool(rec.get('packet')),
            "chat_id": rec.get('chat_id'),
            "message_id": rec.get('message_id'),
            "account": rec.get('account'),
            "media_type": rec.get('media_type'),
            "text": rec.get('text', ""),
            "buttons": rec.get('buttons', []),
            "ts": rec.get('ts'),
        })
    return web.json_response({"status": "ok", "records": slim})


async def handle_save_single_task(request):
    from sign_history import task_revision
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        task = data.get("task")
        if not task:
            return web.json_response({"error": "缺少任务数据"}, status=400)
        
        if not isinstance(task, dict):
            raise ValueError("任务数据无效")
        task_id = task.get("id")
        tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        existing = next((t for t in tasks if str(t.get("id")) == str(task_id)), None) if task_id else None
        if existing:
            task_for(user, accounts, existing)
        if data.get('toggleOnly') is True or data.get('revision') is not None:
            if not existing or task_revision(existing) != data.get('revision'):
                return web.json_response({'error':'任务已变化，请刷新后重试'}, status=409)
        if data.get('toggleOnly') is True:
            if type(task.get('enabled')) is not bool:
                raise ValueError('启停状态无效')
            existing['enabled'] = task['enabled']
            DataManager.write_json(CUSTOM_TASKS_FILE, tasks)
            return web.json_response({'status':'ok', 'task':existing, 'message':'启停状态已保存'})
        if existing:
            if (existing.get('type')=='grab' and task.get('type','sign')=='grab' and
                    existing.get('account_id')==task.get('account_id') and 'workflow' in existing and 'workflow' not in task):
                task={**task,'workflow':existing['workflow']}
        account = task_for(user, accounts, task)
        task = validate_task(task, account)
        
        # 严格权限锁：非超级管理员禁止修改 emos 或伪造 is_admin_only
        if user.get("role") != "admin":
            if task_id == "task_emos_grab" or task.get("is_admin_only"):
                return web.json_response({"error": "无权操作管理员专属任务"}, status=403)
            task["owner"] = user.get("username")
            task["is_admin_only"] = False
        else:
            if not task.get("owner"):
                task["owner"] = "admin"

        if not task_id:
            task["id"] = f"task_{uuid.uuid4().hex[:8]}"
            task_id = task["id"]
        
        idx = next((i for i, t in enumerate(tasks) if str(t.get("id")) == str(task_id)), -1)
        if idx >= 0:
            if user.get("role") != "admin" and tasks[idx].get("is_admin_only"):
                return web.json_response({"error": "无权修改管理员专属任务"}, status=403)
            tasks[idx] = task
        else:
            tasks.append(task)
        DataManager.write_json(CUSTOM_TASKS_FILE, tasks)
        return web.json_response({"status": "ok", "task": task, "message": "任务保存成功"})
    except Forbidden:
        return web.json_response({"error": "无权修改该任务或账号"}, status=403)
    except ValueError as e:
        body = {"error": str(e)}
        if getattr(e, 'field', None) is not None and e.field in WORKFLOW_DEFAULTS:
            body['workflow_field'] = e.field
        return web.json_response(body, status=400)
    except Exception:
        return web.json_response({"error": "任务保存失败"}, status=500)

async def handle_delete_task(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        task_id = data.get("taskId") or data.get("id")
        if not task_id:
            return web.json_response({"error": "缺少 taskId"}, status=400)
        
        # emos 专属抢红包任务禁止被删除
        if str(task_id) == "task_emos_grab":
            return web.json_response({"error": "emos 专属抢红包任务受系统保护，禁止删除！"}, status=403)

        tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
        target_t = next((t for t in tasks if str(t.get("id")) == str(task_id)), None)
        if target_t:
            task_for(user, DataManager.read_json(ACCOUNTS_FILE, []), target_t)
            tasks = [t for t in tasks if str(t.get("id")) != str(task_id)]
            DataManager.write_json(CUSTOM_TASKS_FILE, tasks)
        return web.json_response({"status": "ok", "message": "任务已成功删除"})
    except Forbidden:
        return web.json_response({"error": "无权删除该任务"}, status=403)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception:
        return web.json_response({"error": "任务删除失败"}, status=500)

async def handle_test_task(request):
    """Compatibility route for cached pages. This endpoint only previews configuration."""
    from sign_history import account_online
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError('预览数据无效')
        task = data.get("task")
        if not task:
            task_id = data.get("taskId") or data.get("id")
            if task_id:
                tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
                task = next((t for t in tasks if str(t.get("id")) == str(task_id)), None)
        if not task:
            return web.json_response({"error": "未找到指定任务数据"}, status=400)
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        if isinstance(task, dict) and task.get("id"):
            original = next((t for t in DataManager.read_json(CUSTOM_TASKS_FILE, []) if t.get("id") == task["id"]), None)
            if original:
                task_for(user, accounts, original)
        account = task_for(user, accounts, task)
        task = validate_task(task, account)
        online = account_online(account, MultiAccountManager.active_clients)
        label = '领取' if task['type'] == 'grab' else '签到'
        result = f'{label}配置预览 · 账号{"在线" if online else "离线"}。仅预览，未执行，请刷新页面查看详情。'
        return web.json_response({'status':'ok', 'preview_only':True, 'result':result})
    except Forbidden:
        return web.json_response({"error": "无权测试该任务或账号"}, status=403)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception:
        return web.json_response({'error':'暂时无法预览此任务'}, status=500)


async def handle_run_sign(request):
    """Execute a saved sign after explicit confirmation, sharing the bot's guard and target lock."""
    from sign_history import LABELS, account_online
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({'error':'请重新登录'}, status=401)
    try:
        data = await request.json()
        if (not isinstance(data, dict) or data.get('confirm') is not True
                or not isinstance(data.get('taskId'), str) or not data['taskId']
                or not isinstance(data.get('revision'), str) or not data['revision']):
            return web.json_response({'error':'请先预览已保存的签到任务并确认执行'}, status=400)
        panel = get_bot_task_panel()

        def checked_task(actor):
            matches = [t for t in panel.tasks() if t['id'] == data['taskId']]
            if len(matches) != 1:
                raise ValueError('任务已变化，请刷新列表')
            task = matches[0]
            account = task_for(actor, DataManager.read_json(ACCOUNTS_FILE, []), task)
            if panel.revision(task) != data['revision']:
                raise ValueError('配置已修改，请重新预览')
            if not account_online(account, MultiAccountManager.active_clients):
                raise ValueError('账号已停用或离线，请先检查连接')
            return task, MultiAccountManager.active_clients[task['account_id']]

        task, client = checked_task(user)
        target = clean_single_tg_target(task.get('target'))
        if task.get('type', 'sign') != 'sign' or not target or not task.get('actions'):
            return web.json_response({'error':'请选择有目标和动作的签到任务'}, status=400)
        makeup_key = data.get('makeupKey')
        if makeup_key is not None and not isinstance(makeup_key, str):
            raise ValueError('补签确认无效')
        reference = panel.reserve_run(task, makeup_key=makeup_key)
        try:
            async with MultiAccountManager.get_target_lock(task['account_id'], target):
                actor = AuthManager.authenticate_request(request)
                if not actor:
                    return web.json_response({'error':'请重新登录'}, status=401)
                current, current_client = checked_task(actor)
                if current_client is not client or panel.history.manual_blocked(current, makeup_key=makeup_key):
                    raise ValueError('账号连接或执行状态已变化，请刷新记录')
                result = await execute_custom_task(client, current, is_test=True, makeup_key=makeup_key)
                state = result['run_state']
                label = {'success':'签到成功', 'already':'今日已签到', 'failed':'签到失败', 'unknown':'结果待核对'}.get(result.get('sign_result'), LABELS[state])
                return web.json_response({'status':'ok', 'run_state':state, 'sign_result':result.get('sign_result'), 'label':label})
        finally:
            panel.running.discard(reference)
    except Forbidden:
        return web.json_response({'error':'无权操作该任务'}, status=403)
    except json.JSONDecodeError:
        return web.json_response({'error':'请求数据格式无效'}, status=400)
    except ValueError as exc:
        return web.json_response({'error':str(exc)}, status=409)
    except Exception:
        return web.json_response({'error':'执行结果未确认，请查看最近记录'}, status=500)

# 全局 AI 视觉中枢设置 (仅管理员有权修改)
async def handle_get_ai_config(request):
    user = AuthManager.authenticate_request(request)
    if not user:
        return web.json_response({"error": "未授权"}, status=401)
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    # 非管理员隐藏具体 key 前半段
    if user.get("role") != "admin":
        key = cfg.get("ai_vision_api_key", "")
        masked_key = (key[:6] + "******" + key[-4:]) if len(key) > 10 else "******"
        return web.json_response({
            "status": "ok",
            "ai_vision_api_base": cfg.get("ai_vision_api_base"),
            "ai_vision_model": cfg.get("ai_vision_model"),
            "ai_vision_api_key_masked": masked_key,
            "is_admin": False
        })
    return web.json_response({"status": "ok", "config": cfg, "is_admin": True})

async def handle_save_ai_config(request):
    user = AuthManager.authenticate_request(request)
    if not user or user.get("role") != "admin":
        return web.json_response({"error": "仅超级管理员有权修改全局 AI 视觉中枢配置"}, status=403)
    try:
        data = await request.json()
        cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
        cfg.update(data)
        DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
        return web.json_response({"status": "ok", "message": "全局 AI 配置已保存并实时生效"})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_test_ai_vision(request):
    user = AuthManager.authenticate_request(request)
    if not user or user.get("role") != "admin":
        return web.json_response({"error": "仅超级管理员有权测试全局 AI 视觉中枢"}, status=403)
    try:
        data = await request.json()
    except Exception:
        data = {}
    
    cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
    api_base = (data.get("ai_vision_api_base") or cfg.get("ai_vision_api_base", "https://apihub.agnes-ai.com/v1")).rstrip("/")
    api_key = (data.get("ai_vision_api_key") or cfg.get("ai_vision_api_key", "")).strip()
    model = (data.get("ai_vision_model") or cfg.get("ai_vision_model", "agnes-2.0-flash")).strip()
    
    if not api_key:
        return web.json_response({"error": "API Key 不能为空"}, status=400)
        
    url = f"{api_base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "user", "content": "从选项 [\"测试成功\", \"失败\"] 中选择一个，请直接输出选项文本。"}
        ],
        "max_tokens": 100
    }
    
    t0 = time.time()
    try:
        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                elapsed = round((time.time() - t0) * 1000)
                if resp.status == 200:
                    res_json = await resp.json()
                    msg = res_json.get("choices", [{}])[0].get("message", {})
                    reply = (msg.get("content") or msg.get("reasoning_content") or "OK").strip()
                    return web.json_response({
                        "status": "ok",
                        "message": f"连接成功！延迟 {elapsed}ms，模型回复: {reply}",
                        "model": model,
                        "elapsed_ms": elapsed
                    })
                else:
                    err = await resp.text()
                    return web.json_response({"error": f"API 返回错误 (HTTP {resp.status}): {err}"}, status=400)
    except Exception as e:
        return web.json_response({"error": f"请求超时或网络异常: {str(e)}"}, status=500)

async def handle_admin_get_users(request):
    user = AuthManager.authenticate_request(request)
    if not user or user.get("role") != "admin":
        return web.json_response({"error": "仅超级管理员有权查看用户列表"}, status=403)
    users = DataManager.read_json(USERS_FILE, [])
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])

    safe_users = []
    for u in users:
        uname = u.get("username")
        u_accounts = [a for a in accounts if a.get("owner") == uname]
        u_acc_ids = {a.get("id") for a in u_accounts}

        u_grab_tasks = [
            t for t in tasks 
            if (t.get("owner") == uname or t.get("account_id") in u_acc_ids) and t.get("type") == "grab"
        ]
        u_sign_tasks = [
            t for t in tasks 
            if (t.get("owner") == uname or t.get("account_id") in u_acc_ids) and t.get("type") != "grab"
        ]

        is_super = (u.get("role") == "admin" and u.get("tg_id") == SUPER_ADMIN_ID) or u.get("id") == "u_admin"

        safe_users.append({
            "id": u.get("id"),
            "username": uname,
            "role": u.get("role"),
            "tg_id": u.get("tg_id"),
            "created_at": u.get("created_at"),
            "account_count": len(u_accounts),
            "grab_count": len(u_grab_tasks),
            "sign_count": len(u_sign_tasks),
            "total_tasks": len(u_grab_tasks) + len(u_sign_tasks),
            "is_super_admin": is_super
        })
    return web.json_response({"status": "ok", "users": safe_users})

async def handle_admin_delete_user(request):
    user = AuthManager.authenticate_request(request)
    if not user or user.get("role") != "admin":
        return web.json_response({"error": "仅超级管理员有权删除用户"}, status=403)
    try:
        data = await request.json()
        target_uid = data.get("userId") or data.get("id")
        target_uname = data.get("username")
        
        users = DataManager.read_json(USERS_FILE, [])
        target_user = next((u for u in users if u.get("id") == target_uid or (target_uname and u.get("username") == target_uname)), None)
        if not target_user:
            return web.json_response({"error": "目标用户不存在"}, status=404)
        
        # 保护系统核心超级管理员
        if target_user.get("id") == "u_admin" or target_user.get("tg_id") == SUPER_ADMIN_ID or target_user.get("username").lower() == "admin":
            return web.json_response({"error": "系统核心超级管理员受安全策略保护，禁止删除！"}, status=403)
        if target_user.get("username") == user.get("username"):
            return web.json_response({"error": "无法删除当前已登录的自身账号"}, status=400)
            
        target_uname = target_user.get("username")
        
        # 1. 级联停止并清理该用户绑定的所有 TG 账号
        accounts = DataManager.read_json(ACCOUNTS_FILE, [])
        user_accs = [a for a in accounts if a.get("owner") == target_uname]
        for acc in user_accs:
            acc_id = acc.get("id")
            await MultiAccountManager.stop_single_account(acc_id)
        accounts = [a for a in accounts if a.get("owner") != target_uname]
        DataManager.write_json(ACCOUNTS_FILE, accounts)
        
        # 2. 级联清理该用户的所有任务
        tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
        user_acc_ids = {a.get("id") for a in user_accs}
        tasks = [t for t in tasks if t.get("owner") != target_uname and t.get("account_id") not in user_acc_ids]
        DataManager.write_json(CUSTOM_TASKS_FILE, tasks)

        # 3. 从用户列表中剔除
        users = [u for u in users if u.get("id") != target_user.get("id")]
        DataManager.write_json(USERS_FILE, users)
        
        print(f"[{get_beijing_time()}] 🗑️ 超级管理员已删除用户【{target_uname}】及其附属账号与任务")
        return web.json_response({"status": "ok", "message": f"用户【{target_uname}】及其下属账号与任务已成功清理"})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

async def handle_admin_get_user_tasks(request):
    user = AuthManager.authenticate_request(request)
    if not user or user.get("role") != "admin":
        return web.json_response({"error": "仅超级管理员有权查看用户任务"}, status=403)
    target_uname = request.query.get("username")
    if not target_uname:
        return web.json_response({"error": "缺少 username 参数"}, status=400)
    
    accounts = DataManager.read_json(ACCOUNTS_FILE, [])
    tasks = DataManager.read_json(CUSTOM_TASKS_FILE, [])
    
    u_accounts = [a for a in accounts if a.get("owner") == target_uname]
    u_acc_ids = {a.get("id") for a in u_accounts}
    
    u_tasks = [t for t in tasks if t.get("owner") == target_uname or t.get("account_id") in u_acc_ids]
    return web.json_response({
        "status": "ok",
        "username": target_uname,
        "accounts": u_accounts,
        "tasks": u_tasks
    })

async def serve_admin_html(request):
    try:
        html_path = os.path.join(BASE_DIR, "web_admin.html")
        with open(html_path, "r", encoding="utf-8") as f:
            content = f.read()
        return web.Response(text=content, content_type='text/html')
    except Exception as e:
        return web.Response(text=f"web_admin.html 未找到或读取失败: {e}", status=404)

async def start_web_server():
    app = web.Application(client_max_size=1024 * 1024)
    # 页面路由
    app.router.add_get('/', serve_admin_html)
    
    # 鉴权
    app.router.add_post('/api/auth/register', handle_register)
    app.router.add_post('/api/auth/login', handle_login)
    app.router.add_get('/api/auth/me', handle_me)
    
    # 账号管理与扫码
    app.router.add_get('/api/accounts', handle_get_accounts)
    app.router.add_post('/api/accounts/qr/start', handle_qr_start)
    app.router.add_post('/api/accounts/qr/check', handle_qr_check)
    app.router.add_post('/api/accounts/qr/2fa', handle_qr_2fa)
    app.router.add_post('/api/accounts/toggle', handle_toggle_account)
    app.router.add_post('/api/accounts/reconnect', handle_reconnect_account)
    
    # 抢红包规则（规则页已物理删除；仅保留写接口，保存时仍拒绝遗留主开关字段）
    app.router.add_post('/api/rules', handle_save_rules)
    
    # 签到任务
    app.router.add_get('/api/tasks', handle_get_tasks)
    app.router.add_get('/api/tasks/logs', handle_get_task_logs)
    app.router.add_get('/api/tasks/participations', handle_get_participations)
    app.router.add_post('/api/tasks/participations/result', handle_update_participation)
    app.router.add_post('/api/tasks', handle_save_tasks)
    app.router.add_post('/api/tasks/save_single', handle_save_single_task)
    app.router.add_post('/api/tasks/preview', handle_preview_task)
    app.router.add_post('/api/tasks/add_button_keywords', handle_add_button_keywords)
    app.router.add_get('/api/tasks/preview/topic-messages', handle_preview_topic_messages)
    app.router.add_post('/api/tasks/delete', handle_delete_task)
    app.router.add_post('/api/tasks/test', handle_test_task)
    app.router.add_post('/api/tasks/run', handle_run_sign)
    
    # 全局 AI 视觉中枢
    app.router.add_get('/api/system/ai_config', handle_get_ai_config)
    app.router.add_post('/api/system/ai_config', handle_save_ai_config)
    app.router.add_get('/api/system/word-bank', handle_get_word_bank)
    app.router.add_post('/api/system/word-bank', handle_save_word_bank)
    app.router.add_get('/api/system/unknown-button-forward', handle_get_unknown_button_forward)
    app.router.add_get('/api/system/monitor-sources', handle_monitor_sources)
    app.router.add_post('/api/system/monitor-sources', handle_monitor_sources)
    app.router.add_get('/api/system/personal-replies', handle_personal_replies)
    app.router.add_post('/api/system/personal-replies', handle_personal_replies)
    app.router.add_get('/api/system/personal-reply-dialogs', handle_personal_reply_dialogs)
    app.router.add_get('/api/system/personal-reply-templates', handle_personal_reply_templates)
    app.router.add_post('/api/system/personal-reply-templates', handle_personal_reply_templates)
    app.router.add_post('/api/history/clean-account-chat', handle_clean_account_chat)
    app.router.add_post('/api/system/unknown-button-forward', handle_save_unknown_button_forward)
    app.router.add_post('/api/system/unknown-button-forward/test', handle_test_unknown_button_forward)
    app.router.add_get('/api/system/manual-submit', handle_get_manual_submit)
    app.router.add_post('/api/system/manual-submit', handle_save_manual_submit)
    app.router.add_get('/api/system/at-analyze', handle_get_at_analyze)
    app.router.add_post('/api/system/at-analyze', handle_save_at_analyze)
    app.router.add_get('/api/system/forum-topics', handle_list_forum_topics)
    app.router.add_post('/api/ai/test', handle_test_ai_vision)
    
    # 用户管理 (超级管理员)
    app.router.add_get('/api/admin/users', handle_admin_get_users)
    app.router.add_post('/api/admin/users/delete', handle_admin_delete_user)
    app.router.add_get('/api/admin/users/tasks', handle_admin_get_user_tasks)

    # 自动化历史聊天清理
    app.router.add_post('/api/history/clean', handle_clean_history)

    runner = web.AppRunner(app)
    await runner.setup()
    
    port = int(os.getenv("PORT", os.getenv("SERVER_PORT", os.getenv("WEB_PORT", 20224))))
    host = os.getenv("ABC1_WEB_HOST", "127.0.0.1")
    site_server = web.TCPSite(runner, host, port)
    await site_server.start()
    print(f"[{get_beijing_time()}] 🚀 Web 管理后台服务已就绪: http://{host}:{port}")
    return runner

# ==================== 主入口程序 ====================
async def main():
    print("=" * 60)
    print("🌟 Telegram 多账号多群抢红包与全局 AI 视觉签到中枢启动中...")
    print("=" * 60)
    
    get_sign_history()
    # 1. 启动 Web 服务
    await start_web_server()
    
    # 2. 启动并核验通知 Bot；不可用时不借用领取账号发送管理通知。
    bot_client = None
    try:
        bot_session = os.path.join(BASE_DIR, "notifier_bot")
        bot_client = TelegramClient(
            bot_session,
            API_ID,
            API_HASH,
            catch_up=False,
            sequential_updates=True,
            flood_sleep_threshold=60,
            connection_retries=None,
            retry_delay=3,
            auto_reconnect=True,
            timeout=15,
            request_retries=10
        )
        await bot_client.start(bot_token=NOTIFY_BOT_TOKEN)
        expected_bot_id = int(NOTIFY_BOT_TOKEN.split(':', 1)[0])
        await require_notification_bot(bot_client, expected_id=expected_bot_id)
        MultiAccountManager.bot_client = bot_client
        print("✅ Telegram 通知机器人启动成功（已核验 Bot 类型和配置身份，不输出身份值）")
        _probe = None
        
        # 启动时向号主提示底部设置键盘
        try:
            await bot_client.send_message(
                SUPER_ADMIN_ID,
                "✅ **监控系统已启动！**\n请使用下方底部的【设置】按钮调出控制面板。",
                buttons=[[Button.text("设置", resize=True)]]
            )
            print("✅ 通知机器人启动提示发送接口已返回（不代表用户已读）")
        except Exception as exc:
            print(f"⚠️ 通知机器人启动提示未确认，未使用个人账号补发: {type(exc).__name__}")

        @bot_client.on(events.NewMessage(chats=SUPER_ADMIN_ID))
        async def bot_private_message_handler(event):
            await handle_bot_private_message(event)

        @bot_client.on(events.CallbackQuery())
        async def bot_callback_handler(event):
            if event.sender_id != SUPER_ADMIN_ID:
                return
            data = event.data.decode('utf-8')
            if data.startswith('ubpos:'):
                # 非红包话题“✅ 这是红包”：把该按钮文字加入全局红包词库（所有任务新建可选）
                payload = data[len('ubpos:'):]
                if '|' in payload:
                    acc_id, word = payload.split('|', 1)
                    rules = DataManager.read_json(GRAB_RULES_FILE, {})
                    word = str(word or '').strip()[:100]
                    if isinstance(rules.get(acc_id), dict) and word:
                        word_bank_update('packet', add=[word])
                        await event.answer('已加入全局红包词库：' + word[:30] + '（新建任务可下拉选择导入）', alert=True)
                    else:
                        await event.answer('账号规则不存在或词为空，无法加入红包词库', alert=True)
                else:
                    await event.answer('无效的指定红包指令', alert=True)
                return
            if data.startswith('ubneg:'):
                # 非红包话题“我不认可这是红包”：把按钮文字加入账号忽略词表，永久静默
                payload = data[len('ubneg:'):]
                if '|' in payload:
                    acc_id, word = payload.split('|', 1)
                    rules = DataManager.read_json(GRAB_RULES_FILE, {})
                    if isinstance(rules.get(acc_id), dict):
                        # 独立忽略列表：只让转发静默，绝不写进抢包词表（否则该按钮永远不被抢）
                        cfg = DataManager.read_json(SYSTEM_CONFIG_FILE, {})
                        fwd = cfg.get('unknown_button_forward')
                        if not isinstance(fwd, dict):
                            fwd = {}
                            cfg['unknown_button_forward'] = fwd
                        ignored = fwd.setdefault('ignored_buttons', [])
                        if not isinstance(ignored, list):
                            ignored = []
                            fwd['ignored_buttons'] = ignored
                        if word not in ignored:
                            ignored.append(word)
                            DataManager.write_json(SYSTEM_CONFIG_FILE, cfg)
                        await event.answer('已加入忽略列表：' + word[:30] + '（该按钮以后不再提示；不影响抢红包）', alert=True)
                    else:
                        await event.answer('账号规则不存在，无法加入忽略词表', alert=True)
                else:
                    await event.answer('无效的忽略指令', alert=True)
                return
            await handle_control_panel_callback(event)
    except Exception as e:
        MultiAccountManager.bot_client = None
        if bot_client is not None:
            try:
                await asyncio.wait_for(bot_client.disconnect(), timeout=10)
            except Exception:
                pass
        print(f"⚠️ 通知机器人启动跳过或异常，管理推送已暂停且不回退个人账号: {type(e).__name__}")

    # 3. 有序启动所有已启用的账号客户端 (杜绝并发冲突与 GC 回收)
    await MultiAccountManager.start_all_accounts()

    # 3.5 账号就绪后用 user 权限探测真实话题列表（bot 无话题查询权限）
    _probe_fn = globals().get('probe_forum_topics')
    if _probe_fn:
        _probe = asyncio.create_task(_probe_fn())
        _probe.add_done_callback(lambda t: t.exception() and print("⚠ 话题探测异常: %s" % type(t.exception()).__name__))

    # 4. 启动定时调度后台协程、自动保活看门狗与历史聊天清理看门狗
    MultiAccountManager.spawn_task(background_scheduler())
    MultiAccountManager.spawn_task(account_watchdog())
    MultiAccountManager.spawn_task(auto_history_cleaner_loop())

    # 保持主进程运行
    while True:
        await asyncio.sleep(3600)

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n服务已平滑退出")
