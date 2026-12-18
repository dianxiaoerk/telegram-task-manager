"""One verified Telegram bot conversation for one incoming activity message."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..transport import GatewayRejected, GatewayUncertain
from ..transport.submission import current_submission, is_message_id, iter_message_buttons, message_text
from .arithmetic import choose_arithmetic_option
from .links import parse_telegram_link


def require_ordinary_activity(text):
    if re.search(r'验证码|驗證碼|人机|人機|真人验证|真人驗證|反机器人|反機器人|安全验证|安全驗證|'
                 r'captcha|anti[\s-]?bot|verify.{0,12}human|prove.{0,12}human|'
                 r'密码|密碼|口令验证|登录|登入|授權登錄|one.time.password|two.factor|login code',
                 text, re.I):
        raise GatewayRejected('身份或人机验证需要本人在 Telegram 中完成')


@dataclass(frozen=True)
class Entry:
    kind: str
    label: str
    message_id: int
    private: bool = False
    data: bytes | str = field(default='', repr=False)
    question: str = field(default='', repr=False)
    options: tuple = field(default=(), repr=False)
    photo_id: int | None = None

    @property
    def is_app(self):
        return self.kind in ('mini_app', 'webview', 'simple_webview')

    @property
    def is_answer(self):
        return self.kind in ('answer', 'ai_answer')


def web_origin(url):
    if (not isinstance(url, str) or not url.isascii() or not url.isprintable()
            or '\\' in url or ' ' in url or len(url) > 16384):
        raise GatewayRejected('小程序地址无效，请在 Telegram 中核对')
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise GatewayRejected('小程序地址格式不正确') from None
    if (parsed.scheme != 'https' or not re.fullmatch(
            r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', parsed.netloc.lower())
            or parsed.netloc.lower().endswith(('.local', '.localhost', '.internal', '.lan'))):
        raise GatewayRejected('请在 Telegram 内手动检查小程序地址')
    return 'https://' + parsed.netloc.lower()


class PacketSession:
    def __init__(self, gateway, account_id, target, message_id, rule):
        self.gateway = gateway
        self.account = account_id
        self.target = target
        self.source_id = message_id
        self.rule = rule
        self.connection = gateway._lease(account_id)
        self.client = self.connection.client
        self.api = gateway._telethon()
        self.types = self.api.tl.types
        self.inbox = asyncio.Queue(maxsize=16)
        self.bot_id = rule['bot']
        self.bot = None
        self.source = None
        self.anchor = 0
        self.sent_id = None
        self.last_id = None
        self.last_question = None
        self.reply_targets = set()
        self.original = None
        self.claim = None
        self.interrupted = False
        self.clicked = set()
        self.launch_sent = False

    def check(self):
        self.gateway._check_lease(self.account, self.connection)
        if self.interrupted:
            raise GatewayRejected('机器人对话已中断或消息过多，请手动核对')

    def bind(self, entry, claim):
        self.original = entry
        self.claim = claim

    def interrupt(self):
        self.interrupted = True
        while not self.inbox.empty():
            self.inbox.get_nowait()
        self.inbox.put_nowait(None)

    def receive(self, message_id, edited, has_buttons):
        if self.interrupted or message_id <= self.anchor or (self.sent_id and message_id <= self.sent_id):
            return
        if has_buttons:
            try:
                if not self.claim(message_id):
                    self.interrupt()
                    return
            except Exception:
                self.interrupt()
                return
        if self.inbox.full():
            self.interrupt()
            return
        self.inbox.put_nowait((message_id, edited))

    async def prepare(self):
        """Resolve both peers before re-reading the source and choosing an action."""
        if not self.bot_id.isascii() or not self.bot_id.isdigit():
            raise GatewayRejected('领取机器人尚未绑定，请重新保存任务')
        _, self.bot = await self.gateway._resolve(self.account, self.bot_id, full=True)
        self.check()
        if self.gateway._bot_id(self.bot) != self.bot_id:
            raise GatewayRejected('领取机器人身份已变化')
        _, self.source = await self.gateway._resolve(self.account, self.target)
        self.check()
        submission = current_submission.get()
        submission.check_destination(self.account, self.target, self.gateway._peer_id(self.source))
        submission.event_message_id(self.source_id)
        if self.bot_id == self.target:
            raise GatewayRejected('请选择发红包的群组，领取机器人应单独填写')
        try:
            latest = await self.client.get_messages(self.bot, limit=1)
        except Exception:
            raise GatewayRejected('无法确定机器人最近对话，请检查机器人访问权限') from None
        self.check()
        if latest:
            self.anchor = latest[0].id
            if not is_message_id(self.anchor):
                raise GatewayRejected('无法确定机器人对话的起点')

    def listen(self):
        # Arm only at the first actual outgoing RPC. A bot can reply before
        # that call returns, but earlier messages cannot belong to this run.
        self.check()
        active = self.connection.packet_inboxes.get(self.bot_id)
        if active is not None and active is not self:
            raise GatewayRejected('此机器人已有正在进行的领取流程')
        self.connection.packet_inboxes[self.bot_id] = self

    def close(self):
        if self.connection.packet_inboxes.get(self.bot_id) is self:
            del self.connection.packet_inboxes[self.bot_id]

    def _verified_link(self, url):
        link = parse_telegram_link(url)
        if not link:
            raise GatewayRejected('无法识别的链接，请从原消息手动处理')
        username = getattr(self.bot, 'username', '') or ''
        aliases = {username.casefold()}
        for item in getattr(self.bot, 'usernames', None) or ():
            if getattr(item, 'active', False):
                aliases.add(item.username.casefold())
        if link.username not in aliases:
            raise GatewayRejected('链接指向的机器人与任务指定的机器人不一致')
        if link.kind == 'mini_app' and self.rule['mode'] == 'quiz':
            raise GatewayRejected('发现小程序入口，请在 Telegram 手动打开或改用小程序模式')
        return link

    def linked_entry(self, url, source):
        link = self._verified_link(url)
        return Entry(link.kind, source.label, source.message_id, source.private, link.url)

    def button_entry(self, message, label, *, private=False):
        require_ordinary_activity(message_text(message))
        buttons = [b for b in iter_message_buttons(message) if b.text == label]
        if len(buttons) != 1:
            raise GatewayRejected('找不到唯一的活动按钮，请核对完整文字')
        button = getattr(buttons[0], 'button', buttons[0])
        if getattr(button, 'requires_password', False):
            raise GatewayRejected('按钮要求密码，请在 Telegram 手动处理')
        if isinstance(button, self.types.KeyboardButtonUrl):
            link = self._verified_link(button.url)
            return Entry(link.kind, label, message.id, private, link.url)
        if isinstance(button, self.types.KeyboardButtonCallback):
            checked = self.gateway._callback(message, label)
            return Entry('callback', label, message.id, private, checked.data)
        if isinstance(button, (self.types.KeyboardButtonWebView, self.types.KeyboardButtonSimpleWebView)):
            if self.rule['mode'] == 'quiz':
                raise GatewayRejected('当前流程只允许答题，遇到小程序请手动处理')
            if not private and not self.from_bot(message):
                raise GatewayRejected('小程序按钮与指定机器人不匹配')
            web_origin(button.url)
            kind = 'webview' if isinstance(button, self.types.KeyboardButtonWebView) else 'simple_webview'
            return Entry(kind, label, message.id, private, button.url)
        raise GatewayRejected('暂不支持此按钮类型，请在 Telegram 手动核对')

    def from_bot(self, message):
        via = getattr(message, 'via_bot_id', None)
        return str(via or getattr(message, 'sender_id', None)) == self.bot_id

    async def group_entry(self, label):
        message = await self.gateway._refresh_message(
            self.account, self.connection, self.source, self.source_id)
        self.check()
        entry = self.button_entry(message, label)
        if entry.kind == 'callback' and not self.from_bot(message):
            # A normal callback is still permitted in auto mode. Only the actual
            # button owner can link an unsolicited private message to this click.
            if self.rule['mode'] != 'auto':
                raise GatewayRejected('原消息的按钮不属于指定机器人，请核对账号或选择直接领取')
            return Entry('direct', label, message.id, data=entry.data)
        return entry

    async def _private_message(self, message_id):
        try:
            message = await self.client.get_messages(self.bot, ids=message_id)
        except Exception:
            raise GatewayRejected('无法复核本次机器人消息，请到私聊查看') from None
        self.check()
        if (getattr(message, 'id', None) != message_id or getattr(message, 'out', None) is not False
                or self.gateway._message_chat(message) != self.bot_id
                or str(getattr(message, 'sender_id', None)) != self.bot_id
                or getattr(message, 'fwd_from', None) or getattr(message, 'via_bot_id', None)):
            raise GatewayRejected('机器人消息已变化或来源不匹配')
        require_ordinary_activity(message_text(message))
        peer = getattr(getattr(message, 'reply_to', None), 'reply_to_peer_id', None)
        if peer is not None and self.gateway._peer_id(peer) != self.bot_id:
            raise GatewayRejected('机器人回复引用了其他对话，请手动核对')
        reply = getattr(message, 'reply_to_msg_id', None)
        if reply is not None and reply != self.sent_id and reply not in self.reply_targets:
            raise GatewayRejected('机器人回复属于其他会话，请手动核对')
        return message

    def _photo_id(self, message):
        media = getattr(message, 'media', None)
        if not media:
            return None
        photo = getattr(media, 'photo', None)
        if (not isinstance(media, self.types.MessageMediaPhoto)
                or not isinstance(photo, self.types.Photo) or not photo.id
                or getattr(media, 'ttl_seconds', None) or getattr(message, 'noforwards', False)):
            raise GatewayRejected('仅支持普通活动题照片，其他媒体请手动处理')
        return photo.id

    async def _picture(self, message):
        sizes = []
        for thumb in message.media.photo.sizes:
            if isinstance(thumb, self.types.PhotoSize):
                size = thumb.size
            elif isinstance(thumb, self.types.PhotoSizeProgressive):
                size = max(thumb.sizes, default=0)
            else:
                continue
            if 0 < size <= 1024 * 1024 and max(thumb.w, thumb.h) <= 1600:
                sizes.append((size, thumb.type))
        if not sizes:
            raise GatewayRejected('没有大小合适的题图，请手动处理')
        def progress(received, total):
            self.check()
            if received > 1024 * 1024:
                raise GatewayRejected('题图过大，请手动处理')
        try:
            image = await self.client.download_media(
                message, file=bytes, thumb=max(sizes)[1], progress_callback=progress)
        except GatewayRejected:
            raise
        except Exception:
            raise GatewayRejected('无法读取本次活动题图片，请到 Telegram 内处理') from None
        self.check()
        if not isinstance(image, bytes) or not 0 < len(image) <= 1024 * 1024:
            raise GatewayRejected('题图读取失败或超过 1 MiB')
        return image

    def _options(self, message, labels):
        # The service can select an existing option, never a URL or an action payload.
        if not 2 <= len(labels) <= 20:
            raise GatewayRejected('选项数量异常，请手动处理')
        if len(set(labels)) != len(labels):
            raise GatewayRejected('题目包含重复选项，请手动处理')
        options = tuple((label, self.gateway._callback(message, label).data) for label in labels)
        if len({data for _, data in options}) != len(options):
            raise GatewayRejected('不同选项对应同一操作，请手动核对')
        return options

    async def _ai_answer(self, message, text, labels, provider):
        mode = self.rule.get('ai', 'off')
        if mode == 'off' or provider is None:
            raise GatewayRejected('本地算术无法确定唯一答案，请在机器人私聊处理')
        from .ai import is_ordinary_question
        photo_id = self._photo_id(message)
        if photo_id and (mode != 'vision' or not provider.vision):
            raise GatewayRejected('此任务未启用 AI 图片题，请手动处理')
        # Never use a model to guess an ambiguous or invalid arithmetic result.
        normalized = unicodedata.normalize('NFKC', text)
        if (re.search(r'算术|计算|計算|数学题|\d\s*[+*/×÷➕➖➗✖−-]', normalized)
                or not is_ordinary_question(text, labels, picture=bool(photo_id))):
            raise GatewayRejected('题目或选项不符合普通活动题条件，请手动处理')
        options = self._options(message, labels)
        if await self.group_entry(self.original.label) != self.original:
            raise GatewayRejected('原群入口已变化，未调用 AI')
        image = await self._picture(message) if photo_id else None
        current = await self._private_message(message.id)
        if (message_text(current) != text or self._photo_id(current) != photo_id
                or [b.text for b in iter_message_buttons(current)] != labels
                or self._options(current, labels) != options):
            raise GatewayRejected('题目已变化，未调用 AI')
        self.check()
        answer = await provider.choose(text, labels, image)
        self.check()
        if not isinstance(answer, str) or labels.count(answer) != 1:
            raise GatewayRejected('AI 未选出唯一选项，请手动处理')
        return Entry('ai_answer', answer, message.id, True, dict(options)[answer], text, options, photo_id)

    async def next_private(self, provider, *, can_answer=True):
        while True:
            received = await self.inbox.get()
            self.check()
            if received is None:
                raise GatewayRejected('机器人对话已中断或消息过多，请手动核对')
            message_id, edited = received
            if message_id <= self.anchor or (self.sent_id and message_id <= self.sent_id):
                continue
            if self.last_id and (message_id < self.last_id or (message_id == self.last_id and not edited)):
                continue
            message = await self._private_message(message_id)
            text = message_text(message)
            if self.last_id == message_id and text == self.last_question:
                continue
            labels = [b.text for b in iter_message_buttons(message)]
            media = getattr(message, 'media', None)
            if media and (not labels or self.rule['join_text'] in labels or self.rule['mode'] == 'mini_app'):
                raise GatewayRejected('含媒体的参与入口请到机器人私聊中核对')
            if not labels:
                if re.search(r'领取成功|已领|已抢|已结束|已过期|已参与|参与成功|回答正确|答题成功', text):
                    return None
                continue
            if self.rule['mode'] in ('mini_app', 'auto') and self.rule['join_text'] in labels:
                return self.button_entry(message, self.rule['join_text'], private=True)
            if self.rule['mode'] == 'mini_app':
                raise GatewayRejected('未找到指定的参与抽奖按钮，请在机器人对话核对')
            if not can_answer:
                raise GatewayRejected('已达到本轮答题上限，请手动处理后续题目')
            if not self.claim(message_id):
                raise GatewayRejected('本条私聊已有其他任务处理，请到机器人对话核对')
            answer = None if media else choose_arithmetic_option(text, labels)
            if answer is not None:
                options = self._options(message, labels)
                entry = Entry('answer', answer, message.id, True, dict(options)[answer], text, options)
            else:
                entry = await self._ai_answer(message, text, labels, provider)
            if (message.id, entry.data) in self.clicked:
                continue
            return entry

    async def recheck(self, entry):
        """No answer, link or callback may be chosen using a stale keyboard."""
        self.check()
        if entry.private:
            if await self.group_entry(self.original.label) != self.original:
                raise GatewayRejected('原群领取入口已改变，请手动核对')
            message = await self._private_message(entry.message_id)
            if entry.is_answer:
                labels = [b.text for b in iter_message_buttons(message)]
                if (message_text(message) != entry.question or self._photo_id(message) != entry.photo_id
                        or self._options(message, labels) != entry.options
                        or self.gateway._callback(message, entry.label).data != entry.data):
                    raise GatewayRejected('题目或选项已变化，未提交答案')
                return
            if getattr(message, 'media', None):
                raise GatewayRejected('含媒体的私聊消息需手动核对')
            latest = self.button_entry(message, entry.label, private=True)
        else:
            latest = await self.group_entry(entry.label)
        if latest != entry:
            raise GatewayRejected('领取入口已发生变化，请手动核对')

    async def start(self, entry, source):
        link = self._verified_link(entry.data)
        if link.kind != 'start' or self.sent_id:
            raise GatewayRejected('机器人启动参数不适用或已经使用')
        await self.recheck(source)
        self.listen()
        result = await self.gateway._rpc(lambda: self.client.send_message(
            self.bot, '/start ' + link.parameter, parse_mode=None, link_preview=False))
        self.sent_id = getattr(result, 'id', None)
        if not is_message_id(self.sent_id) or self.sent_id <= self.anchor:
            raise GatewayUncertain('机器人启动结果不确定')
        return self.sent_id, None

    async def callback(self, entry):
        await self.recheck(entry)
        request = self.api.functions.messages.GetBotCallbackAnswerRequest(
            peer=self.bot if entry.private else self.source, msg_id=entry.message_id, data=entry.data)
        self.check()
        if entry.private:
            key = (entry.message_id, entry.data)
            if key in self.clicked:
                raise GatewayRejected('已经处理过此选项，未重复点击')
            self.clicked.add(key)
        elif entry.kind != 'direct':
            self.listen()
        result = await self.gateway._rpc(lambda: self.client(request))
        if result is None:
            raise GatewayUncertain('点击响应不确定')
        if entry.private:
            self.last_id = entry.message_id
            self.reply_targets.add(entry.message_id)
            self.last_question = entry.question or None
        return entry.message_id, result

    async def open_app(self, entry, source, authorize):
        """Only called by the authenticated user's one-use confirmation."""
        await self.recheck(source)
        self.check()
        if entry.kind == 'mini_app':
            link = self._verified_link(entry.data)
            entity = await self.client.get_entity('@' + link.username)
            self.check()
            if self.gateway._bot_id(entity) != self.bot_id or link.kind != 'mini_app':
                raise GatewayRejected('小程序机器人身份已改变')
            authorize()
            return link.url
        if entry.kind == 'webview':
            request = self.api.functions.messages.RequestWebViewRequest(
                peer=self.bot if entry.private else self.source, bot=self.bot,
                url=entry.data, platform='web')
        elif entry.kind == 'simple_webview':
            request = self.api.functions.messages.RequestSimpleWebViewRequest(
                bot=self.bot, url=entry.data, platform='web')
        else:
            raise GatewayRejected('小程序入口类型无效')
        authorize()
        self.launch_sent = True
        result = await self.gateway._rpc(lambda: self.client(request))
        self.check()
        authorize()
        url = getattr(result, 'url', '')
        if web_origin(url) != web_origin(entry.data):
            raise GatewayRejected('小程序返回的域名不一致，请在 Telegram 中核对')
        return url
