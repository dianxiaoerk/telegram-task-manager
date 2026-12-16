"""Bounded durable attributable wins. Stores metadata and optional parsed reward, never raw receipts."""
import copy
import datetime as dt
from decimal import Decimal
import hashlib
from pathlib import Path
import re
from storage import read_json,write_json
from grab_trace import normalize_timeline, quiz_stats
from draw_evidence import draw_evidence

SH=dt.timezone(dt.timedelta(hours=8))
UNITS=r'USDT|USDC|BTC|ETH|TON|TRX|CNY|USD|积分|積分|金币|金幣|点数|點數|元|币|幣|点|點'
REWARD=re.compile(r'(?:获得|獲得|领到|領到|已领取|已領取|成功领取|成功領取|奖励|獎勵|中奖金额|中獎金額|到账|到賬)\s*[:：!！,，]?\s*[+＋]?\s*(\d{1,15}(?:\.\d{1,12})?)\s*('+UNITS+r')(?![A-Za-z])',re.I)
SOURCES={'callback','private','group_reply','attempt'}


def reward_from_receipt(text):
    if not isinstance(text,str):return None
    hits=REWARD.findall(text[:4096])
    if len(hits)!=1:return None
    amount,unit=hits[0];value=format(Decimal(amount),'f')
    if '.' in value:value=value.rstrip('0').rstrip('.')
    if unit.isascii():unit=unit.upper()
    return {'value':value,'unit':unit}


def clean(value,limit):
    return re.sub(r'[\x00-\x1f\x7f]',' ',str(value or '')).strip()[:limit]


def packet_url(row):
    username=row.get('chat_username','')
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{3,31}',username):return f'https://t.me/{username}/{row["message_id"]}'
    chat=str(row['chat_id'])
    if chat.startswith('-100') and chat[4:].isdigit():return f'https://t.me/c/{chat[4:]}/{row["message_id"]}'
    return None


class ParticipationHistory:
    def __init__(self,path=None,*,now=None,read_only=False,maximum=5000,per_task=500):
        self.path=Path(path) if path is not None else None
        self.now=now or (lambda:dt.datetime.now(dt.timezone.utc))
        self.read_only,self.maximum,self.per_task=read_only,maximum,per_task
        raw=read_json(self.path,{'version':1,'next_seq':1,'records':[]}) if self.path else {'version':1,'next_seq':1,'records':[]}
        if (not isinstance(raw,dict) or raw.get('version')!=1 or type(raw.get('next_seq')) is not int
                or raw['next_seq']<1 or not isinstance(raw.get('records'),list) or len(raw['records'])>5000):
            raise ValueError('参与记录格式无效，原文件保留')
        seen=set();seqs=set()
        for row in raw['records']:
            if not isinstance(row,dict):raise ValueError('参与记录行无效')
            for key in ('task_id','owner','account_id','task_name','account_name','chat_title','chat_username','participated_at','source','id'):
                if not isinstance(row.get(key),str) or len(row[key])>200:raise ValueError('参与记录字段无效')
            if (not re.fullmatch(r'[0-9a-f]{64}',row['id']) or row['id'] in seen or type(row.get('seq')) is not int
                    or not 0<row['seq']<raw['next_seq'] or row['seq'] in seqs or row['source'] not in SOURCES
                    or type(row.get('chat_id')) is not int or type(row.get('message_id')) is not int or row['message_id']<=0):
                raise ValueError('参与记录标识无效')
            try:stamp=dt.datetime.fromisoformat(row['participated_at'])
            except ValueError:raise ValueError('参与记录时间无效') from None
            if stamp.tzinfo is None:raise ValueError('参与记录缺少时区')
            reward=row.get('reward')
            if reward is not None and (not isinstance(reward,dict) or set(reward)!={'value','unit'}
                    or not isinstance(reward.get('value'),str) or not re.fullmatch(r'\d{1,15}(?:\.\d{1,12})?',reward['value'])
                    or not isinstance(reward.get('unit'),str) or not re.fullmatch(UNITS,reward['unit'],re.I)):
                raise ValueError('中奖数额记录无效')
            if type(row.get('participated', True)) is not bool:raise ValueError('参与标记无效')
            if row.get('sender_id') is not None and (type(row['sender_id']) is not int or row['sender_id']<=0):raise ValueError('机器人标识无效')
            url=row.get('draw_url')
            if url is not None and (not isinstance(url,str) or not re.fullmatch(r'https://t\.me/(?:[A-Za-z][A-Za-z0-9_]{3,31}|c/[0-9]+)/[1-9][0-9]*',url)):
                raise ValueError('开奖链接无效')
            row['timeline']=normalize_timeline(row.get('timeline', []))
            row['failure_reason']=clean(row.get('failure_reason',''),300)
            seen.add(row['id']);seqs.add(row['seq'])
        self.rows=self.trim(raw['records']);self.next_seq=raw['next_seq']
        for row in self.rows:
            if row.get('outcome') not in ('pending','won','lost') or row.get('request_state') not in ('unconfirmed','submitted','failed') or type(row.get('revision')) is not int:raise ValueError('参与记录状态无效')

    def trim(self,rows):
        cutoff=self.now().astimezone(dt.timezone.utc)-dt.timedelta(days=90)
        kept=[];counts={}
        for row in sorted(rows,key=lambda r:r['seq'],reverse=True):
            key=(row['task_id'],row['account_id'],row['owner'])
            if dt.datetime.fromisoformat(row['participated_at'])<cutoff or counts.get(key,0)>=self.per_task:continue
            kept.append(row);counts[key]=counts.get(key,0)+1
            if len(kept)>=self.maximum:break
        return sorted(kept,key=lambda r:r['seq'])

    def record(self,task,*,account_name,chat_id,message_id,chat_title,chat_username,receipt,source,outcome='won',request_state='submitted',sender_id=None):
        if outcome not in ('pending','won','lost') or request_state not in ('unconfirmed','submitted','failed'):raise ValueError('参与状态无效')
        if self.read_only:raise ValueError('参与记录只读实例不能写入')
        if (source not in SOURCES or task.get('type')!='grab' or not isinstance(task.get('account_id'),str)
                or not isinstance(task.get('id'),str) or type(chat_id) is not int or type(message_id) is not int or message_id<=0):
            raise ValueError('参与记录来源或标识无效')
        if sender_id is not None and (type(sender_id) is not int or sender_id<=0):raise ValueError('机器人标识无效')
        key=hashlib.sha256(f'{task["account_id"]}|{chat_id}|{message_id}'.encode()).hexdigest()
        rows=self.trim(self.rows)
        existing=next((r for r in rows if r['id']==key),None)
        if existing:
            row=copy.deepcopy(existing)
            if not row.get('participated',True):
                row['participated_at']=self.now().astimezone(dt.timezone.utc).isoformat()
            row['participated']=True
            if sender_id is not None and row.get('sender_id') is None:row['sender_id']=sender_id
            if row.get('result_source')!='manual' and outcome=='won':
                row.update(outcome='won',result_source='automatic',reward=reward_from_receipt(receipt),source=source)
            if request_state=='submitted':row['request_state']='submitted'
            elif row['request_state']!='submitted':row['request_state']=request_state
            if row==existing:return False
            row['revision']+=1;row['updated_at']=self.now().astimezone(dt.timezone.utc).isoformat()
            self.commit([row if r['id']==key else r for r in rows],self.next_seq);return True
        username=chat_username if isinstance(chat_username,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{3,31}',chat_username) else ''
        row={'id':key,'seq':self.next_seq,'task_id':clean(task['id'],200),'account_id':clean(task['account_id'],200),
             'owner':clean(task.get('owner') or 'admin',200),'task_name':clean(task.get('name') or task['id'],80),
             'account_name':clean(account_name or task['account_id'],80),'chat_id':chat_id,'message_id':message_id,
             'chat_title':clean(chat_title or ('@'+username if username else str(chat_id)),150),'chat_username':username,
             'participated_at':self.now().astimezone(dt.timezone.utc).isoformat(),'source':source,'reward':reward_from_receipt(receipt) if outcome=='won' else None,
             'outcome':outcome,'request_state':request_state,'revision':1,'result_source':'automatic' if outcome=='won' else 'pending',
             'updated_at':self.now().astimezone(dt.timezone.utc).isoformat(),'participated':True,'sender_id':sender_id,
             'timeline':[],'failure_reason':'','draw_url':None}
        rows=self.trim([*rows,row])
        self.commit(rows,self.next_seq+1)
        return True

    def trace(self,task,*,account_name,chat_id,message_id,chat_title,chat_username,sender_id,timeline,failure_reason=''):
        """Replace the complete execution snapshot; never invent a participation."""
        timeline=normalize_timeline(timeline)
        key=hashlib.sha256(f'{task.get("account_id")}|{chat_id}|{message_id}'.encode()).hexdigest()
        existing=next((r for r in self.trim(self.rows) if r['id']==key),None)
        if existing and (existing['task_id'],existing['account_id'],existing['owner']) != (task.get('id'),task.get('account_id'),task.get('owner') or 'admin'):
            raise ValueError('执行记录归属不匹配')
        # Build new rows in an isolated store, then commit once. A failed write leaves memory intact.
        if existing:row=copy.deepcopy(existing)
        else:
            scratch=ParticipationHistory(now=self.now)
            scratch.record(task,account_name=account_name,chat_id=chat_id,message_id=message_id,
                chat_title=chat_title,chat_username=chat_username,sender_id=sender_id,receipt='',source='attempt',outcome='pending',request_state='unconfirmed')
            row=copy.deepcopy(scratch.rows[0]);row.update(seq=self.next_seq,participated=False)
        if sender_id is not None:
            if type(sender_id) is not int or sender_id<=0:raise ValueError('机器人标识无效')
            if row.get('sender_id') is None:row['sender_id']=sender_id
        row.update(timeline=timeline,failure_reason=clean(failure_reason,300))
        if existing and row==existing:return False
        if existing:row['revision']+=1
        row['updated_at']=self.now().astimezone(dt.timezone.utc).isoformat()
        self.commit(self.trim([r for r in self.rows if r['id']!=key]+[row]),self.next_seq+(existing is None))
        return True

    @staticmethod
    def view(row):
        row=copy.deepcopy(row)
        row.setdefault('timeline',[]);row.setdefault('failure_reason','')
        row.setdefault('participated',True);row.setdefault('draw_url',None)
        return row

    def observe_draw(self,account_id,self_id,message):
        """Read only Telegram evidence; update history only, never workflow or speech."""
        if self.read_only:return False
        rows=self.trim(self.rows);changed=False
        for index,original in enumerate(rows):
            if (original['account_id']!=account_id or not original.get('participated',True)
                    or original.get('result_source')=='manual' or original['outcome']!='pending'):continue
            evidence=draw_evidence(original,self_id,message,self.now())
            if evidence is None:continue
            row=copy.deepcopy(original)
            row['timeline']=normalize_timeline((row.get('timeline',[]) + [{'at':self.now().astimezone(dt.timezone.utc).isoformat(),
                'stage':'draw_confirmed','label':'同群原红包回复、机器人与本人实体已核验，确认中奖'}])[-500:])
            row.update(outcome='won',result_source='automatic',draw_url=evidence,failure_reason='',
                       revision=row['revision']+1,updated_at=self.now().astimezone(dt.timezone.utc).isoformat())
            rows[index]=row;changed=True
        if changed:self.commit(rows,self.next_seq)
        return changed

    def commit(self,rows,next_seq):
        if self.read_only:raise ValueError('参与记录只读')
        if self.path:write_json(self.path,{'version':1,'next_seq':next_seq,'records':rows})
        self.rows,self.next_seq=rows,next_seq

    def find(self,record_id,allowed=None):
        matches=[r for r in self.trim(self.rows) if (r['id']==record_id or r['id'][:16]==record_id)
                 and (allowed is None or (r['task_id'],r['account_id'],r['owner']) in allowed)]
        if len(matches)!=1:raise ValueError('记录不存在、已过期或无权查看')
        return self.view(matches[0])

    def update(self,record_id,outcome,revision,allowed=None):
        if outcome not in ('pending','won','lost'):raise ValueError('回填结果无效')
        row=self.find(record_id,allowed)
        if not row['participated']:raise ValueError('未参与的执行记录不可回填')
        if type(revision) is not int or row['revision']!=revision:raise ValueError('记录已更新，请刷新再回填')
        row.update(outcome=outcome,result_source='manual',revision=revision+1,updated_at=self.now().astimezone(dt.timezone.utc).isoformat())
        if outcome!='won':row['reward']=None
        self.commit([row if r['id']==row['id'] else r for r in self.trim(self.rows)],self.next_seq)
        return self.find(row['id'],allowed)

    def page(self,*,task_id=None,allowed=None,page=1,per_page=10,snapshot=None,outcome=None,chat_id=None,date=None,executions=False):
        if chat_id is not None and type(chat_id) is not int:raise ValueError('群筛选无效')
        if type(executions) is not bool:raise ValueError('执行筛选无效')
        if date is not None:
            if not isinstance(date,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',date):raise ValueError('日期筛选无效')
            try:selected_date=dt.date.fromisoformat(date)
            except ValueError:raise ValueError('日期筛选无效') from None
        if outcome not in (None, 'pending', 'won', 'lost'):
            raise ValueError('参与结果筛选无效')
        if type(page) is not int or not 1<=page<=100000 or per_page not in (5,10):raise ValueError('记录页码无效')
        latest=self.next_seq-1
        if snapshot is None or snapshot==0:snapshot=latest
        if type(snapshot) is not int or not 0<=snapshot<=latest:raise ValueError('记录快照无效，请刷新首页')
        rows=[r for r in reversed(self.trim(self.rows)) if r['seq']<=snapshot and (task_id is None or r['task_id']==task_id)
              and (allowed is None or (r['task_id'],r['account_id'],r['owner']) in allowed)]
        rows=[r for r in rows if executions or r.get('participated',True)]
        chats=[{'chat_id':cid,'chat_title':next(r['chat_title'] for r in rows if r['chat_id']==cid)} for cid in dict.fromkeys(r['chat_id'] for r in rows)]
        rows=[r for r in rows if (chat_id is None or r['chat_id']==chat_id) and
              (date is None or dt.datetime.fromisoformat(r['participated_at']).astimezone(SH).date()==selected_date)]
        participation_rows=[r for r in rows if r.get('participated',True)]
        today=self.now().astimezone(SH).date();first=today-dt.timedelta(days=6)
        days=[dt.datetime.fromisoformat(r['participated_at']).astimezone(SH).date() for r in participation_rows]
        counts = {'today': sum(d == today for d in days), 'last7days': sum(first <= d <= today for d in days),
                  'retained': len(participation_rows)}
        for state in ('pending', 'won', 'lost'):
            counts[state] = sum(r['outcome'] == state for r in participation_rows)
        if outcome:
            rows = [r for r in rows if r['outcome'] == outcome]
        stats=quiz_stats(rows)
        total=len(rows);pages=max(1,(total+per_page-1)//per_page);page=min(page,pages)
        items=[]
        for row in rows[(page-1)*per_page:page*per_page]:
            item=self.view({k:v for k,v in row.items() if k!='owner'});item['packet_url']=packet_url(row);items.append(item)
        return {'records':items,'counts':counts,'chats':chats,'quiz_stats':stats,
                'pagination':{'page':page,'per_page':per_page,'total':total,'total_pages':pages,'has_prev':page>1,'has_next':page<pages,'snapshot':snapshot}}
