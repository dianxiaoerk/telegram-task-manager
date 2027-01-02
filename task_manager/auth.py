"""Single administrator sessions, CSRF and bounded login attempts."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import threading
from collections import defaultdict, deque

from .models import DomainError

COOKIE = 'tgm_session'
SESSION_TTL = 12 * 3600
TICKET_TTL = 30


class Auth:
    def __init__(self, settings):
        self.settings = settings
        self.salt = secrets.token_bytes(16)
        self.password_hash = self._hash(settings.admin_password)
        self.sessions = {}
        self._tickets = {}
        self.attempts = defaultdict(deque)
        self._lock = threading.RLock()

    def _hash(self, password):
        return hashlib.scrypt(password.encode(), salt=self.salt, n=16384, r=8, p=1, dklen=32)

    def login(self, username, password, peer):
        with self._lock:
            self._reserve_attempt(peer)
        valid = hmac.compare_digest(self._hash(password), self.password_hash)
        valid = hmac.compare_digest(username.encode(), self.settings.admin_username.encode()) and valid
        if not valid or not self.settings.admin_password:
            raise DomainError('invalid_credentials', '用户名或密码不正确', 401)
        with self._lock:
            self.attempts.pop(peer, None)
            return self.create_session()

    def _reserve_attempt(self, peer):
        now = time.monotonic()
        # Bound the entire table as well as each peer's window.
        for key in list(self.attempts):
            times = self.attempts[key]
            while times and times[0] < now - 900:
                times.popleft()
            if not times:
                self.attempts.pop(key, None)
        if len(self.attempts) >= 1024 and peer not in self.attempts:
            raise DomainError('rate_limited', '登录请求过多，请稍后重试', 429)
        attempts = self.attempts[peer]
        if len(attempts) >= 8:
            raise DomainError('rate_limited', '尝试次数过多，请 15 分钟后重试', 429)
        attempts.append(now)

    def create_session(self):
        with self._lock:
            self._prune()
            if len(self.sessions) >= 128:
                raise DomainError('session_limit', '会话数量已达上限，请稍后重试', 429)
            session = dict(id=secrets.token_urlsafe(32), csrf_token=secrets.token_urlsafe(32),
                           username=self.settings.admin_username, expires=time.monotonic() + SESSION_TTL)
            self.sessions[session['id']] = session
            return session

    def _prune_tickets(self, now):
        for digest, deadline in list(self._tickets.items()):
            if deadline <= now:
                del self._tickets[digest]

    def issue_ticket(self):
        with self._lock:
            now = time.monotonic()
            self._prune_tickets(now)
            if len(self._tickets) >= 8:
                raise DomainError('ticket_limit', '请求过多，请稍后重试', 429)
            ticket = secrets.token_urlsafe(32)
            self._tickets[hashlib.sha256(ticket.encode()).digest()] = now + TICKET_TTL
            return ticket

    def consume_ticket(self, ticket, request):
        """Burn first. Return a new session only if a cookie needs to be set."""
        digest = hashlib.sha256(ticket.encode()).digest()
        with self._lock:
            now = time.monotonic()
            deadline = self._tickets.pop(digest, None)
            self._prune_tickets(now)
            if deadline is None or now >= deadline:
                raise DomainError('invalid_ticket', '请从控制台重新打开', 401)
            if self.get(request) is not None:
                return None
            # get() prunes expired sessions under this same lock.
            if len(self.sessions) >= 120:
                raise DomainError('session_limit', '会话数量已达上限，请稍后重试', 429)
            return self.create_session()

    def _prune(self):
        now = time.monotonic()
        for token, session in list(self.sessions.items()):
            if session['expires'] <= now:
                self.sessions.pop(token, None)

    def get(self, request):
        with self._lock:
            self._prune()
            return self.sessions.get(request.cookies.get(COOKIE, ''))

    def remove(self, token):
        with self._lock:
            self.sessions.pop(token, None)

    def is_active(self, token):
        with self._lock:
            self._prune()
            return token in self.sessions

    def require(self, request):
        session = self.get(request)
        if session is None:
            raise DomainError('unauthenticated', '请先登录', 401)
        return session

    def csrf(self, request, session):
        token = request.headers.get('X-CSRF-Token', '')
        if not hmac.compare_digest(token.encode(), session['csrf_token'].encode()):
            raise DomainError('csrf', '操作凭证已过期，请刷新后重试', 403)

    def check_origin(self, request):
        origin = request.headers.get('Origin')
        expected = self.settings.public_origin or f'{request.scheme}://{request.host}'
        if origin is not None and origin != expected:
            raise DomainError('origin', '请求来源不受信任', 403)
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise DomainError('origin', '请从工作台发起操作', 403)
