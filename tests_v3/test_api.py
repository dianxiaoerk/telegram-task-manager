import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

from task_manager.api import RUNTIME, create_app
from task_manager.config import Settings


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(Settings(data_dir=Path(self.tmp.name), seed_demo=False))
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.rt = self.app[RUNTIME]
        response = await self.client.post('/api/auth/demo')
        self.assertEqual(response.status, 200)
        self.csrf = (await response.json())['csrf_token']
        self.headers = {'X-CSRF-Token': self.csrf}
        response = await self.client.post('/api/accounts/demo', json={'name': '合成账号'}, headers=self.headers)
        self.assertEqual(response.status, 201, await response.text())
        self.account = await response.json()

    async def asyncTearDown(self):
        await self.client.close()
        self.tmp.cleanup()

    async def task(self, **changes):
        data = dict(name='API测试', kind='sign', account_id=self.account['id'], target='@example_bot',
                    enabled=True, schedule=None, steps=[{'type': 'send', 'text': '/checkin'}])
        data.update(changes)
        response = await self.client.post('/api/tasks', json=data, headers=self.headers)
        self.assertEqual(response.status, 201, await response.text())
        return await response.json()

    async def test_unauthenticated_access_and_missing_csrf_are_blocked(self):
        self.client.session.cookie_jar.clear()
        self.assertEqual((await self.client.get('/api/tasks')).status, 401)
        await self.client.post('/api/auth/demo')
        self.assertEqual((await self.client.post('/api/accounts/demo', json={'name': '不应创建'})).status, 403)

    async def test_cross_origin_demo_login_and_write_are_blocked(self):
        self.assertEqual((await self.client.post('/api/auth/demo', headers={'Origin': 'https://attacker.invalid'})).status, 403)
        response = await self.client.post('/api/accounts/demo', json={'name': '不应创建'},
                                          headers=dict(self.headers, Origin='https://attacker.invalid'))
        self.assertEqual(response.status, 403)

    async def test_stale_preview_and_toggle_conflict_do_not_overwrite(self):
        task = await self.task()
        response = await self.client.post(f"/api/tasks/{task['id']}/preview", json={'revision': task['revision']}, headers=self.headers)
        token = (await response.json())['token']
        response = await self.client.patch(f"/api/tasks/{task['id']}", json={'revision': task['revision'], 'name': '新版名称'}, headers=self.headers)
        self.assertEqual(response.status, 200)
        response = await self.client.patch(f"/api/tasks/{task['id']}", json={'revision': task['revision'], 'enabled': False}, headers=self.headers)
        self.assertEqual(response.status, 409)
        response = await self.client.post(f"/api/tasks/{task['id']}/run", json={'revision': task['revision'], 'token': token}, headers=self.headers)
        self.assertEqual(response.status, 409)
        self.assertEqual(self.rt.gateway.calls, [])
        self.assertEqual(self.rt.store.get_task(task['id'])['name'], '新版名称')

    async def test_double_confirmation_returns_same_run(self):
        task = await self.task()
        preview = await self.client.post(f"/api/tasks/{task['id']}/preview", json={'revision': task['revision']}, headers=self.headers)
        data = dict(revision=task['revision'], token=(await preview.json())['token'])
        a, b = await asyncio.gather(*(self.client.post(f"/api/tasks/{task['id']}/run", json=data, headers=self.headers) for _ in range(2)))
        self.assertEqual(a.status, 200)
        self.assertEqual(b.status, 200)
        first, second = (await a.json())['run'], (await b.json())['run']
        self.assertEqual(first['id'], second['id'])
        self.assertNotIn('snapshot', first)
        self.assertNotIn('event', first)
        await asyncio.sleep(.12)
        self.assertEqual(len(self.rt.gateway.calls), 1)

    async def test_simulation_is_readonly(self):
        task = await self.task(kind='monitor', steps=[{'type': 'click', 'text': '领取'}],
                               match={'include': ['红包'], 'buttons': ['领取']})
        response = await self.client.post(f"/api/tasks/{task['id']}/simulate", json={'text': '红包来了', 'buttons': ['领取']}, headers=self.headers)
        self.assertEqual(response.status, 200, await response.text())
        self.assertTrue((await response.json())['matched'])
        self.assertEqual(self.rt.gateway.calls, [])
        self.assertEqual(self.rt.store.list_runs(), [])

    async def test_demo_event_duplicate_does_not_repeat_action(self):
        task = await self.task(kind='monitor', steps=[{'type': 'click', 'text': '领取'}],
                               match={'include': ['红包'], 'buttons': ['领取']})
        data = dict(task_id=task['id'], text='红包来了', buttons=['领取'], message_id=101)
        first = await self.client.post('/api/demo/events', json=data, headers=self.headers)
        second = await self.client.post('/api/demo/events', json=data, headers=self.headers)
        self.assertEqual(first.status, 200, await first.text())
        self.assertEqual((await first.json())['run']['id'], (await second.json())['run']['id'])
        await asyncio.sleep(.12)
        self.assertEqual(len(self.rt.gateway.calls), 1)

    async def test_task_and_overview_lists_use_batch_latest_run_projection(self):
        await self.task()
        original = self.rt.store.list_runs
        def reject_task_scoped_queries(*args, **kwargs):
            if kwargs.get('task_id') is not None:
                raise AssertionError('unexpected per-task query')
            return original(*args, **kwargs)
        with patch.object(self.rt.store, 'list_runs', side_effect=reject_task_scoped_queries):
            response = await self.client.get('/api/tasks')
            self.assertEqual(response.status, 200, await response.text())
            response = await self.client.get('/api/overview')
            self.assertEqual(response.status, 200, await response.text())

    async def test_qr_owner_isolation_and_logout(self):
        response = await self.client.post('/api/accounts/qr', headers=self.headers)
        self.assertEqual(response.status, 201, await response.text())
        challenge = await response.json()
        self.assertNotIn('url', challenge)
        self.client.session.cookie_jar.clear()
        await self.client.post('/api/auth/demo')
        response = await self.client.get('/api/accounts/qr/' + challenge['id'])
        self.assertIn(response.status, (403, 404))

    async def test_nonfinite_and_unknown_fields_rejected(self):
        task = await self.task()
        response = await self.client.patch(f"/api/tasks/{task['id']}", data='{"revision":1,"name":NaN}',
                                          headers=dict(self.headers, **{'Content-Type': 'application/json'}))
        self.assertEqual(response.status, 422)
        response = await self.client.patch(f"/api/tasks/{task['id']}", json={'revision': task['revision'], 'owner': 'someone'}, headers=self.headers)
        self.assertEqual(response.status, 422)

    async def test_logout_revokes_session_before_async_qr_cleanup(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.rt.qr.cancel_owner
        async def slow(owner):
            entered.set()
            await release.wait()
            await original(owner)
        self.rt.qr.cancel_owner = slow
        leaving = asyncio.create_task(self.client.post('/api/auth/logout', headers=self.headers))
        await entered.wait()
        try:
            response = await self.client.post('/api/accounts/qr', headers=self.headers)
            self.assertEqual(response.status, 401)
        finally:
            release.set()
            await leaving

    async def test_api_and_static_do_not_expose_runtime_files(self):
        response = await self.client.get('/api/accounts')
        account = (await response.json())['items'][0]
        self.assertNotIn('session_path', account)
        for path in ('/api/not-found', '/.env', '/app.sqlite3', '/sessions/private.session'):
            response = await self.client.get(path)
            self.assertEqual(response.status, 404, path)


class LiveBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_login_logout_and_demo_routes_disabled(self):
        from task_manager.gateway import FakeGateway
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(mode='live', data_dir=Path(directory), seed_demo=False,
                                admin_password='long-synthetic-test-password')
            client = TestClient(TestServer(create_app(settings, gateway=FakeGateway())))
            await client.start_server()
            try:
                self.assertEqual((await client.post('/api/auth/demo')).status, 404)
                self.assertEqual((await client.get('/api/tasks')).status, 401)
                response = await client.post('/api/auth/login', json={'username': 'admin', 'password': 'wrong'})
                self.assertEqual(response.status, 401)
                response = await client.post('/api/auth/login', json={'username': 'admin', 'password': settings.admin_password})
                self.assertEqual(response.status, 200)
                self.assertTrue(response.cookies['tgm_session']['httponly'])
                self.assertEqual(response.cookies['tgm_session']['samesite'], 'Strict')
                csrf = (await response.json())['csrf_token']
                headers = {'X-CSRF-Token': csrf}
                self.assertEqual((await client.post('/api/accounts/demo', json={'name': '不应创建'}, headers=headers)).status, 404)
                self.assertEqual((await client.post('/api/demo/events', json={}, headers=headers)).status, 404)
                response = await client.post('/api/auth/logout', headers=headers)
                self.assertEqual(response.status, 200)
                self.assertEqual((await client.get('/api/tasks')).status, 401)
            finally:
                await client.close()


if __name__ == '__main__':
    unittest.main()
