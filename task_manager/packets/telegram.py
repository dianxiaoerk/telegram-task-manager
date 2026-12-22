"""One verified Telegram bot conversation for one incoming activity message."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

from ..models import matching_buttons
from ..transport import GatewayRejected, GatewayUncertain
from ..transport.submission import button_labels, current_submission, is_message_id, iter_message_buttons, message_text
from .arithmetic import choose_arithmetic_option, numeric_question, numeric_reply
from .links import parse_telegram_link


_RESUME = re.compile(
    r'(?:✅\ufe0f?\s*)?(?:回答正确|答题成功|验证通过|验证成功)[，,！!\s]*请'
    r'(?:返回(?:原)?群(?:里|内|组|聊)?\s*)?(?:重新点击|再次点击|再点(?:击)?一次)'
    r'(?:领取红包|领取|参与抽奖)(?:按钮)?[。！!]?'
)
_BEGIN = {'开始验证', '开始答题', '点击答题', '开始数字验证'}
_FINISH = {'立即领取', '领取红包', '参与抽奖', '立即参与'}
_DECORATION = re.compile(r'^(?:[🧧🎁✅👉🔢🎉]\ufe0f?\s*)?')
_ACCEPTED = re.compile(r'(?:✅\ufe0f?\s*)?(?:回答正确|答题成功|验证成功|验证通过)[!！。]?')


_PAID = re.compile(
    r'(?:✅\ufe0f?\s*)?答对了[!！]?\s+(?:🧧\ufe0f?\s*)?已领取\s*[+＋]\s*'
    r'[0-9]{1,12}(?:\.[0-9]{1,8})?\s*[A-Za-z\u3400-\u9fff]{1,12}'
    r'(?:[，,]\s*回群里查看红包消息)?[。!！]?'
)
_WRONG = re.compile(r'(?:❌\ufe0f?\s*)?答错了[!！。]?(?:\s+请回群里重新点「领取红包」再拿新题。?)?')
_PROMOTION = re.compile(r'竞拍推广|正在竞拍|竞拍广告|广告推广|不再接收.{0,12}(?:推广|广告)')


def _is_promotion(text, labels):
    """Ignore unrelated broadcasts even when a button matches a configured action."""
    return any(_PROMOTION.search(re.sub(r'[\s\u200b-\u200f\ufeff]+', '', part))
               for part in (text, *labels))


_VERIFY_REQUEST = re.compile(
    r'私聊.{0,16}(?:验证|答题)|(?:验证|答题).{0,16}私聊|'
    r'(?:请|需要?|必须|先|前往).{0,12}(?:完成验证|数字验证|验证后|答题|回答问题)|'
    r'(?:验证|答题)(?:成功|通过)?后(?:才|可|再)|请先验证'
)
_CLAIMED = re.compile(
    r'(?:恭喜[你您]?(?:抢到|获得|领到|领取)|(?:你|您)?已(?:经)?(?:领取|抢到)|'
    r'(?:红包)?领取成功|(?:你|您)?成功(?:领取|抢到))了?'
    r'(?:[,:!]?\+?[0-9]{1,12}(?:\.[0-9]{1,8})?[A-Za-z\u3400-\u9fff]{0,12})?'
)
_EXHAUSTED = re.compile(r'(?:这个|该)?(?:红包)?(?:已|已经)被?(?:抢|领|领取)完了?')
_PREVIOUS = re.compile(r'(?:你|您)?已经?(?:领取|抢|领)过(?:该|这个)?(?:红包)?了?')


def verification_requested(text):
    return bool(_VERIFY_REQUEST.search(re.sub(r'\s+', '', text)))


def _notice_body(text):
    value = unicodedata.normalize('NFKC', text)
    return _DECORATION.sub('', re.sub(r'\s+', '', value)).rstrip('!。.')


def _closed_activity(value):
    if _EXHAUSTED.fullmatch(value):
        return '机器人提示红包已抢完，已结束本次操作'
    if re.fullmatch(r'(?:该|本次)?(?:红包|活动|抽奖)?已经?(?:结束|过期)了?', value):
        return '机器人提示活动已结束或已过期，已停止后续操作'
    return None


def _claim_callback(text, answered):
    # Callback text belongs to this exact RPC. Do not apply these shortcuts
    # to a group's updated counters or a bot's unrelated broadcasts.
    value = _notice_body(text)
    if closed := _closed_activity(value):
        return closed
    if _PREVIOUS.fullmatch(value):
        return '机器人提示已领取过，未重复领取'
    if _CLAIMED.fullmatch(value):
        stage = '答题后领取' if answered else '直接领取'
        return f'已收到{stage}回执，到账结果以 Telegram 为准'
    return None


def receipt(text, *, answered=False, callback=False):
    """A bot response is evidence for the operator, never proof of a payout."""
    if answered and _PAID.fullmatch(text.strip()):
        return '机器人已回复「答对了、已领取」，请在 Telegram 核对到账结果'
    if answered and _WRONG.fullmatch(text.strip()):
        raise GatewayRejected('机器人提示答错，已停止，未自动回群重领')
    if verification_requested(text):
        return None
    if re.search(r'回答错误|答题失败|领取失败|参与失败|验证失败|答案错误|未领取成功', text):
        raise GatewayRejected('机器人返回失败提示，请在 Telegram 核对')
    if callback and (outcome := _claim_callback(text, answered)):
        return outcome
    if (re.search(r'领取成功|已领完|已结束|已过期|参与成功|报名成功|(?:你|您)已(?:领取|抢到|参与)', text)
            or re.fullmatch(r'(?:已领取|已抢|已参与)[!！。]?', text.strip())):
        return '已收到活动结果提示，请到 Telegram 核对领取或报名结果'
    return None


def require_ordinary_activity(text):
    text = re.sub(r'[\s\u200b-\u200f\ufeff]+', '', unicodedata.normalize('NFKC', text))
    if re.search(r'验证码|驗證碼|人机|人機|真人验证|真人驗證|反机器人|反機器人|安全验证|安全驗證|'
                 r'captcha|anti[\s-]?bot|verify.{0,12}human|prove.{0,12}human|'
                 r'证明.{0,10}(?:机器人|真人|人类)|不是机器人|不是機器人|滑块|拼图验证|防刷|身份验证|两步验证|'
                 r'真人检测|真人认证|反自动化|反作弊|防机器人|反爬|短信码|动态口令|安全码|'
                 r'密码|密碼|口令验证|登录|登入|登錄|授權登錄|one.?time.?password|two.?factor|login|password|otp',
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
        return self.kind in ('answer', 'ai_answer', 'reply')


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
        self.inbox = asyncio.Queue(maxsize=16)
        self.bot_id = rule['bot']
        self.bot = None
        self.source = None
        self.anchor = 0
        self.sent_id = None
        self.last_id = None
        self.last_private = None
        self.private_only = rule.get('private_only', False)
        self.resume_instruction = None
        self.reply_targets = set()
        self.original = None
        self.claim = None
        self.arm = None
        self.alert = None
        self.pending_prompt = None
        self.interrupted = False
        self.clicked = set()
        self.answer_started = False
        self.launch_sent = False

    @property
    def api(self):
        return self.gateway._telethon()

    @property
    def types(self):
        return self.api.tl.types

    def check(self):
        self.gateway._check_lease(self.account, self.connection)
        if self.interrupted:
            raise GatewayRejected('机器人对话已中断或消息过多，请手动核对')

    def bind(self, entry, claim, arm):
        self.arm = arm
        self.original = entry
        self.claim = claim

    def interrupt(self):
        self.interrupted = True
        while not self.inbox.empty():
            self.inbox.get_nowait()
        self.inbox.put_nowait(None)

    def _owns_group_update(self, message):
        if getattr(message, 'out', None) is not False or getattr(message, 'fwd_from', None):
            return False
        if message.id == self.source_id:
            return self.from_bot(message)
        # A different user can also send inline results via this bot. Only
        # accept a new reply written directly by the verified bot.
        return (not getattr(message, 'via_bot_id', None)
                and str(getattr(message, 'sender_id', None)) == self.bot_id)

    def receive_group(self, message, edited):
        if self.private_only or not self._owns_group_update(message):
            return
        if message.id == self.source_id:
            if not edited:
                return
        elif getattr(message, 'reply_to_msg_id', None) != self.source_id or message.id <= self.source_id:
            return
        self._queue(message.id, edited, False, True)

    def receive(self, message_id, edited, labels, text):
        if self.interrupted or message_id <= self.anchor or (self.sent_id and message_id <= self.sent_id):
            return
        # Drop broadcasts before reservation or queuing so a burst cannot
        # displace the real question or its result in the bounded inbox.
        if _is_promotion(text, labels):
            return
        # An old receipt may already be queued behind a question before
        # we submit its answer. Gate it at arrival, not just at consumption.
        if not self.answer_started and (_PAID.fullmatch(text.strip()) or _WRONG.fullmatch(text.strip())):
            return
        self._queue(message_id, edited, True, bool(labels) or numeric_question(text) is not None)

    def _queue(self, message_id, edited, private, reserve):
        if self.interrupted:
            return
        if reserve:
            try:
                if not self.claim(self.bot_id if private else self.target, message_id):
                    self.interrupt()
                    return
            except Exception:
                self.interrupt()
                return
        if self.inbox.full():
            self.interrupt()
            return
        self.inbox.put_nowait((message_id, edited, private))

    async def identify(self):
        if self.rule['mode'] != 'direct':
            return
        _, peer = await self.gateway._resolve(self.account, self.target)
        msg = await self.gateway._refresh_message(self.account, self.connection, peer, self.source_id)
        owner = getattr(msg, 'via_bot_id', None) or getattr(msg, 'sender_id', None)
        if is_message_id(owner) and str(owner) != self.target:
            try:
                self.bot_id = await self.gateway.resolve_target(self.account, str(owner), require_bot=True)
            except GatewayRejected:
                # A normal group callback remains possible without private authority.
                self.bot_id = None

    async def prepare(self):
        """Resolve both peers before re-reading the source and choosing an action."""
        _, self.source = await self.gateway._resolve(self.account, self.target)
        self.check()
        submission = current_submission.get()
        submission.check_destination(self.account, self.target, self.gateway._peer_id(self.source))
        submission.event_message_id(self.source_id)
        if self.bot_id is None:
            return
        if not self.bot_id.isascii() or not self.bot_id.isdigit():
            raise GatewayRejected('领取机器人尚未绑定，请重新保存任务')
        _, self.bot = await self.gateway._resolve(self.account, self.bot_id, full=True)
        self.check()
        if self.gateway._bot_id(self.bot) != self.bot_id:
            raise GatewayRejected('领取机器人身份已变化')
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
        self.arm()
        active = self.connection.packet_inboxes.get(self.bot_id)
        if active is not None and active is not self:
            raise GatewayRejected('此机器人已有正在进行的领取流程')
        self.connection.packet_inboxes[self.bot_id] = self

    def close(self):
        if self.connection.packet_inboxes.get(self.bot_id) is self:
            del self.connection.packet_inboxes[self.bot_id]

    def _verified_link(self, url):
        # Some Telegram keyboards omit the scheme. Accept that spelling
        # only for a strict t.me start link, still verified against the saved bot.
        if isinstance(url, str) and re.fullmatch(r'(?i:t\.me)/[a-zA-Z0-9_]+\?start=[a-zA-Z0-9_-]{1,64}', url):
            url = 'https://' + url
        link = parse_telegram_link(url)
        if not link:
            raise GatewayRejected('无法识别的链接，请从原消息手动处理')
        username = getattr(self.bot, 'username', '') or ''
        aliases = {username.casefold()}
        for item in getattr(self.bot, 'usernames', None) or ():
            if getattr(item, 'active', False):
                aliases.add(item.username.casefold())
        if self.bot is None or link.username not in aliases:
            raise GatewayRejected('链接指向的机器人与任务指定的机器人不一致')
        if link.kind == 'mini_app' and self.rule['mode'] in ('quiz', 'direct'):
            raise GatewayRejected('发现小程序入口，请在 Telegram 手动打开或改用小程序模式')
        return link

    def linked_entry(self, url, source):
        link = self._verified_link(url)
        return Entry(link.kind, source.label, source.message_id, source.private, link.url)

    def button_entry(self, message, label, *, private=False):
        require_ordinary_activity(message_text(message))
        require_ordinary_activity(label)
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
            if self.rule['mode'] in ('quiz', 'direct'):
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
        rule = current_submission.get().task['match']
        labels = matching_buttons([b.text for b in iter_message_buttons(message)], rule)
        if len(labels) != 1:
            raise GatewayRejected('找不到唯一的活动入口')
        entry = self.button_entry(message, labels[0])
        same_bot = self.from_bot(message)
        if not same_bot:
            # Cross-publisher activities have no trusted group quiz source.
            self.private_only = True
        if entry.kind == 'callback' and not same_bot:
            # A publisher can delegate the DM quiz to another bot. The task
            # authorizes the group button and private destination separately.
            if self.rule['mode'] == 'direct':
                return Entry('direct', entry.label, message.id, data=entry.data)
            if self.rule['mode'] == 'mini_app':
                raise GatewayRejected('原消息的小程序入口不属于指定机器人')
        return entry

    async def _same_source(self, entry):
        latest = await self.group_entry(entry.label)
        # group_entry already re-ran the unique match. A changed counter is
        # harmless only when peer, type and actual callback/link are unchanged.
        return replace(latest, label=entry.label) == entry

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
        if not await self._same_source(self.original):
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

    async def _group_message(self, mid):
        # After submission, a valid edit may have replaced both the original
        # text and keyboard. Revalidate the actual peer, author and reply chain.
        message = await self.gateway._refresh_message(
            self.account, self.connection, self.source, mid, follow_up=True)
        self.check()
        if not self._owns_group_update(message):
            raise GatewayRejected('群内题目来源与活动机器人不一致')
        if mid != self.source_id:
            peer = getattr(getattr(message, 'reply_to', None), 'reply_to_peer_id', None)
            if (getattr(message, 'reply_to_msg_id', None) != self.source_id
                    or (peer is not None and self.gateway._peer_id(peer) != self.target)):
                raise GatewayRejected('群内题目没有回复本次活动消息')
        require_ordinary_activity(message_text(message))
        return message

    def popup(self, text, entry):
        if _RESUME.fullmatch(text):
            self.alert = Entry('resume', '', entry.message_id)
        elif numeric_question(text) is not None and (entry.private or not self.private_only):
            self.alert = entry, text

    async def _read_update(self):
        while True:
            prompt = None
            if self.alert:
                alert, self.alert = self.alert, None
                if isinstance(alert, Entry):
                    return alert
                origin, prompt = alert
                message_id, edited, private = origin.message_id, True, origin.private
            else:
                received = await self.inbox.get()
                self.check()
                if received is None:
                    raise GatewayRejected('机器人对话已中断或消息过多，请手动核对')
                message_id, edited, private = received
            if self.pending_prompt and self.pending_prompt[:2] == (message_id, private):
                prompt = self.pending_prompt[2]
                self.pending_prompt = None
            if private:
                if message_id <= self.anchor or (self.sent_id and message_id <= self.sent_id):
                    continue
                if self.last_id and (message_id < self.last_id or (message_id == self.last_id and not edited)):
                    continue
                message = await self._private_message(message_id)
                # Telegram may have edited the message since the update.
                if _is_promotion(message_text(message), button_labels(message)):
                    continue
                self.reply_targets.add(message_id)
                if not prompt and self._revision(message) == self.last_private:
                    continue
            else:
                message = await self._group_message(message_id)
            return message, private, prompt

    @staticmethod
    def _revision(message):
        # MessageEdited may replace just the keyboard or its callback data.
        keys = []
        for item in iter_message_buttons(message):
            raw = getattr(item, 'button', item)
            keys.append((type(raw), item.text, getattr(raw, 'data', None), getattr(raw, 'url', None)))
        return message.id, message_text(message), tuple(keys), bool(getattr(message, 'media', None))

    def _private_control(self, message, labels, answered):
        mode = self.rule['mode']
        if mode == 'direct':
            return None
        join = self.rule['join_text']
        text = message_text(message)
        if mode != 'mini_app' and len(labels) > 1 and numeric_question(text) is not None:
            # A configured join label must never override a numeric choice.
            return None
        controls = []
        for label in labels:
            name = _DECORATION.sub('', label.strip())
            if mode != 'mini_app' and not answered and name in _BEGIN:
                controls.append(('begin', label))
            elif answered and (name in _FINISH or label == join):
                controls.append(('finish', label))
            elif mode in ('auto', 'mini_app') and label == join:
                controls.append(('join', label))
        if not controls:
            return None
        if len(controls) != 1:
            raise GatewayRejected('私聊中有多个可操作的活动按钮，请手动核对')
        stage, label = controls[0]
        if stage != 'join':
            # Never infer a URL, webview, or arbitrary action from a familiar label.
            if len(labels) != 1 or getattr(message, 'media', None):
                raise GatewayRejected('私聊答题入口或收尾按钮不唯一，请手动核对')
            if re.search(r'授权|支付|转账|付款|绑定|关注|订阅|分享|充值|提现|钱包|转发|邀请', text):
                raise GatewayRejected('私聊要求额外操作，请手动核对')
        entry = self.button_entry(message, label, private=True)
        if stage == 'join' or (stage == 'finish' and label == join and mode == 'auto' and entry.is_app):
            return entry
        if entry.kind != 'callback':
            raise GatewayRejected('答题或领取需唯一回调按钮，请手动核对')
        return replace(entry, kind=stage, question=text)

    def _answer_labels(self, message, private):
        labels = [b.text for b in iter_message_buttons(message)]
        if not private and message.id == self.source_id:
            # Some bots append options to the existing claim keyboard.
            rule = current_submission.get().task['match']
            entries = matching_buttons(labels, rule)
            if len(entries) == 1 and self.button_entry(message, entries[0]).data == self.original.data:
                labels.remove(entries[0])
        return labels

    async def next_update(self, provider, *, questions, receipt_only=False):
        can_answer = questions < self.rule['questions']
        while True:
            update = await self._read_update()
            if isinstance(update, Entry):
                return update
            message, private, prompt = update
            message_id = message.id
            text = message_text(message)
            if (not private and message_id == self.source_id and not prompt
                    and not _RESUME.fullmatch(text) and numeric_question(text) is None):
                # Public counters and other recipients' names are not personal
                # receipts, even after the bot removes the original keyboard.
                if closed := _closed_activity(_notice_body(text)):
                    return closed
                continue
            if receipt_only:
                # A completed claim must not consume a new quiz in the same chat.
                if outcome := receipt(text, answered=questions > 0):
                    return outcome
                continue
            labels = self._answer_labels(message, private)
            media = getattr(message, 'media', None)
            join = self.rule['join_text']
            if media and (not private or not labels or join in labels or self.rule['mode'] == 'mini_app'):
                raise GatewayRejected('图片验证或媒体入口需要本人手动处理')
            if not prompt:
                if _RESUME.fullmatch(text):
                    if labels or media:
                        raise GatewayRejected('回点提示包含其他操作，请手动核对')
                    if private:
                        self.resume_instruction = (message_id, text)
                    return Entry('resume', '', message_id)
                if outcome := receipt(text, answered=questions > 0):
                    return outcome
                if not labels and _ACCEPTED.fullmatch(text.strip()):
                    # This can be a transient edit before a new claim keyboard.
                    continue
                if private and labels:
                    control = self._private_control(message, labels, questions > 0)
                    if control:
                        return control
            if self.rule['mode'] == 'mini_app':
                if labels:
                    raise GatewayRejected('未找到指定的参与按钮，请在机器人对话核对')
                continue
            question = prompt or text
            answer = None if media else choose_arithmetic_option(question, labels)
            if answer is not None:
                options = self._options(message, labels)
                entry = Entry('answer', answer, message.id, private, dict(options)[answer], text, options)
            elif not labels:
                number = numeric_reply(question)
                if number is None or (not private and not re.search(r'回复|发送', question)):
                    if prompt:
                        # A popup can arrive ahead of the matching keyboard edit.
                        self.pending_prompt = (message_id, private, prompt)
                    continue
                entry = Entry('reply', number, message.id, private, number, text)
            elif private and set('0123456789').issubset(labels):
                raise GatewayRejected('逐位数字键盘需要本人操作，未猜测或拆分答案')
            elif not private:
                # A counter update or an unrelated group keyboard is not a quiz.
                if prompt or numeric_question(text) is not None:
                    raise GatewayRejected('群内数字选项没有唯一答案，请手动处理')
                continue
            else:
                if not can_answer:
                    raise GatewayRejected('已达到本轮答题上限，请手动处理后续题目')
                entry = await self._ai_answer(message, text, labels, provider)
            if (private, message.id, entry.data) in self.clicked:
                continue
            if not can_answer:
                raise GatewayRejected('已达到本轮答题上限，请手动处理后续题目')
            if not self.claim(self.bot_id if private else self.target, message_id):
                raise GatewayRejected('本条消息已有其他任务处理，请手动核对')
            return entry

    async def recheck(self, entry):
        """No answer, link or callback may be chosen using a stale keyboard."""
        self.check()
        if entry.private:
            if not await self._same_source(self.original):
                raise GatewayRejected('原群领取入口已改变，请手动核对')
            message = await self._private_message(entry.message_id)
            if _is_promotion(message_text(message), button_labels(message)):
                raise GatewayRejected('私聊已变为推广消息，未提交操作')
            self.last_private = self._revision(message)
        elif entry.is_answer:
            message = await self._group_message(entry.message_id)
        else:
            if not await self._same_source(entry):
                raise GatewayRejected('领取入口已发生变化，请手动核对')
            return
        if entry.is_answer:
            labels = self._answer_labels(message, entry.private)
            if (message_text(message) != entry.question or self._photo_id(message) != entry.photo_id
                    or (entry.kind == 'reply' and labels)
                    or (entry.kind != 'reply' and self._options(message, labels) != entry.options)):
                raise GatewayRejected('题目或选项已变化，未提交答案')
            return
        if entry.kind in ('begin', 'finish'):
            labels = [b.text for b in iter_message_buttons(message)]
            if self._private_control(message, labels, entry.kind == 'finish') != entry:
                raise GatewayRejected('私聊答题或领取步骤已变化，请手动核对')
            return
        if getattr(message, 'media', None) or self.button_entry(message, entry.label, private=True) != entry:
            raise GatewayRejected('私聊入口已发生变化，请手动核对')

    async def reply(self, entry):
        await self.recheck(entry)
        self.clicked.add((entry.private, entry.message_id, entry.data))
        self.answer_started = True
        result = await self.gateway._rpc(lambda: self.client.send_message(
            self.bot if entry.private else self.source, entry.label,
            reply_to=entry.message_id, parse_mode=None, link_preview=False))
        sent = getattr(result, 'id', None)
        if not is_message_id(sent):
            raise GatewayUncertain('数字回复结果不确定')
        if entry.private:
            self.last_id = entry.message_id
            self.reply_targets.update((entry.message_id, sent))
        return sent, None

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
        if self.resume_instruction and entry == self.original:
            mid, text = self.resume_instruction
            instruction = await self._private_message(mid)
            if (message_text(instruction) != text or getattr(instruction, 'media', None)
                    or any(iter_message_buttons(instruction))):
                raise GatewayRejected('机器人回点提示已变化，请手动核对')
        await self.recheck(entry)
        request = self.api.functions.messages.GetBotCallbackAnswerRequest(
            peer=self.bot if entry.private else self.source, msg_id=entry.message_id, data=entry.data)
        self.check()
        if entry.private or entry.is_answer:
            key = (entry.private, entry.message_id, entry.data)
            if key in self.clicked:
                raise GatewayRejected('已经处理过此选项，未重复点击')
            self.clicked.add(key)
        elif entry.kind != 'direct':
            self.listen()
        if entry.is_answer:
            self.answer_started = True
        result = await self.gateway._rpc(lambda: self.client(request))
        if result is None:
            raise GatewayUncertain('点击响应不确定')
        if entry.private:
            self.last_id = entry.message_id
            self.reply_targets.add(entry.message_id)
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
