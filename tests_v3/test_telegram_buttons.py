"""Offline Telethon markup through the event and action paths."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from telethon import types

from task_manager.execution.events import matches
from task_manager.gateway import GatewayRejected, TelethonGateway, submission_guard
from task_manager.transport.submission import button_labels
from tests_v3.test_gateway import VirtualClient


def inline(*rows):
    return types.ReplyInlineMarkup([types.KeyboardButtonRow(row) for row in rows])


def group_message(markup):
    return types.Message(id=81, peer_id=types.PeerChannel(123), from_id=types.PeerUser(777),
                         message='群红包', reply_markup=markup)


class TelegramButtonTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.received = []

        async def receive(account_id, payload):
            self.received.append(payload)

        self.gateway = TelethonGateway(0, '', directory.name, event_handler=receive)
        self.addAsyncCleanup(self.gateway.close)
        self.client = VirtualClient(Path(directory.name) / 'offline', {}, {})
        self.client._self_id = 999
        self.client._mb_entity_cache = {}
        self.client.entity = types.InputPeerChannel(123, 0)
        await self.client.connect()
        await self.gateway._adopt_client({'id': 'one'}, self.client, guard=lambda: True)
        self.task = dict(kind='monitor', account_id='one', target='-1000000000123',
                         match=dict(include=['红包'], buttons=['领取红包'], sender='777'))

    async def test_new_and_edited_events_read_all_rows_without_cached_chat(self):
        markup = inline(
            [types.KeyboardButtonCallback(' ', b'blank'), types.KeyboardButtonUrl(' 详情 ', 'https://example.invalid/')],
            [types.KeyboardButtonCallback('领取红包', b'claim')],
        )
        for callback, builder in self.client.handlers:
            event = builder.Event(group_message(markup))
            event._set_client(self.client)
            self.assertIsNone(event.message.buttons)
            await callback(event)
        self.assertEqual([event['edited'] for event in self.received], [False, True])
        for event in self.received:
            self.assertEqual(event['buttons'], [' 详情 ', '领取红包'])
            self.assertTrue(matches(self.task, event))

    async def test_refresh_and_click_with_uncached_inline_switch_bot(self):
        latest = group_message(inline([types.KeyboardButtonCallback('领取红包', b'fresh')],
                                      [types.KeyboardButtonSwitchInline('分享', 'share')]))
        latest._finish_init(self.client, {}, self.client.entity)
        self.assertIsNone(latest.buttons)
        self.client.plan['message'] = latest
        event = dict(target=self.task['target'], message_id=81, sender='777', buttons=['领取红包'])
        with submission_guard(lambda: None, task=self.task, event=event):
            await self.gateway.click('one', self.task['target'], '领取红包', 81)
        self.assertEqual(self.client.reads, [{'ids': 81}])
        self.assertEqual([(req.msg_id, req.data) for req in self.client.requests], [(81, b'fresh')])

    async def test_sign_lookup_and_click_read_the_correlated_raw_reply_again(self):
        self.client.entity = types.User(777, bot=True, access_hash=0)

        def reply(data):
            return types.Message(id=502, peer_id=types.PeerUser(777),
                                 reply_to=types.MessageReplyHeader(reply_to_msg_id=501),
                                 reply_markup=inline([types.KeyboardButtonCallback('签到', data)]))

        self.client.plan.update(recent=[reply(b'first')], message=reply(b'updated'))
        source = await self.gateway.find_button_message('one', '777', '签到', 501)
        with submission_guard(lambda: None, task={'kind': 'sign'}, reply_to_message_id=501):
            await self.gateway.click('one', '777', '签到', source)
        self.assertEqual([(req.msg_id, req.data) for req in self.client.requests], [(502, b'updated')])

    async def test_changed_raw_markup_cannot_authorize_a_stale_cached_callback(self):
        claim = types.KeyboardButtonCallback('领取红包', b'old')
        url = types.KeyboardButtonUrl('领取红包', 'https://example.invalid/')
        for markup, labels in (
            (inline([claim], [claim]), ['领取红包', '领取红包']),
            (inline([claim, url]), ['领取红包', '领取红包']),
            (inline([url]), ['领取红包']),
            (types.ReplyKeyboardMarkup([types.KeyboardButtonRow([types.KeyboardButton('领取红包')])]), ['领取红包']),
            (inline(), []),
            (types.ReplyKeyboardHide(), []),
            (None, []),
        ):
            with self.subTest(markup=markup):
                latest = group_message(inline([claim]))
                latest._finish_init(self.client, {}, self.client.entity)
                self.assertTrue(latest.buttons)  # Populate Telethon's wrapper cache before the edit.
                latest.reply_markup = markup
                self.client.plan['message'] = latest
                self.assertEqual(button_labels(latest), labels)
                with self.assertRaises(GatewayRejected):
                    await self.gateway.click('one', self.task['target'], '领取红包', 81)
        self.assertEqual(self.client.requests, [])

    async def test_wrapper_only_messages_filter_blank_labels_and_keep_exact_text(self):
        message = group_message(inline([types.KeyboardButtonCallback('\t', b'blank'),
                                        types.KeyboardButtonCallback(' 领取红包 ', b'wrapped')]))
        message._finish_init(self.client, {}, self.client.entity)
        wrapped = SimpleNamespace(buttons=message.buttons, id=81, chat_id=message.chat_id, out=False)
        self.assertEqual(button_labels(wrapped), [' 领取红包 '])
        self.client.plan['message'] = wrapped
        await self.gateway.click('one', self.task['target'], ' 领取红包 ', 81)
        self.assertEqual([req.data for req in self.client.requests], [b'wrapped'])
