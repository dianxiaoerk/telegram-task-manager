"""Offline transport/QR contract tests. No real Telethon client is constructed."""
import asyncio
import importlib
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from task_manager.gateway import (
    FakeGateway, GatewayRejected, GatewayUncertain, TelethonGateway, submission_guard,
)
from task_manager.models import DomainError
from task_manager.qr import QrManager


class SessionPasswordNeededError(Exception):
    pass


class PasswordHashInvalidError(Exception):
    pass


class User:
    def __init__(self, id=777, bot=True, username='virtual_bot', first_name='虚拟用户'):
        self.id, self.bot, self.username, self.first_name = id, bot, username, first_name


class Peer:
    def __init__(self, id):
        self.id = id


class Callback:
    def __init__(self, text='签到', data=b'virtual-callback'):
        self.text, self.data = text, data


class Url:
    def __init__(self, text='签到'):
        self.text, self.url = text, 'https://example.invalid/'


class EventBuilder:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


class NewMessage(EventBuilder):
    pass


class MessageEdited(EventBuilder):
    pass


class CallbackRequest:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def message(id=81, chat_id=777, sender_id=777, reply_to=501, buttons=None, out=False):
    return types.SimpleNamespace(id=id, chat_id=chat_id, sender_id=sender_id,
                                 reply_to_msg_id=reply_to, out=out, raw_text='测试消息',
                                 buttons=[[Callback()]] if buttons is None else buttons)


class VirtualSession:
    def __init__(self, path):
        self.path = Path(path if str(path).endswith('.session') else str(path) + '.session')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open('a')
        Path(str(self.path) + '-journal').touch()
        self.closes = 0

    def close(self):
        self.closes += 1
        self.handle.close()


class VirtualQr:
    def __init__(self, client):
        self.client = client
        self.url = 'tg://login?token=virtual-test-only'
        self.expires = datetime.now(timezone.utc) + timedelta(seconds=client.plan.get('qr_ttl', 60))
        self.result = asyncio.get_running_loop().create_future()
        self.started, self.cancelled = asyncio.Event(), asyncio.Event()

    async def wait(self):
        self.started.set()
        if self.client.plan.get('password_required'):
            raise SessionPasswordNeededError()
        while True:
            try:
                user = await asyncio.shield(self.result)
                self.client.authorized = True
                return user
            except asyncio.CancelledError:
                self.cancelled.set()
                if not self.client.plan.get('ignore_wait_cancel'):
                    raise

    def finish(self, user=None):
        self.result.set_result(user or self.client.user)


class VirtualClient:
    def __init__(self, session_path, plan, kwargs):
        self.plan, self.kwargs = plan, kwargs
        self.session = VirtualSession(session_path)
        self.connected = False
        self.authorized = plan.get('authorized', True)
        self.user = plan.get('user', User(id=123, bot=False, username='virtual_user'))
        self.entity = plan.get('entity', User())
        self.started, self.cancelled = asyncio.Event(), asyncio.Event()
        self.read_started, self.entity_started = asyncio.Event(), asyncio.Event()
        self.input_started = asyncio.Event()
        self.sign_started, self.send_started = asyncio.Event(), asyncio.Event()
        self.handlers, self.retired = [], []
        self.reads, self.resolves, self.sends, self.requests, self.deletes = [], [], [], [], []
        self.disconnects, self.password_attempts = 0, 0
        self.login = None

    async def _gate(self, name, ignore=False):
        gate = self.plan.get(name)
        if gate is not None:
            while True:
                try:
                    await gate.wait()
                    break
                except asyncio.CancelledError:
                    self.cancelled.set()
                    if not ignore:
                        raise

    async def connect(self):
        self.started.set()
        await self._gate('connect_gate', self.plan.get('ignore_connect_cancel', False))
        if self.plan.get('connect_error'):
            raise OSError('synthetic connection failure')
        self.connected = True

    async def disconnect(self):
        self.disconnects += 1
        await self._gate('disconnect_gate')
        self.connected = False
        if self.plan.get('disconnect_error'):
            raise OSError('synthetic disconnect failure')

    def is_connected(self):
        return self.connected

    async def is_user_authorized(self):
        await asyncio.sleep(0)
        return self.authorized

    def add_event_handler(self, callback, event):
        if self.plan.get('handler_error') and self.handlers:
            raise RuntimeError('synthetic second handler failure')
        self.handlers.append((callback, event))

    def remove_event_handler(self, callback, event):
        item = (callback, event)
        self.retired.append(item)
        if item in self.handlers:
            self.handlers.remove(item)

    async def get_entity(self, target):
        self.resolves.append(('entity', target))
        self.entity_started.set()
        await self._gate('entity_gate', self.plan.get('ignore_entity_cancel', False))
        if self.plan.get('resolve_error'):
            raise ValueError('synthetic missing peer')
        return self.entity

    async def get_input_entity(self, target):
        self.resolves.append(('input', target))
        self.input_started.set()
        await self._gate('input_gate', self.plan.get('ignore_input_cancel', False))
        await asyncio.sleep(0)
        if self.plan.get('resolve_error'):
            raise ValueError('synthetic missing peer')
        return self.entity

    async def get_messages(self, entity, **kwargs):
        self.reads.append(kwargs)
        self.read_started.set()
        await self._gate('read_gate', self.plan.get('ignore_read_cancel', False))
        if self.plan.get('read_error'):
            raise OSError('synthetic read failure')
        return self.plan.get('message', message()) if 'ids' in kwargs else self.plan.get('recent', [])

    async def send_message(self, entity, text, **kwargs):
        self.sends.append((entity, text, kwargs))
        self.send_started.set()
        await self._gate('send_gate')
        if self.plan.get('rpc_error'):
            raise TimeoutError('synthetic response loss, never expose this text')
        return types.SimpleNamespace(id=501)

    async def __call__(self, request):
        self.requests.append(request)
        if self.plan.get('rpc_error'):
            raise TimeoutError('synthetic response loss')
        return None if self.plan.get('empty_callback') else object()

    async def delete_messages(self, entity, ids, **kwargs):
        self.deletes.append((entity, ids, kwargs))
        if self.plan.get('rpc_error'):
            raise TimeoutError('synthetic response loss')

    async def qr_login(self):
        if self.plan.get('qr_error'):
            raise OSError('synthetic QR failure')
        self.login = VirtualQr(self)
        return self.login

    async def sign_in(self, *, password):
        self.password_attempts += 1
        self.sign_started.set()
        await self._gate('password_gate', self.plan.get('ignore_password_cancel', False))
        if password == 'bad':
            raise PasswordHashInvalidError()
        if self.plan.get('password_error'):
            raise OSError('synthetic password RPC failure')
        self.authorized = True
        return self.user

    async def get_me(self):
        await asyncio.sleep(0)
        if self.plan.get('identity_error'):
            raise OSError('synthetic identity failure')
        return self.user


class TelethonHarness:
    def __init__(self):
        self.clients, self.plans = [], []
        self.module = types.ModuleType('telethon')
        self.module.TelegramClient = self.make_client
        self.module.events = types.SimpleNamespace(NewMessage=NewMessage, MessageEdited=MessageEdited)
        self.module.tl = types.SimpleNamespace(types=types.SimpleNamespace(KeyboardButtonCallback=Callback, User=User))
        self.module.functions = types.SimpleNamespace(messages=types.SimpleNamespace(GetBotCallbackAnswerRequest=CallbackRequest))
        self.module.errors = types.SimpleNamespace(SessionPasswordNeededError=SessionPasswordNeededError,
                                                   PasswordHashInvalidError=PasswordHashInvalidError)
        self.module.utils = types.SimpleNamespace(get_peer_id=lambda peer: peer.id)

    def make_client(self, path, api_id, api_hash, **kwargs):
        plan = self.plans.pop(0) if self.plans else {}
        client = VirtualClient(path, plan, kwargs)
        self.clients.append(client)
        return client


class MemoryStore:
    def __init__(self):
        self.accounts = {}
        self.fail_create = False

    def create_account(self, name, username='', mode='demo', account_id=None, session_path=None):
        if self.fail_create:
            raise OSError('synthetic full disk')
        account_id = account_id or uuid4().hex
        if account_id in self.accounts:
            raise DomainError('account_exists', '账号已存在', 409)
        account = dict(id=account_id, name=name, username=username, mode=mode, enabled=True,
                       status='offline', revision=1, session_path=session_path)
        self.accounts[account_id] = account
        return dict(account)

    def get_account(self, id):
        if id not in self.accounts:
            raise DomainError('not_found', '账号不存在', 404)
        return dict(self.accounts[id])

    def set_account_status(self, id, status):
        self.accounts[id]['status'] = status
        return self.get_account(id)

    def delete_account(self, id, revision):
        del self.accounts[id]


class AsyncCase(unittest.IsolatedAsyncioTestCase):
    async def eventually(self, predicate):
        for _ in range(100):
            if predicate():
                return
            await asyncio.sleep(.001)
        self.fail('virtual asynchronous operation did not settle')


class FakeGatewayTests(AsyncCase):
    async def asyncSetUp(self):
        self.gateway = FakeGateway(simulation_delay=0)
        await self.gateway.connect({'id': 'one'})

    async def asyncTearDown(self):
        await self.gateway.close()

    async def test_actions_only_calls_and_correlated_fake_reply(self):
        self.assertEqual(self.gateway.calls, [])
        own = (await self.gateway.send('one', '@bot', '/start'))['message_id']
        related = await self.gateway.find_button_message('one', '@bot', '签到', own)
        self.assertEqual(await self.gateway.find_button_message('one', '@bot', '签到', own), related)
        self.assertNotEqual(related, own)
        self.assertEqual(len(self.gateway.calls), 1)
        await self.gateway.click('one', '@bot', '签到', related)
        await self.gateway.delete('one', '@bot', own)
        self.assertEqual([c['type'] for c in self.gateway.calls], ['send', 'click', 'delete'])
        self.assertEqual(await self.gateway.resolve_target('one', '@bot'), '@bot')

    async def test_fake_source_must_belong_to_current_account_target_and_generation(self):
        own = (await self.gateway.send('one', '@bot', 'hello'))['message_id']
        await self.gateway.connect({'id': 'two'})
        for account, target, source in [('two', '@bot', own), ('one', '@other', own),
                                        ('one', '@bot', None), ('one', '@bot', True), ('one', '@bot', 999)]:
            with self.subTest(account=account, target=target, source=source), self.assertRaises(GatewayRejected):
                await self.gateway.find_button_message(account, target, '签到', source)
        await self.gateway.connect({'id': 'one'})
        with self.assertRaises(GatewayRejected):
            await self.gateway.find_button_message('one', '@bot', '签到', own)

    async def test_delay_rechecks_lease_after_disconnect(self):
        self.gateway.simulation_delay = .02
        task = asyncio.create_task(self.gateway.send('one', '@bot', 'late'))
        await asyncio.sleep(0)
        old = self.gateway.generation('one')
        await self.gateway.disconnect('one')
        with self.assertRaises(GatewayRejected):
            await task
        self.assertGreater(self.gateway.generation('one'), old)
        self.assertEqual(self.gateway.calls, [])

    async def test_missing_message_source_is_rejected(self):
        with self.assertRaises(GatewayRejected):
            await self.gateway.click('one', '@bot', '签到')
        self.assertEqual(self.gateway.calls, [])

    async def test_constructor_and_fake_never_import_telethon(self):
        real_import = importlib.import_module
        def guarded_import(name, *args):
            if name == 'telethon' or name.startswith('telethon.'):
                raise AssertionError('real Telethon import forbidden')
            return real_import(name, *args)
        with tempfile.TemporaryDirectory() as directory, patch('importlib.import_module', side_effect=guarded_import):
            target = Path(directory) / 'not-created'
            gateway = TelethonGateway(1, 'synthetic', target)
            self.assertFalse(target.exists())
            await gateway.close()
            await self.gateway.send('one', '@bot', 'synthetic')

    async def test_submission_guard_rejects_fake_mutations_without_recording_calls(self):
        error = DomainError('configuration_changed', '任务已修改', 409)
        def reject():
            raise error
        for action in (lambda: self.gateway.send('one', '@bot', 'text'),
                       lambda: self.gateway.click('one', '@bot', '签到', 81),
                       lambda: self.gateway.delete('one', '@bot', 501)):
            with submission_guard(reject), self.assertRaises(DomainError) as caught:
                await action()
            self.assertIs(caught.exception, error)
        self.assertEqual(self.gateway.calls, [])
        await self.gateway.send('one', '@bot', 'unguarded')
        self.assertEqual(len(self.gateway.calls), 1)

    async def test_submission_guard_restores_nested_scope_after_exception(self):
        checked = []
        error = DomainError('configuration_changed', '内部任务已修改', 409)
        def outer():
            checked.append('outer')
        def inner():
            checked.append('inner')
            raise error
        with submission_guard(outer):
            await self.gateway.send('one', '@bot', 'outer')
            with self.assertRaises(DomainError) as caught:
                with submission_guard(inner):
                    await self.gateway.click('one', '@bot', '签到', 81)
            self.assertIs(caught.exception, error)
            await self.gateway.delete('one', '@bot', 501)
        await self.gateway.send('one', '@bot', 'unguarded')
        self.assertEqual(checked, ['outer', 'inner', 'outer'])
        self.assertEqual([call['type'] for call in self.gateway.calls], ['send', 'delete', 'send'])

    async def test_submission_guards_are_isolated_between_concurrent_tasks(self):
        checked = []
        async def guarded_send(label):
            with submission_guard(lambda: checked.append((label, asyncio.current_task().get_name()))):
                return await self.gateway.send('one', '@bot', label)
        tasks = [asyncio.create_task(guarded_send(label), name=label) for label in ('first', 'second')]
        await asyncio.gather(*tasks)
        await self.gateway.send('one', '@bot', 'outside')
        self.assertEqual(sorted(checked), [('first', 'first'), ('second', 'second')])
        self.assertEqual(len(self.gateway.calls), 3)


class TelethonGatewayTests(AsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name)
        self.harness = TelethonHarness()
        self.modules = patch.dict(sys.modules, {'telethon': self.harness.module})
        self.modules.start()
        self.received = []
        async def handler(account_id, event):
            self.received.append((account_id, event))
        self.gateway = TelethonGateway(1, 'virtual-secret', self.directory / 'sessions', handler)

    async def asyncTearDown(self):
        await self.gateway.close()
        self.modules.stop()
        self.tmp.cleanup()

    async def connected(self, **plan):
        self.harness.plans.append(plan)
        await self.gateway.connect({'id': 'one'})
        return self.harness.clients[-1]

    def live_account(self):
        path = self.gateway.session_dir / 'qr-virtual1' / 'login.session'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'virtual session')
        return dict(id='tg_123', mode='live', session_path=str(path))

    async def test_live_connect_verifies_session_owner_before_publication(self):
        account = self.live_account()
        await self.gateway.connect(account)
        self.assertTrue(self.gateway.is_connected('tg_123'))
        self.assertEqual(self.harness.clients[-1].session.path, Path(account['session_path']))
        for plan in ({'user': User(456)}, {'user': User('123')}, {'user': User(True)},
                     {'user': None}, {'identity_error': True}):
            with self.subTest(plan=plan):
                self.harness.plans.append(plan)
                with self.assertRaises(GatewayRejected):
                    await self.gateway.connect(account)
                client = self.harness.clients[-1]
                self.assertFalse(self.gateway.is_connected('tg_123'))
                self.assertFalse(client.handlers)
                self.assertEqual((client.disconnects, client.session.closes), (1, 1))
                with self.assertRaises(GatewayRejected):
                    await self.gateway.send('tg_123', '777', '禁止发送')
                self.assertFalse(client.sends)

    async def test_live_or_explicit_session_never_opens_an_unsafe_or_missing_file(self):
        outside = self.directory / 'outside.session'
        outside.write_text('untouched')
        missing = self.gateway.session_dir / 'missing.session'
        empty = self.live_account()
        Path(empty['session_path']).write_bytes(b'')
        accounts = [dict(id='tg_123', mode='live'), dict(id='one', session_path=str(outside)),
                    dict(id='tg_123', mode='live', session_path=str(missing)), empty]
        for account in accounts:
            with self.subTest(account=account), self.assertRaises(GatewayRejected):
                await self.gateway.connect(account)
        self.assertFalse(self.harness.clients)
        self.assertFalse(missing.exists())
        self.assertEqual(outside.read_text(), 'untouched')

    async def test_live_connect_opens_only_the_restored_local_session(self):
        account = self.live_account()
        local = Path(account['session_path'])
        source = self.directory / 'other' / 'sessions' / 'qr-virtual1' / 'login.session'
        await self.gateway.connect(dict(account, session_path=str(source)))
        self.assertEqual(self.harness.clients[-1].session.path, local)
        self.assertFalse(source.exists())

    async def test_live_session_io_failure_never_constructs_a_client(self):
        account = self.live_account()
        with patch.object(Path, 'stat', side_effect=OSError('synthetic access failure')):
            with self.assertRaises(GatewayRejected):
                await self.gateway.connect(account)
        self.assertFalse(self.harness.clients)

    async def test_qr_adoption_checks_live_owner_and_retains_qr_ownership_on_mismatch(self):
        account = self.live_account()
        client = self.gateway._new_qr_client(Path(account['session_path']))
        await client.connect()
        client.user = User(456)
        try:
            with self.assertRaises(GatewayRejected):
                await self.gateway._adopt_client(account, client, guard=lambda: True)
            self.assertFalse(self.gateway.is_connected('tg_123'))
            self.assertTrue(client.is_connected())
            self.assertFalse(client.handlers)
        finally:
            await client.disconnect()
            client.session.close()

    async def test_invalid_qr_adoption_leaves_existing_connection_intact(self):
        account = self.live_account()
        await self.gateway.connect(account)
        existing = self.harness.clients[-1]
        incoming = self.gateway._new_qr_client(self.gateway.session_dir / 'qr-new' / 'login.session')
        await incoming.connect()
        incoming.plan['identity_error'] = True
        try:
            with self.assertRaises(GatewayRejected):
                await self.gateway._adopt_client(dict(account, session_path=str(incoming.session.path)),
                                                 incoming, guard=lambda: True)
            self.assertTrue(self.gateway.is_connected('tg_123'))
            self.assertEqual(existing.disconnects, 0)
            self.assertFalse(incoming.handlers)
            self.assertTrue(incoming.connected)
        finally:
            await incoming.disconnect()
            incoming.session.close()

    async def test_disconnect_during_qr_identity_read_prevents_late_adoption(self):
        account = self.live_account()
        client = self.gateway._new_qr_client(Path(account['session_path']))
        await client.connect()
        entered = asyncio.Event()

        async def slow_get_me():
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return client.user

        with patch.object(client, 'get_me', slow_get_me):
            adopting = asyncio.create_task(self.gateway._adopt_client(account, client, guard=lambda: True))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                await asyncio.wait_for(self.gateway.disconnect('tg_123'), 1)
                with self.assertRaises((asyncio.CancelledError, GatewayRejected)):
                    await asyncio.wait_for(adopting, 1)
                self.assertFalse(self.gateway.is_connected('tg_123'))
                self.assertTrue(client.connected)
                self.assertFalse(client.handlers)
            finally:
                adopting.cancel()
                await asyncio.gather(adopting, return_exceptions=True)
                await client.disconnect()
                client.session.close()

    async def test_unauthorized_and_partial_connect_are_closed(self):
        for plan in ({'authorized': False}, {'connect_error': True}, {'handler_error': True}):
            with self.subTest(plan=plan):
                self.harness.plans.append(plan)
                with self.assertRaises((GatewayRejected, OSError, RuntimeError)):
                    await self.gateway.connect({'id': 'one'})
                client = self.harness.clients[-1]
                self.assertEqual(client.disconnects, 1)
                self.assertEqual(client.session.closes, 1)
                self.assertTrue(client.session.handle.closed)
                self.assertFalse(client.handlers)
                self.assertFalse(self.gateway.is_connected('one'))

    async def test_disconnect_cancels_ignored_cancellation_without_late_resurrection(self):
        gate = asyncio.Event()
        self.harness.plans.append(dict(connect_gate=gate, ignore_connect_cancel=True))
        connecting = asyncio.create_task(self.gateway.connect({'id': 'one'}))
        await self.eventually(lambda: bool(self.harness.clients))
        client = self.harness.clients[0]
        await client.started.wait()
        disconnecting = asyncio.create_task(self.gateway.disconnect('one'))
        await client.cancelled.wait()
        self.assertFalse(self.gateway.is_connected('one'))
        gate.set()
        result = await asyncio.gather(connecting, disconnecting, return_exceptions=True)
        self.assertIsInstance(result[0], (asyncio.CancelledError, GatewayRejected))
        self.assertIsNone(result[1])
        self.assertFalse(client.connected)
        self.assertEqual(client.session.closes, 1)

    async def test_concurrent_connect_is_serial_and_only_new_generation_survives(self):
        gate = asyncio.Event()
        self.harness.plans.extend([dict(connect_gate=gate, ignore_connect_cancel=True), {}])
        first = asyncio.create_task(self.gateway.connect({'id': 'one'}))
        await self.eventually(lambda: len(self.harness.clients) == 1)
        old = self.harness.clients[0]
        await old.started.wait()
        second = asyncio.create_task(self.gateway.connect({'id': 'one'}))
        await old.cancelled.wait()
        self.assertEqual(len(self.harness.clients), 1)
        gate.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        self.assertIsNone(results[1])
        self.assertEqual(self.gateway.generation('one'), 2)
        self.assertFalse(old.connected)
        self.assertEqual(sum(c.connected for c in self.harness.clients), 1)
        self.assertTrue(self.gateway.is_connected('one'))

    async def test_different_accounts_connect_independently(self):
        a, b = asyncio.Event(), asyncio.Event()
        self.harness.plans.extend([{'connect_gate': a}, {'connect_gate': b}])
        tasks = [asyncio.create_task(self.gateway.connect({'id': id})) for id in ('one', 'two')]
        await self.eventually(lambda: len(self.harness.clients) == 2)
        self.assertTrue(all(c.started.is_set() for c in self.harness.clients))
        a.set()
        b.set()
        await asyncio.gather(*tasks)
        self.assertTrue(all(self.gateway.is_connected(id) for id in ('one', 'two')))

    async def test_close_is_idempotent_and_finishes_resource_pairs(self):
        client = await self.connected()
        await asyncio.gather(self.gateway.close(), self.gateway.close())
        self.assertEqual((client.disconnects, client.session.closes), (1, 1))
        self.assertFalse(client.handlers)
        with self.assertRaises(GatewayRejected):
            await self.gateway.connect({'id': 'one'})

    async def test_action_rpc_failure_is_uncertain_and_not_retried(self):
        client = await self.connected(rpc_error=True)
        for action in (lambda: self.gateway.send('one', '@bot', 'text'),
                       lambda: self.gateway.click('one', '@bot', '签到', 81),
                       lambda: self.gateway.delete('one', '@bot', 501)):
            with self.assertRaises(GatewayUncertain) as caught:
                await action()
            self.assertNotIn('synthetic response', str(caught.exception))
        self.assertEqual((len(client.sends), len(client.requests), len(client.deletes)), (1, 1, 1))
        self.assertEqual(client.kwargs['request_retries'], 0)
        self.assertEqual(client.kwargs['flood_sleep_threshold'], 0)

    async def test_inflight_send_cancellation_is_uncertain(self):
        client = await self.connected(send_gate=asyncio.Event())
        task = asyncio.create_task(self.gateway.send('one', '@bot', 'text'))
        await client.send_started.wait()
        task.cancel()
        with self.assertRaises(GatewayUncertain) as caught:
            await task
        self.assertIsInstance(caught.exception.__cause__, asyncio.CancelledError)
        self.assertGreater(task.cancelling(), 0)
        self.assertEqual(len(client.sends), 1)

    async def test_send_returns_id_and_keeps_text_literal(self):
        client = await self.connected()
        self.assertEqual(await self.gateway.send('one', '@bot', '**literal**', reply_to=80), {'message_id': 501})
        self.assertEqual(client.sends[0][2], {'reply_to': 80, 'parse_mode': None})

    async def test_refresh_exact_original_callback_before_click(self):
        client = await self.connected()
        result = await self.gateway.click('one', '@bot', '签到', 81)
        self.assertEqual(result, {'message_id': 81})
        self.assertEqual(client.reads, [{'ids': 81}])
        self.assertEqual(client.requests[0].msg_id, 81)
        self.assertEqual(client.requests[0].data, b'virtual-callback')

    async def test_url_ambiguous_fuzzy_deleted_and_wrong_chat_never_click(self):
        cases = [message(buttons=[[Url()]]), message(buttons=[[Callback(), Callback()]]),
                 message(buttons=[[Callback('立即签到')]]), message(buttons=[[Callback(), Url()]]),
                 message(chat_id=888), message(id=82), None]
        client = await self.connected()
        for source in cases:
            client.plan['message'] = source
            with self.subTest(source=source), self.assertRaises(GatewayRejected):
                await self.gateway.click('one', '@bot', '签到', 81)
        self.assertEqual(client.requests, [])

    async def test_no_message_id_never_reads_or_clicks(self):
        client = await self.connected()
        with self.assertRaises(GatewayRejected):
            await self.gateway.click('one', '@bot', '签到')
        self.assertEqual(client.reads, [])
        self.assertEqual(client.requests, [])

    async def test_read_failure_is_proven_rejected(self):
        client = await self.connected(read_error=True)
        with self.assertRaises(GatewayRejected):
            await self.gateway.click('one', '@bot', '签到', 81)
        self.assertFalse(client.requests)

    async def test_refresh_rechecks_generation_before_rpc(self):
        gate = asyncio.Event()
        client = await self.connected(read_gate=gate)
        task = asyncio.create_task(self.gateway.click('one', '@bot', '签到', 81))
        await client.read_started.wait()
        await self.gateway.disconnect('one')
        gate.set()
        with self.assertRaises(GatewayRejected):
            await task
        self.assertEqual(client.requests, [])

    async def test_cancel_swallowed_by_input_resolution_never_submits_mutation(self):
        for action in ('send', 'click', 'delete'):
            with self.subTest(action=action):
                gate = asyncio.Event()
                client = await self.connected(input_gate=gate, ignore_input_cancel=True)
                arguments = ('one', '@bot', 501) if action == 'delete' else ('one', '@bot', 'text')
                if action == 'click':
                    arguments = ('one', '@bot', '签到', 81)
                task = asyncio.create_task(getattr(self.gateway, action)(*arguments))
                await asyncio.wait_for(client.input_started.wait(), timeout=1)
                task.cancel()
                await asyncio.wait_for(client.cancelled.wait(), timeout=1)
                gate.set()
                results = await asyncio.gather(task, return_exceptions=True)
                self.assertFalse(client.sends or client.requests or client.deletes)
                self.assertEqual(client.reads, [])
                self.assertIsInstance(results[0], asyncio.CancelledError)

    async def test_cancel_swallowed_by_original_refresh_never_clicks(self):
        gate = asyncio.Event()
        client = await self.connected(read_gate=gate, ignore_read_cancel=True)
        task = asyncio.create_task(self.gateway.click('one', '@bot', '签到', 81))
        await asyncio.wait_for(client.read_started.wait(), timeout=1)
        task.cancel()
        await asyncio.wait_for(client.cancelled.wait(), timeout=1)
        gate.set()
        results = await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(client.sends or client.requests or client.deletes)
        self.assertIsInstance(results[0], asyncio.CancelledError)

    async def test_submission_guard_rechecks_changed_configuration_after_resolving(self):
        for action in ('send', 'click', 'delete'):
            with self.subTest(action=action):
                gate = asyncio.Event()
                client = await self.connected(input_gate=gate)
                valid = True
                error = DomainError('configuration_changed', '解析期间任务已修改', 409)
                def guard():
                    if not valid:
                        raise error
                    return {'revision': 1}
                async def guarded_action():
                    with submission_guard(guard):
                        if action == 'send':
                            return await self.gateway.send('one', '@bot', 'text')
                        if action == 'click':
                            return await self.gateway.click('one', '@bot', '签到', 81)
                        return await self.gateway.delete('one', '@bot', 501)
                task = asyncio.create_task(guarded_action())
                await asyncio.wait_for(client.input_started.wait(), timeout=1)
                valid = False
                gate.set()
                results = await asyncio.gather(task, return_exceptions=True)
                self.assertIs(results[0], error)
                self.assertFalse(client.reads or client.sends or client.requests or client.deletes)

    async def test_submission_guard_rechecks_changed_configuration_after_original_refresh(self):
        gate = asyncio.Event()
        client = await self.connected(read_gate=gate)
        valid = True
        error = DomainError('configuration_changed', '刷新期间任务已停用', 409)
        def guard():
            if not valid:
                raise error
        async def guarded_click():
            with submission_guard(guard):
                return await self.gateway.click('one', '@bot', '签到', 81)
        task = asyncio.create_task(guarded_click())
        await asyncio.wait_for(client.read_started.wait(), timeout=1)
        valid = False
        gate.set()
        results = await asyncio.gather(task, return_exceptions=True)
        self.assertIs(results[0], error)
        self.assertFalse(client.sends or client.requests or client.deletes)
        self.assertEqual(client.reads, [{'ids': 81}])
        # The failed guard belongs to the completed action's context only.
        await self.gateway.click('one', '@bot', '签到', 81)
        self.assertEqual(len(client.requests), 1)

    async def test_submission_guard_does_not_override_success_after_rpc_started(self):
        gate = asyncio.Event()
        client = await self.connected(send_gate=gate)
        valid = True
        def guard():
            if not valid:
                raise DomainError('configuration_changed', '提交后配置已修改', 409)
        async def guarded_send():
            with submission_guard(guard):
                return await self.gateway.send('one', '@bot', 'text')
        task = asyncio.create_task(guarded_send())
        await asyncio.wait_for(client.send_started.wait(), timeout=1)
        valid = False
        gate.set()
        self.assertEqual(await task, {'message_id': 501})
        self.assertEqual(len(client.sends), 1)

    async def test_sign_callback_target_requires_private_bot_before_saving(self):
        client = await self.connected(entity=User(777))
        self.assertEqual(await self.gateway.resolve_target('one', '@sign_bot', require_bot=True), '777')
        for peer in (User(222, bot=False), Peer(-333)):
            client.entity = peer
            with self.assertRaises(GatewayRejected):
                await self.gateway.resolve_target('one', '@some_target', require_bot=True)
        self.assertFalse(client.reads or client.sends or client.requests)

    async def test_resolve_target_returns_canonical_id_with_no_message_reads(self):
        client = await self.connected(entity=Peer(-10012345))
        self.assertEqual(await self.gateway.resolve_target('one', '@channel'), '-10012345')
        self.assertEqual(client.resolves, [('entity', '@channel')])
        self.assertFalse(client.reads or client.sends or client.requests)

    async def test_cache_collision_with_same_bare_id_cannot_redirect_any_action(self):
        client = await self.connected(entity=User(777), recent=[message()])
        for target in ('-1000000000777', -777, '778'):
            for action, args in [('resolve_target', ()), ('find_button_message', ('签到', 501)),
                                 ('send', ('内容',)), ('click', ('签到', 81)), ('delete', (501,))]:
                with self.subTest(target=target, action=action), self.assertRaises(GatewayRejected):
                    await getattr(self.gateway, action)('one', target, *args)
        self.assertFalse(client.reads or client.sends or client.requests or client.deletes)

    async def test_correct_marked_channel_id_remains_usable(self):
        channel = -1000000000777
        client = await self.connected(entity=Peer(channel), message=message(chat_id=channel))
        self.assertEqual(await self.gateway.resolve_target('one', str(channel)), str(channel))
        await self.gateway.send('one', channel, '内容')
        await self.gateway.click('one', str(channel), '签到', 81)
        await self.gateway.delete('one', str(channel), 501)
        self.assertEqual((len(client.sends), len(client.requests), len(client.deletes)), (1, 1, 1))

    async def test_resolve_target_rechecks_lease(self):
        gate = asyncio.Event()
        client = await self.connected(entity_gate=gate)
        task = asyncio.create_task(self.gateway.resolve_target('one', '@bot'))
        await client.entity_started.wait()
        await self.gateway.disconnect('one')
        gate.set()
        with self.assertRaises(GatewayRejected):
            await task

    async def test_cancel_swallowed_by_get_entity_never_returns_resolved_target(self):
        gate = asyncio.Event()
        client = await self.connected(entity_gate=gate, ignore_entity_cancel=True)
        task = asyncio.create_task(self.gateway.resolve_target('one', '@bot'))
        await asyncio.wait_for(client.entity_started.wait(), timeout=1)
        task.cancel()
        await asyncio.wait_for(client.cancelled.wait(), timeout=1)
        gate.set()
        results = await asyncio.gather(task, return_exceptions=True)
        self.assertIsInstance(results[0], asyncio.CancelledError)
        self.assertFalse(client.reads or client.sends or client.requests or client.deletes)

    async def test_find_button_requires_unique_explicit_bot_reply_and_is_read_only(self):
        client = await self.connected(recent=[message(reply_to=500), message(id=82, reply_to=501),
                                               message(id=83, sender_id=888), message(id=84, out=True)])
        self.assertEqual(await self.gateway.find_button_message('one', '@bot', '签到', 501), 82)
        self.assertEqual(client.reads, [{'limit': 20}])
        self.assertFalse(client.requests or client.sends or client.deletes)

    async def test_find_button_rejects_ambiguity_missing_source_or_wrong_origin(self):
        client = await self.connected()
        cases = [[], [message(reply_to=None)], [message(sender_id=888)], [message(chat_id=888)],
                 [message(out=True)], [message(buttons=[[Callback('签到成功')]])],
                 [message(), message(id=82)], [message(buttons=[[Callback(), Callback()]])],
                 [message(buttons=[[Url()]])]]
        for recent in cases:
            client.plan['recent'] = recent
            with self.subTest(recent=recent), self.assertRaises(GatewayRejected):
                await self.gateway.find_button_message('one', '@bot', '签到', 501)
        self.assertFalse(client.requests)
        for own in (None, 0, -1, True):
            with self.subTest(own=own), self.assertRaises(GatewayRejected):
                await self.gateway.find_button_message('one', '@bot', '签到', own)

    async def test_find_button_rejects_groups_and_human_private_chats(self):
        client = await self.connected(recent=[message()])
        for entity in (Peer(-100777), User(bot=False)):
            client.entity = entity
            with self.assertRaises(GatewayRejected):
                await self.gateway.find_button_message('one', '@bot', '签到', 501)
        self.assertEqual(client.reads, [])

    async def test_find_button_rechecks_lease_after_recent_read(self):
        gate = asyncio.Event()
        client = await self.connected(recent=[message()], read_gate=gate)
        task = asyncio.create_task(self.gateway.find_button_message('one', '@bot', '签到', 501))
        await client.read_started.wait()
        await self.gateway.disconnect('one')
        gate.set()
        with self.assertRaises(GatewayRejected):
            await task
        self.assertFalse(client.requests)

    async def test_cancel_swallowed_by_recent_read_never_returns_button_source(self):
        gate = asyncio.Event()
        client = await self.connected(recent=[message()], read_gate=gate, ignore_read_cancel=True)
        task = asyncio.create_task(self.gateway.find_button_message('one', '@bot', '签到', 501))
        await asyncio.wait_for(client.read_started.wait(), timeout=1)
        task.cancel()
        await asyncio.wait_for(client.cancelled.wait(), timeout=1)
        gate.set()
        results = await asyncio.gather(task, return_exceptions=True)
        self.assertIsInstance(results[0], asyncio.CancelledError)
        self.assertFalse(client.sends or client.requests or client.deletes)

    async def test_events_are_canonical_dicts_account_scoped_and_edited(self):
        first = await self.connected()
        await self.gateway.connect({'id': 'two'})
        second = self.harness.clients[-1]
        event = types.SimpleNamespace(chat_id=-100123, sender_id=777, sender=User(),
                                      message=message(chat_id=-100123))
        for client in (first, second):
            for callback, builder in client.handlers:
                self.assertTrue(builder.kwargs['incoming'])
                await callback(event)
        self.assertEqual([account for account, _ in self.received], ['one', 'one', 'two', 'two'])
        payloads = [payload for _, payload in self.received]
        self.assertEqual([p['edited'] for p in payloads], [False, True, False, True])
        self.assertTrue(all(p['target'] == '-100123' and p['sender'] == '777' for p in payloads))
        self.assertEqual(payloads[0]['buttons'], ['签到'])
        self.assertEqual(payloads[0]['sender_username'], 'virtual_bot')
        self.assertTrue(payloads[0]['sender_is_bot'])
        self.assertEqual(payloads[0]['reply_to_message_id'], 501)
        retired = list(first.handlers)
        await self.gateway.disconnect('one')
        for callback, builder in retired:
            await callback(event)
        self.assertEqual(len(self.received), 4)


class QrDemoTests(AsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MemoryStore()
        self.gateway = FakeGateway(simulation_delay=0)
        self.manager = QrManager(self.store, self.gateway, Path(self.tmp.name) / 'sessions')
        self.manager.DEMO_DELAY = 0

    async def asyncTearDown(self):
        await self.manager.close()
        await self.gateway.close()
        self.tmp.cleanup()

    async def test_demo_completes_only_on_get_and_never_exposes_real_url(self):
        view = await self.manager.create('owner')
        self.assertEqual(view['status'], 'waiting')
        self.assertNotIn('url', view)
        await asyncio.sleep(.005)
        self.assertEqual(self.store.accounts, {})
        self.assertFalse(self.manager.session_dir.exists())
        first, second = await asyncio.gather(*(self.manager.get('owner', view['id']) for _ in range(2)))
        self.assertEqual(first, second)
        self.assertEqual(first['status'], 'connected')
        self.assertEqual(len(self.store.accounts), 1)
        self.assertTrue(self.gateway.is_connected(first['account_id']))
        self.assertEqual(self.gateway.calls, [])
        self.assertNotIn('url', first)

    async def test_all_operations_reject_other_owners_without_mutation(self):
        view = await self.manager.create('alice')
        for action in (lambda: self.manager.get('bob', view['id']),
                       lambda: self.manager.password('bob', view['id'], 'secret'),
                       lambda: self.manager.cancel('bob', view['id'])):
            with self.assertRaises(DomainError) as caught:
                await action()
            self.assertEqual(caught.exception.status, 404)
        self.assertEqual(self.manager._challenges[view['id']].status, 'waiting')
        self.assertFalse(self.store.accounts)

    async def test_new_challenge_cancels_previous_and_close_prevents_completion(self):
        first = await self.manager.create('owner')
        second = await self.manager.create('owner')
        self.assertEqual((await self.manager.get('owner', first['id']))['status'], 'cancelled')
        await self.manager.cancel_owner('owner')
        self.assertEqual((await self.manager.get('owner', second['id']))['status'], 'cancelled')
        self.assertFalse(self.store.accounts)
        await self.manager.close()
        await self.manager.close()
        with self.assertRaises(DomainError):
            await self.manager.create('owner')

    async def test_expired_demo_does_not_create_account(self):
        view = await self.manager.create('owner')
        self.manager._challenges[view['id']].expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.assertEqual((await self.manager.get('owner', view['id']))['status'], 'expired')
        self.assertFalse(self.store.accounts)

    async def test_abandoned_demo_expires_without_poll_or_account_creation(self):
        self.manager.LIFETIME = .01
        view = await self.manager.create('owner')
        await self.eventually(lambda: self.manager._challenges[view['id']].status == 'expired')
        await self.eventually(lambda: not self.manager._challenges[view['id']].reserved)
        self.assertFalse(self.store.accounts)

    async def test_active_capacity_and_terminal_record_bounds(self):
        self.manager.MAX_ACTIVE_CHALLENGES = 2
        self.manager.MAX_CHALLENGES = 3
        a = await self.manager.create('a')
        await self.manager.create('b')
        with self.assertRaises(DomainError) as caught:
            await self.manager.create('c')
        self.assertEqual(caught.exception.status, 429)
        await self.manager.cancel('a', a['id'])
        for n in range(6):
            current = await self.manager.create('temporary')
            await self.manager.cancel('temporary', current['id'])
            self.assertLessEqual(len(self.manager._challenges), 3)
        self.manager.TERMINAL_TTL = 0
        self.manager._prune()
        self.assertEqual(len(self.manager._challenges), 1)
        self.assertEqual(set(self.manager._owners), {'b'})

    async def test_completed_account_survives_cancel_owner_and_manager_close(self):
        view = await self.manager.create('owner')
        connected = await self.manager.get('owner', view['id'])
        account_id = connected['account_id']
        await self.manager.cancel('owner', view['id'])
        await self.manager.cancel_owner('owner')
        await self.manager.close()
        self.assertIn(account_id, self.store.accounts)
        self.assertTrue(self.gateway.is_connected(account_id))

    async def test_revoked_owner_cannot_create_but_can_be_cancelled(self):
        view = await self.manager.create('owner')
        self.manager.owner_valid = lambda owner: False
        with self.assertRaises(DomainError) as caught:
            await self.manager.create('owner')
        self.assertEqual(caught.exception.status, 403)
        await self.manager.cancel_owner('owner')
        self.assertEqual((await self.manager.get('owner', view['id']))['status'], 'cancelled')
        self.assertFalse(self.store.accounts)


class QrLiveTests(AsyncCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.directory = Path(self.tmp.name)
        self.harness = TelethonHarness()
        self.modules = patch.dict(sys.modules, {'telethon': self.harness.module})
        self.modules.start()
        self.store = MemoryStore()
        self.gateway = TelethonGateway(1, 'virtual-secret', self.directory / 'accounts', event_handler=self.ignore_event)
        self.manager = QrManager(self.store, self.gateway, self.directory / 'qr', mode='live')

    async def ignore_event(self, account_id, event):
        pass

    async def asyncTearDown(self):
        await self.manager.close()
        await self.gateway.close()
        self.modules.stop()
        self.tmp.cleanup()

    async def create(self, owner='owner', **plan):
        self.harness.plans.append(dict(authorized=False, **plan))
        view = await self.manager.create(owner)
        return view, self.harness.clients[-1]

    async def wait_status(self, id, status):
        await self.eventually(lambda: self.manager._challenges[id].status == status)
        return await self.manager.get(self.manager._challenges[id].owner, id)

    async def test_live_wait_adopts_same_client_and_stable_identity(self):
        view, client = await self.create()
        self.assertEqual(view['status'], 'waiting')
        self.assertTrue(client.login.started.is_set())
        self.assertTrue(view['url'].startswith('tg://login?'))
        client.login.finish()
        result = await self.wait_status(view['id'], 'connected')
        self.assertEqual(result['account_id'], 'tg_123')
        self.assertTrue(self.gateway.is_connected('tg_123'))
        self.assertEqual(len(self.harness.clients), 1)
        self.assertEqual(len(client.handlers), 2)
        stored_path = Path(self.store.get_account('tg_123')['session_path'])
        self.assertTrue(stored_path.exists())
        self.assertEqual(stored_path.parent.parent, self.directory / 'qr')
        await self.manager.close()
        self.assertEqual(client.disconnects, 0)
        self.assertTrue(stored_path.exists())
        await self.gateway.close()
        self.assertEqual((client.disconnects, client.session.closes), (1, 1))
        self.assertTrue(stored_path.exists())

    async def test_cancel_removes_only_this_challenges_session(self):
        existing = self.directory / 'accounts' / 'existing.session'
        existing.parent.mkdir()
        existing.write_text('synthetic existing session')
        view, client = await self.create()
        owned_directory = client.session.path.parent
        await self.manager.cancel('owner', view['id'])
        self.assertEqual((await self.manager.get('owner', view['id']))['status'], 'cancelled')
        self.assertFalse(owned_directory.exists())
        self.assertEqual(existing.read_text(), 'synthetic existing session')
        self.assertEqual((client.disconnects, client.session.closes), (1, 1))
        self.assertFalse(self.store.accounts)

    async def test_late_wait_after_cancel_never_creates_account_or_resurrects(self):
        view, client = await self.create(ignore_wait_cancel=True)
        cancel = asyncio.create_task(self.manager.cancel('owner', view['id']))
        await client.login.cancelled.wait()
        client.login.finish()
        await cancel
        self.assertFalse(self.store.accounts)
        self.assertFalse(client.connected)
        self.assertFalse(client.session.path.parent.exists())
        self.assertEqual((await self.manager.get('owner', view['id']))['status'], 'cancelled')

    async def test_logout_revokes_late_wait_without_touching_other_owner(self):
        first, old = await self.create('alice', ignore_wait_cancel=True)
        second, other = await self.create('bob', user=User(id=456, bot=False))
        logout = asyncio.create_task(self.manager.cancel_owner('alice'))
        await old.login.cancelled.wait()
        old.login.finish()
        await logout
        self.assertFalse(self.store.accounts)
        self.assertEqual((await self.manager.get('alice', first['id']))['status'], 'cancelled')
        self.assertEqual((await self.manager.get('bob', second['id']))['status'], 'waiting')
        other.login.finish()
        self.assertEqual((await self.wait_status(second['id'], 'connected'))['account_id'], 'tg_456')

    async def test_replacement_cleans_old_wait_before_publishing_new_challenge(self):
        first, old = await self.create(ignore_wait_cancel=True)
        self.harness.plans.append({'authorized': False})
        creating = asyncio.create_task(self.manager.create('owner'))
        await old.login.cancelled.wait()
        old.login.finish()
        second = await creating
        self.assertEqual(second['status'], 'waiting')
        self.assertEqual((await self.manager.get('owner', first['id']))['status'], 'cancelled')
        self.assertFalse(self.store.accounts)
        self.assertFalse(old.session.path.parent.exists())

    async def test_password_wrong_then_success_and_concurrent_posts_are_serial(self):
        view, client = await self.create(password_required=True)
        await self.wait_status(view['id'], 'password')
        wrong = await self.manager.password('owner', view['id'], 'bad')
        self.assertEqual(wrong['status'], 'password')
        self.assertNotIn('url', wrong)
        first, second = await asyncio.gather(*(self.manager.password('owner', view['id'], 'correct') for _ in range(2)))
        self.assertEqual(first, second)
        self.assertEqual(first['status'], 'connected')
        self.assertEqual(client.password_attempts, 2)
        self.assertEqual(len(self.store.accounts), 1)

    async def test_password_attempts_are_bounded_and_session_released(self):
        view, client = await self.create(password_required=True)
        await self.wait_status(view['id'], 'password')
        for _ in range(5):
            result = await self.manager.password('owner', view['id'], 'bad')
        self.assertEqual(result['status'], 'error')
        self.assertIn('次数达到上限', result['message'])
        again = await self.manager.password('owner', view['id'], 'correct')
        self.assertEqual(again['status'], 'error')
        self.assertEqual(client.password_attempts, 5)
        self.assertFalse(client.connected)
        self.assertFalse(client.session.path.parent.exists())
        self.assertFalse(self.store.accounts)

    async def test_cancelling_late_password_does_not_import_identity(self):
        gate = asyncio.Event()
        view, client = await self.create(password_required=True, password_gate=gate, ignore_password_cancel=True)
        await self.wait_status(view['id'], 'password')
        password = asyncio.create_task(self.manager.password('owner', view['id'], 'correct'))
        await client.sign_started.wait()
        cancel = asyncio.create_task(self.manager.cancel('owner', view['id']))
        await client.cancelled.wait()
        gate.set()
        await asyncio.gather(password, cancel, return_exceptions=True)
        self.assertFalse(self.store.accounts)
        self.assertFalse(client.session.path.parent.exists())
        self.assertEqual((await self.manager.get('owner', view['id']))['status'], 'cancelled')

    async def test_live_wait_and_password_expire_without_polling(self):
        for password_required in (False, True):
            view, client = await self.create(qr_ttl=.01, password_required=password_required)
            await self.wait_status(view['id'], 'expired')
            await self.eventually(lambda: not client.connected)
            await self.eventually(lambda: not client.session.path.parent.exists())
            self.assertFalse(self.store.accounts)

    async def test_initialization_failures_and_wait_errors_clean_sessions(self):
        for plan in ({'connect_error': True}, {'qr_error': True}):
            view, client = await self.create(**plan)
            self.assertEqual(view['status'], 'error')
            self.assertEqual((client.disconnects, client.session.closes), (1, 1))
            self.assertFalse(client.session.path.parent.exists())
        view, client = await self.create()
        client.login.result.set_exception(OSError('synthetic QR wait failure'))
        await self.wait_status(view['id'], 'error')
        await self.eventually(lambda: not client.session.path.parent.exists())

    async def test_store_failure_and_adoption_failure_release_all_new_resources(self):
        self.store.fail_create = True
        view, client = await self.create()
        client.login.finish()
        await self.wait_status(view['id'], 'error')
        await self.eventually(lambda: not client.session.path.parent.exists())
        self.store.fail_create = False
        async def fail_adoption(*args, **kwargs):
            raise OSError('synthetic adoption failure')
        with patch.object(self.gateway, '_adopt_client', fail_adoption):
            view, client = await self.create()
            client.login.finish()
            await self.wait_status(view['id'], 'error')
            await self.eventually(lambda: not client.session.path.parent.exists())
        self.assertFalse(self.store.accounts)
        self.assertFalse(self.gateway.is_connected('tg_123'))

    async def test_existing_offline_identity_is_rejected_without_deleting_old_session(self):
        existing_path = self.directory / 'existing' / 'account.session'
        existing_path.parent.mkdir()
        existing_path.write_text('keep existing authorization')
        original = self.store.create_account('已有账号', account_id='tg_123', mode='live', session_path=str(existing_path))
        view, client = await self.create()
        client.login.finish()
        result = await self.wait_status(view['id'], 'error')
        self.assertIn('账号已存在', result['message'])
        await self.eventually(lambda: not client.session.path.parent.exists())
        self.assertEqual(self.store.get_account('tg_123'), original)
        self.assertEqual(existing_path.read_text(), 'keep existing authorization')
        self.assertFalse(self.gateway.is_connected('tg_123'))

    async def test_repeat_scan_of_online_identity_keeps_original_owner(self):
        first, old = await self.create()
        old.login.finish()
        original = await self.wait_status(first['id'], 'connected')
        original_path = Path(self.store.get_account(original['account_id'])['session_path'])
        second, duplicate = await self.create('second-browser')
        duplicate.login.finish()
        await self.wait_status(second['id'], 'error')
        await self.eventually(lambda: not duplicate.session.path.parent.exists())
        self.assertEqual(list(self.store.accounts), ['tg_123'])
        self.assertTrue(old.connected)
        self.assertEqual(old.disconnects, 0)
        self.assertTrue(original_path.exists())
        self.assertTrue(self.gateway.is_connected('tg_123'))

    async def test_invalid_live_identity_is_never_imported(self):
        for id in (None, True, 0, -1, '123'):
            view, client = await self.create(user=User(id=id, bot=False))
            client.login.finish()
            result = await self.wait_status(view['id'], 'error')
            self.assertIn('有效的 Telegram 账号编号', result['message'])
            await self.eventually(lambda: not client.session.path.parent.exists())
        self.assertFalse(self.store.accounts)

    async def test_owner_is_rechecked_after_adoption_await(self):
        gate, started, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        adopt = self.gateway._adopt_client
        async def delayed_adopt(*args, **kwargs):
            started.set()
            try:
                await gate.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await gate.wait()
            return await adopt(*args, **kwargs)
        with patch.object(self.gateway, '_adopt_client', delayed_adopt):
            view, client = await self.create()
            client.login.finish()
            await started.wait()
            cancel = asyncio.create_task(self.manager.cancel_owner('owner'))
            await cancelled.wait()
            gate.set()
            await cancel
        self.assertFalse(self.store.accounts)
        self.assertFalse(self.gateway.is_connected('tg_123'))
        self.assertFalse(client.session.path.parent.exists())

    async def test_live_capacity_rejection_does_not_allocate_client_or_directory(self):
        self.manager.MAX_ACTIVE_CHALLENGES = 1
        await self.create('first')
        count = len(self.harness.clients)
        with self.assertRaises(DomainError) as caught:
            await self.manager.create('second')
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(len(self.harness.clients), count)
        self.assertEqual(len(list(self.manager.session_dir.iterdir())), 1)

    async def test_admitted_create_cannot_publish_after_logout_while_old_cleanup_waits(self):
        active = {'owner'}
        self.manager.owner_valid = lambda owner: owner in active
        first, old = await self.create(ignore_wait_cancel=True)
        self.harness.plans.append({'authorized': False})
        admitted_create = asyncio.create_task(self.manager.create('owner'))
        await old.login.cancelled.wait()
        active.clear()
        old.login.finish()
        result = await admitted_create
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(len(self.harness.clients), 1)
        self.assertFalse(self.store.accounts)
        self.assertFalse(old.session.path.parent.exists())
        # Logout cleanup remains callable after Auth has revoked the owner.
        await self.manager.cancel_owner('owner')

    async def test_owner_revocation_is_checked_after_qr_wait_even_without_cancel_call(self):
        active = {'owner'}
        self.manager.owner_valid = lambda owner: owner in active
        view, client = await self.create()
        active.clear()
        client.login.finish()
        await self.wait_status(view['id'], 'cancelled')
        await self.eventually(lambda: not client.session.path.parent.exists())
        self.assertFalse(self.store.accounts)


if __name__ == '__main__':
    unittest.main()
