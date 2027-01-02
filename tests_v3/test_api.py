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
        self.assertEqual(response.cookies['tgm_session']['samesite'], 'Strict')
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

    async def test_creation_key_retries_one_operation_and_rejects_another_payload(self):
        data = dict(name='一次创建', kind='sign', account_id=self.account['id'], target='@example_bot',
                    steps=[{'type': 'send', 'text': '/start'}])
        headers = {**self.headers, 'Idempotency-Key': 'request_001'}
        results = await asyncio.gather(*(self.client.post('/api/tasks', json=body, headers=headers)
                                        for body in (data, dict(reversed(list(data.items()))))))
        self.assertEqual([response.status for response in results], [201, 201])
        self.assertEqual((await results[0].json())['id'], (await results[1].json())['id'])
        conflict = await self.client.post('/api/tasks', json={**data, 'name': '改名'}, headers=headers)
        self.assertEqual(conflict.status, 409)
        self.assertEqual((await conflict.json())['error']['code'], 'idempotency_mismatch')
        invalid = await self.client.post('/api/tasks', json=data, headers={**headers, 'Idempotency-Key': 'bad'})
        self.assertEqual(invalid.status, 422)
        self.assertEqual(len(self.rt.store.list_tasks()), 1)

    async def test_unchanged_patch_does_not_cancel_a_waiting_run(self):
        task = await self.task(steps=[{'type': 'wait', 'seconds': .1}, {'type': 'send', 'text': '/ok'}])
        run = await self.rt.engine.enqueue(task['id'], 1, 'keep-running', 'manual')
        for entity, item in [('tasks', task), ('accounts', self.account)]:
            response = await self.client.patch(f"/api/{entity}/{item['id']}",
                                               json={'revision': 1, 'enabled': True}, headers=self.headers)
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())['revision'], 1)
        async with asyncio.timeout(2):
            while self.rt.store.get_run(run['id'])['status'] in {'queued', 'running'}:
                await asyncio.sleep(.01)
        self.assertEqual(self.rt.store.get_run(run['id'])['status'], 'submitted')
        self.assertEqual(len(self.rt.gateway.calls), 1)

    async def test_old_account_change_cannot_disconnect_a_later_login(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def invalidate(**kwargs):
            entered.set()
            await release.wait()

        account_id = self.account['id']
        with patch.object(self.rt.engine, 'invalidate', side_effect=invalidate):
            pending = asyncio.create_task(self.client.patch('/api/accounts/' + account_id,
                json={'revision': 1, 'enabled': False}, headers=self.headers))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                self.rt.store.delete_account(account_id, 2)
                replacement = self.rt.store.create_account('重新登录', account_id=account_id)
                await self.rt.gateway.connect(replacement)
                self.rt.store.set_account_status(account_id, 'online')
                generation = self.rt.gateway.generation(account_id)
            finally:
                release.set()
                response = await pending
        self.assertEqual(response.status, 409)
        self.assertEqual(self.rt.gateway.generation(account_id), generation)
        self.assertTrue(self.rt.gateway.is_connected(account_id))
        self.assertTrue(self.rt.store.get_account(account_id)['enabled'])

    async def test_preview_must_be_repeated_after_account_reconnect(self):
        task = await self.task()
        path = f"/api/tasks/{task['id']}"
        preview = await self.client.post(path + '/preview', json={'revision': 1}, headers=self.headers)
        token = (await preview.json())['token']
        await self.rt.gateway.disconnect(self.account['id'])
        await self.rt.sync_account(self.account['id'])
        result = await self.client.post(path + '/run', json={'revision': 1, 'token': token}, headers=self.headers)
        self.assertEqual(result.status, 409)
        self.assertEqual(self.rt.store.list_runs(), [])

    async def test_projection_skips_reserved_day_even_after_later_run(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        zone = 'Asia/Shanghai' if now.hour < 14 else 'America/New_York'
        from zoneinfo import ZoneInfo
        day = now.astimezone(ZoneInfo(zone)).date()
        task = await self.task(schedule={'time': '23:59', 'timezone': zone})
        run, _ = self.rt.store.reserve_run(task['id'], 1, f"sign:{task['id']}:{day}", 'manual')
        self.rt.store.set_run_status(run['id'], 'cancelled')
        self.rt.store.reserve_run(task['id'], 1, 'another', 'manual')
        for endpoint, key in [('/api/tasks', 'items'), ('/api/overview', 'upcoming')]:
            result = (await (await self.client.get(endpoint)).json())[key]
            next_date = datetime.fromisoformat(result[0]['next_run_at']).astimezone(ZoneInfo(zone)).date()
            self.assertEqual(next_date, day + timedelta(days=1))

    async def test_unsaved_rule_simulation_uses_exact_match_without_creating_or_executing(self):
        path = '/api/tasks/simulate'
        message = dict(match={'include': ['红包'], 'exclude': ['领完'], 'buttons': ['立即领取']},
                       text='群红包', buttons=['立即领取'])
        self.assertEqual((await self.client.post(path, json=message)).status, 403)
        for changes, expected in [({}, True), ({'text': '红包已领完'}, False),
                                  ({'buttons': ['领取']}, False), ({'buttons': ['立即领取'] * 2}, False)]:
            response = await self.client.post(path, headers=self.headers, json={**message, **changes})
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())['matched'], expected)
        for changes in [{'match': None}, {'match': {'arbitrary': 1}}, {'buttons': ['a'] * 31},
                        {'target': '@ignored'}]:
            response = await self.client.post(path, headers=self.headers, json={**message, **changes})
            self.assertEqual(response.status, 422)
        self.assertEqual(self.rt.store.list_tasks(), [])
        self.assertEqual(self.rt.store.list_runs(), [])
        self.assertEqual(self.rt.gateway.calls, [])

    async def test_group_sign_rejects_bot_click_on_create_and_update_before_sending(self):
        data = dict(name='签到', kind='sign', account_id=self.account['id'], target='-123',
                    steps=[{'type': 'send', 'text': '签到'}, {'type': 'click', 'text': '签到'}])
        result = await self.client.post('/api/tasks', headers=self.headers, json=data)
        self.assertEqual(result.status, 422)
        self.assertIn('target', (await result.json())['error']['fields'])
        task = await self.task(target=data['target'])
        result = await self.client.patch('/api/tasks/' + task['id'], headers=self.headers,
                                         json={'revision': 1, 'steps': data['steps']})
        self.assertEqual(result.status, 422)
        self.assertEqual(self.rt.store.get_task(task['id'])['revision'], 1)
        self.assertEqual(self.rt.gateway.calls, [])

    async def test_valid_large_task_can_be_submitted(self):
        task = await self.task(steps=[{'type': 'send', 'text': '字' * 4096}] * 20)
        self.assertEqual(len(task['steps']), 20)

    async def test_run_exposes_only_its_own_retraction_without_private_event(self):
        task = await self.task(kind='reply', steps=[], reply={'text': '回复', 'daily_limit': 1, 'retract_after': 60})
        run, = await self.rt.engine.handle_event(self.account['id'], dict(
            target=task['target'], message_id=92, text='不应出现在详情', buttons=[]))
        async with asyncio.timeout(2):
            while self.rt.store.get_run(run['id'])['status'] in {'queued', 'running'}:
                await asyncio.sleep(.01)
        self.rt.store.add_retraction(self.account['id'], '333', 1, '2100-01-01T00:00:00Z')
        result = await self.client.get(f"/api/runs/{run['id']}")
        detail = await result.json()
        self.assertNotIn('不应出现在详情', await result.text())
        item, = detail['retractions']
        self.assertEqual(item['message_id'], detail['actions'][0]['message_id'])
        self.assertEqual(item['status'], 'pending')
        self.assertEqual(set(item), {'status', 'reason', 'message_id', 'due_at', 'finished_at'})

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

    async def test_demo_callback_link_and_dm_routes_use_only_configured_bot(self):
        task = await self.task(kind='monitor', target='-123', match={'buttons': ['领取']},
                               steps=[dict(type='click', text='领取',
                                           packet=dict(mode='quiz', bot='12345', private_only=True))])
        for route, expected in [('callback_start', ['领取', '/start demo', '✅ 12']),
                                ('callback_dm', ['领取', '开始验证', '✅ 12', '参与抽奖'])]:
            self.rt.gateway.calls.clear()
            data = dict(task_id=task['id'], buttons=['领取'], sender='98765', entry=route,
                        quiz=dict(text='3×4=?', buttons=['✅ 12', '13']))
            response = await self.client.post('/api/demo/events', headers=self.headers, json=data)
            self.assertEqual(response.status, 200, await response.text())
            run = (await response.json())['run']
            async with asyncio.timeout(2):
                while self.rt.store.get_run(run['id'])['status'] in ('queued', 'running'):
                    await asyncio.sleep(.005)
            self.assertEqual(self.rt.store.get_run(run['id'])['status'], 'submitted')
            self.assertEqual([c['text'] for c in self.rt.gateway.calls], expected)
            self.assertEqual([c['target'] for c in self.rt.gateway.calls], ['-123'] + ['12345'] * (len(expected)-1))

    async def test_demo_runs_delayed_quiz_and_replies_without_a_keyboard(self):
        task = await self.task(kind='monitor', target='-101', match={'buttons': ['领取'], 'button_mode': 'contains'},
                               steps=[dict(type='click', text='领取', delay_seconds=.01,
                                           packet={'mode': 'auto', 'bot': '@demo_bot'})])
        data = dict(task_id=task['id'], buttons=['🎁 领 取 2/3'], quiz=dict(text='请回复：3加5=?', buttons=[]))
        response = await self.client.post('/api/demo/events', json=data, headers=self.headers)
        self.assertEqual(response.status, 200, await response.text())
        run = (await response.json())['run']
        async with asyncio.timeout(2):
            while self.rt.store.get_run(run['id'])['status'] in ('queued', 'running'):
                await asyncio.sleep(.005)
        self.assertEqual(self.rt.store.get_run(run['id'])['status'], 'submitted')
        actions = self.rt.store.list_actions(run['id'])
        self.assertEqual([a['type'] for a in actions], ['wait', 'send', 'send'])
        self.assertIn('0.01 秒', actions[0]['reason'])
        self.assertEqual([c['text'] for c in self.rt.gateway.calls], ['/start demo', '8'])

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

    async def test_existing_run_displays_current_name_and_retains_executed_name(self):
        task = await self.task(name='旧群名 · 签到')
        run, _ = self.rt.store.reserve_run(task['id'], 1, 'rename-history', 'manual')
        self.rt.store.set_run_status(run['id'], 'submitted')
        task_path, run_path = f"/api/tasks/{task['id']}", f"/api/runs/{run['id']}"
        response = await self.client.patch(task_path, json={'revision': 1, 'name': '新群名 · 签到'},
                                           headers=self.headers)
        self.assertEqual(response.status, 200, await response.text())
        self.assertEqual((await response.json())['last_run']['current_task_name'], '新群名 · 签到')

        async def get_json(path):
            response = await self.client.get(path)
            self.assertEqual(response.status, 200, await response.text())
            return await response.json()

        for view in ((await get_json('/api/runs'))['items'][0],
                     (await get_json('/api/overview'))['recent_runs'][0],
                     (await get_json(run_path))['run']):
            self.assertEqual(view['current_task_name'], '新群名 · 签到')
            self.assertEqual(view['task_name'], '旧群名 · 签到')
            self.assertEqual(view['status'], 'submitted')
        response = await self.client.delete(task_path, json={'revision': 2}, headers=self.headers)
        self.assertEqual(response.status, 200, await response.text())
        view = (await get_json(run_path))['run']
        self.assertNotIn('current_task_name', view)
        self.assertEqual(view['task_name'], '旧群名 · 签到')
        self.assertEqual(self.rt.gateway.calls, [])

    async def test_activity_purpose_survives_saving_and_is_visible_on_a_run(self):
        task = await self.task(name='群抽奖', kind='monitor', match={'buttons': ['抽奖']},
                               steps=[{'type': 'click', 'text': '抽奖', 'activity': 'giveaway'}])
        self.assertEqual(task['steps'][0]['activity'], 'giveaway')
        response = await self.client.post('/api/demo/events', headers=self.headers,
                                          json={'task_id': task['id'], 'buttons': ['抽奖']})
        self.assertEqual(response.status, 200, await response.text())
        run = (await response.json())['run']
        self.assertEqual(run['activity'], 'giveaway')
        detail = await self.client.get(f"/api/runs/{run['id']}")
        self.assertEqual((await detail.json())['run']['activity'], 'giveaway')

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

    async def test_multi_wave_preview_run_wave_and_run_views(self):
        task = await self.task(
            name='早晚签到',
            schedule={'time': '10:20', 'timezone': 'Asia/Shanghai'},
            steps=[
                {'type': 'send', 'text': '早安'},
                {'type': 'send', 'text': '/zao'},
                {'type': 'send', 'text': '午安', 'at': '14:30', 'jitter_seconds': 300},
                {'type': 'wait', 'seconds': 0.01},
                {'type': 'send', 'text': '打卡'},
            ],
        )
        path = f"/api/tasks/{task['id']}"
        preview = await self.client.post(path + '/preview', json={'revision': 1}, headers=self.headers)
        self.assertEqual(preview.status, 200)
        data = await preview.json()
        self.assertIn('waves', data)
        self.assertEqual([w['time'] for w in data['waves']], ['10:20', '14:30'])
        self.assertEqual(data['waves'][0]['message_count'], 2)
        self.assertIn('早安 等 2 条消息', data['waves'][0]['summary'])
        self.assertIn(data['default_wave_index'], (0, 1))
        self.assertTrue(any('跳过该时段的定时随机延迟' in w for w in data['warnings']))

        token = data['token']
        # Binding wave_index=1 first, then retrying with wave_index=0 must return 409.
        first = await self.client.post(path + '/run', json={
            'revision': 1, 'token': token, 'wave_index': 1,
        }, headers=self.headers)
        self.assertEqual(first.status, 200, await first.text())
        run = (await first.json())['run']
        self.assertEqual(run['wave'], {'index': 1, 'total': 2, 'time': '14:30'})
        self.assertNotIn('dedup_key', run)
        self.assertNotIn('snapshot', run)

        mismatch = await self.client.post(path + '/run', json={
            'revision': 1, 'token': token, 'wave_index': 0,
        }, headers=self.headers)
        self.assertEqual(mismatch.status, 409)
        self.assertEqual((await mismatch.json())['error']['code'], 'confirmation_mismatch')

        # Same wave_index retry is idempotent.
        retry = await self.client.post(path + '/run', json={
            'revision': 1, 'token': token, 'wave_index': 1,
        }, headers=self.headers)
        self.assertEqual((await retry.json())['run']['id'], run['id'])

        async with asyncio.timeout(3):
            while self.rt.store.get_run(run['id'])['status'] in ('queued', 'running'):
                await asyncio.sleep(0.01)
        stored = self.rt.store.get_run(run['id'])
        self.assertTrue(stored['dedup_key'].endswith(':at:14:30'))
        # Manual execution skips jitter and runs wave 1 steps only (with its relative wait).
        self.assertEqual([c['text'] for c in self.rt.gateway.calls], ['午安', '打卡'])
        actions = self.rt.store.list_actions(run['id'])
        self.assertEqual([a['type'] for a in actions], ['send', 'wait', 'send'])
        self.assertNotIn('随机延迟', actions[1]['reason'])

        # Task edit/delete must not break historical wave label.
        edited = await self.client.patch(path, json={'revision': 1, 'name': '改名签到'}, headers=self.headers)
        self.assertEqual(edited.status, 200)
        renamed = await (await self.client.get('/api/runs/' + run['id'])).json()
        self.assertEqual(renamed['run']['wave'], {'index': 1, 'total': 2, 'time': '14:30'})
        self.assertEqual(renamed['run']['current_task_name'], '改名签到')
        self.rt.store.delete_task(task['id'], 2)
        detail = await (await self.client.get('/api/runs/' + run['id'])).json()
        self.assertEqual(detail['run']['wave'], {'index': 1, 'total': 2, 'time': '14:30'})
        listing = (await (await self.client.get('/api/runs')).json())['items']
        self.assertEqual(next(r for r in listing if r['id'] == run['id'])['wave']['time'], '14:30')

        # Out-of-range wave_index rejected.
        t2 = await self.task(schedule={'time': '08:00', 'timezone': 'Asia/Shanghai'})
        p2 = await (await self.client.post(f"/api/tasks/{t2['id']}/preview", json={'revision': 1}, headers=self.headers)).json()
        self.assertNotIn('waves', p2)
        bad = await self.client.post(f"/api/tasks/{t2['id']}/run", json={
            'revision': 1, 'token': p2['token'], 'wave_index': 5,
        }, headers=self.headers)
        self.assertEqual(bad.status, 422)

    async def test_manual_wave1_reserves_1430_but_wave0_can_still_run(self):
        task = await self.task(
            schedule={'time': '10:20', 'timezone': 'Asia/Shanghai'},
            steps=[
                {'type': 'send', 'text': '早安'},
                {'type': 'send', 'text': '午安', 'at': '14:30'},
            ],
        )
        path = f"/api/tasks/{task['id']}"
        p = await (await self.client.post(path + '/preview', json={'revision': 1}, headers=self.headers)).json()
        self.assertEqual(p['default_wave_index'], 0)
        r1 = await (await self.client.post(path + '/run', json={
            'revision': 1, 'token': p['token'], 'wave_index': 1,
        }, headers=self.headers)).json()
        async with asyncio.timeout(3):
            while self.rt.store.get_run(r1['run']['id'])['status'] in ('queued', 'running'):
                await asyncio.sleep(0.01)
        # Manually trigger wave 0; it uses sign:{id}:{today} and still executes.
        run0 = await self.rt.engine.enqueue(task['id'], 1, 'manual:w0', 'manual', wave_index=0)
        await self.settle_engine(run0['id'])
        texts = [c['text'] for c in self.rt.gateway.calls]
        self.assertEqual(sorted(texts), ['午安', '早安'])
        # Preview now marks wave 0 reserved today and picks wave... both reserved -> default 0.
        p_after = await (await self.client.post(path + '/preview', json={'revision': 1}, headers=self.headers)).json()
        self.assertTrue(all(w['reserved_today'] for w in p_after['waves']))
        self.assertEqual(p_after['default_wave_index'], 0)

    async def test_manual_run_idempotent_replay_omitting_wave_index_across_default_shift(self):
        task = await self.task(
            schedule={'time': '10:20', 'timezone': 'Asia/Shanghai'},
            steps=[
                {'type': 'send', 'text': '早安'},
                {'type': 'send', 'text': '午安', 'at': '14:30'},
            ],
        )
        path = f"/api/tasks/{task['id']}"
        p = await (await self.client.post(path + '/preview', json={'revision': 1}, headers=self.headers)).json()
        self.assertEqual(p['default_wave_index'], 0)
        # Omit wave_index on first submit: default resolves to wave 0 and binds to token.
        first = await self.client.post(path + '/run', json={'revision': 1, 'token': p['token']}, headers=self.headers)
        self.assertEqual(first.status, 200, await first.text())
        run = (await first.json())['run']
        self.assertEqual(run['wave']['index'], 0)
        await self.settle_engine(run['id'])

        # Wave 0 is now reserved today, so current-time default_wave_index shifts to wave 1.
        p_after = await (await self.client.post(path + '/preview', json={'revision': 1}, headers=self.headers)).json()
        self.assertEqual(p_after['default_wave_index'], 1)

        # Same-token retry omitting wave_index must replay run 0, never recompute default wave 1.
        retry = await self.client.post(path + '/run', json={'revision': 1, 'token': p['token']}, headers=self.headers)
        self.assertEqual(retry.status, 200, await retry.text())
        replay_run = (await retry.json())['run']
        self.assertEqual(replay_run['id'], run['id'])
        self.assertEqual(replay_run['wave']['index'], 0)

        # Explicit wave_index=0 also matches the bound wave.
        retry_explicit = await self.client.post(
            path + '/run', json={'revision': 1, 'token': p['token'], 'wave_index': 0}, headers=self.headers)
        self.assertEqual(retry_explicit.status, 200)

        # Explicit different wave_index on an already-completed token is still a 409 conflict.
        mismatch = await self.client.post(
            path + '/run', json={'revision': 1, 'token': p['token'], 'wave_index': 1}, headers=self.headers)
        self.assertEqual(mismatch.status, 409)
        self.assertEqual((await mismatch.json())['error']['code'], 'confirmation_mismatch')

        # Also replay without wave_index after task edit removed wave 1 (revision bumped to 2).
        edited = await self.client.patch(path, json={
            'revision': 1, 'steps': [{'type': 'send', 'text': '早安'}],
        }, headers=self.headers)
        self.assertEqual(edited.status, 200)
        retry_after_edit = await self.client.post(
            path + '/run', json={'revision': 1, 'token': p['token']}, headers=self.headers)
        self.assertEqual(retry_after_edit.status, 200, await retry_after_edit.text())
        self.assertEqual((await retry_after_edit.json())['run']['id'], run['id'])
        # Omitted wave_index on replay does not revalidate against new waves; a different explicit wave still conflicts.
        mismatch_after_edit = await self.client.post(
            path + '/run', json={'revision': 1, 'token': p['token'], 'wave_index': 1}, headers=self.headers)
        self.assertEqual(mismatch_after_edit.status, 409)

    async def test_manual_run_revision_conflict_checked_before_wave_index_validation(self):
        task = await self.task(
            schedule={'time': '10:20', 'timezone': 'Asia/Shanghai'},
            steps=[
                {'type': 'send', 'text': '早安'},
                {'type': 'send', 'text': '午安', 'at': '14:30'},
            ],
        )
        path = f"/api/tasks/{task['id']}"
        p = await (await self.client.post(path + '/preview', json={'revision': 1}, headers=self.headers)).json()
        edited = await self.client.patch(path, json={
            'revision': 1, 'steps': [{'type': 'send', 'text': '早安'}],
        }, headers=self.headers)
        self.assertEqual(edited.status, 200)
        self.assertEqual((await edited.json())['revision'], 2)

        for wave_index in (1, 9):
            stale = await self.client.post(path + '/run', json={
                'revision': 1, 'token': p['token'], 'wave_index': wave_index,
            }, headers=self.headers)
            self.assertEqual(stale.status, 409, await stale.text())
            self.assertEqual((await stale.json())['error']['code'], 'revision_conflict')

        omitted = await self.client.post(
            path + '/run', json={'revision': 1, 'token': p['token']}, headers=self.headers)
        self.assertEqual(omitted.status, 409)
        self.assertEqual((await omitted.json())['error']['code'], 'revision_conflict')
        self.assertEqual(self.rt.store.list_runs(), [])

    async def test_overview_and_task_views_next_run_at_skip_finished_waves(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        tz = ZoneInfo('Asia/Shanghai')
        now_local = datetime.now(tz)
        base = (now_local.replace(second=0, microsecond=0) + timedelta(minutes=5)).strftime('%H:%M')
        later = (now_local.replace(second=0, microsecond=0) + timedelta(hours=3)).strftime('%H:%M')
        task = await self.task(
            schedule={'time': base, 'timezone': 'Asia/Shanghai'},
            steps=[
                {'type': 'send', 'text': '第一时段'},
                {'type': 'send', 'text': '第二时段', 'at': later},
            ],
        )
        self.assertIn(task['next_run_at'], (None, task['next_run_at']))
        detail = await (await self.client.get('/api/tasks')).json()
        item = next(t for t in detail['items'] if t['id'] == task['id'])
        local_next = datetime.fromisoformat(item['next_run_at']).astimezone(tz)
        self.assertEqual(local_next.strftime('%H:%M'), base)
        # Reserve wave 0 by manual run of wave 0.
        run0 = await self.rt.engine.enqueue(task['id'], 1, 'manual:0', 'manual', wave_index=0)
        await self.settle_engine(run0['id'])
        overview = await (await self.client.get('/api/overview')).json()
        upcoming = next(t for t in overview['upcoming'] if t['id'] == task['id'])
        self.assertEqual(datetime.fromisoformat(upcoming['next_run_at']).astimezone(tz).strftime('%H:%M'), later)

    async def settle_engine(self, run_id):
        async with asyncio.timeout(3):
            while self.rt.store.get_run(run_id)['status'] in ('queued', 'running'):
                await asyncio.sleep(0.01)


class LiveBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_deleting_live_account_disconnects_and_removes_local_session(self):
        from task_manager.gateway import FakeGateway
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            settings = Settings(mode='live', data_dir=root, seed_demo=False,
                                admin_password='long-synthetic-test-password')
            gateway = FakeGateway()
            client = TestClient(TestServer(create_app(settings, gateway=gateway)))
            await client.start_server()
            try:
                login = await client.post('/api/auth/login', json={
                    'username': 'admin', 'password': settings.admin_password,
                })
                csrf = (await login.json())['csrf_token']
                session = root / 'sessions' / 'qr-test' / 'login.session'
                session.parent.mkdir(parents=True)
                session.write_bytes(b'authorized session')
                sidecar = Path(str(session) + '-wal')
                sidecar.write_bytes(b'pending session data')
                account = client.app[RUNTIME].store.create_account(
                    '本地会话账号', mode='live', account_id='tg_123', session_path=str(session),
                )
                await gateway.connect(account)
                client.app[RUNTIME].store.set_account_status(account['id'], 'online')

                response = await client.delete(
                    '/api/accounts/' + account['id'],
                    json={'revision': account['revision']},
                    headers={'X-CSRF-Token': csrf},
                )
                self.assertEqual(response.status, 200, await response.text())
                self.assertFalse(session.exists())
                self.assertFalse(sidecar.exists())
                self.assertFalse(session.parent.exists())
                self.assertFalse(gateway.is_connected(account['id']))
                self.assertEqual(client.app[RUNTIME].store.list_accounts(), [])
            finally:
                await client.close()

    async def test_password_throttle_and_strict_cookie_with_sso_enabled(self):
        from task_manager.gateway import FakeGateway
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(mode='live', data_dir=Path(directory), secure_cookie=True,
                                admin_password='long-synthetic-test-password', sso_enabled=True,
                                public_origin='https://tg.zhangzk.cn', bridge_token='synthetic')
            async with TestClient(TestServer(create_app(settings, FakeGateway()))) as client:
                path = '/api/auth/login'
                valid = {'username': 'admin', 'password': settings.admin_password}
                login = await client.post(path, json=valid)
                self.assertEqual(login.status, 200)
                cookie = login.cookies['tgm_session']
                self.assertEqual(cookie['samesite'], 'Strict')
                self.assertTrue(cookie['secure'])
                self.assertTrue(cookie['httponly'])
                self.assertEqual(cookie['max-age'], '43200')
                for _ in range(8):
                    self.assertEqual((await client.post(path, json=valid | {'password': 'wrong'})).status, 401)
                self.assertEqual((await client.post(path, json=valid)).status, 429)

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
