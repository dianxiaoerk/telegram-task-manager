"""Network boundary regressions for receipt attribution and durable sends."""
import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from test_sign_execution import SignExecutionTests


class SignIntegrationV15Tests(unittest.IsolatedAsyncioTestCase):
    setUp = SignExecutionTests.setUp
    execute = SignExecutionTests.execute
    async def trusted_reply(self, text):
        async def get_sender():
            return SimpleNamespace(id=123, bot=True)
        async def messages(*args, **kwargs):
            return [SimpleNamespace(id=50, chat_id=-100777, sender_id=123, get_sender=get_sender,
                                    message=text, date=datetime.datetime.now(datetime.timezone.utc),
                                    reply_to_msg_id=42, out=False, media=None)]
        self.client.get_messages = messages

    async def test_reliable_success_is_saved_with_links_and_reward(self):
        await self.trusted_reply('签到成功，获得 5 积分，连续签到 3 天')
        result = await self.execute()
        row = self.history.recent(self.task['id'])[0]
        self.assertEqual(row['result'], 'success')
        self.assertEqual(row['points'], '5')
        self.assertEqual(row['streak'], 3)
        self.assertEqual(row['receipt_url'], 'https://t.me/c/777/50')
        self.assertNotIn('PRIVATE-COMMAND', self.history.path.read_text())

    async def test_untrusted_human_cannot_confirm_sign(self):
        await self.trusted_reply('签到成功')
        async def human():
            return SimpleNamespace(id=123, bot=False)
        original = self.client.get_messages
        async def messages(*args, **kwargs):
            rows = await original(*args, **kwargs)
            rows[0].get_sender = human
            return rows
        self.client.get_messages = messages
        await self.execute()
        self.assertEqual(self.history.recent(self.task['id'])[0]['result'], 'unknown')

    async def test_network_attempt_persisted_before_send(self):
        original = self.client.send_message
        async def send(*args, **kwargs):
            self.assertGreaterEqual(self.history.recent(self.task['id'])[0]['attempted'], 1)
            return await original(*args, **kwargs)
        self.client.send_message = send
        await self.execute()

    async def test_unknown_send_cannot_repeat_after_restart(self):
        from sign_history import RunHistory
        await self.execute()
        recovered = RunHistory(self.history.path)
        self.assertTrue(recovered.manual_blocked(self.task))
