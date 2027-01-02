"""Explicit configuration. Importing this module never reads local secrets."""
from dataclasses import dataclass, field
from pathlib import Path
import os
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SSO_HOST = 'tg.zhangzk.cn'
SSO_ORIGIN = 'https://' + SSO_HOST


@dataclass(frozen=True)
class Settings:
    mode: str = 'demo'
    data_dir: Path = Path('var/v3-demo')
    host: str = '127.0.0.1'
    port: int = 20225
    timezone: str = 'Asia/Shanghai'
    admin_username: str = 'admin'
    admin_password: str = field(default='', repr=False)
    api_id: int = 0
    api_hash: str = field(default='', repr=False)
    secure_cookie: bool = False
    public_origin: str | None = None
    web_dir: Path = Path(__file__).resolve().parents[1] / 'web' / 'dist'
    drain_file: Path | None = None
    seed_demo: bool = True
    ai_base: str = ''
    ai_model: str = ''
    ai_key: str = field(default='', repr=False)
    ai_timeout: int = 15
    ai_vision: bool = False
    control_bot_token: str = field(default='', repr=False)
    control_bot_admin_id: int = 0
    bridge_token: str = field(default="", repr=False)
    sso_enabled: bool = False

    @property
    def sso_available(self):
        return (self.mode == 'live' and self.sso_enabled and bool(self.bridge_token.strip())
                and self.public_origin == SSO_ORIGIN and self.secure_cookie)

    @classmethod
    def from_env(cls, *, demo=False, data_dir=None, host=None, port=None):
        mode = 'demo' if demo else 'live'
        password = os.environ.get('TGM_ADMIN_PASSWORD', '')
        username = os.environ.get('TGM_ADMIN_USERNAME', 'admin').strip()
        api_id = int(os.environ.get('TGM_API_ID', '0'))
        api_hash = os.environ.get('TGM_API_HASH', '')
        timezone = os.environ.get('TGM_TIMEZONE', 'Asia/Shanghai')
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError('TGM_TIMEZONE 必须是有效的 IANA 时区') from error
        public_origin = os.environ.get('TGM_PUBLIC_ORIGIN') or None
        if public_origin:
            parsed = urlsplit(public_origin)
            if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
                    or parsed.password or parsed.path or parsed.query or parsed.fragment):
                raise ValueError('TGM_PUBLIC_ORIGIN 应为不含路径的 http(s) 来源，例如 https://tasks.example.com')
            _ = parsed.port
        if mode == 'live':
            if len(password) < 20:
                raise ValueError('正式模式需设置至少 20 字符的 TGM_ADMIN_PASSWORD')
            if api_id <= 0 or len(api_hash) != 32 or any(c not in '0123456789abcdefABCDEF' for c in api_hash):
                raise ValueError('正式模式需有效的 TGM_API_ID 与 TGM_API_HASH')
        if not username or len(username) > 80:
            raise ValueError('管理员用户名无效')
        bot_enabled = not demo and os.getenv('TGM_CONTROL_BOT_ENABLED', 'true').strip().lower() in {'true', '1', 'yes', 'on'}
        bot_token = os.getenv('TGM_CONTROL_BOT_TOKEN', '').strip() if bot_enabled else ''
        bot_admin = os.environ.get('TGM_CONTROL_BOT_ADMIN_ID', '').strip() if bot_token else ''
        if bot_token:
            if (not re.fullmatch(r'[1-9][0-9]{0,15}:[A-Za-z0-9_-]{20,128}', bot_token)
                    or not re.fullmatch(r'[1-9][0-9]{0,15}', bot_admin)):
                raise ValueError('管理 Bot 需要合法的令牌和管理员 Telegram 数字 ID')
        return cls(mode=mode, data_dir=Path(data_dir or os.environ.get('TGM_DATA_DIR', f'var/v3-{mode}')).expanduser().resolve(),
                   drain_file=Path(os.environ['TGM_DRAIN_FILE']) if not demo and os.getenv('TGM_DRAIN_FILE') else None,
                   ai_base=os.environ.get('TGM_AI_BASE', '').strip().rstrip('/') if not demo else '',
                   ai_model=os.environ.get('TGM_AI_MODEL', '').strip() if not demo else '',
                   ai_key=os.environ.get('TGM_AI_KEY', '').strip() if not demo else '',
                   ai_timeout=int(os.environ.get('TGM_AI_TIMEOUT', '15')) if not demo else 15,
                   ai_vision=not demo and os.environ.get('TGM_AI_VISION', '').lower() == 'true',
                   bridge_token=os.getenv('TGM_BRIDGE_TOKEN', '').strip(),
                   sso_enabled=os.getenv('TGM_SSO_ENABLED', '').strip().lower() == 'true',
                   control_bot_token=bot_token, control_bot_admin_id=int(bot_admin or 0),
                   host=host or os.environ.get('TGM_HOST', '127.0.0.1'),
                   port=port if port is not None else int(os.environ.get('TGM_PORT', '20225')),
                   timezone=timezone, admin_username=username, admin_password=password,
                   api_id=api_id, api_hash=api_hash,
                   secure_cookie=os.environ.get('TGM_COOKIE_SECURE', '').lower() == 'true' or bool(public_origin and public_origin.startswith('https://')),
                   public_origin=public_origin)
