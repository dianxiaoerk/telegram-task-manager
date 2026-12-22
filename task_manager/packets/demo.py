"""Synthetic transport for the same guarded packet workflow and numeric solver."""
from types import SimpleNamespace

from ..models import matching_buttons
from ..transport import GatewayRejected
from ..transport.submission import current_submission
from .telegram import Entry, PacketSession, require_ordinary_activity


class DemoPacketSession(PacketSession):
    async def identify(self):
        self.bot_id = self.rule['bot'] or '@demo_activity_bot'

    async def prepare(self):
        self.check()
        self.bot = SimpleNamespace(username='demo_activity_bot')
        self.event = current_submission.get().event
        self.route = (self.event.get('demo_entry', 'start')
                      if self.rule['mode'] in ('quiz', 'auto') else 'direct')
        self.quiz = self.event.get('demo_quiz')
        if self.quiz is None and self.rule['mode'] in ('quiz', 'auto'):
            self.quiz = dict(text='数字验证：6×4+3=?', buttons=['A. 24', 'B. 27', 'C. 30'])

    async def group_entry(self, label):
        self.check()
        submission = current_submission.get()
        submission.check_destination(self.account, self.target)
        submission.event_message_id(self.source_id)
        require_ordinary_activity(self.event.get('text', ''))
        labels = matching_buttons(self.event['buttons'], submission.task['match'])
        if len(labels) != 1:
            raise GatewayRejected('模拟消息中没有唯一的活动入口')
        if self.rule['mode'] == 'mini_app':
            return Entry('webview', labels[0], self.source_id, data='https://demo.invalid/activity')
        return Entry('start' if self.route == 'start' else 'callback', labels[0], self.source_id)

    def _deliver(self, quiz, *, edit=False):
        mid = self.message.id if edit else self.gateway._allocate_message_id()
        buttons = [SimpleNamespace(text=label, data=label.encode()) for label in quiz['buttons']]
        self.message = SimpleNamespace(id=mid, message=quiz['text'], buttons=[buttons])
        self.receive(mid, edit, quiz['buttons'], self.message.message)

    def button_entry(self, message, label, *, private=False):
        require_ordinary_activity(label)
        if not private or [b.text for b in message.buttons[0]].count(label) != 1:
            raise GatewayRejected('模拟私聊按钮不唯一')
        return Entry('callback', label, message.id, True, label.encode())

    async def _private_message(self, message_id):
        self.check()
        if self.message.id != message_id:
            raise GatewayRejected('模拟消息来源已变化')
        require_ordinary_activity(self.message.message)
        return self.message

    def _options(self, message, labels):
        if not 2 <= len(labels) <= 20 or len(set(labels)) != len(labels):
            raise GatewayRejected('模拟选项不唯一，请手动核对')
        return tuple((b.text, b.data) for b in message.buttons[0])

    async def _record(self, kind, peer, text, mid, reply_to=None):
        await self.gateway._before_action(self.account)
        self.gateway.calls.append(dict(type=kind, account_id=self.account, target=peer,
                                       text=text, message_id=mid, reply_to=reply_to))

    async def start(self, entry, source):
        await self.recheck(source)
        self.listen()
        self.sent_id = self.gateway._allocate_message_id()
        await self._record('send', self.bot_id, '/start demo', self.sent_id)
        self._deliver(self.quiz)
        return self.sent_id, None

    async def callback(self, entry):
        await self.recheck(entry)
        if not entry.private:
            self.listen()
        await self._record('click', self.bot_id if entry.private else self.target, entry.label, entry.message_id)
        if not entry.private and self.route == 'callback_direct':
            return entry.message_id, SimpleNamespace(message='领取成功')
        if not entry.private and self.route == 'callback_silent':
            return entry.message_id, SimpleNamespace(message=None)
        if not entry.private and self.route == 'callback_start':
            return entry.message_id, SimpleNamespace(url='t.me/demo_activity_bot?start=demo')
        if not entry.private and self.route == 'callback_dm':
            self._deliver(dict(text='欢迎参与活动', buttons=['开始验证']))
            return entry.message_id, SimpleNamespace(message='请前往机器人私聊验证')
        if entry.kind == 'begin' or (not entry.private and self.quiz is not None):
            self._deliver(self.quiz, edit=entry.private)
            return entry.message_id, None
        return self._result(entry, entry.message_id)

    def _result(self, entry, mid):
        if entry.is_answer:
            self.answer_started = True
        if entry.is_answer and self.route == 'callback_dm':
            self._deliver(dict(text='验证通过', buttons=[self.rule['join_text']]), edit=True)
            return mid, None
        return mid, SimpleNamespace(message='模拟活动已结束')

    async def reply(self, entry):
        await self.recheck(entry)
        mid = self.gateway._allocate_message_id()
        await self._record('send', self.bot_id, entry.label, mid, entry.message_id)
        return self._result(entry, mid)

    async def open_app(self, entry, source, authorize):
        await self.recheck(source)
        authorize()
        return entry.data
