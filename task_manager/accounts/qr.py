"""Owner-bound QR challenges. Temporary sessions never share account paths.

The gateway's private _new_qr_client(path) constructs an unowned client, and
_adopt_client(account, client, guard=...) transfers it only on success. A live
account keeps its unique QR session directory after that transfer.
"""
from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from ..gateway import _await_cleanup, _dispose_client
from .binding import find_account, same_revision
from ..models import DomainError


_ACTIVE = {'waiting', 'password'}


def _now():
    return datetime.now(timezone.utc)


class _Stale(Exception):
    pass


@dataclass
class _Challenge:
    id: str
    owner: str
    sequence: int
    expires_at: datetime
    ready_at: float
    status: str = 'waiting'
    generation: int = 0
    url: str | None = None
    message: str | None = None
    account: dict | None = None
    client: object = None
    login: object = None
    directory: Path | None = None
    session_path: Path | None = None
    transferred: bool = False
    gateway_owns: bool = False
    reserved: bool = False
    finished_at: float | None = None
    tasks: set = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cleanup_task: asyncio.Task | None = None
    timer: asyncio.Task | None = None
    password_attempts: int = 0


class QrManager:
    DEMO_DELAY = 2.0
    LIFETIME = 60.0
    MAX_ACTIVE_CHALLENGES = 16
    MAX_CHALLENGES = 128
    TERMINAL_TTL = 300.0
    MAX_PASSWORD_ATTEMPTS = 5

    def __init__(self, store, gateway, session_dir: Path, mode: str = 'demo'):
        if mode not in ('demo', 'live'):
            raise ValueError('mode must be demo or live')
        self.store, self.gateway = store, gateway
        self.session_dir = Path(session_dir)
        self.mode = mode
        # Runtime may bind this to Auth.is_active. Revocation is synchronous
        # and checked again after every login/adoption network wait.
        self.owner_valid = lambda owner: True
        self._challenges: dict[str, _Challenge] = {}
        self._owners: dict[str, tuple[str, int]] = {}
        self._sequence = 0
        self._closed = False
        self._close_task = None

    @property
    def busy(self):
        return any(c.reserved or c.tasks or c.status in _ACTIVE for c in self._challenges.values())

    def _owner(self, owner):
        if not isinstance(owner, str) or not owner:
            raise DomainError('qr_owner', '扫码需要有效的登录会话', 403)
        return owner

    def _prune(self, *, make_room=False):
        terminals = sorted(
            (c for c in self._challenges.values()
             if c.status not in _ACTIVE and not c.reserved and not c.tasks
             and (c.cleanup_task is None or c.cleanup_task.done())),
            key=lambda c: c.finished_at if c.finished_at is not None else float('inf'),
        )
        now = time.monotonic()
        for challenge in terminals:
            old = challenge.finished_at is not None and now - challenge.finished_at >= self.TERMINAL_TTL
            if not old and not (make_room and len(self._challenges) >= self.MAX_CHALLENGES):
                continue
            self._challenges.pop(challenge.id, None)
            if self._owners.get(challenge.owner) == (challenge.id, challenge.sequence):
                self._owners.pop(challenge.owner, None)

    def _find(self, owner, challenge_id):
        self._owner(owner)
        self._prune()
        challenge = self._challenges.get(challenge_id)
        if challenge is None or challenge.owner != owner:
            raise DomainError('qr_not_found', '扫码挑战不存在或不属于当前会话', 404)
        return challenge

    def _view(self, challenge):
        result = dict(id=challenge.id, status=challenge.status,
                      expires_at=challenge.expires_at.isoformat().replace('+00:00', 'Z'))
        if challenge.status == 'waiting' and challenge.url:
            result['url'] = challenge.url
        if challenge.status == 'connected' and challenge.account:
            result['account_id'] = challenge.account['id']
        if challenge.message:
            result['message'] = challenge.message
        return result

    def _valid(self, challenge, generation):
        task = asyncio.current_task()
        return (not self._closed and challenge.generation == generation
                and self.owner_valid(challenge.owner)
                and challenge.status in _ACTIVE and _now() < challenge.expires_at
                and self._owners.get(challenge.owner) == (challenge.id, challenge.sequence)
                and not (task and task.cancelling()))

    def _require(self, challenge, generation):
        if not self._valid(challenge, generation):
            if challenge.status in _ACTIVE and _now() >= challenge.expires_at:
                self._end(challenge, 'expired', '二维码已过期，请重新扫码')
            elif challenge.status in _ACTIVE:
                self._end(challenge, 'cancelled', '登录会话或扫码挑战已失效')
            raise _Stale

    def _end(self, challenge, status, message=None):
        if challenge.status not in _ACTIVE:
            return
        challenge.generation += 1
        challenge.status, challenge.message = status, message
        challenge.url = None
        challenge.finished_at = time.monotonic()
        if challenge.timer is not None and challenge.timer is not asyncio.current_task():
            challenge.timer.cancel()

    async def _cleanup_resources(self, challenge):
        if challenge.transferred:
            challenge.reserved = False
            return
        failure = None
        client, challenge.client = challenge.client, None
        if client is not None:
            try:
                await _dispose_client(client)
            except Exception as error:
                failure = error
        if challenge.account is not None:
            account_id = challenge.account['id']
            try:
                account = find_account(self.store, account_id)
                if challenge.gateway_owns and same_revision(account, challenge.account):
                    await self.gateway.disconnect(account_id)
                    account = find_account(self.store, account_id)
                if same_revision(account, challenge.account):
                    self.store.delete_account(account_id, challenge.account['revision'])
                elif account and account.get('session_path') == str(challenge.session_path):
                    # Someone else still owns this directory, even after a failed scan.
                    challenge.directory = None
                challenge.account = None
            except Exception as error:
                failure = failure or error
        if challenge.directory is not None and challenge.account is None:
            try:
                # This is exclusively our mkdtemp directory, never session_dir
                # itself, an account-supplied path, or a glob of session files.
                shutil.rmtree(challenge.directory)
                challenge.directory = None
            except FileNotFoundError:
                challenge.directory = None
            except OSError as error:
                failure = failure or error
        challenge.login = None
        if failure is not None:
            raise DomainError('qr_cleanup_failed', '扫码临时资源清理失败', 500) from failure
        challenge.reserved = False

    async def _cleanup(self, challenge):
        if challenge.cleanup_task is None:
            challenge.cleanup_task = asyncio.create_task(self._cleanup_resources(challenge))
        await _await_cleanup(challenge.cleanup_task)

    async def _stop(self, challenge):
        current = asyncio.current_task()
        pending = [task for task in tuple(challenge.tasks) if task is not current and not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await self._cleanup(challenge)

    def _start_task(self, challenge, coroutine):
        task = asyncio.create_task(coroutine)
        challenge.tasks.add(task)
        task.add_done_callback(challenge.tasks.discard)
        return task

    def _reserve(self, challenge):
        if sum(c.reserved for c in self._challenges.values()) >= self.MAX_ACTIVE_CHALLENGES:
            raise DomainError('qr_capacity', '扫码请求过多，请稍后重试', 429)
        challenge.reserved = True

    async def _prepare_live(self, challenge, generation):
        self.session_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        challenge.directory = Path(tempfile.mkdtemp(prefix='qr-', dir=self.session_dir))
        challenge.session_path = challenge.directory / 'login.session'
        challenge.client = self.gateway._new_qr_client(challenge.session_path)
        # Both RPCs spend the same remaining lifetime, including any time
        # already spent stopping the previous challenge for this owner.
        deadline = asyncio.timeout((challenge.expires_at - _now()).total_seconds())
        try:
            async with deadline:
                await challenge.client.connect()
                self._require(challenge, generation)
                challenge.login = await challenge.client.qr_login()
                self._require(challenge, generation)
        except TimeoutError:
            if not deadline.expired():
                raise
            self._end(challenge, 'expired', '二维码已过期，请重新扫码')
            raise _Stale from None
        expires = challenge.login.expires
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        challenge.expires_at = min(challenge.expires_at, expires.astimezone(timezone.utc))
        challenge.url = challenge.login.url
        if not isinstance(challenge.url, str) or not challenge.url:
            raise ValueError('missing QR URL')
        self._require(challenge, generation)

    async def create(self, owner) -> dict:
        owner = self._owner(owner)
        if not self.owner_valid(owner):
            raise DomainError('qr_owner', '登录会话已失效，请重新登录', 403)
        if self._closed:
            raise DomainError('qr_closed', '扫码管理器已关闭', 409)
        self._prune(make_room=True)
        if len(self._challenges) >= self.MAX_CHALLENGES:
            raise DomainError('qr_capacity', '扫码请求过多，请稍后重试', 429)
        previous_ref = self._owners.get(owner)
        previous = self._challenges.get(previous_ref[0]) if previous_ref else None
        self._sequence += 1
        challenge = _Challenge(uuid4().hex, owner, self._sequence,
                               _now() + timedelta(seconds=self.LIFETIME),
                               time.monotonic() + self.DEMO_DELAY)
        self._challenges[challenge.id] = challenge
        self._owners[owner] = (challenge.id, challenge.sequence)
        current = asyncio.current_task()
        challenge.tasks.add(current)
        generation = challenge.generation
        try:
            if previous is not None and previous.status in _ACTIVE:
                self._end(previous, 'cancelled', '已由新的扫码挑战替代')
                await self._stop(previous)
            self._require(challenge, generation)
            self._reserve(challenge)
            if self.mode == 'demo':
                challenge.message = '演示登录：约两秒后刷新完成虚拟账号连接'
                challenge.timer = self._start_task(challenge, self._expire(challenge, generation))
                return self._view(challenge)
            await self._prepare_live(challenge, generation)
            started = asyncio.Event()
            # Resource ownership now belongs to the waiter. Cancelling this
            # publishing request must not create a waiter/expiry join cycle.
            challenge.tasks.discard(current)
            waiter = self._start_task(challenge, self._wait(challenge, generation, started))
            # A replacement can cancel the waiter before its first step.
            # In that case even a finally inside _wait would never run.
            waiter.add_done_callback(lambda _: started.set())
            challenge.timer = self._start_task(challenge, self._expire(challenge, generation))
            # qr_login.wait installs its update handler before publishing the URL.
            await started.wait()
            return self._view(challenge)
        except asyncio.CancelledError:
            self._end(challenge, 'cancelled', '扫码已取消')
            await self._stop(challenge)
            raise
        except _Stale:
            self._end(challenge, 'cancelled', '扫码已取消')
            await self._stop(challenge)
            return self._view(challenge)
        except Exception as error:
            self._end(challenge, 'error', '无法创建扫码连接，请重新尝试')
            await self._stop(challenge)
            if isinstance(error, DomainError) and error.code == 'qr_capacity':
                raise
            return self._view(challenge)
        finally:
            challenge.tasks.discard(current)

    async def _expire(self, challenge, generation):
        try:
            await asyncio.sleep(max(0, (challenge.expires_at - _now()).total_seconds()))
            if challenge.generation == generation and challenge.status in _ACTIVE:
                self._end(challenge, 'expired', '二维码已过期，请重新扫码')
                await self._stop(challenge)
        except asyncio.CancelledError:
            return

    def _is_error(self, error, name):
        try:
            error_type = getattr(self.gateway._telethon().errors, name, None)
            return isinstance(error_type, type) and isinstance(error, error_type)
        except Exception:
            return False

    async def _wait(self, challenge, generation, started):
        try:
            self._require(challenge, generation)
            started.set()
            user = await challenge.login.wait()
            await self._finish_live(challenge, generation, user)
        except asyncio.CancelledError:
            self._end(challenge, 'cancelled', '扫码已取消')
            await self._cleanup(challenge)
            raise
        except _Stale:
            await self._cleanup(challenge)
        except Exception as error:
            if self._is_error(error, 'SessionPasswordNeededError') and self._valid(challenge, generation):
                challenge.status = 'password'
                challenge.url = None
                challenge.message = '请输入 Telegram 二步验证密码'
            else:
                status = 'expired' if isinstance(error, TimeoutError) or _now() >= challenge.expires_at else 'error'
                message = '二维码已过期' if status == 'expired' else '扫码授权失败，请重新尝试'
                if isinstance(error, DomainError) and error.code in ('qr_account_exists', 'qr_identity'):
                    message = error.message
                self._end(challenge, status, message)
                await self._cleanup(challenge)

    def _create_account(self, challenge, *, user=None):
        if self.mode == 'demo':
            challenge.account = self.store.create_account('演示扫码账号',
                                                          username='demo_' + challenge.id[:8], mode='demo')
        else:
            user_id = getattr(user, 'id', None)
            if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id <= 0:
                raise DomainError('qr_identity', '扫码结果没有有效的 Telegram 账号编号', 422)
            account_id = 'tg_' + str(user_id)
            try:
                self.store.get_account(account_id)
            except DomainError as error:
                if error.status != 404:
                    raise
            else:
                raise DomainError('qr_account_exists', '该 Telegram 账号已存在；本阶段暂不支持原位重新授权', 409)
            username = getattr(user, 'username', None) or ''
            name = getattr(user, 'first_name', None) or username or 'Telegram 账号'
            challenge.account = self.store.create_account(
                name, username=username, mode='live', account_id=account_id,
                session_path=str(challenge.session_path))

    def _connected(self, challenge):
        if not self._owns_account(challenge):
            raise DomainError('qr_account_changed', '扫码过程中账号配置已改变', 409)
        self.store.set_account_status(challenge.account['id'], 'online')
        challenge.transferred = True
        challenge.reserved = False
        challenge.status = 'connected'
        challenge.url = None
        challenge.message = '演示账号已连接' if self.mode == 'demo' else '账号已连接'
        challenge.finished_at = time.monotonic()
        challenge.login = None
        if challenge.timer is not None:
            challenge.timer.cancel()

    def _owns_account(self, challenge):
        current = find_account(self.store, challenge.account['id'])
        return same_revision(current, challenge.account) and current['enabled']

    async def _finish_live(self, challenge, generation, user):
        self._require(challenge, generation)
        if not await challenge.client.is_user_authorized():
            raise ValueError('unauthorized QR client')
        self._require(challenge, generation)
        if user is None:
            user = await challenge.client.get_me()
            self._require(challenge, generation)
        if user is None:
            raise ValueError('missing authorized user')
        self._create_account(challenge, user=user)
        # Account creation is synchronous; no cancellation point exists between
        # its guard and the commit. Adoption rechecks the guard after its awaits.
        await self.gateway._adopt_client(
            challenge.account, challenge.client,
            guard=lambda: self._valid(challenge, generation) and self._owns_account(challenge))
        challenge.client = None
        challenge.gateway_owns = True
        self._connected(challenge)

    async def get(self, owner, challenge_id) -> dict:
        challenge = self._find(owner, challenge_id)
        if challenge.status in _ACTIVE and _now() >= challenge.expires_at:
            self._end(challenge, 'expired', '二维码已过期，请重新扫码')
            await self._stop(challenge)
        if self.mode == 'demo' and challenge.status == 'waiting' and time.monotonic() >= challenge.ready_at:
            current = asyncio.current_task()
            challenge.tasks.add(current)
            generation = challenge.generation
            try:
                async with challenge.lock:
                    if challenge.status != 'waiting':
                        return self._view(challenge)
                    self._require(challenge, generation)
                    self._create_account(challenge)
                    await self.gateway.connect(challenge.account)
                    self._require(challenge, generation)
                    challenge.gateway_owns = True
                    self._connected(challenge)
            except asyncio.CancelledError:
                self._end(challenge, 'cancelled', '扫码已取消')
                await self._cleanup(challenge)
                raise
            except _Stale:
                self._end(challenge, 'cancelled', '扫码已取消')
                await self._cleanup(challenge)
            except Exception:
                self._end(challenge, 'error', '演示账号连接失败')
                await self._cleanup(challenge)
            finally:
                challenge.tasks.discard(current)
        return self._view(challenge)

    async def password(self, owner, challenge_id, password) -> dict:
        challenge = self._find(owner, challenge_id)
        if not isinstance(password, str) or not password:
            raise DomainError('qr_password', '请输入二步验证密码', 422)
        if challenge.status in _ACTIVE and _now() >= challenge.expires_at:
            self._end(challenge, 'expired', '二维码已过期，请重新扫码')
            await self._stop(challenge)
        current = asyncio.current_task()
        challenge.tasks.add(current)
        generation = challenge.generation
        try:
            async with challenge.lock:
                if challenge.status not in _ACTIVE:
                    return self._view(challenge)
                if challenge.status != 'password' or self.mode != 'live':
                    raise DomainError('qr_not_ready', '当前扫码挑战不需要二步验证密码', 409)
                self._require(challenge, generation)
                if challenge.password_attempts >= self.MAX_PASSWORD_ATTEMPTS:
                    self._end(challenge, 'error', '二步验证尝试次数达到上限，请重新扫码')
                    await self._cleanup(challenge)
                    return self._view(challenge)
                challenge.password_attempts += 1
                try:
                    user = await challenge.client.sign_in(password=password)
                except Exception as error:
                    self._require(challenge, generation)
                    if self._is_error(error, 'PasswordHashInvalidError'):
                        if challenge.password_attempts >= self.MAX_PASSWORD_ATTEMPTS:
                            self._end(challenge, 'error', '二步验证尝试次数达到上限，请重新扫码')
                            await self._cleanup(challenge)
                        else:
                            challenge.message = '二步验证密码不正确，请重试'
                        return self._view(challenge)
                    raise
                await self._finish_live(challenge, generation, user)
        except asyncio.CancelledError:
            self._end(challenge, 'cancelled', '扫码已取消')
            await self._cleanup(challenge)
            raise
        except _Stale:
            self._end(challenge, 'cancelled', '扫码已取消')
            await self._cleanup(challenge)
        except DomainError as error:
            if error.code == 'qr_not_ready':
                raise
            message = error.message if error.code in ('qr_account_exists', 'qr_identity') else '二步验证失败，请重新扫码'
            self._end(challenge, 'error', message)
            await self._cleanup(challenge)
        except Exception:
            self._end(challenge, 'error', '二步验证失败，请重新扫码')
            await self._cleanup(challenge)
        finally:
            challenge.tasks.discard(current)
        return self._view(challenge)

    async def cancel(self, owner, challenge_id):
        challenge = self._find(owner, challenge_id)
        if challenge.status == 'connected':
            return
        self._end(challenge, 'cancelled', '扫码已取消')
        await self._stop(challenge)

    async def cancel_owner(self, owner):
        """Revoke in-flight login on logout; completed accounts stay connected."""
        owner = self._owner(owner)
        self._owners.pop(owner, None)
        challenges = [c for c in self._challenges.values() if c.owner == owner and c.status in _ACTIVE]
        for challenge in challenges:
            self._end(challenge, 'cancelled', '登录会话已退出，扫码已取消')
        results = await asyncio.gather(*(self._stop(c) for c in challenges), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        self._prune()

    async def close(self):
        if self._close_task is None:
            self._closed = True
            for challenge in self._challenges.values():
                self._end(challenge, 'cancelled', '扫码管理器已关闭')
            self._owners.clear()
            self._close_task = asyncio.create_task(self._close_all())
        await _await_cleanup(self._close_task)

    async def _close_all(self):
        results = await asyncio.gather(
            *(self._stop(c) for c in tuple(self._challenges.values())), return_exceptions=True)
        self._challenges.clear()
        for result in results:
            if isinstance(result, BaseException):
                raise result
