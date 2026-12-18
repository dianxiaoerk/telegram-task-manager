"""Context local to one guarded action, including its original trigger."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable

from . import GatewayRejected
from ..models import DomainError, match_message


def is_message_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def message_text(message):
    text = getattr(message, 'raw_text', None)
    return text if isinstance(text, str) else (getattr(message, 'message', '') or '')


def iter_message_buttons(message):
    """Prefer current markup even when Telethon's wrappers are unavailable or stale."""
    if hasattr(message, 'reply_markup'):
        # An edit may clear the keyboard while cached wrappers still exist.
        rows = getattr(message.reply_markup, 'rows', None) or ()
        keyboard = (row.buttons for row in rows)
    else:
        keyboard = getattr(message, 'buttons', None) or ()
    for row in keyboard:
        for button in row:
            text = getattr(button, 'text', None)
            if isinstance(text, str) and text.strip():
                yield button


def button_labels(message):
    return [button.text for button in iter_message_buttons(message)]


@dataclass(frozen=True)
class Submission:
    callback: Callable[[], Any] | None = None
    task: dict | None = None
    event: dict | None = None
    reply_to_message_id: int | None = None

    def check_destination(self, account_id, target, peer_id=None):
        """The task binds the destination even when no event triggered the action."""
        destinations = (str(target).casefold(), peer_id)
        for source in (self.task or {}, self.event or {}):
            if (str(source.get('account_id', account_id)) != str(account_id)
                    or str(source.get('target', target)).casefold() not in destinations):
                raise GatewayRejected('动作与任务或触发消息的账号、对话不匹配')

    def event_message_id(self, expected_id=None):
        if not self.event:
            return None
        message_id = self.event.get('message_id')
        if not is_message_id(message_id) or (expected_id is not None and expected_id != message_id):
            raise GatewayRejected('动作与触发消息编号不匹配')
        return message_id

    def check_match(self, message, sender_id):
        """Only refreshed fields may satisfy the rule, including a username filter."""
        if not self.event:
            return
        original_sender = self.event.get('sender')
        if original_sender is not None and str(original_sender) != sender_id:
            raise GatewayRejected('触发消息的发送者已变化')
        task = self.task or {}
        sender = sender_id
        if (task.get('match', {}).get('sender') or '').startswith('@'):
            username = getattr(getattr(message, 'sender', None), 'username', None)
            sender = '@' + username.lstrip('@') if isinstance(username, str) and username else None
        try:
            result = match_message(task, message_text(message), button_labels(message), sender)
        except DomainError as error:
            raise GatewayRejected('无法核实最新消息的匹配条件') from error
        if not result['matched']:
            raise GatewayRejected('最新消息已不满足任务匹配条件')

    def sign_command(self, message_id):
        command = self.reply_to_message_id
        if command is None and (self.task or {}).get('kind') != 'sign':
            return None
        if not is_message_id(command) or command == message_id:
            raise GatewayRejected('签到点击缺少本次发送消息的明确来源')
        return command


current_submission = ContextVar('submission_guard', default=Submission())


@contextmanager
def submission_guard(callback: Callable[[], Any], *, task=None, event=None, reply_to_message_id=None):
    """Run callback synchronously at lease checks, up to the final action RPC.

    Event actions carry their triggering message and matching rules. For a
    sign-in click, reply_to_message_id identifies the command we just sent.
    Nested scopes restore the whole context even on error or cancellation.
    """
    token = current_submission.set(Submission(callback, task, event, reply_to_message_id))
    try:
        yield
    finally:
        current_submission.reset(token)
