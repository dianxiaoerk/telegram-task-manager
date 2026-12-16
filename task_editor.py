"""Pure, narrow edits preserve every unrelated task/action field."""
import copy
import datetime
import re

SH = datetime.timezone(datetime.timedelta(hours=8))


def action_spec(task, index):
    actions = task.get('actions') or []
    if type(index) is not int or not 0 <= index < len(actions) or not isinstance(actions[index], dict):
        raise ValueError('动作步骤不存在，请重新打开任务')
    action = actions[index]
    kind = action.get('type')
    if kind == 'send_command':
        return {'field':'content','label':'签到内容/指令','value':str(action.get('content') or ''),
                'hint':'发送完整文字或指令；此处输入仅形成草稿。'}
    if kind == 'group_chat_points':
        field = 'messages' if action.get('messages') or 'content' not in action else 'content'
        return {'field':field,'label':'签到文字/发言词库','value':str(action.get(field) or ''),
                'hint':'每行是一条候选文字；按原来的顺序/随机模式使用。次数、间隔与撤回设置保持。'}
    if kind == 'click_button' and str(action.get('content') or '').strip().lower() not in {'{{ai}}','ai','ai识图','ai:'}:
        return {'field':'content','label':'签到按钮关键词','value':str(action.get('content') or ''),
                'hint':'填写需要匹配的按钮文字，沿用原来的包含匹配；不会点击测试。'}
    raise ValueError('此步骤为高级动作，请在网页编辑，原配置已保留')


def apply_edit(task, field, value, index=None):
    from sign_receipt import KEYWORD_FIELDS, validate_keywords
    if field in KEYWORD_FIELDS:
        if task.get('type', 'sign') != 'sign':raise ValueError('只有签到任务可以修改回执关键词')
        result = copy.deepcopy(task)
        result[field] = value
        normalized = validate_keywords(result)
        result[field] = normalized[field]
        return result
    if not isinstance(value,str) or not value.strip():
        raise ValueError('内容不能为空')
    result = copy.deepcopy(task)
    if field == 'name':
        if len(value.strip()) > 80:raise ValueError('任务名称最多 80 个字符')
        result['name'] = value.strip()
    elif field == 'time':
        if task.get('type','sign') != 'sign':raise ValueError('只有签到任务可以修改时间')
        match = re.fullmatch(r'(\d{1,2}):([0-5]\d)',value.strip())
        if not match or not 0<=int(match[1])<=23:raise ValueError('请输入北京时间，例如 08:30')
        result['cron_time'] = f'{int(match[1]):02d}:{match[2]}'
    elif field == 'content':
        if task.get('type','sign') != 'sign':raise ValueError('只有签到任务可以修改签到内容')
        if len(value.encode('utf-16-le'))//2 > 4096:raise ValueError('内容过长，最多 4096 个 Telegram 字符单位')
        spec = action_spec(task,index)
        if spec['label']=='签到按钮关键词' and len(value)>200:raise ValueError('按钮关键词最多 200 个字符')
        result['actions'][index][spec['field']] = value
    else:
        raise ValueError('不支持修改此字段')
    return result


def next_plan(task, now=None, was_planned=None):
    if task.get('type','sign') != 'sign':return '等待匹配的新消息'
    if task.get('enabled',True) is not True:return '已停用，无自动计划'
    raw = str(task.get('cron_time') or '').strip()
    if not raw:return '未设置定时，仅手动执行'
    match = re.fullmatch(r'(\d{1,2}):([0-5]\d)',raw)
    if not match or not 0<=int(match[1])<=23:return '时间格式有误，请编辑时间'
    now = (now or datetime.datetime.now(SH)).astimezone(SH)
    hour,minute=int(match[1]),int(match[2])
    due=now.replace(hour=hour,minute=minute,second=0,microsecond=0)
    if due<=now<due+datetime.timedelta(minutes=1):
        if was_planned and was_planned(task.get('id'),due.strftime('%Y-%m-%d %H:%M')):
            return f'明天 {hour:02d}:{minute:02d}（本分钟计划已触发，见记录）'
        return f'本分钟 {hour:02d}:{minute:02d} 到点，请查看执行记录'
    return f'{"今天" if due>now else "明天"} {hour:02d}:{minute:02d}（北京时间）'
