"""One bounded conversation per account and bot, with durable intent per RPC."""
from __future__ import annotations

import asyncio
from weakref import WeakValueDictionary

from ..execution.actions import ActionStopped
from ..models import task_activity
from ..transport import GatewayRejected
from ..transport.submission import submission_guard
from .telegram import receipt, require_ordinary_activity, verification_requested


class PacketFlows:
    def __init__(self, actions, apps, ai):
        self.actions = actions
        self.apps = apps
        self.ai = ai
        self._bots = WeakValueDictionary()

    async def execute(self, pending, index, step, guard):
        task = guard()
        # Legacy direct activities have no configured private peer. Bind only
        # the verified bot that authored this exact group keyboard.
        rule = step.get('packet') or dict(mode='direct', bot=None, timeout=15, questions=1,
                                          join_text=step['text'])
        try:
            with submission_guard(guard, task=task, event=pending.event):
                chat = self.actions.gateway.packet_session(
                    task['account_id'], task['target'], pending.event['message_id'], rule)
                async with asyncio.timeout(15):
                    await chat.identify()
                key = task['account_id'], chat.bot_id or task['target']
                async with self._bots.setdefault(key, asyncio.Lock()):
                    guard()
                    try:
                        return await self._run(chat, pending, index, step, guard, task_activity(task) == 'giveaway')
                    finally:
                        chat.close()
        except GatewayRejected as error:
            raise ActionStopped('failed', error.message) from error
        except TimeoutError as error:
            raise ActionStopped('failed', '活动入口复核或等待验证题超时，请到 Telegram 核对，未重发') from error

    async def _run(self, chat, pending, index, step, guard, giveaway):
        rule = chat.rule
        run_id = pending.id
        async with asyncio.timeout(15):
            await chat.prepare()
            entry = source = await chat.group_entry(step['text'])

        def arm():
            # Only after the first final readback may an edit legitimately
            # replace the trigger with a different verification keyboard.
            pending.following = True

        chat.bind(entry, lambda peer, mid: self.actions.store.reserve_packet_reply(run_id, peer, mid), arm)
        questions = 0
        began = joined = initiated = resumed = claimed = False
        expects_quiz = False
        deadline = None
        while True:
            guard()
            if entry.is_app:
                self.apps.offer(pending, chat, entry, source)
                return None
            if entry.kind == 'start':
                if initiated or entry.private or resumed or claimed:
                    raise GatewayRejected('遇到重复或跨会话的启动链接，请在 Telegram 核对')
                initiated = True
                await self.actions.packet_action(
                    run_id, index, 'send', '已按活动入口向指定机器人发送启动指令',
                    lambda: chat.start(entry, source), guard)
            else:
                reply = entry.kind == 'reply'
                if entry.is_answer:
                    questions += 1
                    method = 'AI' if entry.kind == 'ai_answer' else '本地算术'
                    scope = '私聊' if entry.private else '群内'
                    action = '回复数字' if reply else '点击唯一匹配选项'
                    description = f'已在{scope}{action}（第 {questions} 题，{method}）'
                elif entry.kind == 'begin':
                    if began or questions:
                        raise GatewayRejected('已开始答题，未重复点击私聊入口')
                    began = True
                    description = '已在指定机器人私聊点击开始答题'
                elif entry.kind == 'finish':
                    claimed = True
                    description = '已在指定机器人私聊点击答题后的领取或参与按钮'
                elif entry.private:
                    if joined:
                        raise GatewayRejected('已点击参与按钮，请在 Telegram 核对结果')
                    joined = True
                    description = '已点击指定机器人的参与按钮'
                elif resumed:
                    description = '已按机器人明确提示复核并回点原活动入口'
                else:
                    description = '已点击群消息上的抽奖入口' if giveaway else '已点击群消息上的领取按钮'
                result = await self.actions.packet_action(
                    run_id, index, 'send' if reply else 'click', description,
                    lambda: chat.reply(entry) if reply else chat.callback(entry), guard)
                text = getattr(result, 'message', '') or ''
                require_ordinary_activity(text)
                if outcome := receipt(text, answered=questions > 0, callback=True):
                    return outcome
                if verification_requested(text):
                    expects_quiz = True
                url = getattr(result, 'url', None)
                if url:
                    source, entry = entry, chat.linked_entry(url, entry)
                    index += 1
                    continue
                if entry.kind == 'direct':
                    return '已提交直接操作，无法核实来源机器人，请到原对话核对'
                if text:
                    chat.popup(text, entry)
            index += 1
            scope = '指定机器人私聊' if chat.private_only else '关联的群内更新或机器人私聊'
            self.actions.store.run_progress(run_id, f'动作已提交，正在等待{scope}')
            if deadline is None:
                deadline = asyncio.get_running_loop().time() + rule['timeout']
            # Keep the configured DM window open after the last answer. A bot
            # may edit the same message again to present its claim button.
            until = deadline
            group_quiz = rule['mode'] == 'quiz' and not entry.private and entry.is_answer
            if questions >= rule['questions'] and (rule['mode'] == 'direct' or group_quiz):
                until = min(deadline, asyncio.get_running_loop().time() + .35)
            try:
                async with asyncio.timeout_at(until):
                    entry = source = await chat.next_update(
                        self.ai, questions=questions, receipt_only=claimed or resumed)
            except TimeoutError:
                if questions or joined:
                    return '活动动作已提交，未收到明确回执，请到 Telegram 核对结果'
                if expects_quiz or began:
                    raise ActionStopped('failed', '机器人要求验证，但等待窗口内未收到可处理的题目，请到 Telegram 核对')
                if not initiated and rule['mode'] in ('auto', 'quiz', 'direct'):
                    return '已点击群内入口，等待窗口内未收到私聊验证题或明确回执，按直接提交结束，结果以 Telegram 为准'
                raise
            if isinstance(entry, str):
                return entry
            if entry.kind == 'resume':
                if resumed or claimed or not questions or chat.original.kind != 'callback':
                    raise GatewayRejected('无法安全回点原入口，请在 Telegram 核对')
                resumed = True
                entry = source = chat.original
