"""Prove task opt-in, private-message checks and local-first ordering end to end."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestClient, TestServer
from telethon import types

from task_manager.api import create_app, RUNTIME
from task_manager.config import Settings
from task_manager.packets.ai import AIProvider
from task_manager.packets.diagnostics import color_sample
from tests_v3 import test_packet_workflows as workflow
from tests_v3.test_packet_workflows import message, quiz


def knowledge():
    return message(502, types.KeyboardButtonCallback('上海', b'other'),
                   types.KeyboardButtonCallback('北京', b'right'),
                   text='知识问答：中国的首都是哪座城市？', reply=501)


def photo_question():
    text, labels, expected, content = color_sample()
    buttons = [types.KeyboardButtonCallback(name, b'correct' if name == expected else name.encode())
               for name in labels]
    msg = message(502, *buttons, text=text, reply=501)
    msg.media = types.MessageMediaPhoto(photo=types.Photo(
        id=912, access_hash=64, file_reference=b'opaque', date=datetime.now(timezone.utc),
        sizes=[types.PhotoSize('m', 160, 160, len(content))], dc_id=3))
    return msg, expected, content


class QuizFlowTests(unittest.IsolatedAsyncioTestCase):
    draft = workflow.PacketFlowTests.draft
    trigger = workflow.PacketFlowTests.trigger
    settled = workflow.PacketFlowTests.settled

    async def asyncSetUp(self):
        await workflow.PacketFlowTests.asyncSetUp(self)
        self.provider = AsyncMock(vision=True)
        self.provider.choose.return_value = '北京'
        self.rt.ai = self.engine._packets.ai = self.provider

    async def test_local_arithmetic_even_when_service_enabled(self):
        self.client.response = quiz()
        await self.trigger(ai='vision')
        await self.settled('submitted')
        self.assertEqual([r.data for r in self.client.requests], [b'correct'])
        self.provider.choose.assert_not_awaited()

    async def test_local_only_does_not_forward_a_knowledge_question(self):
        self.client.response = knowledge()
        await self.trigger()
        await self.settled('failed')
        self.provider.choose.assert_not_awaited()
        self.assertFalse(self.client.requests)

    async def test_third_party_is_limited_to_ordinary_text_and_candidates(self):
        self.client.response = knowledge()
        await self.trigger(ai='text')
        await self.settled('submitted')
        self.provider.choose.assert_awaited_once_with('知识问答：中国的首都是哪座城市？', ['上海','北京'], None)
        self.assertEqual([r.data for r in self.client.requests], [b'right'])
        history = await (await self.http.get(self.path)).json()
        self.assertIn('AI', history['actions'][-1]['reason'])
        self.assertNotIn('北京', str(history))
        self.assertEqual(history['source_url'], 'https://t.me/c/123/81')

    async def test_ai_may_not_guess_an_ambiguous_arithmetic_question(self):
        self.client.response = message(502, types.KeyboardButtonCallback('27', b'a'),
                                       types.KeyboardButtonCallback('27.0', b'b'), text='6×4+3=?', reply=501)
        await self.trigger(ai='text')
        await self.settled('failed')
        self.assertFalse(self.client.requests)
        self.provider.choose.assert_not_awaited()

    async def test_choice_replaced_while_waiting_is_never_clicked(self):
        self.client.response = knowledge()
        async def edited(*args):
            self.client.private[502].reply_markup.rows[0].buttons[0].data = b'changed'
            return '北京'
        self.provider.choose.side_effect = edited
        await self.trigger(ai='text')
        await self.settled('failed')
        self.assertFalse(self.client.requests)

    async def test_image_uses_only_a_supported_photo_when_opted_in(self):
        self.client.response, right, data = photo_question()
        self.client.download_media = AsyncMock(return_value=data)
        self.provider.choose.return_value = right
        await self.trigger(ai='vision')
        await self.settled('submitted')
        self.client.download_media.assert_awaited_once()
        self.assertIs(self.client.download_media.call_args.kwargs['file'], bytes)
        self.assertEqual(self.client.download_media.call_args.kwargs['thumb'], 'm')
        self.assertEqual(self.provider.choose.call_args.args[-1], data)
        self.assertEqual([r.data for r in self.client.requests], [b'correct'])

    async def test_verification_and_unlabelled_media_do_not_leave_telegram(self):
        self.client.response, _, _ = photo_question()
        self.client.response.message = '安全验证：看图选择'
        self.client.download_media = AsyncMock()
        await self.trigger(ai='vision')
        await self.settled('failed')
        self.client.download_media.assert_not_awaited()
        self.provider.choose.assert_not_awaited()
        self.assertFalse(self.client.requests)

    async def test_text_only_never_downloads_photo(self):
        self.client.response, _, _ = photo_question()
        self.client.download_media = AsyncMock()
        await self.trigger(ai='text')
        await self.settled('failed')
        self.client.download_media.assert_not_awaited()
        self.provider.choose.assert_not_awaited()

    async def test_stop_during_ai_does_not_submit_a_late_answer(self):
        self.client.response = knowledge()
        started = asyncio.Event()
        async def delayed(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return '北京'
        self.provider.choose.side_effect = delayed
        await self.trigger(ai='text')
        async with asyncio.timeout(2):
            await started.wait()
            await self.engine.cancel(self.run_id)
        await self.settled('cancelled')
        self.assertFalse(self.client.requests)

    async def test_no_service_when_disabled_and_no_ai_for_mini_apps(self):
        self.rt.ai = None
        for mode in ('quiz','auto','mini_app'):
            with self.subTest(mode=mode):
                response = await self.http.post('/api/tasks', headers=self.headers,
                                                json=self.draft(mode,ai='vision'))
                self.assertEqual(response.status, 422)
                self.assertIn('steps.0.packet.ai',(await response.json())['error']['fields'])
        self.assertFalse(self.store.list_tasks())


class DiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_health_sample_is_fixed_csrf_protected_and_redacted(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = Settings(mode='live', data_dir=Path(folder.name), admin_password='testing-credentials-here',
                            ai_base='https://provider.example.invalid/v1', ai_key='credential-for-test',
                            ai_model='fixture', ai_vision=True)
        server = TestClient(TestServer(create_app(settings)))
        self.addAsyncCleanup(server.close)
        await server.start_server()
        self.assertEqual((await server.post('/api/ai/test',json={'kind':'text'})).status,401)
        login = await server.post('/api/auth/login',json={'username':'admin','password':settings.admin_password})
        headers = {'X-CSRF-Token': (await login.json())['csrf_token']}
        data = await (await server.get('/api/settings')).json()
        self.assertTrue(data['capabilities']['ai'])
        self.assertTrue(data['ai']['vision'])
        self.assertNotIn(settings.ai_key,str(data))
        self.assertNotIn(settings.ai_key,repr(settings))
        self.assertIsInstance(server.app[RUNTIME].ai,AIProvider)
        self.assertEqual((await server.post('/api/ai/test',json={'kind':'text'})).status,403)
        with patch.object(AIProvider,'choose',new_callable=AsyncMock,return_value='太阳') as answer:
            response = await server.post('/api/ai/test',headers=headers,json={'kind':'text','text':'user data'})
            self.assertEqual(response.status,422)
            answer.assert_not_called()
            response = await server.post('/api/ai/test',headers=headers,json={'kind':'text'})
            self.assertTrue((await response.json())['ok'])
            self.assertNotIn('user data',str(answer.call_args))
            response = await server.post('/api/ai/test',headers=headers,json={'kind':'vision'})
            self.assertFalse((await response.json())['ok'])
            self.assertTrue(answer.call_args.args[2].startswith(b'\x89PNG'))

    async def test_demo_ignores_service_credentials(self):
        with patch.dict('os.environ', {'TGM_AI_KEY':'test-value','TGM_AI_BASE':'https://test.invalid/v1',
                                       'TGM_AI_MODEL':'fixture', 'TGM_AI_VISION':'true'}):
            settings = Settings.from_env(demo=True)
            self.assertFalse(settings.ai_key or settings.ai_vision or settings.ai_base)
