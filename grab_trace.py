"""Bounded, content-free execution snapshots and per-question aggregates."""
import datetime as dt
import math
import re
from sign_receipt import safe_excerpt

RESULTS=('correct','wrong','submitted','failed','unknown')


def text(value,limit):
    return re.sub(r'[\x00-\x1f\x7f]',' ',str(value or '')).strip()[:limit]


def normalize_timeline(events):
    if not isinstance(events,list) or len(events)>500:raise ValueError('执行时间线无效')
    result=[]
    for event in events:
        if not isinstance(event,dict):raise ValueError('执行事件无效')
        try:stamp=dt.datetime.fromisoformat(event['at'])
        except (KeyError,TypeError,ValueError):raise ValueError('执行时间无效') from None
        if stamp.tzinfo is None:raise ValueError('执行时间缺少时区')
        if not isinstance(event.get('stage'),str) or not event['stage'] or not isinstance(event.get('label'),str):raise ValueError('执行阶段无效')
        item={'at':stamp.astimezone(dt.timezone.utc).isoformat(),'stage':text(event['stage'],80),'label':text(event['label'],200)}
        for key in ('detail','reason'):
            if key in event:item[key]=text(safe_excerpt(event[key]) if key=='detail' else event[key],400 if key=='detail' else 300)
        if 'duration_ms' in event:
            value=event['duration_ms']
            if type(value) not in (int,float) or not math.isfinite(value) or value<0:raise ValueError('答题耗时无效')
            item['duration_ms']=round(value,3)
        if 'quiz_result' in event:
            if event['quiz_result'] not in RESULTS:raise ValueError('答题结果无效')
            item['quiz_result']=event['quiz_result']
        result.append(item)
    return result


def quiz_stats(rows):
    events=[e for r in rows for e in r.get('timeline',[]) if e.get('quiz_result') in RESULTS]
    durations=[e['duration_ms'] for e in events if 'duration_ms' in e]
    reasons={}
    for event in events:
        if event.get('reason'):reasons[event['reason']]=reasons.get(event['reason'],0)+1
    return {'total':len(events),**{state:sum(e['quiz_result']==state for e in events) for state in RESULTS},
            'avg_ms':round(sum(durations)/len(durations),3) if durations else 0,'reasons':reasons}


def quiz_excerpt(question,answer=None):
    """Only bounded redacted excerpts from one ordinary text question, never a thread."""
    def excerpt(value,limit):
        value=re.sub(r'\b(?:sk|pk|ghp|gho|xoxb|xoxp)[-_][A-Za-z0-9_-]{12,}', '[凭据已隐藏]',str(value or ''))
        value=re.sub(r'\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[凭据已隐藏]',value)
        return text(safe_excerpt(value),limit)
    if re.search(r'验证码|驗證碼|人机验证|人機驗證|captcha|one[- ]?time|\botp\b',str(question),re.I):
        return '验证类内容不记录，需手动处理'
    detail='问题摘要：'+excerpt(question,280)
    if answer is not None:detail+='；提交答案摘要：'+excerpt(answer,80)
    return detail[:400]
