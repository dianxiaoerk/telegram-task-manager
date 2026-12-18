"""Offline checks for the target picker, including saving a selected peer."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from telethon import errors, types, utils
from telethon.helpers import TotalList

from task_manager.api import RUNTIME, create_app
from task_manager.config import Settings
from task_manager.gateway import GatewayRejected, TelethonGateway


class DialogApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = create_app(Settings(data_dir=Path(directory.name), seed_demo=False))
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.rt = app[RUNTIME]
        login = await self.client.post('/api/auth/demo')
        self.headers = {'X-CSRF-Token': (await login.json())['csrf_token']}
        response = await self.client.post('/api/accounts/demo', json={'name': '演示'}, headers=self.headers)
        self.account = await response.json()
        self.account_id = self.account['id']
        self.path = f'/api/accounts/{self.account_id}/dialogs'

    async def test_demo_choices_work_for_task_creation_and_simulated_events(self):
        response = await self.client.get(self.path)
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        data = await response.json()
        self.assertEqual(set(data), {'items', 'truncated'})
        self.assertIs(data['truncated'], False)
        self.assertEqual(self.rt.gateway.calls, [])
        self.assertEqual(self.rt.store.list_runs(), [])
        items = data['items']
        self.assertIn(sum(item['kind'] == 'group' for item in items), (2, 3))
        self.assertEqual(sum(item['kind'] == 'bot' for item in items), 1)
        self.assertEqual(len({item['id'] for item in items}), len(items))
        for item in items:
            self.assertEqual(set(item), {'id', 'kind', 'title', 'username'})
            self.assertRegex(item['title'], '[一-龥]')
            self.assertRegex(item['username'], r'^[A-Za-z0-9_]*$')
            self.assertRegex(item['id'], r'^[1-9]\d*$' if item['kind'] == 'bot' else r'^-[1-9]\d*$')
            task = dict(name=item['title'], kind='monitor', account_id=self.account_id, target=item['id'],
                        steps=[{'type': 'click', 'text': '参加'}], match={'buttons': ['参加']})
            created = await self.client.post('/api/tasks', json=task, headers=self.headers)
            self.assertEqual(created.status, 201, await created.text())
            saved = await created.json()
            self.assertEqual(saved['target'], item['id'])
            event = await self.client.post('/api/demo/events', headers=self.headers,
                                           json={'task_id': saved['id'], 'buttons': ['参加']})
            self.assertEqual(event.status, 200, await event.text())
            self.assertEqual((await event.json())['run']['target'], item['id'])

    async def test_login_existing_enabled_and_connected_account_are_required(self):
        self.assertEqual((await self.client.get('/api/accounts/missing/dialogs')).status, 404)
        self.rt.store.update_account(self.account_id, 1, {'enabled': False})
        self.assertEqual((await self.client.get(self.path)).status, 409)
        self.rt.store.update_account(self.account_id, 2, {'enabled': True})
        await self.rt.gateway.disconnect(self.account_id)
        self.assertEqual((await self.client.get(self.path)).status, 409)
        self.assertFalse(self.rt.gateway.is_connected(self.account_id))
        self.client.session.cookie_jar.clear()
        self.assertEqual((await self.client.get(self.path)).status, 401)

    async def request_during(self, change):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.rt.gateway._read_dialogs

        async def delayed(*args, **kwargs):
            result = await original(*args, **kwargs)
            entered.set()
            await release.wait()
            return result

        with patch.object(self.rt.gateway, '_read_dialogs', delayed):
            pending = asyncio.create_task(self.client.get(self.path))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                await change()
            finally:
                release.set()
                response = await pending
        self.assertNotIn('items', await response.json())
        return response.status

    async def test_logout_discards_late_result(self):
        async def logout():
            await self.client.post('/api/auth/logout', headers=self.headers)
        self.assertEqual(await self.request_during(logout), 401)

    async def test_new_connection_or_account_revision_discards_late_result(self):
        async def reconnect():
            await self.rt.gateway.connect(self.account)

        async def rename():
            self.rt.store.update_account(self.account_id, 1, {'name': '新名称'})

        self.assertEqual(await self.request_during(reconnect), 409)
        self.assertEqual(await self.request_during(rename), 409)


def group(number, **flags):
    return types.Chat(number, '讨论组', types.ChatPhotoEmpty(), 5, None, 1, **flags)


def channel(number, **flags):
    return types.Channel(number, '公告', types.ChatPhotoEmpty(), None, access_hash=987654321, **flags)


class DialogClient:
    """Only the existing client is available. Bare IDs cannot resolve collisions."""

    def __init__(self, owner, entities):
        self.owner, self.entities = owner, entities
        self.connected = True
        self.limits = []
        self.handlers = []

    async def get_me(self):
        return types.User(self.owner)

    def is_connected(self):
        return self.connected

    def add_event_handler(self, handler, event):
        self.handlers.append((handler, event))

    def remove_event_handler(self, handler, event):
        self.handlers.remove((handler, event))

    async def disconnect(self):
        self.connected = False

    async def get_dialogs(self, *, limit):
        self.limits.append(limit)
        result = TotalList(SimpleNamespace(entity=entity, id=utils.get_peer_id(entity),
                                           message='保密正文', title='不可回传的名称')
                           for entity in self.entities[:limit])
        result.total = len(self.entities)
        return result

    async def get_entity(self, peer):
        for entity in self.entities:
            if utils.get_input_peer(entity) == peer:
                return entity
        raise ValueError('missing typed peer')


class TelegramDialogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = Settings(mode='live', data_dir=Path(directory.name), admin_password='offline-test-only')
        self.gateway = TelethonGateway(0, '', settings.data_dir / 'sessions')
        app = create_app(settings, gateway=self.gateway)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.rt = app[RUNTIME]
        login = await self.client.post('/api/auth/login', json={'username': 'admin', 'password': settings.admin_password})
        self.headers = {'X-CSRF-Token': (await login.json())['csrf_token']}
        self.account = self.rt.store.create_account('测试账号', mode='live', account_id='tg_42')
        self.telegram = DialogClient(42, [])
        await self.gateway._adopt_client(self.account, self.telegram, guard=lambda: True)
        self.rt.store.set_account_status('tg_42', 'online')
        self.path = '/api/accounts/tg_42/dialogs'

    async def test_only_joined_conversations_and_bots_are_listed_and_save_by_marked_id(self):
        self.telegram.entities = [
            group(17), channel(17, megagroup=True, username='@PublicGroup'),
            channel(21, broadcast=True), group(17),
            types.User(17, bot=True, username='test_bot', first_name='打卡助手', phone='123456', access_hash=111),
            types.User(18, first_name='隐私', phone='123456', access_hash=222),
            types.User(19, bot=True, deleted=True, access_hash=333),
            group(22, left=True), group(23, deactivated=True), group(24, migrated_to=types.InputChannel(17, 5)),
            channel(25, left=True, broadcast=True), types.ChatForbidden(26, '禁止'),
            types.ChannelForbidden(27, 777, '禁止'), channel(28, megagroup=True, min=True),
            channel(29, megagroup=True, banned_rights=types.ChatBannedRights(None, view_messages=True)),
            channel(30, megagroup=True, monoforum=True),
        ]
        await self.client.get('/api/accounts')
        self.assertEqual(self.telegram.limits, [])
        response = await self.client.get(self.path)
        self.assertEqual(response.status, 200, await response.text())
        result = await response.json()
        self.assertEqual(result, {'items': [
            dict(id='-17', title='讨论组', kind='group', username=''),
            dict(id='-1000000000017', title='公告', kind='group', username='PublicGroup'),
            dict(id='-1000000000021', title='公告', kind='channel', username=''),
            dict(id='17', title='打卡助手', kind='bot', username='test_bot'),
        ], 'truncated': False})
        for item in result['items']:
            task = dict(name=item['title'], kind='sign', account_id='tg_42', target=item['id'],
                        steps=[{'type': 'send', 'text': '/start'}])
            created = await self.client.post('/api/tasks', json=task, headers=self.headers)
            self.assertEqual(created.status, 201, await created.text())
            self.assertEqual((await created.json())['target'], item['id'])
        self.assertEqual(self.rt.store.list_runs(), [])

    async def test_unusable_peers_and_phone_fallbacks_are_excluded(self):
        self.telegram.entities = [
            types.User(37, bot=True, phone='123456', access_hash=12, username='@quiz_bot'),
            types.User(38, bot=True, phone='123456', access_hash=13, username='+123456'),
            types.User(39, bot=True, first_name='无可用凭据'),
            channel(40, gigagroup=True, banned_rights=types.ChatBannedRights(None, send_messages=True)),
        ]
        result = await (await self.client.get(self.path)).json()
        self.assertEqual(result['items'], [
            dict(id='37', title='quiz_bot', kind='bot', username='quiz_bot'),
            dict(id='38', title='38', kind='bot', username=''),
            dict(id='-1000000000040', title='公告', kind='group', username=''),
        ])

    async def test_window_counts_private_dialogs_without_exposing_them(self):
        self.telegram.entities = [types.User(i, access_hash=1) for i in range(1, 101)]
        result = await (await self.client.get(self.path)).json()
        self.assertEqual(result, {'items': [], 'truncated': False})
        self.telegram.entities.append(group(101))
        result = await (await self.client.get(self.path + '?limit=100000')).json()
        self.assertEqual(result, {'items': [], 'truncated': True})
        self.assertEqual(self.telegram.limits, [100, 100])

    async def test_telegram_errors_are_redacted_and_do_not_expire_admin_login(self):
        for error, status, code in [
            (errors.SessionRevokedError(None), 403, 'dialogs_forbidden'),
            (errors.AuthKeyNotFound(), 403, 'dialogs_forbidden'),
            (errors.ForbiddenError(None, 'secret', 403), 403, 'dialogs_forbidden'),
            (errors.FloodWaitError(None, 45), 429, 'dialogs_rate_limited'),
            (OSError('secret'), 502, 'dialogs_unavailable'),
            (TimeoutError('secret'), 504, 'dialogs_timeout'),
        ]:
            with self.subTest(code=code), patch.object(self.telegram, 'get_dialogs', side_effect=error):
                response = await self.client.get(self.path)
                self.assertEqual(response.status, status)
                result = await response.json()
                self.assertEqual(result['error']['code'], code)
                self.assertNotIn('secret', str(result))
        self.assertEqual((await self.client.get(self.path)).status, 200)

    async def test_timeout_does_not_publish_late_peers_or_block_next_read(self):
        self.telegram.entities = [group(19)]
        original = self.telegram.get_dialogs

        async def slow(**kwargs):
            try:
                await asyncio.sleep(.2)
            except asyncio.CancelledError:
                pass
            return await original(**kwargs)

        with patch.object(self.telegram, 'get_dialogs', slow), patch('task_manager.gateway.DIALOG_TIMEOUT', .01):
            response = await self.client.get(self.path)
        self.assertEqual(response.status, 504)
        with self.assertRaises(GatewayRejected):
            await self.gateway.resolve_target('tg_42', '-19')
        self.assertEqual((await self.client.get(self.path)).status, 200)
        self.assertEqual(await self.gateway.resolve_target('tg_42', '-19'), '-19')

    async def test_read_deadline_does_not_wait_for_client_cancellation_cleanup(self):
        release, finished = asyncio.Event(), asyncio.Event()

        async def stubborn(**kwargs):
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            finally:
                finished.set()
            return []

        with patch.object(self.telegram, 'get_dialogs', stubborn), patch('task_manager.gateway.DIALOG_TIMEOUT', .02):
            pending = asyncio.create_task(self.client.get(self.path))
            try:
                done, _ = await asyncio.wait({pending}, timeout=.5)
                self.assertTrue(done, 'HTTP response waited for cancelled Telegram request')
                self.assertEqual(pending.result().status, 504)
                self.assertEqual((await self.client.get(self.path)).status, 429)
            finally:
                release.set()
                await asyncio.wait_for(finished.wait(), 1)
                await pending
        self.assertEqual((await self.client.get(self.path)).status, 200)

    async def test_revoked_admin_cannot_replace_the_last_valid_peer_cache(self):
        self.telegram.entities = [group(19)]
        self.assertEqual((await self.client.get(self.path)).status, 200)
        self.telegram.entities = [group(20)]
        original = self.telegram.get_dialogs

        async def logged_out(**kwargs):
            page = await original(**kwargs)
            await self.client.post('/api/auth/logout', headers=self.headers)
            return page

        with patch.object(self.telegram, 'get_dialogs', logged_out):
            response = await self.client.get(self.path)
        self.assertEqual(response.status, 401)
        with self.assertRaises(GatewayRejected):
            await self.gateway.resolve_target('tg_42', '-20')
        self.telegram.entities = [group(19)]
        self.assertEqual(await self.gateway.resolve_target('tg_42', '-19'), '-19')

    async def test_concurrent_read_and_replacement_cannot_publish_stale_dialogs(self):
        self.telegram.entities = [group(19)]
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.telegram.get_dialogs

        async def delayed(**kwargs):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await original(**kwargs)

        with patch.object(self.telegram, 'get_dialogs', delayed):
            pending = asyncio.create_task(self.client.get(self.path))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                concurrent = await self.client.get(self.path)
                new = DialogClient(42, [group(19)])
                await self.gateway._adopt_client(self.account, new, guard=lambda: True)
            finally:
                release.set()
                response = await pending
        self.assertEqual(concurrent.status, 429)
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())['error']['code'], 'account_changed')
        with self.assertRaises(GatewayRejected):
            await self.gateway.resolve_target('tg_42', '-19')

    async def test_cached_input_peers_cannot_cross_accounts_or_reconnects(self):
        self.telegram.entities = [group(19)]
        await self.gateway.list_dialogs('tg_42')
        self.assertEqual(await self.gateway.resolve_target('tg_42', '-19'), '-19')
        for owner in (43, 42):
            account = dict(id=f'tg_{owner}', mode='live')
            other = DialogClient(owner, [group(19)])
            await self.gateway._adopt_client(account, other, guard=lambda: True)
            with self.assertRaises(GatewayRejected):
                await self.gateway.resolve_target(account['id'], '-19')
