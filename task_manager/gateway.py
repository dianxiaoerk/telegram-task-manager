"""Account-owned transports, with no Telethon import or I/O at import time.

Only GatewayRejected proves an action was not submitted. Any other exception,
including GatewayUncertain, must be treated as an unknown outcome by callers.
QR uses TelethonGateway._new_qr_client(path) and _adopt_client(account, client,
guard=...). Adoption transfers ownership only on a successful return; guard is
checked immediately before publication, without an intervening await.
submission_guard(callback, *, task=None, event=None, reply_to_message_id=None)
binds an action to its task and trigger. Lease checks invoke the callback
synchronously before each action RPC. Its exceptions propagate outside _rpc.
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import math
import re
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Any, Callable

from .accounts.sessions import resolve_session
from .packets.telegram import PacketSession, require_ordinary_activity
from .transport import GatewayRejected, GatewayUncertain
from .transport.submission import (
    button_labels, current_submission, is_message_id as _message_id, iter_message_buttons,
    message_text, submission_guard,
)

DIALOG_LIMIT = 100
DIALOG_TIMEOUT = 8


@dataclass
class _Connection:
    client: Any
    generation: int
    handlers: list = field(default_factory=list)
    dialog_peers: dict[str, Any] = field(default_factory=dict, repr=False)
    dialog_read: asyncio.Task | None = field(default=None, repr=False)
    packet_inboxes: dict[str, PacketSession] = field(default_factory=dict, repr=False)

    def finish_dialog_read(self, read):
        self.dialog_read = None
        if not read.cancelled():
            read.exception()  # Also consume failures after the HTTP waiter has gone.


@dataclass
class _Slot:
    generation: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connection: _Connection | None = None
    pending: set = field(default_factory=set)


async def _await_cleanup(task):
    """Finish releasing resources even if the waiter is repeatedly cancelled."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            break
    # Retrieve exceptions even when cancellation is the caller's final result.
    try:
        result = task.result()
    except BaseException:
        if cancelled:
            raise asyncio.CancelledError from None
        raise
    if cancelled:
        raise asyncio.CancelledError
    return result


async def _dispose_client(client, handlers=()):
    """Detach handlers, disconnect, and close even a half-open SQLite session."""
    failure = None
    for callback, event in handlers:
        try:
            client.remove_event_handler(callback, event)
        except Exception as error:
            failure = failure or error
    try:
        await client.disconnect()
    except Exception as error:
        failure = failure or error
    finally:
        session = getattr(client, 'session', None)
        close = getattr(session, 'close', None)
        if close is not None:
            try:
                result = close()
                if inspect.isawaitable(result):
                    await result
            except Exception as error:
                failure = failure or error
    if failure is not None:
        raise GatewayRejected('连接资源关闭失败') from failure


async def _release(client, handlers=()):
    await _await_cleanup(asyncio.create_task(_dispose_client(client, handlers)))


def _canonical_id(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.lstrip('-').isdigit():
        try:
            return str(int(value))
        except ValueError:
            pass
    return None


class Gateway:
    """One live client per account. New connect requests supersede old ones."""

    def __init__(self):
        self._slots: dict[str, _Slot] = {}
        self._closed = False
        self._close_task = None

    def generation(self, account_id):
        slot = self._slots.get(str(account_id))
        return slot.generation if slot else 0

    def is_connected(self, account_id):
        slot = self._slots.get(str(account_id))
        if self._closed or not slot or not slot.connection:
            return False
        connection = slot.connection
        try:
            return (connection.generation == slot.generation
                    and bool(connection.client.is_connected()))
        except Exception:
            return False

    def _current(self, slot, generation):
        return not self._closed and slot.generation == generation

    def _check_connect(self, slot, generation, guard=None):
        task = asyncio.current_task()
        if task and task.cancelling():
            raise asyncio.CancelledError
        if not self._current(slot, generation) or (guard is not None and not guard()):
            raise GatewayRejected('连接已取消或被新连接替代')

    async def _drop(self, slot):
        connection, slot.connection = slot.connection, None
        if connection is not None:
            for session in connection.packet_inboxes.values():
                session.interrupt()
            if connection.dialog_read is not None:
                connection.dialog_read.cancel()
            await _release(connection.client, connection.handlers)

    async def connect(self, account: dict):
        if self._closed:
            raise GatewayRejected('传输已关闭')
        account = dict(account)
        account_id = str(account['id'])
        slot = self._slots.setdefault(account_id, _Slot())
        slot.generation += 1
        generation = slot.generation
        for pending in tuple(slot.pending):
            pending.cancel()
        task = asyncio.create_task(self._connect(account, slot, generation))
        slot.pending.add(task)
        try:
            await task
        finally:
            slot.pending.discard(task)

    async def _connect(self, account, slot, generation):
        async with slot.lock:
            self._check_connect(slot, generation)
            await self._drop(slot)
            self._check_connect(slot, generation)
            if account.get('enabled') is False:
                raise GatewayRejected('账号已停用')
            connection = _Connection(self._make_client(account), generation)
            published = False
            try:
                await connection.client.connect()
                self._check_connect(slot, generation)
                if not await connection.client.is_user_authorized():
                    raise GatewayRejected('账号尚未授权，请重新扫码')
                self._check_connect(slot, generation)
                await self._verify_owner(account, connection.client)
                self._check_connect(slot, generation)
                if not connection.client.is_connected():
                    raise GatewayRejected('账号连接未建立')
                self._install_handlers(str(account['id']), connection)
                self._check_connect(slot, generation)
                slot.connection = connection
                published = True
            finally:
                if not published:
                    await _release(connection.client, connection.handlers)

    async def disconnect(self, account_id):
        slot = self._slots.setdefault(str(account_id), _Slot())
        slot.generation += 1
        generation = slot.generation
        pending = tuple(slot.pending)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        async with slot.lock:
            # An explicitly newer connect may legitimately follow this request.
            if slot.connection and slot.connection.generation <= generation:
                await self._drop(slot)

    async def close(self):
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close_all())
        await _await_cleanup(self._close_task)

    async def _close_all(self):
        results = await asyncio.gather(
            *(self.disconnect(account_id) for account_id in tuple(self._slots)),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    def _make_client(self, account):
        raise NotImplementedError

    async def _verify_owner(self, account, client):
        """Live transports must verify the authenticated account before use."""

    def _install_handlers(self, account_id, connection):
        pass

    def _lease(self, account_id):
        account_id = str(account_id)
        if not self.is_connected(account_id):
            raise GatewayRejected('账号离线，动作未提交')
        return self._slots[account_id].connection

    def _check_lease(self, account_id, connection):
        task = asyncio.current_task()
        if task and task.cancelling():
            raise asyncio.CancelledError
        slot = self._slots.get(str(account_id))
        if not slot or slot.connection is not connection or not self.is_connected(account_id):
            raise GatewayRejected('账号连接已变化，动作未提交')
        guard = current_submission.get().callback
        if guard is not None:
            guard()

    async def send(self, account_id, target, text, reply_to=None) -> dict:
        raise NotImplementedError

    async def click(self, account_id, target, text, message_id=None) -> dict:
        raise NotImplementedError

    async def delete(self, account_id, target, message_id):
        raise NotImplementedError

    async def resolve_target(self, account_id, target, *, require_bot=False) -> str:
        raise NotImplementedError

    async def read_message_sample(self, account_id, target, source, message_id) -> dict:
        raise NotImplementedError

    def packet_session(self, account_id, target, message_id, packet):
        raise NotImplementedError

    async def list_dialogs(self, account_id, *, guard: Callable[[], None] | None = None) -> dict:
        connection = self._lease(account_id)
        if connection.dialog_read is not None:
            raise GatewayRejected('正在加载此账号的会话，请稍后重试', code='dialogs_busy', status=429)
        read = connection.dialog_read = asyncio.create_task(self._read_dialogs(connection.client))
        try:
            # The HTTP deadline must not depend on the client's cancellation cleanup.
            done, _ = await asyncio.wait({read}, timeout=DIALOG_TIMEOUT)
            if not done:
                raise TimeoutError
            self._check_lease(account_id, connection)
            if read.cancelled():
                raise GatewayRejected('会话读取已中断，请重试', code='dialogs_unavailable', status=502)
            page, peers = read.result()
        except TimeoutError:
            raise GatewayRejected('加载会话超时，请稍后重试', code='dialogs_timeout', status=504) from None
        finally:
            if read.done():
                connection.finish_dialog_read(read)
            else:
                read.add_done_callback(connection.finish_dialog_read)
                read.cancel()
            # Recheck the session and binding even if a disconnect caused an RPC error.
            if guard is not None and not asyncio.current_task().cancelling():
                guard()
        # Publish only typed input peers, atomically with the authorized page.
        connection.dialog_peers = peers
        return page

    async def _read_dialogs(self, client) -> tuple[dict, dict]:
        raise NotImplementedError

    async def find_button_message(self, account_id, target, text, reply_to_message_id) -> int:
        raise NotImplementedError


class _FakeClient:
    def __init__(self):
        self.connected = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    def is_connected(self):
        return self.connected

    async def is_user_authorized(self):
        return True


class FakeGateway(Gateway):
    """Offline action simulation; calls contains only submitted action dicts."""

    def __init__(self, simulation_delay=0.05, *, next_message_id: Callable[[], int] | None = None):
        super().__init__()
        if not isinstance(simulation_delay, (int, float)) or not math.isfinite(simulation_delay) or simulation_delay < 0:
            raise ValueError('simulation_delay must be finite and non-negative')
        self.simulation_delay = simulation_delay
        self.calls: list[dict] = []
        self._next_message_id = count(1).__next__ if next_message_id is None else next_message_id
        self._sent_messages = {}
        self._synthetic_replies = {}

    def _make_client(self, account):
        return _FakeClient()

    def packet_session(self, account_id, target, message_id, packet):
        from .packets.demo import DemoPacketSession
        return DemoPacketSession(self, account_id, target, message_id, packet)

    def _allocate_message_id(self):
        try:
            message_id = self._next_message_id()
        except Exception as error:
            raise GatewayRejected('无法分配模拟消息编号') from error
        if not _message_id(message_id):
            raise GatewayRejected('模拟消息编号无效')
        return message_id

    async def _before_action(self, account_id):
        connection = self._lease(account_id)
        await asyncio.sleep(self.simulation_delay)
        self._check_lease(account_id, connection)

    async def send(self, account_id, target, text, reply_to=None):
        if not isinstance(text, str) or not text or (reply_to is not None and not _message_id(reply_to)):
            raise GatewayRejected('消息或回复来源无效')
        await self._before_action(account_id)
        current_submission.get().check_destination(account_id, target)
        message_id = self._allocate_message_id()
        self.calls.append(dict(type='send', account_id=str(account_id), target=str(target),
                               text=text, reply_to=reply_to, message_id=message_id))
        self._sent_messages[message_id] = (str(account_id), str(target), self.generation(account_id))
        return {'message_id': message_id}

    async def click(self, account_id, target, text, message_id=None):
        # No fabricated recent-message source: ambiguous sign-in is rejected.
        if not _message_id(message_id) or not isinstance(text, str) or not text:
            raise GatewayRejected('点击需要明确的原消息和按钮文字')
        await self._before_action(account_id)
        submission = current_submission.get()
        submission.check_destination(account_id, target)
        if submission.event:
            if 'message_id' in submission.event:
                submission.event_message_id(message_id)
            buttons = submission.event.get('buttons')
            if not isinstance(buttons, list) or buttons.count(text) != 1:
                raise GatewayRejected('按钮文字必须精确且唯一')
        command = submission.sign_command(message_id)
        if command is not None:
            key = (str(account_id), str(target), self.generation(account_id), command, text)
            if self._synthetic_replies.get(key) != message_id:
                raise GatewayRejected('未找到本次指令的模拟回复')
        self.calls.append(dict(type='click', account_id=str(account_id), target=str(target),
                               text=text, message_id=message_id))
        return {'message_id': message_id}

    async def delete(self, account_id, target, message_id):
        if not _message_id(message_id):
            raise GatewayRejected('撤回消息来源无效')
        await self._before_action(account_id)
        self.calls.append(dict(type='delete', account_id=str(account_id),
                               target=str(target), message_id=message_id))

    async def resolve_target(self, account_id, target, *, require_bot=False):
        self._lease(account_id)
        if require_bot and str(target).startswith('-'):
            raise GatewayRejected('签到后点击按钮仅支持与机器人私聊')
        return str(target)

    async def _read_dialogs(self, client):
        return {'items': [
            dict(id='-1002000000001', title='学习打卡群', kind='group', username='demo_study_group'),
            dict(id='-1002000000002', title='社区活动群', kind='group', username=''),
            dict(id='-1002000000003', title='周末交流群', kind='group', username=''),
            dict(id='2000000004', title='每日签到机器人', kind='bot', username='demo_checkin_bot'),
        ], 'truncated': False}, {}

    async def find_button_message(self, account_id, target, text, reply_to_message_id):
        if not _message_id(reply_to_message_id) or not isinstance(text, str) or not text:
            raise GatewayRejected('签到点击缺少本次发送消息的明确来源')
        await self._before_action(account_id)
        source = (str(account_id), str(target), self.generation(account_id))
        if self._sent_messages.get(reply_to_message_id) != source:
            raise GatewayRejected('签到按钮必须关联当前连接中本账号向该目标发送的消息')
        key = (*source, reply_to_message_id, text)
        if key not in self._synthetic_replies:
            self._synthetic_replies[key] = self._allocate_message_id()
        return self._synthetic_replies[key]


class TelethonGateway(Gateway):
    def __init__(self, api_id: int, api_hash: str, session_dir: Path, event_handler=None):
        super().__init__()
        self.api_id, self.api_hash = api_id, api_hash
        self.session_dir = Path(session_dir)
        self.event_handler = event_handler

    def _telethon(self):
        try:
            return importlib.import_module('telethon')
        except ImportError as error:
            raise GatewayRejected('未安装 Telegram 传输依赖', code='telegram_unavailable') from error

    def _new_qr_client(self, session_path: Path):
        """Construct only. The QR manager owns this client until adoption."""
        if self._closed:
            raise GatewayRejected('传输已关闭')
        telethon = self._telethon()
        if not self.api_id or not self.api_hash:
            raise GatewayRejected('未配置 Telegram API', code='telegram_unconfigured')
        session_path = Path(session_path)
        session_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Do not silently retry a submitted action or sleep through a flood limit.
        return telethon.TelegramClient(str(session_path), self.api_id, self.api_hash,
                                       request_retries=0, connection_retries=0,
                                       auto_reconnect=False, flood_sleep_threshold=0,
                                       raise_last_call_error=True)

    def _make_client(self, account):
        if account.get('mode') == 'live' or account.get('session_path'):
            try:
                session_path = resolve_session(self.session_dir, account)
            except (ValueError, OSError, TypeError) as error:
                raise GatewayRejected('本工作区内的账号会话缺失或无效') from error
        else:
            account_id = str(account['id'])
            if Path(account_id).name != account_id or account_id in ('.', '..'):
                raise GatewayRejected('账号会话路径无效')
            session_path = self.session_dir / account_id
        return self._new_qr_client(session_path)

    async def _verify_owner(self, account, client):
        if account.get('mode') != 'live':
            return
        try:
            user = await client.get_me()
        except Exception as error:
            raise GatewayRejected('无法核实 Telegram 会话所属账号') from error
        user_id = getattr(user, 'id', None)
        if type(user_id) is not int or user_id <= 0 or account['id'] != f'tg_{user_id}':
            raise GatewayRejected('Telegram 会话与账号不匹配')

    async def _adopt_client(self, account, client, *, guard: Callable[[], bool]):
        """Take an already-authorized QR client; failure retains QR ownership."""
        if self._closed or not guard() or not client.is_connected():
            raise GatewayRejected('扫码连接已失效')
        account = dict(account)
        account_id = str(account['id'])
        slot = self._slots.setdefault(account_id, _Slot())
        generation = slot.generation
        current = asyncio.current_task()
        slot.pending.add(current)
        connection = _Connection(client, generation + 1)
        try:
            # A failed identity check must not evict a working connection.
            await self._verify_owner(account, client)
            self._check_connect(slot, generation, guard)
            if not client.is_connected():
                raise GatewayRejected('扫码连接已失效')
            slot.generation = generation = connection.generation
            for pending in tuple(slot.pending):
                if pending is not current:
                    pending.cancel()
            async with slot.lock:
                self._check_connect(slot, generation, guard)
                await self._drop(slot)
                self._check_connect(slot, generation, guard)
                if not client.is_connected():
                    raise GatewayRejected('扫码连接已失效')
                self._install_handlers(account_id, connection)
                self._check_connect(slot, generation, guard)
                slot.connection = connection
        except BaseException:
            for callback, event in connection.handlers:
                client.remove_event_handler(callback, event)
            raise
        finally:
            slot.pending.discard(current)

    def _peer_id(self, value):
        direct = _canonical_id(value)
        if direct is not None:
            return direct
        try:
            telethon = self._telethon()
            utils = getattr(telethon, 'utils', None) or importlib.import_module('telethon.utils')
            return _canonical_id(utils.get_peer_id(value))
        except (AttributeError, TypeError, ValueError):
            return None

    @staticmethod
    def _dialog_kind(entity, types):
        # A forbidden chat may still be labelled is_group by Telethon.
        if isinstance(entity, types.Chat):
            if not (entity.left or entity.deactivated or entity.migrated_to):
                return 'group'
        elif isinstance(entity, types.Channel) and not (entity.left or entity.monoforum):
            if entity.banned_rights and entity.banned_rights.view_messages:
                return None
            if entity.megagroup or entity.gigagroup:
                return 'group'
            if entity.broadcast:
                return 'channel'
        elif isinstance(entity, types.User) and entity.bot is True and not (entity.deleted or entity.is_self):
            return 'bot'
        return None

    def _dialog_page(self, dialogs):
        telethon = self._telethon()
        items, peers = [], {}
        for dialog in dialogs[:DIALOG_LIMIT]:
            entity = dialog.entity
            kind = self._dialog_kind(entity, telethon.tl.types)
            if not kind or type(entity.id) is not int or entity.id <= 0:
                continue
            try:
                peer = telethon.utils.get_input_peer(entity)
            except TypeError:
                # Partial entities lack a usable access hash.
                continue
            marked = self._peer_id(peer)
            if not marked or marked != _canonical_id(dialog.id) or marked in peers:
                continue
            username = (getattr(entity, 'username', None) or '').strip().lstrip('@')
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,31}', username):
                username = ''
            title = telethon.utils.get_display_name(entity).strip() or username or marked
            items.append(dict(id=marked, title=title, kind=kind, username=username))
            peers[marked] = peer
        total = getattr(dialogs, 'total', len(dialogs))
        return dict(items=items, truncated=max(len(dialogs), total) > DIALOG_LIMIT), peers

    async def _read_dialogs(self, client):
        try:
            dialogs = await client.get_dialogs(limit=DIALOG_LIMIT)
            return self._dialog_page(dialogs)
        except TimeoutError:
            raise
        except Exception as error:
            code = getattr(error, 'code', None)
            if code in (401, 403, 406) or isinstance(error, self._telethon().errors.AuthKeyNotFound):
                raise GatewayRejected('请检查 Telegram 账号的授权和访问权限',
                                      code='dialogs_forbidden', status=403) from None
            if code in (420, 429):
                raise GatewayRejected('Telegram 请求过于频繁，请稍后重试',
                                      code='dialogs_rate_limited', status=429) from None
            raise GatewayRejected('暂时无法读取 Telegram 会话，请稍后重试',
                                  code='dialogs_unavailable', status=502) from None

    def _install_handlers(self, account_id, connection):
        if self.event_handler is None:
            return
        events = self._telethon().events
        for builder, edited in ((events.NewMessage, False), (events.MessageEdited, True)):
            async def handle(event, *, _edited=edited):
                try:
                    self._check_lease(account_id, connection)
                except GatewayRejected:
                    return
                message = getattr(event, 'message', None)
                if message is None:
                    return
                target = self._peer_id(getattr(event, 'chat_id', None))
                if target is None:
                    target = self._peer_id(getattr(message, 'peer_id', None))
                message_id = getattr(message, 'id', None)
                if target is None or not _message_id(message_id):
                    return
                sender = self._peer_id(getattr(event, 'sender_id', None))
                if sender is None:
                    sender = self._peer_id(getattr(message, 'sender_id', None))
                payload = dict(target=target, message_id=message_id, text=message_text(message),
                               buttons=button_labels(message), sender=sender, edited=_edited)
                cached_sender = getattr(event, 'sender', None)
                username = getattr(cached_sender, 'username', None)
                if isinstance(username, str) and username:
                    payload['sender_username'] = username
                is_bot = getattr(cached_sender, 'bot', None)
                if isinstance(is_bot, bool):
                    payload['sender_is_bot'] = is_bot
                reply_to = getattr(message, 'reply_to_msg_id', None)
                if _message_id(reply_to):
                    payload['reply_to_message_id'] = reply_to
                session = connection.packet_inboxes.get(target)
                if session is not None and sender == target and getattr(message, 'out', None) is False:
                    session.receive(message_id, _edited, bool(payload['buttons']), payload['text'])
                for flow in tuple(connection.packet_inboxes.values()):
                    if target == flow.target:
                        flow.receive_group(message, _edited)
                await self.event_handler(account_id, payload)
            event = builder(incoming=True)
            connection.client.add_event_handler(handle, event)
            connection.handlers.append((handle, event))

    async def _resolve(self, account_id, target, *, full=False):
        connection = self._lease(account_id)
        if not isinstance(target, (str, int)) or isinstance(target, bool) or not str(target):
            raise GatewayRejected('目标无效')
        numeric = _canonical_id(target)
        try:
            lookup = connection.client.get_entity if full else connection.client.get_input_entity
            # Bare IDs can collide in the client's in-memory entity cache.
            key = connection.dialog_peers.get(numeric, int(numeric)) if numeric is not None else target
            entity = await lookup(key)
        except Exception as error:
            raise GatewayRejected('无法解析目标，动作未提交') from error
        self._check_lease(account_id, connection)
        # Telethon's cache can return a different peer type for the same bare ID.
        canonical = self._peer_id(entity)
        if canonical in (None, '0') or (numeric is not None and numeric != canonical):
            raise GatewayRejected('无法核实目标类型和编号，动作未提交')
        return connection, entity

    async def resolve_target(self, account_id, target, *, require_bot=False):
        _, entity = await self._resolve(account_id, target, full=True)
        if require_bot:
            if not getattr(entity, 'bot', False):
                raise GatewayRejected('请检查目标是否为有效的 Telegram 机器人')
            return self._bot_id(entity)
        return self._peer_id(entity)

    def packet_session(self, account_id, target, message_id, packet):
        return PacketSession(self, account_id, target, message_id, packet)

    def _callback(self, message, text):
        matches = [button for button in iter_message_buttons(message) if button.text == text]
        if len(matches) != 1:
            raise GatewayRejected('按钮文字必须精确且唯一')
        button = getattr(matches[0], 'button', matches[0])
        if (not isinstance(button, self._telethon().tl.types.KeyboardButtonCallback)
                or not isinstance(button.data, bytes) or getattr(button, 'requires_password', False)):
            raise GatewayRejected('仅允许回调按钮，不操作 URL 或其他按钮')
        return button

    def _bot_id(self, entity):
        bot_id = self._peer_id(entity)
        if (not isinstance(entity, self._telethon().tl.types.User) or getattr(entity, 'bot', None) is not True
                or bot_id is None or int(bot_id) <= 0):
            raise GatewayRejected('关联签到按钮仅支持与真实 Bot 的私聊')
        return bot_id

    def _message_chat(self, message):
        chat = getattr(message, 'chat_id', None)
        return self._peer_id(chat if chat is not None else getattr(message, 'peer_id', None))

    async def read_message_sample(self, account_id, target, source, message_id):
        expected = _canonical_id(target)
        try:
            if expected is None and target.casefold() != source.casefold():
                expected = await self.resolve_target(account_id, target)
            # Resolve public usernames afresh so a reassigned name cannot match a stale peer.
            connection, entity = await self._resolve(account_id, source, full=source.startswith('@'))
        except GatewayRejected:
            raise GatewayRejected('无法找到消息所在对话，请确认任务账号可以访问',
                                  code='message_chat_unavailable', status=422) from None
        peer_id = self._peer_id(entity)
        if expected is not None and peer_id != expected:
            raise GatewayRejected('消息链接与任务的目标对话不一致', code='message_chat_mismatch', status=422)
        try:
            message = await connection.client.get_messages(entity, ids=message_id)
        except Exception as error:
            if getattr(error, 'code', None) in (420, 429):
                raise GatewayRejected('Telegram 请求过于频繁，请稍后重试',
                                      code='message_rate_limited', status=429) from None
            raise GatewayRejected('无法读取原消息，请确认任务账号可以访问这条消息',
                                  code='message_unavailable', status=422) from None
        self._check_lease(account_id, connection)
        if getattr(message, 'id', None) != message_id or self._message_chat(message) != peer_id:
            raise GatewayRejected('原消息可能已删除，或任务账号无权查看',
                                  code='message_unavailable', status=422)
        sender = getattr(message, 'sender', None)
        return dict(text=message_text(message), buttons=button_labels(message),
                    sender=self._peer_id(getattr(message, 'sender_id', None)),
                    sender_username=getattr(sender, 'username', None))

    def _is_bot_reply(self, message, bot_id, command):
        reply_to = getattr(message, 'reply_to_msg_id', None)
        return (getattr(message, 'out', None) is False
                and self._peer_id(getattr(message, 'sender_id', None)) == bot_id
                and self._message_chat(message) == bot_id
                and _message_id(reply_to) and reply_to == command)

    async def find_button_message(self, account_id, target, text, reply_to_message_id):
        if not _message_id(reply_to_message_id) or not isinstance(text, str) or not text:
            raise GatewayRejected('签到点击缺少本次发送消息的明确来源')
        connection, entity = await self._resolve(account_id, target, full=True)
        bot_id = self._bot_id(entity)
        try:
            messages = await connection.client.get_messages(entity, limit=20)
        except Exception as error:
            raise GatewayRejected('无法查询关联签到消息') from error
        self._check_lease(account_id, connection)
        if not isinstance(messages, (list, tuple)) or len(messages) > 20:
            raise GatewayRejected('关联签到消息结果无效')
        candidates = []
        for message in messages:
            if not self._is_bot_reply(message, bot_id, reply_to_message_id):
                continue
            if text not in button_labels(message):
                continue
            self._callback(message, text)
            message_id = getattr(message, 'id', None)
            if not _message_id(message_id) or message_id == reply_to_message_id:
                raise GatewayRejected('关联签到消息编号无效')
            candidates.append(message_id)
        if len(candidates) != 1:
            raise GatewayRejected('没有唯一且明确回复本次发送的签到按钮消息')
        return candidates[0]

    async def _refresh_message(self, account_id, connection, entity, message_id, *, follow_up=False):
        try:
            message = await connection.client.get_messages(entity, ids=message_id)
        except Exception as error:
            raise GatewayRejected('无法刷新原消息，动作未提交') from error
        self._check_lease(account_id, connection)
        if isinstance(message, (list, tuple)):
            message = message[0] if len(message) == 1 else None
        actual_id = getattr(message, 'id', None)
        if not _message_id(actual_id) or actual_id != message_id:
            raise GatewayRejected('原消息不存在或已变化')
        if getattr(message, 'out', None) is not False or self._message_chat(message) != self._peer_id(entity):
            raise GatewayRejected('无法确认原消息来源')
        sender_id = self._peer_id(getattr(message, 'sender_id', None))
        sender = getattr(message, 'sender', None)
        if sender is not None and self._peer_id(sender) != sender_id:
            raise GatewayRejected('原消息的发送者信息不一致')
        if not follow_up:
            current_submission.get().check_match(message, sender_id)
        return message

    async def _rpc(self, action):
        try:
            return await action()
        except asyncio.CancelledError as error:
            # Preserve cancellation for the engine while marking the RPC in doubt.
            raise GatewayUncertain('请求中断，结果不确定，请核对目标。不会自动重发') from error
        except Exception as error:
            raise GatewayUncertain('请求结果不确定，请核对目标；不会自动重发') from error

    async def send(self, account_id, target, text, reply_to=None):
        if not isinstance(text, str) or not text or (reply_to is not None and not _message_id(reply_to)):
            raise GatewayRejected('消息或回复来源无效')
        connection, entity = await self._resolve(account_id, target)
        submission = current_submission.get()
        submission.check_destination(account_id, target, self._peer_id(entity))
        original = submission.event_message_id(reply_to)
        if original is not None:
            await self._refresh_message(account_id, connection, entity, original)
        self._check_lease(account_id, connection)
        result = await self._rpc(lambda: connection.client.send_message(
            entity, text, reply_to=reply_to, parse_mode=None))
        message_id = getattr(result, 'id', None)
        if not _message_id(message_id):
            raise GatewayUncertain('发送接口未返回可核验的消息编号')
        return {'message_id': message_id}

    async def click(self, account_id, target, text, message_id=None):
        # Conservatively refuse source-less sign-in. Never choose the newest
        # similarly named button, even if an earlier event supplied one.
        if not _message_id(message_id) or not isinstance(text, str) or not text:
            raise GatewayRejected('点击需要明确的原消息和按钮文字')
        submission = current_submission.get()
        command = submission.sign_command(message_id)
        connection, entity = await self._resolve(account_id, target, full=command is not None)
        submission.check_destination(account_id, target, self._peer_id(entity))
        submission.event_message_id(message_id)
        bot_id = self._bot_id(entity) if command is not None else None
        message = await self._refresh_message(account_id, connection, entity, message_id)
        if (submission.task or {}).get('kind') == 'monitor':
            require_ordinary_activity(message_text(message))
        if command is not None and not self._is_bot_reply(message, bot_id, command):
            raise GatewayRejected('最新消息不是该 Bot 对本次签到指令的回复')
        button = self._callback(message, text)
        telethon = self._telethon()
        # Bypass MessageButton.click, which can hide callback response timeouts.
        request = telethon.functions.messages.GetBotCallbackAnswerRequest(
            peer=entity, msg_id=message_id, data=button.data)
        self._check_lease(account_id, connection)
        result = await self._rpc(lambda: connection.client(request))
        if result is None:
            raise GatewayUncertain('点击接口未返回可核验的响应')
        return {'message_id': message_id}

    async def delete(self, account_id, target, message_id):
        if not _message_id(message_id):
            raise GatewayRejected('撤回消息来源无效')
        connection, entity = await self._resolve(account_id, target)
        self._check_lease(account_id, connection)
        await self._rpc(lambda: connection.client.delete_messages(entity, [message_id], revoke=True))
