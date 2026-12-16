"""Ephemeral private-admin task creation, sharing the existing validated task store."""
import asyncio
import re
import secrets
import uuid
from telethon import Button, utils
from telethon.tl.types import User, Chat, Channel
from monitor_policy import reference
from task_policy import validate_task
from task_editor import apply_edit
from grab_editor import apply_grab_edit, grab_spec


def build_task(draft, account, rule=None):
    """Build only supported single-target tasks. Never performs Telegram I/O."""
    kind=draft['kind']
    task={'id':draft['id'],'type':kind,'account_id':account['id'],'enabled':False}
    if kind=='sign':
        action=draft['action']
        if action not in {'send_command','group_chat_points','click_button'}:raise ValueError('签到方式无效')
        task.update(target=reference(draft['target']),cron_time='',actions=[{'type':action,'content':''}])
        if action=='group_chat_points':
            task['actions']=[{'type':action,'messages':'','repeat_count':1,'interval':5,
                'message_mode':'random','random_at':False,'auto_delete':False}]
        task=apply_edit(task,'content',draft['content'],0)
        # Reserved legacy AI markers change execution type; keep this wizard literal.
        if action=='click_button' and task['actions'][0]['content'].strip().lower() in {'{{ai}}','ai','ai识图','ai:'}:
            raise ValueError('识图按钮属于高级动作，请在网页配置')
        if draft['time']:task=apply_edit(task,'time',draft['time'])
    elif kind=='grab':
        task.update(target_chat=reference(draft['target']),target_bot='',workflow={'mode':'once'},
                    enable_pre_speak=False,enable_auto_delete=False)
        task=apply_grab_edit(task,'grab_bots',draft['bots'],rule)
        task=apply_grab_edit(task,'grab_claim',draft['keywords'],rule)
    else:raise ValueError('任务类型无效')
    task=apply_edit(task,'name',draft['name'])
    return validate_task(task,account)


def equivalent_task(task, new, aliases=()):
    """Block duplicate supported automations even if their names or enabled state differ."""
    if task.get('type','sign')!=new['type'] or task.get('account_id')!=new['account_id']:return False
    target_key='target' if new['type']=='sign' else 'target_chat'
    try:target=reference(task.get(target_key,''))
    except ValueError:return False
    if target not in set(aliases)|{new[target_key]}:return False
    if new['type']=='grab':
        norm=lambda value:sorted({str(x).strip().casefold() for x in value})
        bots=lambda value:norm(reference(x,bot=True) for x in re.split(r'[,，\n]',str(value or '')) if x.strip())
        try:return (bots(task.get('target_bot'))==bots(new['target_bot'])
                    and norm(task.get('button_keywords') or [])==norm(new['button_keywords']))
        except ValueError:return False
    old_actions=task.get('actions') or []
    if len(old_actions)!=1:return False
    old,new_action=old_actions[0],new['actions'][0]
    content=lambda a:str(a.get('messages') or a.get('content') or '').strip()
    return (old.get('type')==new_action['type'] and content(old)==content(new_action)
            and str(task.get('cron_time') or '')==new['cron_time'])


class TaskCreator:
    PAGE_SIZE=5
    TTL=600

    def __init__(self,panel):self.panel=panel;self.state=None
    def cancel(self):self.state=None
    def active(self,state):
        if self.state is not state:raise ValueError('新建已取消或被其他操作取代')
        if state['expires']<=self.panel.clock():
            self.cancel();raise ValueError('新建已过期，未创建；请重新开始')
    def accounts(self):
        data=self.panel.read(self.panel.accounts_file,[])
        if not isinstance(data,list) or any(not isinstance(a,dict) or not a.get('id') for a in data):
            raise ValueError('账号数据无效，请到网页检查')
        return data
    def online(self,account):
        client=self.panel.clients().get(account['id'])
        return account.get('is_active',True) is True and client is not None and client.is_connected()
    def account(self,state):
        aid=state['values'].get('account_id')
        found=[a for a in self.accounts() if a['id']==aid]
        if len(found)!=1 or not self.online(found[0]):raise ValueError('执行账号已停用、离线或不存在，请重新选择在线账号')
        if self.panel.revision(found[0])!=state.get('account_revision'):
            raise ValueError('账号配置已修改，请重新开始新建')
        return found[0]
    def rule(self,state):
        return self.panel.rule_for({'account_id':state['values']['account_id']})
    def steps(self,state):
        return ['account','target','action','content','time','name','review'] if state['kind']=='sign' else ['account','target','bots','keywords','name','review']
    def shorten(self,value,limit=180):return self.panel.short(value,limit)

    async def show(self,event,state,text,options=(),from_text=False,back=True):
        self.active(state);nonce=secrets.token_hex(6);state['nonce']=nonce
        rows=[[Button.inline(label,f'tp:n:{nonce}:{action}'+(':'+str(value) if value is not None else ''))
               for label,action,value in row] for row in options]
        nav=[]
        if back and state['step']!='account':nav.append(Button.inline('⬅️ 上一步',f'tp:n:{nonce}:back'))
        nav.append(Button.inline('取消新建',f'tp:n:{nonce}:cancel'));rows.append(nav)
        text+='\n\n10 分钟内完成；确认前不会创建。取消可点按钮或发 /cancel。'
        if from_text:
            reply=await event.respond(text,buttons=rows,parse_mode=None,link_preview=False)
            self.active(state);state['message']=reply.id
        else:
            await self.panel.edit(event,text,rows)
            self.active(state);state['message']=event.message_id

    async def start(self,event,kind):
        if kind not in ('sign','grab'):raise ValueError('任务类型无效')
        self.panel.cancel_editing()
        available=[a for a in self.accounts() if self.online(a)]
        if not available:
            await self.panel.edit(event,'暂无可用的在线账号。请先在网页扫码登录并连接账号，再新增任务。',
                [[Button.inline('返回任务列表',f'tp:list:{kind}:0')]])
            return
        state={'kind':kind,'id':'task_'+uuid.uuid4().hex,'step':'account','values':{},
               'expires':self.panel.clock()+self.TTL,'busy':False}
        self.state=state
        await self.prompt(event,state)

    async def prompt(self,event,state,from_text=False):
        self.active(state);step=state['step'];v=state['values'];options=[]
        title='➕ 新增'+('签到' if state['kind']=='sign' else '抢红包')
        if step=='account':
            available=[a for a in self.accounts() if self.online(a)]
            state['accounts']=[a['id'] for a in available]
            page=max(0,min(state.get('account_page',0),max(0,(len(available)-1)//self.PAGE_SIZE)))
            state['account_page']=page
            options=[[(self.shorten(a.get('name') or a['id'],60)+' · 在线','account',i)] for i,a in enumerate(available)
                     if page*self.PAGE_SIZE<=i<(page+1)*self.PAGE_SIZE]
            nav=[]
            if page:nav.append(('上一页','accounts',page-1))
            if (page+1)*self.PAGE_SIZE<len(available):nav.append(('下一页','accounts',page+1))
            if nav:options.append(nav)
            text=title+f' · 选择执行账号 · 第 {page+1} 页\n只列出已连接且启用的账号。'
        elif step=='target':
            text=title+' · 填写目标'+('群或机器人' if state['kind']=='sign' else '群/频道')+'\n\n发送 @用户名、数字 ID 或 t.me 链接。\n只有群名时，可从最近会话选择。账号需已能访问目标；不会自动加群。\n消息链接仅取群标识，不选择具体话题；话题设置请用网页。'
            options=[[('📋 从最近会话选择','dialogs',None)]]
        elif step=='action':
            text=title+' · 选择签到方式\n目标：'+v['target_label']+'\n单条指令、发言词库或匹配普通按钮。组合动作创建后在网页编辑。'
            options=[[(label,'action',code)] for label,code in [('发送指令','cmd'),('发送文字/发言词库','text'),('点击按钮','button')]]
        elif step=='content':
            hint={'send_command':'发送完整签到指令，例如 /checkin@DNSHEbot。',
                  'group_chat_points':'每行一条候选发言，每次随机发送一条；默认一次、不 @成员、不撤回。',
                  'click_button':'发送要匹配的普通按钮文字。每天会查找最近消息中的匹配按钮；高级识图请用网页。'}[v['action']]
            text=title+' · 填写签到内容\n'+hint+'\n输入 /start 在这里也是内容，不会执行。'
        elif step=='time':
            text=title+' · 签到时间（北京时间）\n发送 HH:MM，例如 08:30，或选择下方时间。\n仅手动可不设自动计划。'
            options=[[(t,'time',t.replace(':','')) for t in ('08:00','08:30','09:00')],
                     [('仅手动，不设定时','manual',None)]]
        elif step=='bots':
            text=title+' · 限定发包机器人\n每行/逗号分隔一个 @用户名、t.me 链接或正整数 ID。\n仅校验格式；输入实际发包者。不限机器人会扩大到目标群内任意发包者，需明确选择。'
            options=[[('不限机器人（扩大范围）','all',None)]]
        elif step=='keywords':
            text=title+' · 领取按钮词\n填写实际领取按钮上的词，每行或逗号分隔；不会自动追加候选词。\n默认单次尝试、不开前置发言或撤回，不扫描历史。创建后可编辑候选词及其他流程。'
        elif step=='name':
            default=(v['target_label']+' '+('签到' if state['kind']=='sign' else '红包'))[:80]
            state['default_name']=default
            text=title+' · 任务名称\n发送名称（最多 80 个字符），或使用默认名称：\n'+default
            options=[[('使用默认名称','default',None)]]
        elif step=='review':
            account=self.account(state);rule=self.rule(state)
            task=build_task({**v,'kind':state['kind'],'id':state['id']},account,rule)
            state['rule_revision']=self.panel.rule_revision(rule)
            text='📋 创建前预览\n账号：'+self.shorten(account.get('name') or account['id'],80)+'\n目标：'+v['target_label']+'\n标识：'+v['target']+'\n名称：'+v['name']+'\n'
            if state['kind']=='sign':
                text+='方式：'+{'send_command':'发送指令','group_chat_points':'随机发言（一次）','click_button':'匹配普通按钮'}[v['action']]
                text+='\n内容：\n'+self.shorten(v['content'],550)+'\n时间：'+(task['cron_time']+'（北京时间）' if task['cron_time'] else '仅手动')
                text+='\n启用后按计划发送/点击；设为当前分钟可能立即触发。'
            else:
                text+='发包机器人：'+self.shorten(task['target_bot'] or '不限（范围扩大）',150)+'\n领取词：'+self.shorten(', '.join(task['button_keywords']),350)
                text+='\n当前有效候选词：'+self.shorten(grab_spec(task,'grab_candidates',rule)['value'] or '（空）',160)
                text+='\n单次尝试；前置发言关闭、自动撤回关闭；不补查历史。\n候选/排除等词层沿用当前账号规则或默认值，领取词未联动追加候选词。\n启用后会对新消息按规则自动领取。'
            text+='\n\n选择创建状态；创建本身不立即提交签到或红包操作。'
            options=[[('✅ 创建并启用','save','on')],[('⏸ 创建为停用','save','off')]]
        else:raise ValueError('新建步骤无效，请重新开始')
        await self.show(event,state,text,options,from_text)

    async def advance(self,event,state,from_text=False):
        steps=self.steps(state);state['step']=steps[steps.index(state['step'])+1]
        await self.prompt(event,state,from_text)

    @staticmethod
    def target_info(entity,kind):
        if isinstance(entity,User):
            if kind=='grab' or not entity.bot or entity.is_self or entity.deleted:
                raise ValueError('请选择群组或机器人；抢红包仅支持群组/频道')
        elif not isinstance(entity,(Chat,Channel)) or getattr(entity,'left',False) or getattr(entity,'deactivated',False):
            raise ValueError('请选择当前账号可访问的群组/频道')
        target=str(utils.get_peer_id(entity))
        label=(getattr(entity,'title',None) or ' '.join(x for x in (getattr(entity,'first_name',None),getattr(entity,'last_name',None)) if x) or target)
        aliases=[target]
        if getattr(entity,'username',None):aliases.append('@'+entity.username.lower())
        return target,str(label).replace('\n',' ')[:150],aliases

    async def resolve(self,event,state,value):
        peer=reference(value);account=self.account(state);client=self.panel.clients()[account['id']]
        try:entity=await asyncio.wait_for(client.get_entity(int(peer) if peer.lstrip('-').isdigit() else peer),8)
        except asyncio.CancelledError:raise
        except Exception:raise ValueError('无法解析目标，请检查标识和账号访问权限，或从最近会话选择') from None
        self.active(state);self.account(state)
        target,label,aliases=self.target_info(entity,state['kind'])
        state['values'].update(target=target,target_label=label,aliases=aliases)
        await self.advance(event,state,True)

    async def dialogs(self,event,state,page=0,load=False):
        if load:
            account=self.account(state);client=self.panel.clients()[account['id']]
            try:dialogs=await asyncio.wait_for(client.get_dialogs(limit=50),10)
            except asyncio.CancelledError:raise
            except Exception:raise ValueError('最近会话读取失败；可重试，或直接发送目标标识') from None
            self.active(state);self.account(state);items=[]
            for dialog in dialogs[:50]:
                try:items.append(self.target_info(dialog.entity,state['kind']))
                except ValueError:continue
            state['dialogs']=items
        items=state.get('dialogs',[]);page=max(0,min(page,max(0,(len(items)-1)//self.PAGE_SIZE)))
        state['step']='dialogs'
        options=[[(self.shorten(label,50),'dialog',i)] for i,(_,label,_) in enumerate(items)
                 if page*self.PAGE_SIZE<=i<(page+1)*self.PAGE_SIZE]
        nav=[]
        if page:nav.append(('上一页','page',page-1))
        if (page+1)*self.PAGE_SIZE<len(items):nav.append(('下一页','page',page+1))
        if nav:options.append(nav)
        await self.show(event,state,f'📋 最近会话 · {len(items)} 个可选目标 · 第 {page+1} 页\n只读取最近 50 个会话名称，未列出可返回输入标识；不读取消息内容。',options)

    async def callback(self,event,parts):
        state=self.state
        if not state:raise ValueError('新建已取消、已完成或过期，请重新开始')
        self.active(state)
        if (len(parts) not in (4,5) or parts[2]!=state.get('nonce') or event.message_id!=state.get('message')):
            raise ValueError('这是旧的新建按钮，请使用最新一步')
        action=parts[3];value=parts[4] if len(parts)==5 else None
        if action=='cancel':
            kind=state['kind'];self.cancel();await event.answer('已取消，未创建任务');await self.panel.listing(event,kind,0);return
        if state['busy']:raise ValueError('正在读取，请稍候')
        state['busy']=True
        try:
            await event.answer();self.active(state)
            step=state['step'];v=state['values']
            if action=='back':
                state['step']='target' if step=='dialogs' else self.steps(state)[max(0,self.steps(state).index(step)-1)]
                await self.prompt(event,state);return
            if step=='account' and action=='accounts':
                if not value or not value.isdigit():raise ValueError('账号分页无效')
                state['account_page']=int(value);await self.prompt(event,state);return
            if step=='account' and action=='account':
                if not value or not value.isdigit() or not 0<=int(value)<len(state['accounts']):raise ValueError('账号选项无效')
                aid=state['accounts'][int(value)]
                account=next((a for a in self.accounts() if a['id']==aid),None)
                if account is None or not self.online(account):raise ValueError('账号已离线或不存在，请重新开始')
                state['values']={'account_id':aid};state['account_revision']=self.panel.revision(account)
                await self.advance(event,state)
            elif step=='target' and action=='dialogs':await self.dialogs(event,state,load=True)
            elif step=='dialogs' and action=='page':await self.dialogs(event,state,int(value))
            elif step=='dialogs' and action=='dialog':
                if not value or not value.isdigit() or not 0<=int(value)<len(state['dialogs']):raise ValueError('会话选项无效')
                target,label,aliases=state['dialogs'][int(value)];self.account(state)
                v.update(target=target,target_label=label,aliases=aliases);state['step']='target'
                await self.advance(event,state)
            elif step=='action' and action=='action' and value in ('cmd','text','button'):
                v['action']={'cmd':'send_command','text':'group_chat_points','button':'click_button'}[value]
                await self.advance(event,state)
            elif step=='time' and action in ('time','manual'):
                if action=='time' and (value is None or not re.fullmatch(r'\d{4}',value)):raise ValueError('时间选项无效')
                v['time']='' if action=='manual' else apply_edit({'type':'sign'},'time',value[:2]+':'+value[2:])['cron_time']
                await self.advance(event,state)
            elif step=='bots' and action=='all':v['bots']='';await self.advance(event,state)
            elif step=='name' and action=='default':v['name']=state['default_name'];await self.advance(event,state)
            elif step=='review' and action=='save' and value in ('on','off'):
                account=self.account(state);rule=self.rule(state)
                if state['rule_revision']!=self.panel.rule_revision(rule):raise ValueError('共享规则已修改，请返回上一步重新预览')
                task=build_task({**v,'kind':state['kind'],'id':state['id']},account,rule);task['enabled']=value=='on'
                tasks=self.panel.tasks()
                if any(t['id']==task['id'] for t in tasks):raise ValueError('任务标识已存在，请重新开始')
                if any(equivalent_task(t,task,v.get('aliases',[])) for t in tasks):
                    raise ValueError('已有同账号、目标和规则/计划的相同任务，请返回任务列表查看，未重复创建')
                # No awaits from final revalidation through atomic append.
                self.panel.write(self.panel.tasks_file,[*tasks,task]);self.cancel()
                await self.panel.detail(event,task)
            else:raise ValueError('按钮与当前新建步骤不符，请使用最新一步')
        finally:
            if self.state is state:state['busy']=False

    async def input(self,event):
        state=self.state
        if not state:return False
        try:
            self.active(state)
            value=str(getattr(event,'raw_text','') or '')
            if value.strip() in {'/cancel','/取消'}:
                kind=state['kind'];self.cancel()
                await event.respond('已取消新建，未创建任务。',buttons=[[Button.inline('返回任务列表',f'tp:list:{kind}:0')]],parse_mode=None)
                return True
            if state['busy']:raise ValueError('正在读取，请稍候')
            state['busy']=True
            step=state['step'];v=state['values']
            if not value.strip():raise ValueError('请发送文字；不限机器人需点击明确按钮，空消息不会清空设置')
            if step not in ('target','content','time','bots','keywords','name'):
                raise ValueError('请使用最新一步的按钮选择；取消可发送 /cancel')
            if step=='target':await self.resolve(event,state,value);return True
            self.account(state)
            if step=='content':
                base={'type':'sign','actions':[{'type':v['action'],'content':''}]}
                apply_edit(base,'content',value,0)
                if v['action']=='click_button' and value.strip().lower() in {'{{ai}}','ai','ai识图','ai:'}:raise ValueError('识图动作请使用网页配置')
                v['content']=value
            elif step=='time':v['time']=apply_edit({'type':'sign'},'time',value)['cron_time']
            elif step in ('bots','keywords'):
                field='grab_bots' if step=='bots' else 'grab_claim'
                apply_grab_edit({'type':'grab'},field,value,self.rule(state));v[step]=value
            elif step=='name':v['name']=apply_edit({},'name',value)['name']
            await self.advance(event,state,True)
        except (ValueError,KeyError) as exc:
            await event.respond(str(exc),parse_mode=None,link_preview=False)
        finally:
            if self.state is state:state['busy']=False
        return True
