"""Bounded, durable execution metadata; never infer sign success from old replies."""
import datetime
import hashlib
import json
from pathlib import Path
import re
import secrets
import fcntl
import threading
from contextlib import contextmanager
from sign_receipt import safe_excerpt, classify_receipt
from storage import read_json, write_json
from task_editor import SH, next_plan

LABELS={'queued':'排队中','running':'执行中','submitted':'动作已发出，签到结果待核对',
        'failed':'执行失败','unconfirmed':'结果未确认','interrupted':'服务中断，结果未确认','cancelled':'已取消本次执行'}
REASONS={'AccountOffline':'执行账号离线','TaskChanged':'配置变化，未使用旧配置执行',
         'TaskDisabled':'任务已停用','ButtonNotFound':'没有找到匹配按钮',
         'NoActionConfirmed':'没有确认任何动作发出','ServiceRestarted':'服务重启，不自动重试',
         'ActionIncomplete':'部分动作未完成'}


def task_revision(task):
    encoded = json.dumps(task, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()[:12]


def account_online(account, clients):
    client = clients.get(account.get('id'))
    return bool(account.get('is_active', True) is True and client and client.is_connected())


def _run_summary(row, revision):
    when = datetime.datetime.fromisoformat(row['started_utc']).astimezone(SH)
    receipt = ''
    if row.get('has_receipt'):
        receipt = '已收到回复，请核对内容'
    elif row.get('has_receipt') is False and row.get('accepted'):
        receipt = '未检测到关联回复'
    code = row.get('error_code')
    return {
        'time': when.strftime('%m-%d %H:%M'),
        'origin': '手动' if row['origin'] == 'manual' else '定时',
        'label': {'success':'签到成功','already':'今日已签到','failed':'签到失败'}.get(row_result(row), LABELS.get(row['status'], '结果未确认')),
        'reason': REASONS.get(code, code or ''), 'receipt': receipt,
        'previous': row.get('revision') != revision,
        'attempted': row.get('attempted', 0), 'accepted': row.get('accepted', 0),
        **{field: row.get(field) for field in ('result','excerpt','points','streak','message_url','receipt_url')},
    }


def task_overview(tasks, accounts, clients, history, wins, *, allowed=None):
    """Summarize visible tasks for both clients, without inferring missed or successful sign-ins."""
    now = history.now().astimezone(SH) if history else datetime.datetime.now(SH)
    online = {a['id'] for a in accounts if account_online(a, clients)}
    pending = wins.page(allowed=allowed)['counts']['pending'] if wins else 0
    recent = {}
    if history:
        for row in reversed(history.rows):
            when = datetime.datetime.fromisoformat(row['started_utc']).astimezone(SH)
            if when < now - datetime.timedelta(days=14):
                continue
            key = (row['task_id'], row.get('account_id'), row.get('owner', 'admin'))
            group = recent.setdefault(key, [])
            if len(group) < 5:
                group.append(row)

    items = {}
    sign_counts = dict.fromkeys(('success','already','failed','unknown','missed','pending','running','disabled'), 0)
    sign_count = 0
    for task in tasks:
        task_id = str(task['id'])
        enabled = task.get('enabled', True) is True
        connected = task.get('account_id') in online
        revision = task_revision(task)
        plan = next_plan(task, now, history.was_planned if history else None) if enabled else '已停用'
        reason = '执行账号离线' if enabled and not connected else ''
        today = ''
        has_today = False
        summaries = []
        if task.get('type', 'sign') == 'sign':
            sign_count += 1
            key = (task_id, str(task.get('account_id') or ''), task.get('owner') or 'admin')
            rows = recent.get(key, [])
            summaries = [_run_summary(row, revision) for row in rows]
            today = '今日暂无记录' if enabled else '已停用'
            if enabled and plan.startswith('时间格式有误'):
                reason = reason or plan
            if rows:
                last = rows[0]
                has_today = row_day(last) == now.date().isoformat()
                if has_today:
                    summary = summaries[0]
                    today = summary['label']
                    if last['status'] in ('failed', 'interrupted', 'unconfirmed'):
                        reason = reason or summary['reason'] or today
        result = None; makeup_key = None; blocked = False
        if task.get('type', 'sign') == 'sign':
            today_rows = history.day_rows(task) if history else []
            if not enabled:result = 'disabled'
            elif today_rows:
                last = today_rows[-1]
                result = 'running' if last['status'] in ('queued','running') else row_result(last)
                if result == 'failed':makeup_key = last['id']
            else:
                result = history.empty_result(task) if history else 'unknown'
                if result == 'missed':makeup_key = history.missed_key(task)
            blocked = history.manual_blocked(task, makeup_key=makeup_key) if history else False
            sign_counts[result] += 1
            today = {'success':'签到成功','already':'今日已签到','failed':'签到失败','unknown':'结果待核对（暂无可靠记录）',
                     'missed':'今日漏签','pending':'等待今日计划','running':'执行中','disabled':'已停用'}[result]
            if (result in ('failed','missed') or result=='unknown' and has_today) and enabled:
                reason = reason or today
        items[task_id] = {
            'result':result, 'can_makeup':bool(makeup_key and enabled), 'makeup_key':makeup_key, 'blocked':blocked,
            'online': connected, 'attention': bool(reason), 'reason': reason,
            'today': today, 'has_today': has_today, 'next': plan,
            'revision': revision, 'history': summaries,
        }
    return {
        'as_of': now.isoformat(timespec='seconds'), 'items': items, 'sign_count': sign_count, 'sign_counts':sign_counts,
        'today_count': sum(item['has_today'] for item in items.values()),
        'attention_count': sum(item['attention'] for item in items.values()), 'pending_count': pending,
    }


class Progress:
    def __init__(self):
        self.attempted=0;self.accepted=0;self.issues=[];self.message_ids=set()
        self.has_receipt = False
        self.evidence = {}; self.before_attempt = None; self.chat_id = None
    def attempt(self):
        if self.before_attempt is not None:self.before_attempt()
        self.attempted += 1
    def returned(self,message_id=None):
        self.accepted+=1
        if isinstance(message_id,int):self.message_ids.add(message_id)
    def problem(self,code):
        code=str(code)
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}',code):code='ActionIncomplete'
        if len(self.issues)<3:self.issues.append(code)
    def outcome(self):
        if self.issues:
            return ('unconfirmed' if self.attempted or self.accepted else 'failed'),self.issues[0]
        if self.accepted:return 'submitted',None
        return 'failed','NoActionConfirmed'


def row_day(row):
    return row.get('action_day') or datetime.datetime.fromisoformat(row['started_utc']).astimezone(SH).date().isoformat()


def row_result(row):
    value = row.get('result')
    if value in ('success', 'already', 'failed', 'unknown'):return value
    # A failed action is definite only when no network action was attempted.
    if row.get('status') == 'failed' and not row.get('attempted') and not row.get('accepted'):return 'failed'
    return 'unknown'


_LOCK = threading.RLock()


class RunHistory:
    def __init__(self,path,*,now=None,recover=True):
        self.path=Path(path);self.now=now or (lambda:datetime.datetime.now(datetime.timezone.utc))
        self.read_only=not recover
        self.meta_path=self.path.with_name(self.path.name+'.v15.json')
        self.rows=[];self.meta={}
        if recover:
            with self.transaction():
                for row in self.rows:
                    if row.get('status') in ('queued','running'):
                        row.update(status='interrupted', result='unknown', error_code='ServiceRestarted',finished_utc=self.stamp())
                self.save()
        else:self.reload()

    def reload(self):
        rows=read_json(self.path,[])
        meta=read_json(self.meta_path,{'baselines':{},'notified':{}})
        if not isinstance(rows,list) or not isinstance(meta,dict) or not isinstance(meta.get('baselines'),dict) or not isinstance(meta.get('notified'),dict):
            raise ValueError('执行记录格式无效')
        self.rows=rows;self.meta=meta;self.trim()

    @contextmanager
    def transaction(self):
        if self.read_only:raise ValueError('只读执行记录不能修改')
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        with _LOCK, open(self.path.with_name(self.path.name+'.lock'),'a') as lock:
            import os
            os.chmod(lock.name,0o600)
            fcntl.flock(lock,fcntl.LOCK_EX)
            try:
                self.reload()
                yield
            finally:fcntl.flock(lock,fcntl.LOCK_UN)

    def stamp(self):return self.now().astimezone(datetime.timezone.utc).isoformat()
    def trim(self):
        cutoff=self.now().astimezone(datetime.timezone.utc)-datetime.timedelta(days=14)
        kept=[];counts={}
        for row in reversed(self.rows):
            try:when=datetime.datetime.fromisoformat(row['started_utc'])
            except (ValueError,KeyError,TypeError):continue
            key=(row.get('task_id'),row.get('account_id'),row.get('owner','admin'))
            if when<cutoff or counts.get(key,0)>=100:continue
            kept.append(row);counts[key]=counts.get(key,0)+1
            if len(kept)>=1000:break
        self.rows=list(reversed(kept))
    def save(self):self.trim();write_json(self.path,self.rows)
    @staticmethod
    def identity(task):
        return (str(task.get('id') or 'draft-'+task_revision(task)),str(task.get('account_id') or ''),task.get('owner') or 'admin')
    def day_rows(self,task):
        identity=self.identity(task);today=self.now().astimezone(SH).date()
        return [r for r in self.rows if (r.get('task_id'),r.get('account_id'),r.get('owner') or 'admin')==identity
                and row_day(r)==today.isoformat()]
    def _blocked(self,task,makeup_key=None,exclude_id=None):
        rows=[r for r in self.day_rows(task) if r['id']!=exclude_id]
        identity=self.identity(task)
        if any((r.get('task_id'),r.get('account_id'),r.get('owner') or 'admin')==identity and r.get('status') in ('queued','running') for r in self.rows if r['id']!=exclude_id):return True
        if not rows:
            if self.empty_result(task)=='missed':return makeup_key!=self.missed_key(task)
            return makeup_key is not None
        last=rows[-1]
        # Any earlier positive/uncertain attempt also vetoes a later failure marker.
        if any(row_result(r) in ('success','already') or (row_result(r)=='unknown' and (r.get('attempted') or r.get('accepted') or r.get('status') not in ('cancelled','failed'))) for r in rows):return True
        return not (makeup_key is not None and makeup_key==last['id'] and row_result(last)=='failed')
    def begin(self,task,origin,planned_for=None,state='running',makeup_key=None):
        if origin not in ('manual','scheduled') or state not in ('queued','running'):raise ValueError('执行记录状态无效')
        if makeup_key is not None and origin!='manual':raise ValueError('补签必须手动确认')
        with self.transaction():
            if self._blocked(task,makeup_key):raise ValueError('今日已有执行记录，请核对结果；明确失败须确认补签')
            task_id,account_id,owner=self.identity(task)
            if len(self.rows)>=1000 or sum((r.get('task_id'),r.get('account_id'),r.get('owner') or 'admin')==(task_id,account_id,owner) for r in self.rows)>=100:
                raise ValueError('执行记录容量已满，停止执行以保留防重复标记')
            key=secrets.token_hex(8)
            self.rows.append({'id':key,'task_id':task_id,'account_id':account_id,'owner':owner,
                'revision':task_revision(task),'origin':origin,'planned_for':planned_for,'status':state,'started_utc':self.stamp(),
                'attempted':0,'accepted':0,'result':'unknown','makeup_key':makeup_key})
            self.save()
            return key
    def before_attempt(self,key):
        """Reserve this network action durably; callback raises before any I/O on conflict."""
        with self.transaction():
            row=next((r for r in self.rows if r['id']==key),None)
            if row is None or row.get('status') not in ('queued','running'):
                raise ValueError('执行记录已失效，停止发送')
            task={'id':row['task_id'],'account_id':row['account_id'],'owner':row.get('owner') or 'admin'}
            others=[r for r in self.day_rows(task) if r['id']!=key]
            if others and self._blocked(task,row.get('makeup_key'),exclude_id=key):
                raise ValueError('今日已有其他执行记录，停止发送并核对')
            row.update(attempted=row.get('attempted',0)+1,action_day=self.now().astimezone(SH).date().isoformat())
            self.save()
            return dict(row)
    def start(self,key):self.change(key,status='running')
    def change(self,key,**updates):
        with self.transaction():
            row=next((r for r in self.rows if r['id']==key),None)
            if row is None:raise ValueError('执行记录已过期')
            row.update(updates);self.save()
    @staticmethod
    def evidence(value):
        value=value if isinstance(value,dict) else {}
        result=value.get('result','unknown')
        if result not in ('success','already','failed','unknown'):result='unknown'
        points=value.get('points');streak=value.get('streak')
        if not isinstance(points,str) or not re.fullmatch(r'\d{1,12}(?:\.\d{1,8})?',points):points=None
        if type(streak) is not int or not 0<streak<=100000:streak=None
        def link(field):
            url=value.get(field)
            return url if isinstance(url,str) and re.fullmatch(r'https://t\.me/(?:c/\d+|[A-Za-z][A-Za-z0-9_]{3,31})/[1-9]\d*',url) else None
        return dict(result=result,excerpt=safe_excerpt(value.get('excerpt')),points=points,streak=streak,
                    message_url=link('message_url'),receipt_url=link('receipt_url'))
    def finish(self,key,progress):
        state,code=progress.outcome();evidence=self.evidence(progress.evidence)
        if evidence['result']=='unknown' and state=='failed' and not progress.attempted and not progress.accepted:evidence['result']='failed'
        self.change(key,status=state,error_code=code,finished_utc=self.stamp(),attempted=progress.attempted,
                    accepted=progress.accepted,has_receipt=progress.has_receipt,message_ids=sorted(progress.message_ids),
                    chat_id=progress.chat_id if type(progress.chat_id) is int else None,**evidence)
        return state
    def finish_state(self,key,state,code=None):
        if state not in LABELS:raise ValueError('状态无效')
        if code and not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,79}',code):code='ActionIncomplete'
        with self.transaction():
            row=next((r for r in self.rows if r['id']==key),None)
            if row is None:raise ValueError('执行记录已过期')
            row.update(status=state,error_code=code,finished_utc=self.stamp())
            row['result']='failed' if state=='failed' and not row.get('attempted') and not row.get('accepted') else 'unknown'
            self.save()
    def recent(self,task_id,limit=5):
        self.reload()
        return [dict(r) for r in reversed(self.rows) if r.get('task_id')==str(task_id)][:limit]
    def was_planned(self,task_id,planned_for):
        self.reload()
        return any(r.get('task_id')==str(task_id) and r.get('origin')=='scheduled' and r.get('planned_for')==planned_for for r in self.rows)
    def manual_blocked(self,task,makeup_key=None):
        self.reload();return self._blocked(task,makeup_key)
    def baseline_key(self,task):return json.dumps(self.identity(task),ensure_ascii=False)
    def schedule(self,task):
        raw=str(task.get('cron_time') or '').strip()
        match=re.fullmatch(r'(\d{1,2}):([0-5]\d)',raw)
        if not match or int(match[1])>23:return None
        now=self.now().astimezone(SH)
        return now.replace(hour=int(match[1]),minute=int(match[2]),second=0,microsecond=0)
    def empty_result(self,task):
        due=self.schedule(task);base=self.meta.get('baselines',{}).get(self.baseline_key(task))
        if not due or not base or base.get('revision')!=task_revision(task):return 'unknown'
        observed=datetime.datetime.fromisoformat(base['since'])
        if observed>due:return 'unknown'
        return 'missed' if self.now().astimezone(SH)>=due+datetime.timedelta(minutes=5) else 'pending'
    def missed_key(self,task):
        due=self.schedule(task)
        if due is None:return None
        digest=hashlib.sha256((self.baseline_key(task)+task_revision(task)).encode()).hexdigest()[:24]
        return 'missed:'+due.date().isoformat()+':'+digest
    def check_missed(self,tasks):
        notices=[]
        with self.transaction():
            original=json.dumps(self.meta,sort_keys=True)
            active=set()
            for task in tasks:
                if task.get('type','sign')!='sign':continue
                key=self.baseline_key(task);active.add(key)
                if task.get('enabled',True) is not True:
                    self.meta['baselines'].pop(key,None);continue
                revision=task_revision(task);base=self.meta['baselines'].get(key)
                if not base or base.get('revision')!=revision:
                    self.meta['baselines'][key]={'revision':revision,'since':self.stamp()}
                if not self.day_rows(task) and self.empty_result(task)=='missed':
                    day=self.now().astimezone(SH).date().isoformat()
                    if self.meta['notified'].get(key)==day:continue
                    self.meta['notified'][key]=day
                    notices.append({'task_id':str(task['id']),'account_id':str(task.get('account_id') or ''),
                                    'owner':task.get('owner') or 'admin','name':safe_excerpt(task.get('name') or ''),
                                    'result':'missed','reason':'计划已过5分钟，今日没有执行记录','date':day,
                                    'planned_for':self.schedule(task).strftime('%Y-%m-%d %H:%M')})
            for field in ('baselines','notified'):
                self.meta[field]={k:v for k,v in self.meta[field].items() if k in active}
            if json.dumps(self.meta,sort_keys=True)!=original:write_json(self.meta_path,self.meta)
        return notices
    def observe_receipt(self,task,message):
        # Sender trust is checked by the account dispatcher before calling this method.
        chat_id=getattr(message,'chat_id',None);reply=getattr(message,'reply_to_msg_id',None)
        date=getattr(message,'date',None);now=self.now().astimezone(datetime.timezone.utc)
        if type(chat_id) is not int or type(reply) is not int or getattr(message,'out',False) or not isinstance(date,datetime.datetime) or date.tzinfo is None:return False
        date=date.astimezone(datetime.timezone.utc)
        if not now-datetime.timedelta(minutes=10)<=date<=now:return False
        with self.transaction():
            identity=self.identity(task)
            for row in reversed(self.rows):
                if (row.get('task_id'),row.get('account_id'),row.get('owner') or 'admin')!=identity:continue
                if row_result(row)!='unknown' or row.get('revision')!=task_revision(task):continue
                if type(row.get('chat_id')) is not int or row['chat_id']!=chat_id or reply not in row.get('message_ids',[]):continue
                if not row.get('finished_utc'):continue
                start=datetime.datetime.fromisoformat(row['started_utc']);finish=datetime.datetime.fromisoformat(row['finished_utc'])
                if not start<=date<=finish+datetime.timedelta(minutes=10):continue
                text=getattr(message,'message',None) or getattr(message,'text','')
                evidence=classify_receipt(task,text)
                if evidence['result']=='unknown':return False
                from sign_links import message_link
                evidence.update(excerpt=safe_excerpt(text),message_url=row.get('message_url'),receipt_url=message_link(chat_id,message))
                row.update(self.evidence(evidence),has_receipt=True,receipt_observed_utc=self.stamp())
                self.save();return dict(row)
        return False
