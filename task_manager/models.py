"""Pure domain models and validation for the rebuilt task manager.

Task drafts require name, kind, account_id and target. Optional defaults are
enabled=True, schedule=None, steps=[], an empty match, and an empty reply with
daily_limit=1 and retract_after=None. Sign/monitor tasks must provide actionable
steps; reply tasks require reply text and empty steps. A zero retract_after means
immediate withdrawal. Only sign tasks accept a non-null schedule.
Targets (and sender filters) are nonzero signed decimal ID strings, or an ASCII
@username of 1..32 characters starting with a letter. Bare usernames and all
links are rejected. IDs are canonicalized and usernames are case insensitive.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .build import VERSION

TASK_FIELDS = frozenset({
    'name', 'kind', 'account_id', 'target', 'enabled', 'schedule', 'steps',
    'match', 'reply',
})
TASK_KINDS = frozenset({'sign', 'monitor', 'reply'})
STEP_TYPES = frozenset({'send', 'wait', 'click'})
ACTIVITIES = frozenset({'red_packet', 'giveaway'})
_ID_PATTERN = re.compile(r'-?[0-9]+', re.ASCII)
_USERNAME_PATTERN = re.compile(r'@[A-Za-z][A-Za-z0-9_]{0,31}', re.ASCII)
_TIME_PATTERN = re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', re.ASCII)
_MAX_INTEGER = (1 << 63) - 1


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 422,
                 fields: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.fields = fields


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def new_id() -> str:
    return uuid4().hex


def _invalid(field: str, message: str):
    raise DomainError('validation_error', message, fields={field: message})


def _object(value, field: str, allowed: set | frozenset) -> dict:
    if not isinstance(value, dict):
        _invalid(field, '必须是对象')
    unknown = set(value) - allowed
    if unknown:
        paths = {f'{field}.{key}' if field else str(key): '未知字段' for key in unknown}
        raise DomainError('validation_error', '包含未知字段', fields=paths)
    return value


def _string(value, field: str, *, empty: bool = False, strip: bool = False, maximum: int | None = None) -> str:
    if not isinstance(value, str):
        _invalid(field, '必须是字符串')
    if not empty and not value.strip():
        _invalid(field, '不能为空')
    value = value.strip() if strip else value
    if maximum is not None and len(value) > maximum:
        _invalid(field, f'最多允许 {maximum} 个字符')
    return value


def _integer(value, field: str, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= _MAX_INTEGER:
        _invalid(field, f'必须是大于等于 {minimum} 的有效整数')
    return value


def _number(value, field: str, *, positive: bool = False):
    if type(value) not in (int, float):
        _invalid(field, '必须是有限数字，不能使用布尔值')
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value < 0 or (positive and value == 0):
        _invalid(field, '必须是有限的正数' if positive else '必须是有限的非负数')
    return value


def _target(value, field: str = 'target') -> str:
    value = _string(value, field, strip=True)
    if _ID_PATTERN.fullmatch(value):
        # Bound the input before int() to keep arbitrarily long IDs a domain error.
        if len(value.lstrip('-').lstrip('0')) > 19:
            _invalid(field, '数字 ID 超出有效范围')
        digits = value.lstrip('-').lstrip('0') or '0'
        number = int(digits) * (-1 if value.startswith('-') else 1)
        if number == 0 or not -(1 << 63) <= number <= _MAX_INTEGER:
            _invalid(field, '数字 ID 必须是非零的 64 位整数')
        return str(number)
    if _USERNAME_PATTERN.fullmatch(value):
        return value.lower()
    _invalid(field, '请输入数字 ID 或 @username；不接受裸用户名、邀请链接或 URL')


def _strings(value, field: str, *, maximum: int | None = None, item_maximum: int | None = None) -> list[str]:
    if not isinstance(value, list):
        _invalid(field, '必须是字符串列表')
    if maximum is not None and len(value) > maximum:
        _invalid(field, f'最多允许 {maximum} 项')
    return [_string(item, f'{field}.{index}', maximum=item_maximum) for index, item in enumerate(value)]


def _match(value) -> dict:
    value = _object(value, 'match', {'include', 'exclude', 'buttons', 'sender', 'button_mode'})
    mode = value.get('button_mode', 'exact')
    if mode not in ('exact', 'contains'):
        _invalid('match.button_mode', '请选择精确匹配或包含文字')
    sender = value.get('sender')
    if sender is not None:
        sender = _target(sender, 'match.sender')
    rule = {
        'include': _strings(value.get('include', []), 'match.include', maximum=40, item_maximum=120),
        'exclude': _strings(value.get('exclude', []), 'match.exclude', maximum=40, item_maximum=120),
        'buttons': _strings(value.get('buttons', []), 'match.buttons', maximum=40, item_maximum=120),
        'sender': sender,
    }

    if mode == 'contains':
        if len(rule['buttons']) != 1:
            _invalid('match.buttons', '包含匹配需要一个按钮关键词')
        rule['button_mode'] = mode
    return rule


def matching_buttons(buttons, rule):
    if rule.get('button_mode') == 'contains':
        # Retain the exact Telegram label for callback lookup and audit checks.
        def compact(label):
            return re.sub(r'[\s\ufe0f\u200b]+', '', label)
        word = compact(rule['buttons'][0])
        return [label for label in buttons if word and word in compact(label)]
    return [label for label in buttons if label in rule['buttons']]


def packet_rule(value, field='packet'):
    """Only a monitor's bound button can initiate a conversation with a bot."""
    rule = _object(value, field, {'mode', 'bot', 'timeout', 'join_text', 'questions', 'ai', 'private_only'})
    mode = rule.get('mode')
    if mode not in ('quiz', 'mini_app', 'auto'):
        _invalid(f'{field}.mode', '请选择机器人答题、小程序抽奖或自动识别')
    bot = _target(rule.get('bot'), f'{field}.bot')
    if bot.startswith('-'):
        _invalid(f'{field}.bot', '请填写领取机器人的 @用户名或正整数 ID')
    timeout = _integer(rule.get('timeout', 30), f'{field}.timeout', 5)
    if timeout > 300:
        _invalid(f'{field}.timeout', '等待机器人回复的时间应为 5–300 秒')
    questions = _integer(rule.get('questions', 1), f'{field}.questions', 1)
    if questions > 3:
        _invalid(f'{field}.questions', '每轮最多处理 3 道题')
    join_text = _string(rule.get('join_text', '参与抽奖'), f'{field}.join_text', strip=True, maximum=120)
    clean = dict(mode=mode, bot=bot, timeout=timeout, join_text=join_text, questions=questions)
    private_only = rule.get('private_only', False)
    if type(private_only) is not bool or (private_only and mode == 'mini_app'):
        _invalid(f'{field}.private_only', '仅机器人答题和自动识别可限制为私聊答题')
    if private_only:
        clean['private_only'] = True
    ai = rule.get('ai', 'off')
    if ai not in ('off', 'text', 'vision') or (ai != 'off' and mode == 'mini_app'):
        _invalid(f'{field}.ai', '只有机器人答题和自动识别支持 AI 选择题')
    if ai != 'off':
        clean['ai'] = ai
    return clean


def _validate_sign_timing(clean_steps, *, schedule):
    """Validate optional wave timing (at / jitter_seconds) on sign steps."""
    previous_time = schedule['time'] if schedule else None
    wave_jitter = 0
    wave_wait = 0
    has_send = False
    for index, step in enumerate(clean_steps):
        field = f'steps.{index}'
        at = step.get('at')
        if at is not None:
            wave_wait, wave_jitter = _validate_wave_start(
                clean_steps, index, at, schedule, previous_time, wave_jitter + wave_wait, has_send)
            wave_jitter = step.get('jitter_seconds', 0)
            previous_time = at
            has_send = False
        wave_wait += _step_wait_upper(step)
        if step['type'] == 'send':
            has_send = True
        elif step['type'] == 'click' and not has_send:
            _invalid(field, '按钮签到需要先发送本次指令，再查找明确关联的 Bot 回复')
    if wave_jitter + wave_wait > 7200:
        _invalid('steps', '单个时段内累计等待最多 7200 秒，随机等待按上限计算')


def _validate_wave_start(clean_steps, index, at, schedule, previous_time, prev_budget, has_send):
    field = f'steps.{index}.at'
    if not schedule:
        _invalid(field, '开启每日计划后才能指定发送时间')
    if not has_send:
        _invalid(field, '第 1 条消息沿用任务主触发时间，不能单独指定发送时间')
    if index > 0 and clean_steps[index - 1]['type'] == 'wait':
        _invalid(f'steps.{index - 1}', '指定发送时间的消息前不能添加等待步骤')
    if not _TIME_PATTERN.fullmatch(at):
        _invalid(field, '指定发送时间格式必须为 HH:MM')
    if at == previous_time:
        _invalid(field, f'不能与上一时段（{previous_time}）相同；若需同时段连续发送，请切换为按间隔等待')
    if at < previous_time:
        _invalid(field, f'指定时间必须晚于上一时段（{previous_time}），请调整顺序或主触发时间')
    if prev_budget > 7200:
        _invalid('steps', '单个时段内累计等待最多 7200 秒，随机等待按上限计算')
    return 0, 0


def _step_wait_upper(step):
    if step['type'] == 'wait':
        return step.get('max_seconds', step['seconds'])
    if 'delay_seconds' in step or 'delay_max_seconds' in step:
        return step.get('delay_max_seconds', step.get('delay_seconds', 0))
    return 0


def _send_timing(step: dict, field: str, kind: str) -> dict:
    allowed = {'type', 'text'} if 'text' in step else {'type', 'choices'}
    if kind == 'sign':
        allowed |= {'at', 'jitter_seconds'}
    _object(step, field, allowed)
    timing = {}
    if 'at' in step:
        if not isinstance(step['at'], str):
            _invalid(f'{field}.at', '必须是字符串')
        timing['at'] = step['at']
    if 'jitter_seconds' in step:
        value = _number(step['jitter_seconds'], f'{field}.jitter_seconds')
        if value > 3600:
            _invalid(f'{field}.jitter_seconds', '随机延迟上限应在 0 至 3600 秒之间')
        if 'at' not in step:
            _invalid(f'{field}.jitter_seconds', '随机延迟上限仅可与指定发送时间配合使用')
        if value != 0:
            timing['jitter_seconds'] = value
    return timing


def validate_task(data: dict) -> dict:
    """Return a fresh, complete TaskDraft; never coerce booleans to numbers."""
    data = _object(data, '', TASK_FIELDS)
    for field in ('name', 'kind', 'account_id', 'target'):
        if field not in data:
            _invalid(field, '缺少必填字段')
    name = _string(data['name'], 'name', strip=True, maximum=80)
    kind = _string(data['kind'], 'kind')
    if kind not in TASK_KINDS:
        _invalid('kind', '任务类型必须是 sign、monitor 或 reply')
    account_id = _string(data['account_id'], 'account_id', strip=True, maximum=80)
    target = _target(data['target'])
    enabled = data.get('enabled', True)
    if type(enabled) is not bool:
        _invalid('enabled', '必须是布尔值')

    schedule = data.get('schedule')
    if schedule is not None:
        if kind != 'sign':
            _invalid('schedule', '只有签到任务可以配置定时计划')
        schedule = _object(schedule, 'schedule', {'time', 'timezone'})
        clock = _string(schedule.get('time'), 'schedule.time')
        zone = _string(schedule.get('timezone'), 'schedule.timezone')
        if not _TIME_PATTERN.fullmatch(clock):
            _invalid('schedule.time', '时间格式必须为 HH:MM')
        try:
            ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            _invalid('schedule.timezone', '必须是有效的 IANA 时区')
        schedule = {'time': clock, 'timezone': zone}

    steps = data.get('steps', [])
    if not isinstance(steps, list):
        _invalid('steps', '必须是动作列表')
    if kind == 'reply' and steps:
        _invalid('steps', '回复任务通过 reply.text 发送消息，不接受额外步骤')
    if kind != 'reply' and not 1 <= len(steps) <= 20:
        _invalid('steps', '签到或监听任务必须包含 1 至 20 个步骤')
    clean_steps = []
    total_wait = 0
    for index, step in enumerate(steps):
        field = f'steps.{index}'
        if not isinstance(step, dict):
            _invalid(field, '动作必须是对象')
        step_type = step.get('type')
        if not isinstance(step_type, str) or step_type not in STEP_TYPES:
            _invalid(f'{field}.type', '动作类型必须是 send、wait 或 click')
        if step_type == 'wait':
            _object(step, field, {'type', 'seconds', 'max_seconds'})
            seconds = _number(step.get('seconds'), f'{field}.seconds')
            if seconds > 3600:
                _invalid(f'{field}.seconds', '单步等待最多为 3600 秒')
            wait = {'type': 'wait', 'seconds': seconds}
            if 'max_seconds' in step:
                upper = _number(step['max_seconds'], f'{field}.max_seconds')
                if not seconds <= upper <= 3600:
                    _invalid(f'{field}.max_seconds', '最大等待时间须在最小值与 3600 秒之间')
                wait['max_seconds'] = upper
            total_wait += wait.get('max_seconds', seconds)
            clean_steps.append(wait)
        elif step_type == 'send' and 'choices' in step:
            if kind != 'sign':
                _invalid(field, '随机发言仅用于签到任务')
            timing = _send_timing(step, field, kind)
            choices = _strings(step['choices'], f'{field}.choices', maximum=20, item_maximum=4096)
            if len(choices) < 2 or any(choice != choice.strip() or '\n' in choice or '\r' in choice
                                       for choice in choices):
                _invalid(f'{field}.choices', '请填写 2 至 20 条随机备选消息，每条一行并去掉首尾空白')
            clean_steps.append({'type': 'send', 'choices': choices, **timing})
        else:
            if step_type == 'send':
                timing = _send_timing(step, field, kind)
            else:
                timing = None
                allowed = {'type', 'text'}
                if kind == 'monitor':
                    allowed.update({'packet', 'activity', 'delay_seconds', 'delay_max_seconds'})
                _object(step, field, allowed)
            maximum = 4096 if step_type == 'send' else 120
            action = {'type': step_type, 'text': _string(step.get('text'), f'{field}.text', maximum=maximum), **(timing or {})}
            if 'activity' in step:
                activity = _string(step['activity'], f'{field}.activity')
                if activity not in ACTIVITIES:
                    _invalid(f'{field}.activity', '请选择红包或抽奖')
                action['activity'] = activity
            if 'delay_seconds' in step or 'delay_max_seconds' in step:
                delay = _number(step.get('delay_seconds', 0), f'{field}.delay_seconds')
                if delay > 300:
                    _invalid(f'{field}.delay_seconds', '等待时间应在 0 至 300 秒之间')
                action['delay_seconds'] = delay
                upper = delay
                if 'delay_max_seconds' in step:
                    upper = _number(step['delay_max_seconds'], f'{field}.delay_max_seconds')
                    if upper > 300:
                        _invalid(f'{field}.delay_max_seconds', '最长等待时间应在 0 至 300 秒之间')
                    if upper < delay:
                        _invalid(f'{field}.delay_max_seconds', '最长等待时间不能短于最短等待时间')
                    action['delay_max_seconds'] = upper
                total_wait += upper
            if 'packet' in step:
                if index != len(steps) - 1 or any(s['type'] != 'wait' for s in clean_steps):
                    _invalid('steps', '红包流程只允许在入口按钮前添加等待步骤')
                action['packet'] = packet_rule(step['packet'], f'{field}.packet')
            clean_steps.append(action)
    if total_wait > 7200 and not (kind == 'sign' and schedule):
        _invalid('steps', '累计等待最多为 7200 秒')
    if kind != 'reply' and not any(step['type'] in {'send', 'click'} for step in clean_steps):
        _invalid('steps', '签到或监听任务必须至少包含一个发送或点击动作')
    if kind == 'sign':
        _validate_sign_timing(clean_steps, schedule=schedule)

    match = _match(data.get('match', {}))
    if match.get('button_mode') == 'contains' or any('packet' in s for s in clean_steps):
        if (kind != 'monitor' or clean_steps[-1]['type'] != 'click'
                or any(s['type'] != 'wait' for s in clean_steps[:-1])
                or match['buttons'] != [clean_steps[-1]['text']]):
            _invalid('match.buttons', '活动匹配条件和入口动作需要使用同一个按钮关键词')
    reply = _object(data.get('reply', {}), 'reply', {'text', 'daily_limit', 'retract_after'})
    reply_text = _string(reply.get('text', ''), 'reply.text', empty=kind != 'reply', maximum=4096)
    daily_limit = _integer(reply.get('daily_limit', 1), 'reply.daily_limit', 1)
    if daily_limit > 1000:
        _invalid('reply.daily_limit', '每日上限不能超过 1000')
    retract_after = reply.get('retract_after')
    if retract_after is not None:
        retract_after = _number(retract_after, 'reply.retract_after')
        if retract_after > 86400:
            _invalid('reply.retract_after', '撤回延迟最多为 86400 秒')
    return {
        'name': name, 'kind': kind, 'account_id': account_id, 'target': target,
        'enabled': enabled, 'schedule': schedule, 'steps': clean_steps, 'match': match,
        'reply': {'text': reply_text, 'daily_limit': daily_limit, 'retract_after': retract_after},
    }


def task_activity(task):
    """Classify a linked activity, including configurations saved before the presets split."""
    steps = task.get('steps', [])
    if task.get('kind') != 'monitor' or not steps:
        return None
    entry = steps[-1]
    rule = task['match']
    if (entry['type'] != 'click' or rule['buttons'] != [entry['text']]
            or any(step['type'] != 'wait' for step in steps[:-1])):
        return None
    if 'activity' in entry:
        return entry['activity']
    for text in (entry['text'], task['name'], *rule['include']):
        red_packet, giveaway = '红包' in text, '抽奖' in text
        if giveaway != red_packet:
            return 'giveaway' if giveaway else 'red_packet'
    return None


def match_message(task: dict, text: str, buttons: list[str], sender: str | None = None) -> dict:
    """Require exactly one matching button, including in contains mode."""
    if not isinstance(task, dict):
        _invalid('task', '必须是任务对象')
    text = _string(text, 'text', empty=True)
    buttons = _strings(buttons, 'buttons')
    if sender is not None:
        sender = _string(sender, 'sender')
    rule = _match(task.get('match', {}))
    reasons = []
    if rule['include'] and not any(word in text for word in rule['include']):
        reasons.append('正文不包含指定关键词')
    if any(word in text for word in rule['exclude']):
        reasons.append('正文包含排除关键词')
    if rule['sender'] is not None and (sender is None or rule['sender'].casefold() != sender.casefold()):
        reasons.append('发送者不匹配')
    candidates = matching_buttons(buttons, rule)
    if rule['buttons'] and len(candidates) != 1:
        missing = '没有包含指定文字的按钮' if rule.get('button_mode') else '没有精确匹配的按钮'
        reasons.append(missing if not candidates else '匹配按钮不唯一')
    matched = not reasons
    return {
        'matched': matched, 'reasons': reasons if reasons else ['消息满足匹配条件'],
        'selected_button': candidates[0] if matched and len(candidates) == 1 else None,
    }
