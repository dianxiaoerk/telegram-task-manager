"""Conservative offline proof of a reply announcing this user's win."""
import datetime as dt
import re


def draw_evidence(row,self_id,message,now):
    if type(self_id) is not int or self_id<=0:return None
    sender=row.get('sender_id')
    if type(sender) is not int or sender<=0 or getattr(message,'sender_id',None)!=sender:return None
    if getattr(message,'chat_id',None)!=row['chat_id'] or row['chat_id']>=0:return None
    reply=getattr(message,'reply_to_msg_id',None) or getattr(getattr(message,'reply_to',None),'reply_to_msg_id',None)
    if type(reply) is not int or reply!=row['message_id']:return None
    if getattr(message,'fwd_from',None) is not None or getattr(message,'out',False):return None
    mid=getattr(message,'id',None);stamp=getattr(message,'date',None)
    if type(mid) is not int or mid<=row['message_id'] or not isinstance(stamp,dt.datetime) or stamp.tzinfo is None:return None
    start=dt.datetime.fromisoformat(row['participated_at'])
    if not start<=stamp<=min(start+dt.timedelta(days=7),now):return None
    body=getattr(message,'message','') or ''
    if not isinstance(body,str) or len(body)>16000:return None
    # Text mentions by username or plain numeric strings cannot establish identity.
    encoded=body.encode('utf-16-le')
    for entity in getattr(message,'entities',None) or []:
        if type(entity).__name__ not in ('MessageEntityMentionName','InputMessageEntityMentionName'):continue
        uid=getattr(entity,'user_id',None)
        if not isinstance(uid,int):uid=getattr(uid,'user_id',None)
        if type(uid) is not int or uid!=self_id:continue
        offset,length=getattr(entity,'offset',None),getattr(entity,'length',None)
        if type(offset) is not int or type(length) is not int or offset<0 or length<=0 or (offset+length)*2>len(encoded):continue
        try:
            before=encoded[:offset*2].decode('utf-16-le');mention=encoded[offset*2:(offset+length)*2].decode('utf-16-le')
            after=encoded[(offset+length)*2:].decode('utf-16-le')
        except UnicodeError:continue
        if not mention.strip():continue
        # Only a single local affirmative sentence; never infer from a whole mixed winner/loser list.
        prefix=re.split(r'[\n。！？!?]',before)[-1]
        suffix=re.split(r'[\n。！？!?]',after)[0]
        context=prefix+mention+suffix
        if re.search(r'未|没有|沒有|没中|沒中|落选|落選|失败|失敗|非中奖|非中獎|不中奖|不中獎|待开奖|待開獎|取消|候选|候選|参与者|參與者|报名|報名|如果|若|可能|机会|機會|不(?:是|算|代表|属于|屬於|含|包括)|示例|样例|樣例|测试|測試',context):continue
        if not (re.search(r'(?:中奖(?:用户|名单|者)?|中獎(?:用戶|名單|者)?|获奖(?:用户|名单|者)?|獲獎(?:用戶|名單|者)?)\s*[:：]\s*$',prefix)
                or re.match(r'\s*(?:已|成功)?(?:中奖|中獎|获奖|獲獎)(?:[\s，,：:！!。]|$)',suffix)):continue
        from participation_history import packet_url
        return packet_url({**row,'message_id':mid})
    return None


def is_draw_announcement(message):
    """A draw/result announcement must never become a fresh packet workflow."""
    body=getattr(message,'message','') or ''
    if not isinstance(body,str):return False
    if any(type(e).__name__ in ('MessageEntityMentionName','InputMessageEntityMentionName') for e in (getattr(message,'entities',None) or [])) and re.search(r'中奖|中獎|获奖|獲獎',body):return True
    return bool(re.search(r'开奖(?:结果|公告|名单)|開獎(?:結果|公告|名單)|(?:中奖|获奖)(?:名单|用户|者)|(?:中獎|獲獎)(?:名單|用戶|者)|(?:中奖|中獎|获奖|獲獎)\s*[:：]|恭喜[^\n]{0,120}(?:中奖|中獎|获奖|獲獎)',body))
