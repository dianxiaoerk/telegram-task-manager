import asyncio

from task_manager.engine import Engine
from task_manager.gateway import GatewayUncertain
from task_manager.models import DomainError
from tests_v3.test_engine import EngineCase


class LifecycleTests(EngineCase):
    async def test_shutdown_joins_a_finished_run_before_its_scheduled_callback(self):
        errors = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()
        loop.set_exception_handler(lambda loop, context: errors.append(context))
        try:
            task = self.task()
            run = await self.engine.enqueue(task['id'], 1, 'finishing', 'manual')
            job = self.engine._queue.jobs[run['id']]
            # Finish the job while its completion callback is still in the ready queue.
            # Python 3.14 gather can complete without yielding for an already-done job.
            while not job.done():
                await asyncio.sleep(0)
            await self.engine.close()
            await asyncio.sleep(0)
            self.assertEqual(self.store.get_run(run['id'])['status'], 'submitted')
            self.assertFalse(self.engine._queue.entries)
            self.assertEqual(errors, [])
        finally:
            loop.set_exception_handler(previous)

    async def test_an_old_due_list_cannot_submit_a_completed_retraction_twice(self):
        for message_id in [41, 42]:
            self.store.add_retraction(self.account['id'], '@example_bot', message_id,
                                      f'2020-01-01T00:00:{message_id}Z')
        entered, release = asyncio.Event(), asyncio.Event()
        sent = []

        async def delete(account_id, target, message_id):
            sent.append(message_id)
            if message_id == 41:
                entered.set()
                await release.wait()

        self.gateway.delete = delete
        first = asyncio.create_task(self.engine.retract_due())
        try:
            await asyncio.wait_for(entered.wait(), 1)
            await self.engine.retract_due()
        finally:
            release.set()
            await first
        self.assertEqual(sent, [41, 42])

    async def test_disabling_during_delete_resolution_pauses_before_submission(self):
        self.store.add_retraction(self.account['id'], '@example_bot', 42, '2020-01-01T00:00:00Z')
        before = self.gateway._before_action

        async def disable(account_id):
            self.store.update_account(account_id, 1, {'enabled': False})
            await before(account_id)

        self.gateway._before_action = disable
        await self.engine.retract_due()
        self.assertEqual(self.gateway.calls, [])
        self.assertEqual(len(self.store.due_retractions('2100-01-01T00:00:00Z')), 1)

    async def test_close_before_first_turn_cancels_durable_queue(self):
        task = self.task()
        runs = [await self.engine.enqueue(task['id'], task['revision'], str(i), 'manual')
                for i in range(3)]
        await self.engine.close()
        self.assertFalse(self.engine._queue.entries)
        for run in runs:
            self.assertEqual(self.store.get_run(run['id'])['status'], 'cancelled')
        self.engine = Engine(self.store, self.gateway)
        await self.engine.start()
        self.assertFalse(self.engine._queue.entries)
        self.assertEqual(self.gateway.calls, [])

    async def test_stop_accepting_blocks_new_work_and_close_still_drains(self):
        task = self.task(steps=[{'type': 'wait', 'seconds': 60}, {'type': 'send', 'text': 'later'}])
        run = await self.engine.enqueue(task['id'], task['revision'], 'accepted', 'manual')
        await asyncio.sleep(0)
        self.assertEqual(self.store.get_run(run['id'])['status'], 'running')
        self.store.add_retraction(self.account['id'], task['target'], 42, '2020-01-01T00:00:00Z')
        self.engine.stop_accepting()
        with self.assertRaises(DomainError) as caught:
            await self.engine.enqueue(task['id'], task['revision'], 'new', 'manual')
        self.assertEqual(caught.exception.code, 'stopping')
        await self.engine.retract_due()
        await self.engine.close()
        await self.engine.close()
        self.assertFalse(self.engine._queue.entries)
        self.assertEqual(self.store.get_run(run['id'])['status'], 'cancelled')
        self.assertEqual(len(self.store.list_runs()), 1)
        self.assertEqual(len(self.store.due_retractions('2100-01-01T00:00:00Z')), 1)
        self.assertEqual(self.gateway.calls, [])

    async def test_stop_during_startup_cannot_reopen_admission(self):
        task = self.task()
        engine = Engine(self.store, self.gateway)
        engine.stop_accepting()
        try:
            await engine.start()
            with self.assertRaises(DomainError) as caught:
                await engine.enqueue(task['id'], task['revision'], 'late', 'manual')
            self.assertEqual(caught.exception.code, 'stopping')
            self.assertEqual(self.store.list_runs(), [])
        finally:
            await engine.close()

    async def test_retraction_cancellation_wrapped_by_transport_still_propagates(self):
        item = self.store.add_retraction(self.account['id'], '@example_bot', 42, '2020-01-01T00:00:00Z')
        self.store.add_retraction(self.account['id'], '@example_bot', 43, '2020-01-02T00:00:00Z')
        entered = asyncio.Event()

        async def delete(account_id, target, message_id):
            if message_id == 42:
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError as error:
                    # A mutating RPC can turn cancellation into an uncertain result.
                    raise GatewayUncertain() from error

        self.gateway.delete = delete
        worker = asyncio.create_task(self.engine.retract_due())
        await asyncio.wait_for(entered.wait(), 1)
        worker.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await worker
        status = self.store._conn.execute('SELECT status FROM retractions WHERE id = ?', (item['id'],)).fetchone()
        self.assertEqual(status[0], 'unknown')
        pending = self.store.due_retractions('2100-01-01T00:00:00Z')
        self.assertEqual([row['message_id'] for row in pending], [43])
