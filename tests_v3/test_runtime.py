import asyncio
import tempfile
import unittest
from pathlib import Path

from task_manager.auth import Auth
from task_manager.config import Settings
from task_manager.gateway import FakeGateway
from task_manager.models import DomainError
from task_manager.runtime import Runtime


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_retraction_does_not_block_scheduled_tick(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as directory:
            runtime = Runtime(Settings(data_dir=Path(directory), seed_demo=False), FakeGateway(simulation_delay=0))
            await runtime.start()
            entered, release, scheduled = asyncio.Event(), asyncio.Event(), asyncio.Event()
            clock = [datetime(2026, 12, 16, 7, 59, 59, tzinfo=timezone.utc)]
            original_tick = runtime.engine.tick
            async def tick():
                await original_tick(clock[0])
                if clock[0].minute == 0:
                    scheduled.set()
            async def blocked_delete(*args):
                entered.set()
                await release.wait()
            runtime.engine.tick = tick
            runtime.gateway.delete = blocked_delete
            try:
                account = runtime.store.create_account('调度测试')
                await runtime.gateway.connect(account)
                task = runtime.store.create_task(dict(name='独立计划', kind='sign', account_id=account['id'], target='200',
                    schedule={'time': '08:00', 'timezone': 'UTC'}, steps=[{'type': 'send', 'text': '/checkin'}]))
                runtime.store._conn.execute("UPDATE tasks SET updated_at='2026-12-15T00:00:00Z' WHERE id=?", (task['id'],))
                runtime.store.add_retraction(account['id'], '100', 55, '2026-12-15T00:00:00Z')
                await asyncio.wait_for(entered.wait(), 2)
                clock[0] = datetime(2026, 12, 16, 8, 0, 30, tzinfo=timezone.utc)
                await asyncio.wait_for(scheduled.wait(), 1.5)
                self.assertEqual(len(runtime.store.list_runs(task_id=task['id'])), 1)
            finally:
                release.set()
                await runtime.close()

    async def test_instance_lock_and_idempotent_close(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(data_dir=Path(directory), seed_demo=False)
            first, second = Runtime(settings), Runtime(settings)
            await first.start()
            try:
                with self.assertRaisesRegex(RuntimeError, '已有运行实例'):
                    await second.start()
            finally:
                await first.close()
                await first.close()
            await second.start()
            await second.close()

    async def test_cleanup_failure_releases_store_and_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(data_dir=Path(directory), seed_demo=False)
            class FailingGateway(FakeGateway):
                async def close(self):
                    await super().close()
                    raise OSError('synthetic close failure')
            runtime = Runtime(settings, FailingGateway())
            await runtime.start()
            await runtime.close()
            self.assertIsNone(runtime.store)
            other = Runtime(settings)
            await other.start()
            await other.close()

    async def test_partial_start_failure_releases_all_resources(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(data_dir=Path(directory), seed_demo=False)
            runtime = Runtime(settings)
            with patch('task_manager.runtime.Auth', side_effect=OSError('synthetic init failure')):
                with self.assertRaises(OSError):
                    await runtime.start()
            self.assertIsNone(runtime.store)
            other = Runtime(settings)
            await other.start()
            await other.close()

    async def test_shutdown_cancellation_waits_for_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Runtime(Settings(data_dir=Path(directory), seed_demo=False))
            await runtime.start()
            entered, release = asyncio.Event(), asyncio.Event()
            original = runtime.gateway.close
            async def slow_close():
                entered.set()
                await release.wait()
                await original()
            runtime.gateway.close = slow_close
            closing = asyncio.create_task(runtime.close())
            await entered.wait()
            closing.cancel()
            await asyncio.sleep(0)
            self.assertFalse(closing.done())
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await closing
            self.assertIsNone(runtime.store)

    async def test_disable_during_connection_does_not_revive_account(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = Runtime(Settings(data_dir=Path(directory), seed_demo=False))
            await runtime.start()
            try:
                account = runtime.store.create_account('慢连接')
                entered, release = asyncio.Event(), asyncio.Event()
                original = runtime.gateway.connect
                async def slow(account):
                    entered.set()
                    await release.wait()
                    await original(account)
                runtime.gateway.connect = slow
                pending = asyncio.create_task(runtime.sync_account(account['id']))
                await entered.wait()
                runtime.store.update_account(account['id'], account['revision'], {'enabled': False})
                release.set()
                await pending
                self.assertFalse(runtime.gateway.is_connected(account['id']))
                current = runtime.store.get_account(account['id'])
                self.assertFalse(current['enabled'])
                self.assertEqual(current['status'], 'offline')
            finally:
                await runtime.close()


class AuthTests(unittest.TestCase):
    def test_password_and_bounded_attempts(self):
        auth = Auth(Settings(admin_password='long-synthetic-test-password'))
        for _ in range(8):
            with self.assertRaises(DomainError) as error:
                auth.login('admin', 'wrong', 'peer')
            self.assertEqual(error.exception.status, 401)
        with self.assertRaises(DomainError) as error:
            auth.login('admin', 'long-synthetic-test-password', 'peer')
        self.assertEqual(error.exception.status, 429)
        session = auth.login('admin', 'long-synthetic-test-password', 'other-peer')
        self.assertNotEqual(session['id'], session['csrf_token'])

    def test_live_configuration_requires_explicit_credentials(self):
        from unittest.mock import patch
        with patch.dict('os.environ', {}, clear=True):
            with self.assertRaises(ValueError):
                Settings.from_env()
            self.assertEqual(Settings.from_env(demo=True).mode, 'demo')

    def test_workspace_timezone_is_configurable_and_validated(self):
        from unittest.mock import patch
        with patch.dict('os.environ', {'TGM_TIMEZONE': 'Pacific/Kiritimati'}, clear=True):
            self.assertEqual(Settings.from_env(demo=True).timezone, 'Pacific/Kiritimati')
        with patch.dict('os.environ', {'TGM_TIMEZONE': 'Mars/Nowhere'}, clear=True):
            with self.assertRaises(ValueError):
                Settings.from_env(demo=True)

    def test_explicit_public_origin_uses_secure_cookie_without_trusting_forwarded_headers(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        with patch.dict('os.environ', {'TGM_PUBLIC_ORIGIN': 'https://tasks.example.test'}, clear=True):
            settings = Settings.from_env(demo=True)
        self.assertTrue(settings.secure_cookie)
        auth = Auth(settings)
        request = SimpleNamespace(scheme='http', host='127.0.0.1:20225', headers={'Origin': settings.public_origin})
        auth.check_origin(request)
        request.headers = {'Origin': 'https://attacker.test', 'X-Forwarded-Host': 'attacker.test', 'X-Forwarded-Proto': 'https'}
        with self.assertRaises(DomainError):
            auth.check_origin(request)
        with patch.dict('os.environ', {'TGM_PUBLIC_ORIGIN': 'https://tasks.example.test/path'}, clear=True):
            with self.assertRaises(ValueError):
                Settings.from_env(demo=True)


if __name__ == '__main__':
    unittest.main()
