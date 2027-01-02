from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from aiohttp import web

from task_manager.api import boundaries, create_app
from task_manager.bridge import authorize, issue_ticket
from task_manager.config import Settings
from task_manager.gateway import FakeGateway
from task_manager.http_support import RUNTIME
from task_manager.runtime import Runtime


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def client(self, token='synthetic-bridge', *, live=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.dict(os.environ, {'TGM_BRIDGE_TOKEN': token}, clear=True):
            settings = Settings.from_env(demo=True, data_dir=temp.name)
        if live:
            settings = replace(settings, mode='live', public_origin='https://tg.zhangzk.cn',
                               secure_cookie=True, sso_enabled=True)
        client = TestClient(TestServer(create_app(settings, FakeGateway() if live else None)))
        self.addAsyncCleanup(client.close)
        await client.start_server()
        return client

    async def test_closed_and_authenticated(self):
        closed = await self.client('  ')
        client = await self.client()
        for name in ('summary', 'tasks', 'runs'):
            url = '/api/bridge/' + name
            self.assertEqual((await closed.get(url)).status, 404)
            for headers in ({}, {'X-Bridge-Token': 'wrong'}, {'X-Bridge-Token': '错误'}):
                self.assertEqual((await client.get(url, headers=headers)).status, 403)
            for key in ('CF-Connecting-IP', 'X-Forwarded-For', 'X-Real-IP', 'Forwarded', 'X-Forwarded-Proto',
                        'CF-Ray', 'cF-other'):
                headers = {'X-Bridge-Token': 'synthetic-bridge', key: ''}
                self.assertEqual((await client.get(url, headers=headers)).status, 403)
            self.assertGreaterEqual((await client.post(url)).status, 400)

    async def test_peer_is_socket_address(self):
        for ip in ('127.0.0.1', '::1', '127.0.0.2', '192.0.2.1'):
            req = make_mocked_request('GET', '/', transport=Mock(), headers={'X-Bridge-Token': 'test'})
            req.transport.get_extra_info.return_value = (ip, 1234)
            if ip in ('127.0.0.1', '::1'):
                authorize(req, 'test')
            else:
                with self.assertRaises(web.HTTPForbidden):
                    authorize(req, 'test')

    async def test_ticket_authorization_and_contract(self):
        client = await self.client(live=True)
        path = '/api/bridge/sso/ticket'
        headers = {'Host': '127.0.0.1:20228', 'X-Bridge-Token': 'synthetic-bridge'}
        for verb in ('GET', 'HEAD', 'PUT', 'OPTIONS', 'DELETE'):
            response = await client.request(verb, path, headers=headers)
            self.assertGreaterEqual(response.status, 400)
        self.assertEqual((await client.post(path, json={}, headers={'Host': headers['Host']})).status, 403)
        duplicate = [*headers.items(), ('X-Bridge-Token', headers['X-Bridge-Token'])]
        self.assertEqual((await client.post(path, json={}, headers=duplicate)).status, 403)
        for key in ('Origin', 'sEC-fetch-site', 'Sec-Fetch-Mode', 'Sec-Fetch-Other', 'CF-Ray',
                    'cf-ipcountry', 'Forwarded', 'Via', 'X-Forwarded-Test', 'X-Real-IP',
                    'True-Client-IP', 'X-Client-IP', 'X-Original-Forwarded-For', 'CF-Connecting-IPv6'):
            response = await client.post(path, json={}, headers={**headers, key: ''})
            self.assertEqual(response.status, 403, key)
        for extra in ({'Host': 'tg.zhangzk.cn'}, {'Host': 'localhost:20228'},
                      {'Host': '127.0.0.1'}, {'X-Bridge-Token': 'bad'}, {'Origin': 'https://tg.zhangzk.cn'}):
            self.assertEqual((await client.post(path, json={}, headers=headers | extra)).status, 403)
        app = client.server.app
        remote = make_mocked_request('POST', path, headers=headers, app=app, transport=Mock())
        remote.transport.get_extra_info.return_value = ('192.0.2.1', 1234)
        self.assertEqual((await boundaries(remote, issue_ticket)).status, 403)
        req = make_mocked_request('POST', path, headers=[*headers.items(), ('Host', headers['Host'])], app=app)
        with self.assertRaises(web.HTTPForbidden):
            await issue_ticket(req)
        json_headers = headers | {'Content-Type': 'application/json'}
        for raw in ('', '[]', 'null', '{"next":"/"}', '{"a":0,"a":0}', '{}' * 2, ' ' * 255 + '{}'):
            self.assertGreaterEqual((await client.post(path, data=raw, headers=json_headers)).status, 400)
        self.assertEqual((await client.post(path, data='{}', headers=headers)).status, 415)
        self.assertEqual((await client.post(path + '?x=1', json={}, headers=headers)).status, 400)
        self.assertFalse(app[RUNTIME].auth._tickets)
        valid = await client.post(path, json={}, headers=headers)
        self.assertEqual(valid.status, 200)
        result = await valid.json()
        self.assertEqual(set(result), {'ticket', 'ttl'})
        self.assertEqual(result['ttl'], 30)
        self.assertRegex(result['ticket'], r'^[a-zA-Z0-9_-]{43}\Z')
        for path in ('summary', 'tasks', 'runs'):
            self.assertEqual((await client.get('/api/bridge/' + path, headers=headers)).status, 200)

    async def test_loopback_proxy_cannot_issue_with_correct_token(self):
        backend = await self.client(live=True)
        path = '/api/bridge/sso/ticket'

        async def forward(request):
            headers = {'Host': '127.0.0.1:20228', 'X-Bridge-Token': request.headers['X-Bridge-Token'],
                       'CF-Ray': 'synthetic'}
            result = await backend.post(path, headers=headers, json={})
            return web.Response(status=result.status)

        proxy = web.Application()
        proxy.router.add_post(path, forward)
        async with TestClient(TestServer(proxy)) as client:
            headers = {'Host': 'tg.zhangzk.cn', 'X-Bridge-Token': 'synthetic-bridge'}
            self.assertEqual((await client.post(path, json={}, headers=headers)).status, 403)
        self.assertFalse(backend.server.app[RUNTIME].auth._tickets)

    async def test_contract_and_redaction(self):
        client = await self.client()
        store = client.server.app[RUNTIME].store
        account = store.list_accounts()[0]
        store.update_account(account['id'], account['revision'], {'name': '+8613800138000'})
        task = store.create_task(dict(name='token=private', kind='sign', account_id=account['id'],
                                      target='@private_bot', steps=[dict(type='send', text='private action')]))
        store.reserve_run(task['id'], task['revision'], 'sensitive-key', 'manual')

        async def get(path):
            response = await client.get('/api/bridge/' + path, headers={'X-Bridge-Token': 'synthetic-bridge'})
            self.assertEqual(response.status, 200, await response.text())
            self.assertNotRegex(await response.text(), r'private|13800138000|session|api_hash|cookie|password|token|snapshot|reason')
            result = await response.json()
            self.assertTrue(result['ok'])
            self.assertRegex(result['generated_at'], r'T.*[+-]\d\d:\d\d$')
            return result

        summary = await get('summary')
        self.assertEqual(set(summary), {'ok', 'generated_at', 'accounts', 'tasks'})
        self.assertEqual(summary['accounts'], {'total': 3, 'online': 2})
        self.assertEqual(summary['tasks'], {'total': 7, 'enabled': 6, 'disabled': 1})
        tasks = await get('tasks?page=0&limit=0')
        self.assertEqual(set(tasks), {'ok', 'generated_at', 'page', 'total_pages', 'total', 'accounts', 'tasks', 'items'})
        self.assertEqual((tasks['page'], tasks['total_pages'], len(tasks['items'])), (1, 7, 1))
        self.assertEqual(set(tasks['items'][0]), {'id', 'name', 'kind', 'enabled', 'schedule', 'account_label',
                                                'last_status', 'last_run_at'})
        self.assertEqual(len((await get('tasks?limit=99'))['items']), 7)
        runs = await get('runs?limit=1&page=2')
        self.assertEqual(set(runs), {'ok', 'generated_at', 'page', 'total_pages', 'total', 'items'})
        self.assertEqual((runs['page'], runs['total_pages'], len(runs['items'])), (2, 3, 1))
        self.assertEqual(set(runs['items'][0]), {'id', 'task_name', 'status', 'summary', 'started_at', 'finished_at'})
        self.assertEqual((await get('runs'))['items'][0]['task_name'], '***')
        self.assertEqual((await get('runs?page=999'))['items'], [])


class DisabledBotTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_start_without_bot(self):
        env = dict(TGM_ADMIN_PASSWORD='x' * 24, TGM_API_ID='123', TGM_API_HASH='a' * 32,
                   TGM_CONTROL_BOT_ADMIN_ID='123')
        for extra in ({}, {'TGM_CONTROL_BOT_ENABLED': 'false', 'TGM_CONTROL_BOT_TOKEN': '12345:' + 'a' * 32}):
            with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, env | extra, clear=True):
                settings = Settings.from_env(data_dir=Path(temp))
                with patch('task_manager.control_bot.ControlBot') as bot:
                    rt = Runtime(settings, FakeGateway())
                    await rt.start()
                    try:
                        self.assertIsNone(rt.control_bot)
                        self.assertTrue(rt.health()['ready'])
                        self.assertFalse(rt._ticker.done())
                        bot.assert_not_called()
                    finally:
                        await rt.close()
