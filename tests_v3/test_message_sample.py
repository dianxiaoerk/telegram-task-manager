"""Read message-link samples through the HTTP API with an offline Telegram client."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
from telethon import types

from task_manager.api import RUNTIME, create_app
from task_manager.config import Settings
from task_manager.gateway import TelethonGateway
from tests_v3.test_gateway import VirtualClient
from tests_v3.test_telegram_buttons import inline


class MessageSampleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        settings = Settings(mode='live', data_dir=root, seed_demo=False, admin_password='offline-test-only')
        gateway = TelethonGateway(0, '', root / 'sessions')
        app = create_app(settings, gateway=gateway)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.rt = app[RUNTIME]
        login = await self.client.post('/api/auth/login', json={'username': 'admin', 'password': settings.admin_password})
        self.headers = {'X-CSRF-Token': (await login.json())['csrf_token']}
        account = self.rt.store.create_account('测试账号', mode='live', account_id='tg_123')
        self.account_id = account['id']
        self.telegram = VirtualClient(root / 'virtual', {}, {})
        self.telegram.entity = types.InputPeerChannel(123, 42)
        await self.telegram.connect()
        await gateway._adopt_client(account, self.telegram, guard=lambda: True)
        self.task = self.rt.store.create_task(dict(
            name='红包试算', kind='monitor', account_id=self.account_id, target='-1000000000123',
            steps=[{'type': 'click', 'text': '领取红包'}],
            match={'include': ['红包'], 'buttons': ['领取红包'], 'sender': '777'},
        ))
        self.path = f"/api/tasks/{self.task['id']}"
        self.link = 'https://t.me/mybigbanana/17438'
        self.telegram.plan['message'] = types.Message(
            id=17438, peer_id=types.PeerChannel(123), from_id=types.PeerUser(777), message='群红包来了',
            reply_markup=inline([types.KeyboardButtonCallback('领取红包', b'private-callback')],
                                [types.KeyboardButtonUrl(' 详情\n两行 ', 'https://example.invalid/private')]),
        )

    async def read(self, link):
        return await self.client.post(self.path + '/message-sample', json={'link': link}, headers=self.headers)

    async def test_public_and_private_topic_links_read_the_same_exact_sample_without_actions(self):
        for link in (self.link, 'https://t.me/c/123/42/17438?single&thread=42'):
            response = await self.read(link)
            self.assertEqual(response.status, 200, await response.text())
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            sample = await response.json()
            self.assertEqual(sample, {'text': '群红包来了', 'buttons': ['领取红包', ' 详情\n两行 '], 'sender': '777'})
            check = await self.client.post(self.path + '/simulate', json=sample, headers=self.headers)
            self.assertEqual(check.status, 200, await check.text())
            self.assertEqual((await check.json())['selected_button'], '领取红包')
        self.assertEqual(self.telegram.resolves, [('entity', '@mybigbanana'), ('input', -1000000000123)])
        self.assertEqual(self.telegram.reads, [{'ids': 17438}] * 2)
        self.assertEqual(self.telegram.sends + self.telegram.requests + self.telegram.deletes, [])
        self.assertEqual(self.rt.store.list_runs(), [])
        self.assertEqual(self.rt.store.get_task(self.task['id']), self.task)

    async def test_invalid_links_and_a_different_chat_cannot_read_messages(self):
        csrf_missing = await self.client.post(self.path + '/message-sample', json={'link': self.link})
        self.assertEqual(csrf_missing.status, 403)
        for link in ('https://t.me/mybigbanana', 'https://t.me.evil.test/mybigbanana/17438',
                     'https://t.me/+invite', self.link + '?comment=77'):
            with self.subTest(link=link):
                response = await self.read(link)
                self.assertEqual(response.status, 422)
                self.assertEqual((await response.json())['error']['code'], 'invalid_message_link')
        self.assertEqual(self.telegram.resolves, [])
        self.telegram.entity = types.InputPeerChannel(124, 42)
        response = await self.read(self.link)
        self.assertEqual((await response.json())['error']['code'], 'message_chat_mismatch')
        self.assertEqual(self.telegram.reads, [])

    async def test_missing_message_and_offline_account_have_clear_errors(self):
        self.telegram.plan['message'] = None
        missing = await self.read(self.link)
        self.assertEqual((await missing.json())['error']['code'], 'message_unavailable')
        await self.rt.gateway.disconnect(self.account_id)
        offline = await self.read(self.link)
        self.assertEqual(offline.status, 409)
        self.assertEqual((await offline.json())['error']['code'], 'account_offline')

    async def test_logout_during_read_discards_late_message(self):
        release = self.telegram.plan['read_gate'] = asyncio.Event()
        pending = asyncio.create_task(self.read(self.link))
        try:
            await asyncio.wait_for(self.telegram.read_started.wait(), 2)
            await self.client.post('/api/auth/logout', headers=self.headers)
        finally:
            release.set()
            response = await pending
        self.assertEqual(response.status, 401)
        self.assertNotIn('群红包来了', await response.text())
