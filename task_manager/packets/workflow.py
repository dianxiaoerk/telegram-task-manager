"""Route one matched button through explicit, bounded Telegram actions."""
from __future__ import annotations

import asyncio
from weakref import WeakValueDictionary

from ..execution.actions import ActionStopped
from ..models import task_activity
from ..transport import GatewayRejected
from ..transport.submission import submission_guard
from .telegram import require_ordinary_activity


class PacketFlows:
    def __init__(self, actions, apps, ai):
        self.actions = actions
        self.apps = apps
        self.ai = ai
        self._bots = WeakValueDictionary()

    async def execute(self, pending, index, step, guard):
        rule = step['packet']
        task = guard()
        key = task['account_id'], rule['bot']
        lock = self._bots.setdefault(key, asyncio.Lock())
        # The private conversation is shared by different source groups. Release
        # this lock as soon as a Mini App has been handed off to the user.
        async with lock:
            task = guard()
            try:
                with submission_guard(guard, task=task, event=pending.event):
                    chat = self.actions.gateway.packet_session(
                        task['account_id'], task['target'], pending.event['message_id'], rule)
                    try:
                        return await self._run(chat, pending, index, step, guard, task_activity(task) == 'giveaway')
                    finally:
                        chat.close()
            except GatewayRejected as error:
                raise ActionStopped('failed', error.message) from error
            except TimeoutError as error:
                raise ActionStopped('failed', '等待领取机器人超时，请到私聊核对，未重发') from error

    async def _run(self, chat, pending, index, step, guard, giveaway):
        rule = step['packet']
        run_id = pending.id
        async with asyncio.timeout(15):
            await chat.prepare()
            entry = source = await chat.group_entry(step['text'])
        chat.bind(entry, lambda mid: self.actions.store.reserve_packet_reply(run_id, rule['bot'], mid))
        questions = 0
        joined = False
        initiated = False
        deadline = None
        while True:
            guard()
            if entry.is_app:
                self.apps.offer(pending, chat, entry, source)
                return None
            if entry.kind == 'start':
                if initiated or entry.private:
                    raise GatewayRejected('遇到重复或跨会话的启动链接，请在 Telegram 核对')
                initiated = True
                await self.actions.packet_action(
                    run_id, index, 'send', '已按活动入口向指定机器人发送启动指令',
                    lambda: chat.start(entry, source), guard)
            else:
                if entry.is_answer:
                    questions += 1
                    method = 'AI' if entry.kind == 'ai_answer' else '本地算术'
                    description = f'已提交第 {questions} 道题的唯一匹配选项（{method}）'
                elif entry.private:
                    if joined:
                        raise GatewayRejected('已点击参与按钮，请在 Telegram 核对结果')
                    joined = True
                    description = '已点击指定机器人的参与按钮'
                else:
                    description = '已点击群消息上的抽奖入口' if giveaway else '已点击群消息上的领取按钮'
                result = await self.actions.packet_action(
                    run_id, index, 'click', description, lambda: chat.callback(entry), guard)
                require_ordinary_activity(getattr(result, 'message', '') or '')
                if entry.kind == 'direct':
                    if giveaway:
                        return '已提交参与操作，请在原对话核对报名结果'
                    return '已提交直接领取，请在原对话核对结果'
                url = getattr(result, 'url', None)
                if url:
                    follow = chat.linked_entry(url, entry)
                    source, entry = entry, follow
                    index += 1
                    continue
                if entry.is_answer and questions >= rule['questions'] and rule['mode'] == 'quiz':
                    if giveaway:
                        return '已提交答题选项，请到机器人对话核对报名结果'
                    return '已提交答题选项，请到机器人对话核对领取结果'
            index += 1
            self.actions.store.run_progress(run_id, '已提交活动动作，正在等待指定机器人回复')
            if deadline is None:
                deadline = asyncio.get_running_loop().time() + rule['timeout']
            try:
                async with asyncio.timeout_at(deadline):
                    entry = source = await chat.next_private(self.ai, can_answer=questions < rule['questions'])
            except TimeoutError:
                if questions or joined or (not initiated and rule['mode'] == 'auto'):
                    return '活动动作已提交，等待后续回复超时，请到 Telegram 核对结果'
                raise
            if entry is None:
                return '收到机器人回复，请前往私聊核对活动结果'
