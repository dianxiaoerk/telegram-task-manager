"""Administrator's private Telegram controls for persisted per-task settings."""
import asyncio
import copy
import hashlib
import json
import logging
import re
import secrets
import time
from telethon import Button
from task_editor import action_spec, apply_edit
from sign_history import LABELS, account_online, task_overview, task_revision
from grab_editor import CODES, grab_spec, apply_grab_edit, trial_grab, trial_description

logger = logging.getLogger(__name__)


class TaskPanel:
    PAGE_SIZE = 5
    OVERVIEW_TITLES = {'today': '今日签到', 'attention': '需关注'}
    SIGN_RESULTS = {'success': '签到成功', 'already': '已签到', 'failed': '失败', 'unknown': '未确认',
                    'missed': '漏签', 'pending': '待执行', 'running': '执行中', 'disabled': '已停用'}
    SIGN_FIELDS = {'ok': 'sign_success_keywords', 'fail': 'sign_failure_keywords', 'repeat': 'sign_repeat_keywords'}
    SIGN_LABELS = {'sign_success_keywords': '成功关键词', 'sign_failure_keywords': '失败关键词',
                   'sign_repeat_keywords': '重复签到关键词'}
    OUTCOMES = {'pending': '待开奖', 'won': '已中奖', 'lost': '未中奖'}

    def __init__(self, *, admin_id, tasks_file, accounts_file, read, write, clients,
                 execute, target_lock, spawn, clock=time.monotonic, history=None, web_url='', grab_history=None, grab_rules=None, quiz_ai=None, wins=None):
        self.admin_id = admin_id
        self.tasks_file, self.accounts_file = tasks_file, accounts_file
        self.read, self.write = read, write
        self.clients, self.execute = clients, execute
        self.target_lock, self.spawn, self.clock = target_lock, spawn, clock
        self.views = {}
        self.pending = {}
        self.inputs = {}
        self.editor_generation = 0
        self.history, self.web_url = history, web_url
        self.wins = wins
        self.grab_history = grab_history
        self.grab_rules = grab_rules
        self.quiz_ai = quiz_ai
        self.running = set()
        self.last_run = {}
        self.name_cache = {}
        self.name_lookup_slots = asyncio.Semaphore(4)
        from bot_task_creator import TaskCreator
        self.creator = TaskCreator(self)

    def authorized(self, event):
        return event.sender_id == self.admin_id and event.chat_id == self.admin_id

    @staticmethod
    def ref(task):
        return hashlib.sha256(str(task['id']).encode()).hexdigest()[:12]

    @staticmethod
    def revision(task):
        return task_revision(task)

    def reserve_run(self, task, makeup_key=None):
        """Reserve a manual sign-in synchronously. The caller releases running in finally."""
        reference = self.ref(task)
        now = self.clock()
        if (reference in self.running or now - self.last_run.get(reference, float('-inf')) < 60
                or (self.history is not None and self.manual_blocked(task, makeup_key))):
            raise ValueError('此任务已排队、正在执行或刚执行过，请稍后再试')
        self.running.add(reference)
        self.last_run[reference] = now
        return reference

    def manual_blocked(self, task, makeup_key=None):
        if self.history is None:
            return False
        return (self.history.manual_blocked(task, makeup_key=makeup_key) if makeup_key is not None
                else self.history.manual_blocked(task))

    def makeup_item(self, task, key=None):
        item = self.overview()['items'][str(task['id'])]
        if (not item.get('can_makeup') or item.get('blocked') or not item.get('makeup_key')
                or (key is not None and item['makeup_key'] != key)):
            raise ValueError('当前结果不允许补签或记录已变化，请刷新任务')
        return item

    def overview(self):
        return task_overview(self.tasks(), self.read(self.accounts_file, []), self.clients(),
                             self.history, self.wins)

    def tasks(self):
        tasks = self.read(self.tasks_file, [])
        if not isinstance(tasks, list) or any(not isinstance(t, dict) or not t.get('id') for t in tasks):
            raise ValueError('任务数据无效，请到后台检查')
        return tasks

    def find(self, reference, revision=None):
        matches = [t for t in self.tasks() if self.ref(t) == reference]
        if len(matches) != 1:
            raise ValueError('任务已删除或无法唯一定位，请刷新列表')
        task = matches[0]
        if revision and self.revision(task) != revision:
            raise ValueError('任务已在其他位置修改，请刷新后重试')
        accounts = self.read(self.accounts_file, [])
        if not any(a.get('id') == task.get('account_id') for a in accounts):
            raise ValueError('执行账号已不存在，请到后台检查')
        return task

    @staticmethod
    def title(task):
        return str(task.get('name') or task['id']).replace('\n', ' ')[:40]

    async def target_name(self, task):
        """Resolve only configured targets through the already connected account."""
        raw = task.get('target') if task.get('type','sign') == 'sign' else task.get('target_chat')
        targets = [s.strip() for s in re.split(r'[,，\n]', str(raw or '')) if s.strip()]
        names = []
        for value in targets[:2]:
            key = (task.get('account_id'), value)
            cached = self.name_cache.get(key)
            if cached and cached[0] > self.clock():
                names.append(cached[1])
                continue
            label = value
            expires = self.clock() + 30
            client = self.clients().get(task.get('account_id'))
            if client is not None and hasattr(client, 'get_entity'):
                try:
                    from monitor_policy import reference as normalize
                    peer = normalize(value)
                    if re.fullmatch(r'-?\d+',peer):peer=int(peer)
                    async with self.name_lookup_slots:
                        entity = await asyncio.wait_for(client.get_entity(peer), timeout=4)
                    label = (getattr(entity,'title',None)
                             or ' '.join(str(s) for s in (getattr(entity,'first_name',None),getattr(entity,'last_name',None)) if s)
                             or ('@'+entity.username if getattr(entity,'username',None) else value))
                    label = str(label).replace('\n',' ')[:150]
                    expires = self.clock() + 300
                except Exception as exc:
                    logger.debug('Task target display lookup unavailable: %s',type(exc).__name__)
            if len(self.name_cache) >= 500:
                self.name_cache = {k:v for k,v in self.name_cache.items() if v[0] > self.clock()}
                if len(self.name_cache) >= 500:self.name_cache.pop(next(iter(self.name_cache)))
            self.name_cache[key] = (expires,label)
            names.append(label)
        return ' / '.join(names) + (f' 等 {len(targets)} 个目标' if len(targets)>2 else '') if names else '未设置'

    async def edit(self, event, text, rows):
        try:
            await event.edit(text, buttons=rows, parse_mode=None, link_preview=False)
        except Exception as exc:
            # Telegram rejects an identical refresh; it does not indicate failure.
            if type(exc).__name__ != 'MessageNotModifiedError':
                raise

    def back(self, kind):
        return [Button.inline('⬅️ 任务列表', f'tp:list:{kind}:0'), Button.inline('🏠 主菜单', b'menu_main')]

    @staticmethod
    def plan_order(task):
        value = str(task.get('cron_time') or '').strip()
        match = re.fullmatch(r'([01]?\d|2[0-3]):([0-5]\d)', value)
        return int(match[1]) * 60 + int(match[2]) if match else 24 * 60

    @staticmethod
    def run_summary(row):
        fields = [row['time'], row['origin'], row['label']]
        if row.get('result'):
            fields.append(TaskPanel.SIGN_RESULTS.get(row['result'], '未确认'))
        if row['reason']:
            fields.append(row['reason'])
        if row['receipt']:
            fields.append('回执：' + row['receipt'])
        if row.get('excerpt'):
            fields.append('回执摘录：' + str(row['excerpt'])[:160])
        for key, label in (('points', '积分'), ('streak', '连续天数')):
            if row.get(key) is not None:
                fields.append(label + '：' + str(row[key])[:40])
        if row['previous']:
            fields.append('来自此前的配置版本')
        return ' · '.join(fields)

    async def listing(self, event, kind, page):
        overview = self.overview()
        items = overview['items']
        tasks = self.tasks()
        if kind == 'attention':
            tasks = [task for task in tasks if items[str(task['id'])]['attention']]
        elif kind in ('today', 'sign', 'grab'):
            task_kind = 'sign' if kind == 'today' else kind
            tasks = [task for task in tasks if task.get('type', 'sign') == task_kind]
            if kind == 'today':
                tasks.sort(key=self.plan_order)
        else:
            raise ValueError('任务类型无效')
        pages = max(1, (len(tasks) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        page = max(0, min(page, pages - 1))
        titles = {'sign': '📅 签到任务', 'grab': '🧧 抢红包任务', **self.OVERVIEW_TITLES}
        summary = kind in self.OVERVIEW_TITLES
        prefix = f'tp:{kind}' if summary else f'tp:list:{kind}'
        lines = [f'{titles[kind]} · {len(tasks)} 条 · 第 {page+1}/{pages} 页']
        if kind == 'today':
            lines.append(f'{overview["as_of"][5:10]} 北京时间 · {overview["today_count"]} 条有今日记录')
            if 'sign_counts' in overview:
                lines.append('今日结果：' + ' · '.join(f'{label} {overview["sign_counts"].get(key, 0)}'
                                                     for key, label in self.SIGN_RESULTS.items()))
        if not tasks:
            lines.append('暂无需关注的任务。' if kind == 'attention' else '暂无任务。')
        rows = []
        visible = tasks[page*self.PAGE_SIZE:(page+1)*self.PAGE_SIZE]
        target_names = await asyncio.gather(*(self.target_name(task) for task in visible))
        for index, (task, target_name) in enumerate(zip(visible, target_names), 1):
            item = items[str(task['id'])]
            sign = task.get('type', 'sign') == 'sign'
            status = '▶️' if task.get('enabled', True) is True else '⏸'
            title = self.title(task)
            label = f'{status} {target_name[:24]} · {title[:16]}'
            clock = str(task.get('cron_time') or '未定时')[:8]
            if sign:
                label += ' · ' + clock
            callback = 'tp:task:' + self.ref(task)
            if summary:
                callback += f':{item["revision"]}:{kind}:{page}'
            rows.append([Button.inline(label, callback)])
            if kind == 'attention':
                lines.append(f'\n{index}. {"签到" if sign else "抢红包"} · {title}\n{item["reason"]}')
            elif kind == 'today':
                lines.append(f'\n{index}. {clock} · {title}\n今日状态：{item["today"]}\n下次计划：{item["next"]}')
                recent = self.run_summary(item['history'][0]) if item['history'] else '暂无执行记录'
                lines.append('最近执行：' + recent)
            else:
                state = item['today'] if sign else item['next']
                lines.append(f'\n{index}. {title} · {state}')
                if item['attention']:
                    lines.append('需关注：' + item['reason'])
        nav = []
        if page:
            nav.append(Button.inline('上一页', f'{prefix}:{page-1}'))
        if page + 1 < pages:
            nav.append(Button.inline('下一页', f'{prefix}:{page+1}'))
        if nav: rows.append(nav)
        if summary:
            rows.append([Button.inline('刷新', f'{prefix}:{page}'), Button.inline('签到任务列表', 'tp:list:sign:0')])
            if kind == 'attention':
                rows[-1].append(Button.inline('抢红包列表', 'tp:list:grab:0'))
        else:
            rows.append([Button.inline('➕ 新增签到' if kind=='sign' else '➕ 新增抢红包',f'tp:new:{kind}')])
            if tasks:
                rows.append([Button.inline('▶️ 全部启用', f'tp:batch:{kind}:1'),
                             Button.inline('⏸ 全部停用', f'tp:batch:{kind}:0')])
                lines.append('\n批量启停会影响此类任务的所有分页。')
        rows.append([Button.inline('🏠 主菜单', b'menu_main')])
        await self.edit(event, '\n'.join(lines), rows)

    async def detail(self, event, task, source=None, page=0):
        kind = task.get('type', 'sign')
        ref, rev = self.ref(task), self.revision(task)
        enabled = task.get('enabled', True) is True
        target = str(task.get('target') if kind == 'sign' else task.get('target_chat') or '')[:250]
        text = f'{"📅 签到" if kind == "sign" else "🧧 抢红包"} · {self.title(task)}\n\n'
        item = self.overview()['items'][str(task['id'])]
        target_name = await self.target_name(task)
        text += f'状态：{"启用" if enabled else "停用"}\n目标：{target_name}\n标识：{target}\n'
        accounts = self.read(self.accounts_file, [])
        account = next((a for a in accounts if a.get('id') == task.get('account_id')), {})
        text += f'账号：{str(account.get("name") or account.get("id") or "未知")[:80]} · {"在线" if item["online"] else "离线"}\n'
        if item['attention']:
            text += '需关注：' + item['reason'] + '\n'
        rows = [[Button.inline('⏸ 停用此任务' if enabled else '▶️ 启用此任务', f'tp:set:{ref}:{rev}:{0 if enabled else 1}')]]
        if kind == 'sign':
            text += f'签到时间：{str(task.get("cron_time") or "未设置")}（北京时间）\n'
            text += f'今日状态：{item["today"]}\n下次计划：{item["next"]}\n'
            actions = task.get('actions') or []
            for index, step in enumerate(actions[:5]):
                try:
                    spec=action_spec(task,index)
                    text += f'第{index+1}步 {spec["label"]}：{spec["value"].replace(chr(10)," / ")[:160]}\n'
                except ValueError:
                    label={'wait':'等待','cmd_hitokoto':'一言文字','ai_vision_button':'识图动作'}.get(step.get('type'),'高级动作')
                    text += f'第{index+1}步：{label}（完整参数见网页）\n'
            recent = item['history']
            text += '最近执行：' + (self.run_summary(recent[0]) if recent else '暂无执行记录') + '\n'
            if 'result' not in item or (not item.get('blocked') and not item.get('can_makeup')):
                rows[0].append(Button.inline('⚡ 立即签到一次', f'tp:run:{ref}:{rev}'))
            if item.get('result'):
                text += '今日结果：' + self.SIGN_RESULTS.get(item['result'], '未确认') + '\n'
            if item.get('can_makeup') and item.get('makeup_key') and not item.get('blocked'):
                rows.append([Button.inline('补签（先确认）', f'tp:makeup:{ref}:{rev}')])
            if item.get('blocked'):
                text += '今日结果已记录或任务正在执行，请核对回执与最近记录。\n'
            if recent:
                rows += self.receipt_links(recent[0])
        else:
            text += f'发包机器人：{str(task.get("target_bot") or "未限定")[:150]}\n'
            text += '领取按钮词：' + ', '.join(str(x) for x in task.get('button_keywords', []))[:250] + '\n'
            rule=self.rule_for(task)
            text+='首次领取前延迟：'+grab_spec(task,'grab_claim_delay',rule)['value']+' 秒\n'
            text+='领取模式：'+grab_spec(task,'grab_mode',rule)['value']+'\n'
            text+='等待解锁：'+grab_spec(task,'grab_wait',rule)['value']+'\n'
            text+='前置发言：'+grab_spec(task,'grab_prespeak',rule)['value']+'\n'
            text+='后置发言：'+grab_spec(task,'grab_post_speak',rule)['value']+'\n'
            text+='自动答题：'+grab_spec(task,'grab_quiz',rule)['value']+'\n'
            text += '启用后等待新消息匹配；停用后停止后续领取。\n'
            rows.append([Button.inline('🧪 匹配试算（不领取）',f'tp:trial:{ref}:{rev}')])
        rows.append([Button.inline('🛠 编辑设置',f'tp:edit:{ref}:{rev}'),
                     Button.inline('🕘 最近记录',f'tp:history:{ref}')])
        if kind=='grab':rows.append([Button.inline('📋 已参与记录',f'tp:wins:{ref}:1:0')])
        if source in self.OVERVIEW_TITLES:
            rows.append([Button.inline('返回' + self.OVERVIEW_TITLES[source], f'tp:{source}:{page}')])
        rows.append(self.back(kind))
        await self.edit(event, text, rows)

    def ticket(self, event, action, message_id=None):
        now = self.clock()
        self.pending = {k: v for k, v in self.pending.items() if v['expires'] > now}
        if len(self.pending) >= 100:
            raise ValueError('待确认操作过多，请稍后重试')
        key = secrets.token_hex(10)
        self.pending[key] = {**action, 'expires': now+300, 'chat': event.chat_id,
                             'message': message_id if message_id is not None else event.message_id}
        return key

    async def time_picker(self, event, task):
        if task.get('type', 'sign') != 'sign':
            raise ValueError('仅签到任务可修改时间')
        ref, rev = self.ref(task), self.revision(task)
        choices = ['00:05', '08:00', '08:30', '09:00', '12:00', '20:00']
        rows = [[Button.inline(value, f'tp:clock:{ref}:{rev}:{value.replace(":", "")}') for value in choices[i:i+3]] for i in range(0,6,3)]
        rows.append([Button.inline('⌨️ 自定义时间', f'tp:custom:{ref}:{rev}')])
        rows.append([Button.inline('取消', 'tp:task:'+ref)])
        await self.edit(event, f'🕒 {self.title(task)}\n当前：{task.get("cron_time") or "未设置"}\n选择北京时间，点击保存每日计划。\n若设为当前分钟，启用的任务可能按计划触发。', rows)

    def set_field(self, task, field, value):
        # No awaits between re-reading and atomic write: Web handlers share the
        # same process/event loop, so unrelated fields cannot be clobbered here.
        tasks = self.tasks()
        current = self.find(self.ref(task), self.revision(task))
        for index, item in enumerate(tasks):
            if item['id'] == current['id']:
                tasks[index] = {**item, field: value}
                break
        self.write(self.tasks_file, tasks)
        return tasks[index]

    def cancel_editing(self):
        self.creator.cancel()
        self.editor_generation+=1
        self.inputs.clear()
        self.pending={k:v for k,v in self.pending.items() if v.get('action') not in ('edit','participation','result_choice')}

    def rule_for(self,task):
        rule=self.grab_rules(task.get('account_id')) if self.grab_rules else {}
        if not isinstance(rule,dict):raise ValueError('账号规则无效，请先到网页检查')
        return copy.deepcopy(rule)

    @staticmethod
    def rule_revision(rule):
        return hashlib.sha256(json.dumps(rule,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:12]

    def apply_value(self,task,field,value,index=None,rule=None):
        return apply_grab_edit(task,field,value,rule if rule is not None else self.rule_for(task)) if field.startswith('grab_') else apply_edit(task,field,value,index)

    @staticmethod
    def short(value,limit=550):
        value=str(value)
        return value if len(value)<=limit else value[:limit]+'…（预览已截短，保存保留全文）'

    async def edit_page(self,event,task):
        ref,rev=self.ref(task),self.revision(task)
        rows=[]
        if task.get('type','sign')=='sign':
            rows.append([Button.inline('📝 签到内容',f'tp:steps:{ref}:{rev}:0'),
                         Button.inline('🕒 修改签到时间',f'tp:time:{ref}:{rev}')])
            rows.append([Button.inline('🔎 签到回执关键词',f'tp:keywords:{ref}:{rev}')])
        else:
            rows += [[Button.inline('🔘 领取按钮词',f'tp:gf:{ref}:{rev}:kw'),
                      Button.inline('🧭 按钮候选词',f'tp:gf:{ref}:{rev}:cand')],
                     [Button.inline('🤖 发包机器人',f'tp:gf:{ref}:{rev}:bots')],
                     [Button.inline('💬 前置发言与撤回',f'tp:gmenu:{ref}:{rev}:speak'),
                      Button.inline('⚙️ 领取流程',f'tp:gmenu:{ref}:{rev}:flow')],
                     [Button.inline('🎉 领取成功后发言',f'tp:gmenu:{ref}:{rev}:post')],
                     [Button.inline('🧠 自动答题',f'tp:gmenu:{ref}:{rev}:quiz'),
                      Button.inline('🧪 匹配试算（不领取）',f'tp:trial:{ref}:{rev}')]]
        rows.append([Button.inline('✏️ 任务名称',f'tp:input:{ref}:{rev}:name')])
        if self.web_url:rows.append([Button.url('🌐 网页完整配置',self.web_url)])
        rows.append([Button.inline('⬅️ 返回任务','tp:task:'+ref)])
        inheritance='\n红包设置显示当前有效值；保存后只覆盖本任务对应项，不改共享规则。' if task.get('type')=='grab' else ''
        await self.edit(event,f'🛠 编辑 {self.title(task)}\n目标：{await self.target_name(task)}\n\n输入先生成草稿，确认保存后用于后续运行；保存不主动提交任务。\n目标群、账号和复杂动作仍可在网页编辑。'+inheritance,rows)

    def quiz_status_text(self):
        try:state=self.quiz_ai() if self.quiz_ai else 'unknown'
        except Exception:state='unknown'
        if not isinstance(state,str):state='unknown'
        labels={'missing_key':'未配置 AI 密钥，当前无法自动答题',
                'invalid_endpoint':'AI 接口地址无效，需在网页“全局 AI 视觉中枢”修正',
                'missing_model':'未配置 AI 模型，需在网页“全局 AI 视觉中枢”填写',
                'configured':'基础配置齐全（未验证连通或模型可用性）',
                'unknown':'配置状态未知，请在网页“全局 AI 视觉中枢”检查'}
        return 'AI 状态：'+labels.get(state,labels['unknown'])

    async def grab_menu(self,event,task,section):
        if task.get('type')!='grab':raise ValueError('仅抢红包任务支持此设置')
        ref,rev=self.ref(task),self.revision(task);rule=self.rule_for(task)
        if section=='speak':
            fields=[('前置发言开关','speak'),('前置发言词库','pool'),('自动撤回开关','del'),('撤回延迟','delay')]
            title='前置发言与撤回'
        elif section=='post':
            fields=[('后置发言开关','post'),('后置发言内容','pmsg')]
            title='领取成功后发言'
        elif section=='flow':
            fields=[('首次领取前延迟','cwait'),('领取模式','mode'),('等待解锁','unlock'),('持续尝试间隔','retry')]
            title='领取流程'
        elif section=='quiz':
            fields=[('自动答题开关','quiz'),('答题机器人','qbot'),('答案格式','qfmt'),
                    ('私聊等待时间','qtime'),('每红包答题上限','qlim'),('自定义识题词','qwords')]
            title='自动答题'
        else:raise ValueError('配置页面无效')
        text=f'⚙️ {title} · {self.title(task)}\n\n'
        for label,code in fields:text+=label+'：'+self.short(grab_spec(task,CODES[code],rule)['value'],120)+'\n'
        if section=='post':
            text+='\n仅确认属于本账号的本次领取成功后，向原红包群发一条；未确认、失败、已领过不发。不补发旧红包；单条固定、多条随机，不与前置词库/撤回联动。'
        if section=='quiz':
            text+='\n'+self.quiz_status_text()+'\n仅处理本次领取关联的机器人私聊普通文字题；自动答题开启时会等待关联私聊，无需另开私聊监听。图片题、验证码、人机验证需手动。\nAI 接口、模型和密钥在网页“全局 AI 视觉中枢”维护，请勿在机器人对话发送密钥。'
        text+='\n只修改本任务所选项，保存后用于后续匹配；不发送、点击或清理历史。'
        rows=[[Button.inline(label,f'tp:gf:{ref}:{rev}:{code}')] for label,code in fields]
        if section=='quiz' and self.web_url:rows.append([Button.url('🌐 打开网页配置 AI',self.web_url)])
        rows.append([Button.inline('返回编辑设置',f'tp:edit:{ref}:{rev}')])
        await self.edit(event,text,rows)

    async def open_grab_field(self,event,task,field):
        spec=grab_spec(task,field,self.rule_for(task))
        if spec['kind']!='choice':
            await self.begin_input(event,task,field);return
        self.cancel_editing()
        code=next(k for k,v in CODES.items() if v==field)
        ref,rev=self.ref(task),self.revision(task)
        rows=[[Button.inline(label,f'tp:gc:{ref}:{rev}:{code}:{value}') for label,value in spec['choices']]]
        rows.append([Button.inline('返回编辑设置',f'tp:edit:{ref}:{rev}')])
        status='\n'+self.quiz_status_text() if field=='grab_quiz' else ''
        await self.edit(event,f'⚙️ {spec["label"]}\n当前：{spec["value"]}\n\n{spec["hint"]}'+status+'\n选择后先预览，再确认保存。',rows)

    def trial_buttons(self,task,part,nonce):
        ref,rev=self.ref(task),self.revision(task)
        return [[Button.inline('无正文' if part=='text' else '无按钮',f'tp:empty:{ref}:{rev}:{part}:{nonce}')],
                [Button.inline('取消','tp:cancel:'+ref)]]

    async def begin_trial(self,event,task):
        if task.get('type')!='grab':raise ValueError('只有抢红包任务可匹配试算')
        self.cancel_editing()
        nonce=secrets.token_hex(4)
        self.inputs[event.sender_id]={'mode':'trial_text','ref':self.ref(task),'revision':self.revision(task),
            'expires':self.clock()+300,'chat':event.chat_id,'nonce':nonce,
            'rule_revision':self.rule_revision(self.rule_for(task))}
        await self.edit(event,f'🧪 匹配试算 · {self.title(task)}\n\n第 1/2 步：粘贴红包消息的正文或图片说明。\n没有正文可点“无正文”。\n5 分钟有效，不读取聊天历史、不向目标发送或点击。',self.trial_buttons(task,'text',nonce))

    async def accept_trial_text(self,event,task,value,from_text):
        if len(value.encode('utf-16-le'))//2>4096:raise ValueError('正文最多 4096 字符单位')
        pending=self.inputs[event.sender_id]
        pending.update(mode='trial_buttons',trial_text=value)
        text='🧪 匹配试算 · 第 2/2 步\n请粘贴按钮文字，每行一个，最多 20 行。\n没有按钮可点“无按钮”。\n只做文字规则预测，不会真实点击。'
        rows=self.trial_buttons(task,'buttons',pending['nonce'])
        if from_text:await event.respond(text,buttons=rows,parse_mode=None,link_preview=False)
        else:await self.edit(event,text,rows)

    async def finish_trial(self,event,task,labels,from_text):
        pending=self.inputs[event.sender_id]
        result=trial_grab(task,pending.get('trial_text',''),labels,self.rule_for(task))
        text=trial_description(result)
        rows=[[Button.inline('再试一次',f'tp:trial:{self.ref(task)}:{self.revision(task)}')],
              [Button.inline('编辑规则',f'tp:edit:{self.ref(task)}:{self.revision(task)}'),
               Button.inline('返回任务','tp:task:'+self.ref(task))]]
        if from_text:await event.respond(text,buttons=rows,parse_mode=None,link_preview=False)
        else:await self.edit(event,text,rows)
        self.inputs.pop(event.sender_id,None)

    async def step_picker(self,event,task,page):
        if task.get('type','sign')!='sign':raise ValueError('只有签到任务可以修改内容')
        actions=task.get('actions') or []
        if len(actions)==1:
            action_spec(task,0)
            await self.begin_input(event,task,'content',0)
            return
        page=max(0,min(page,max(0,(len(actions)-1)//5)))
        ref,rev=self.ref(task),self.revision(task);rows=[];descriptions=[]
        for index in range(page*5,min(len(actions),(page+1)*5)):
            try:
                spec=action_spec(task,index)
                rows.append([Button.inline(f'第{index+1}步 · {spec["label"]}',f'tp:input:{ref}:{rev}:content:{index}')])
            except ValueError:descriptions.append(f'第{index+1}步为高级动作，原设置保留，可在网页编辑。')
        nav=[]
        if page:nav.append(Button.inline('上一页',f'tp:steps:{ref}:{rev}:{page-1}'))
        if (page+1)*5<len(actions):nav.append(Button.inline('下一页',f'tp:steps:{ref}:{rev}:{page+1}'))
        if nav:rows.append(nav)
        rows.append([Button.inline('返回编辑设置',f'tp:edit:{ref}:{rev}')])
        await self.edit(event,f'📝 {self.title(task)}\n请选择要修改的具体步骤；其他步骤保持。\n'+('\n'.join(descriptions) or ('暂无动作，请先在网页添加。' if not actions else '')),rows)

    def field_value(self,task,field,index=None,rule=None):
        if field.startswith('grab_'):
            spec=grab_spec(task,field,rule if rule is not None else self.rule_for(task))
            return spec['value'],spec['label']
        if field in self.SIGN_LABELS:
            if task.get('type', 'sign') != 'sign':raise ValueError('只有签到任务可编辑回执关键词')
            return str(task.get(field) or ''), self.SIGN_LABELS[field]
        if field=='name':return str(task.get('name') or ''),'任务名称'
        if field=='time':return str(task.get('cron_time') or ''),'签到时间'
        spec=action_spec(task,index);return spec['value'],f'第{index+1}步 {spec["label"]}'

    async def begin_input(self,event,task,field,index=None,previous=None):
        is_grab=field.startswith('grab_')
        if field not in ('content','name','time') and field not in self.SIGN_LABELS and not is_grab:raise ValueError('字段无效')
        rule=self.rule_for(task) if is_grab else None
        grab=grab_spec(task,field,rule) if is_grab else None
        if grab and grab['kind']=='choice':
            await self.open_grab_field(event,task,field);return
        if field=='time' and task.get('type','sign')!='sign':raise ValueError('只有签到任务有时间设置')
        old,label=self.field_value(task,field,index)
        self.cancel_editing()
        self.inputs[event.sender_id]={'ref':self.ref(task),'revision':self.revision(task),'field':field,
             'index':index,'expires':self.clock()+300,'chat':event.chat_id,'generation':self.editor_generation,
             'rule_revision':self.rule_revision(rule) if is_grab else None}
        hint=('每行一个关键词；清空后使用系统默认。仅用于后续关联回执判定。' if field in self.SIGN_LABELS else grab['hint'] if grab else '请输入北京时间，例如 08:30，也兼容 /时间 08:30。' if field=='time'
              else '请输入新名称，最多 80 个字符。' if field=='name' else action_spec(task,index)['hint'])
        text=f'✍️ 编辑 {self.title(task)}\n目标：{await self.target_name(task)}\n字段：{label}\n当前值：\n{self.short(old)}\n\n{hint}\n5 分钟内有效，输入不执行；请使用下方取消按钮退出。'
        if previous is not None:text+='\n刚才的草稿：\n'+self.short(previous)
        rows=[]
        if field in self.SIGN_LABELS:
            code = next(k for k, v in self.SIGN_FIELDS.items() if v == field)
            rows.append([Button.inline('恢复默认关键词', f'tp:kwclear:{self.ref(task)}:{self.revision(task)}:{code}')])
        if field=='content':
            choices=[('填入“签到”','text')]
            if action_spec(task,index)['label']!='签到按钮关键词':choices.append(('填入 /checkin','checkin'))
            rows.append([Button.inline(label,f'tp:sample:{self.ref(task)}:{self.revision(task)}:{index}:{key}') for label,key in choices])
            text+='\n模板只填入草稿，请确认目标支持后再保存。'
        if field=='grab_candidates':rows.append([Button.inline('清空本层候选词',f'tp:gc:{self.ref(task)}:{self.revision(task)}:cand:clear')])
        if field=='grab_bots':rows.append([Button.inline('不限机器人（扩大范围）',f'tp:gc:{self.ref(task)}:{self.revision(task)}:bots:all')])
        if field=='grab_quiz_bot':rows.append([Button.inline('跟随领取机器人',f'tp:gc:{self.ref(task)}:{self.revision(task)}:qbot:follow')])
        if field=='grab_quiz_words':rows.append([Button.inline('清空自定义识题词',f'tp:gc:{self.ref(task)}:{self.revision(task)}:qwords:clear')])
        rows.append([Button.inline('取消','tp:cancel:'+self.ref(task))])
        await self.edit(event,text,rows)

    async def preview_draft(self,event,task,field,value,index=None,from_text=False):
        is_grab=field.startswith('grab_');rule=self.rule_for(task) if is_grab else None
        edited=self.apply_value(task,field,value,index,rule)
        new,label=self.field_value(edited,field,index,rule);old,_=self.field_value(task,field,index,rule)
        pending={'action':'edit','ref':self.ref(task),'revision':self.revision(task),'field':field,
                 'index':index,'value':value if is_grab else new,'generation':self.editor_generation,
                 'rule_revision':self.rule_revision(rule) if is_grab else None}
        text=(f'确认修改 · {self.title(task)}\n目标：{await self.target_name(task)}\n字段：{label}\n\n'
              f'原值：\n{self.short(old,350) or "（空）"}\n\n新值：\n{self.short(new,350) or "（空）"}\n\n只修改选定项，其他动作和设置保持。保存不主动发送或领取，已启用任务继续按新配置匹配。')
        if field in self.SIGN_LABELS and not new:
            text += '\n空关键词：使用系统默认。'
        if is_grab:text+='\n'+grab_spec(task,field,rule)['hint']
        if field.startswith('grab_quiz'):text+='\n'+self.quiz_status_text()
        if field=='grab_bots' and not new:text+='\n⚠️ 新范围：群内任意发包机器人，范围比限定机器人更大。'
        if field=='grab_candidates' and not new:text+='\n此层候选词为空，正文候选、领取按钮兜底和排除规则仍保持。'
        if field=='grab_claim_linked':
            before=grab_spec(task,'grab_candidates',rule)['value'];after=grab_spec(edited,'grab_candidates',rule)['value']
            text+='\n\n联动追加到本任务按钮候选词：\n原：'+self.short(before,160)+'\n新：'+self.short(after,160)+'\n保存为本任务候选词配置，正文词与其他规则保持。'
        def draft_rows(key):
            rows=[[Button.inline('✅ 确认保存','tp:confirm:'+key)],
                  [Button.inline('返回修改','tp:retry:'+key),cancel]]
            if field=='grab_claim':rows.insert(1,[Button.inline('同时追加候选词（可选）','tp:link:'+key)])
            return rows
        cancel=Button.inline('取消','tp:cancel:'+self.ref(task))
        if from_text:
            sent=await event.respond(text,buttons=[[cancel]],parse_mode=None,link_preview=False)
            key=self.ticket(event,pending,message_id=sent.id)
            rows=draft_rows(key)
            await sent.edit(text,buttons=rows,parse_mode=None,link_preview=False)
        else:
            key=self.ticket(event,pending)
            await self.edit(event,text,draft_rows(key))
        self.inputs.pop(event.sender_id,None)

    async def handle_input_message(self,event):
        if not self.authorized(event):return False
        if await self.creator.input(event):return True
        pending=self.inputs.get(event.sender_id)
        if not pending:return False
        if pending['expires']<=self.clock() or pending['chat']!=event.chat_id:
            self.cancel_editing()
            await event.respond('编辑已过期，未保存。请重新选择任务和字段。',parse_mode=None)
            return True
        try:
            if pending.get('mode') == 'wins_date':
                import datetime
                value = str(getattr(event, 'raw_text', '') or '').strip()
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):raise ValueError('请输入日期 YYYY-MM-DD')
                datetime.date.fromisoformat(value)
                location = list(pending['location']); location[5] = value; location[1:3] = [1, 0]
                callback = self.record_callback(tuple(location))
                self.inputs.pop(event.sender_id, None)
                await event.respond('日期筛选：' + value, buttons=[[Button.inline('查看筛选记录', callback)]], parse_mode=None)
                return True
            task=self.find(pending['ref'],pending['revision'])
            if pending.get('rule_revision') and pending['rule_revision']!=self.rule_revision(self.rule_for(task)):
                raise ValueError('账号共享规则已修改，请重新打开任务预览')
            value=str(getattr(event,'raw_text','') or '')
            if pending.get('mode')=='trial_text':
                if not value.strip():raise ValueError('请发送正文文字，或点击“无正文”')
                await self.accept_trial_text(event,task,value,True);return True
            if pending.get('mode')=='trial_buttons':
                if not value.strip():raise ValueError('请每行发送一个按钮文字，或点击“无按钮”')
                await self.finish_trial(event,task,[x.strip() for x in value.splitlines() if x.strip()],True);return True
            if pending['field'].startswith('grab_') and not value.strip():
                raise ValueError('请发送文字；清空词表或恢复机器人默认范围请用页面中的明确按钮')
            if pending['field']=='time':value=re.sub(r'^/时间\s+','',value.strip())
            await self.preview_draft(event,task,pending['field'],value,pending['index'],from_text=True)
        except (ValueError,KeyError) as exc:
            await event.respond(str(exc),parse_mode=None)
        return True

    @staticmethod
    def receipt_links(row):
        rows = []
        for key, label in (('message_url', '查看执行原消息'), ('receipt_url', '查看回执原消息')):
            url = row.get(key)
            if isinstance(url, str) and re.fullmatch(r'https://t\.me/(?:c/\d+|[A-Za-z0-9_]+)/\d+', url):
                rows.append([Button.url(label, url)])
        return rows

    async def keywords_page(self, event, task):
        if task.get('type', 'sign') != 'sign':raise ValueError('只有签到任务可编辑回执关键词')
        ref, rev = self.ref(task), self.revision(task)
        lines = ['🔎 签到回执关键词 · ' + self.title(task)]
        rows = []
        for code, field in self.SIGN_FIELDS.items():
            value, label = self.field_value(task, field)
            lines.append(label + '：' + (self.short(value, 240) or '系统默认'))
            rows.append([Button.inline('编辑' + label, f'tp:kw:{ref}:{rev}:{code}')])
        rows.append([Button.inline('返回编辑设置', f'tp:edit:{ref}:{rev}')])
        await self.edit(event, '\n\n'.join(lines) + '\n\n独立编辑，输入后预览并确认；空值使用默认。', rows)

    def view_callback(self, action, **payload):
        self.views = {k: v for k, v in self.views.items() if v['expires'] > self.clock()}
        if len(self.views) >= 500:
            self.views.pop(next(iter(self.views)))
        key = secrets.token_hex(8)
        self.views[key] = dict(payload, action=action, expires=self.clock() + 600)
        return 'tp:view:' + key

    def record_callback(self, location, record_ref=None):
        if len(location) == 4:
            return self.wins_callback(*location, record_ref=record_ref)
        return self.view_callback('record' if record_ref else 'wins', location=location, record_ref=record_ref)

    @staticmethod
    def full_location(location):
        return tuple(location) if len(location) == 7 else (*location, None, None, False)

    async def filter_page(self, event, location, category=None, page=0):
        import datetime
        from task_editor import SH
        location = self.full_location(location)
        scope, _, _, outcome, chat_id, date, executions = location
        task = None if scope == 'all' else self.find(scope)
        data = self.wins.page(task_id=task['id'] if task else None, per_page=self.PAGE_SIZE,
                              **({'executions': True} if executions else {}))
        rows = []
        def choose(label, index, value):
            new = list(location); new[index] = value; new[1:3] = [1, 0]
            return Button.inline(label, self.record_callback(tuple(new)))
        if category == 'task':
            choices = [('全部任务', 'all')] + [(self.title(t), self.ref(t)) for t in self.tasks() if t.get('type') == 'grab']
            index = 0
        elif category == 'chat':
            choices = [('全部群', None)] + [(str(c['chat_title'])[:45], c['chat_id']) for c in data.get('chats', [])]
            index = 4
        elif category == 'date':
            today = datetime.datetime.now(SH).date()
            choices = [('全部日期', None), ('今天', today.isoformat()), ('昨天', (today-datetime.timedelta(days=1)).isoformat())]
            index = 5
            rows.append([Button.inline('输入日期 YYYY-MM-DD', self.view_callback('date', location=location))])
        else:
            choices = []
            for label, kind in (('按任务', 'task'), ('按群', 'chat'), ('按日期', 'date')):
                rows.append([Button.inline(label, self.view_callback('filters', location=location, category=kind))])
        for label, value in choices[page*8:(page+1)*8]:
            rows.append([choose(label, index, value)])
        nav = []
        for label, new in (('上一页', page-1), ('下一页', page+1)):
            if new >= 0 and new*8 < len(choices):
                nav.append(Button.inline(label, self.view_callback('filters', location=location, category=category, page=new)))
        if nav:rows.append(nav)
        rows.append([Button.inline('返回记录', self.record_callback(location))])
        await self.edit(event, f'组合筛选 · 任务 {self.title(task) if task else "全部"}\n群 {chat_id or "全部"} · 日期 {date or "全部"}\n结果 {self.OUTCOMES.get(outcome, "全部")}\n各条件组合生效。', rows)

    @staticmethod
    def quiz_summary(stats):
        if not stats:return ''
        text = 'AI答题：' + ' · '.join(label + ' ' + str(stats.get(key, 0)) for key, label in
            (('total', '总数'), ('correct', '正确'), ('wrong', '错误'), ('submitted', '已提交'),
             ('failed', '失败'), ('unknown', '未知')))
        if stats.get('avg_ms') is not None:text += ' · 平均 ' + str(stats['avg_ms']) + ' ms'
        reasons = stats.get('reasons') or {}
        text += '\n原因：' + str(reasons)[:220] if reasons else ''
        return text + '\n'

    @staticmethod
    def timeline_text(row):
        lines = []
        if row.get('failure_reason'):lines.append('原因：' + str(row['failure_reason'])[:180])
        for event in (row.get('timeline') or [])[-8:]:
            import datetime
            from task_editor import SH
            try:stamp = datetime.datetime.fromisoformat(event['at']).astimezone(SH).strftime('%m-%d %H:%M:%S')
            except (KeyError, TypeError, ValueError):stamp = '时间未知'
            parts = [stamp, str(event.get('label') or event.get('stage') or '')[:55]]
            for key in ('detail', 'quiz_result', 'reason'):
                if event.get(key):parts.append(str(event[key])[:100])
            if event.get('duration_ms') is not None:parts.append(str(event['duration_ms']) + ' ms')
            lines.append(' · '.join(parts))
        return '\n'.join(lines)

    @classmethod
    def wins_location(cls, parts, *, record=False):
        if len(parts) not in (3, 4):
            raise ValueError('参与记录页面无效')
        scope, page, snapshot = parts[0], int(parts[1]), int(parts[2])
        outcome = parts[3] if len(parts) == 4 else None
        if record and outcome:
            outcome = {'p': 'pending', 'w': 'won', 'l': 'lost'}.get(outcome, outcome)
        if outcome is not None and outcome not in cls.OUTCOMES:
            raise ValueError('参与结果筛选无效')
        if not re.fullmatch(r'all|[0-9a-f]{12}', scope) or not 1 <= page <= 100000 or snapshot < 0:
            raise ValueError('参与记录页面无效')
        return scope, page, snapshot, outcome

    @staticmethod
    def wins_callback(scope, page, snapshot, outcome, *, record_ref=None):
        prefix = 'tp:wins' if record_ref is None else f'tp:pr:{record_ref}'
        # Record callbacks also carry a 16-character ID. Leave room for a 64-bit snapshot.
        if record_ref and outcome:
            outcome = outcome[0]
        suffix = f':{outcome}' if outcome else ''
        data = f'{prefix}:{scope}:{page}:{snapshot}{suffix}'
        # Keep the scope, filter and page even when a very long sequence no longer fits.
        if len(data.encode()) > 64:
            data = f'{prefix}:{scope}:{page}:0{suffix}'
        return data

    async def wins_page(self, event, scope, page, snapshot, outcome=None, chat_id=None, date=None, executions=False, *, after_save=False):
        import datetime
        from task_editor import SH
        try:
            task = None if scope == 'all' else self.find(scope)
            if task and task.get('type') != 'grab':
                raise ValueError('只有领取任务有参与记录')
        except ValueError:
            if not after_save:
                raise
            # A retained record can outlive its task or account.
            scope, task, page, snapshot = 'all', None, 1, 0
        if self.wins is None:raise ValueError('参与记录暂不可用，请稍后刷新')
        extra = dict(chat_id=chat_id, date=date, executions=executions) if (chat_id is not None or date or executions) else {}
        data = self.wins.page(task_id=task['id'] if task else None, page=page, snapshot=snapshot,
                              per_page=self.PAGE_SIZE, outcome=outcome, **extra)
        counts,paging=data['counts'],data['pagination']
        page, snapshot = paging['page'], paging['snapshot']
        location = (scope, page, snapshot, outcome, chat_id, date, executions) if extra else (scope, page, snapshot, outcome)
        def callback(page=page, snapshot=snapshot, outcome=outcome, record_ref=None):
            loc = (scope, page, snapshot, outcome, chat_id, date, executions) if extra else (scope, page, snapshot, outcome)
            return self.record_callback(loc, record_ref)
        text=('🕘 执行记录' if executions else '📋 已参与记录')+(' · '+self.title(task) if task else '')+'\n\n'
        text+=f'今日 {counts["today"]} 次 · 近7天 {counts["last7days"]} 次 · 保留记录 {counts["retained"]} 次\n'
        text+=f'待开奖 {counts["pending"]} · 已中奖 {counts["won"]} · 未中奖 {counts["lost"]}\n'
        text+='中奖以实际回执或手动回填为准。北京时间，最多保留90天。\n\n'
        text += self.quiz_summary(data.get('quiz_stats'))
        if chat_id is not None or date:text += f'群：{chat_id or "全部"} · 日期：{date or "全部"}\n'
        filters = {None: '全部', **self.OUTCOMES}
        text += f'筛选：{filters[outcome]} · {paging["total"]} 条\n\n'
        filter_row = []
        for value, label in filters.items():
            mark = '✓ ' if value == outcome else ''
            filter_row.append(Button.inline(mark + label, callback(page=1, snapshot=0, outcome=value)))
        rows = [filter_row]
        if not data['records']:
            text += '暂无符合筛选条件的参与记录。\n\n' if outcome else '暂无参与记录。\n\n'
        for index,row in enumerate(data['records'],1):
            stamp=datetime.datetime.fromisoformat(row['participated_at']).astimezone(SH).strftime('%m-%d %H:%M')
            reward=row['reward'];amount=(reward['value']+' '+reward['unit']) if reward else '数额未提供/未识别'
            participated = row.get('participated', True)
            status = self.OUTCOMES.get(row.get('outcome'), '待确认') if participated else '未参与'
            transport='动作接口已返回' if row['request_state']=='submitted' else '动作提交未确认'
            provenance='手动回填' if row.get('result_source')=='manual' else '系统确认' if row['outcome']=='won' else '待回填'
            text+=f'{index}. {stamp} · {status}（{provenance}）\n{transport}\n{row["chat_title"][:60]} · {row["task_name"][:40]}\n账号：{row["account_name"][:40]}\n奖励：{amount}\n\n'
            if row.get('failure_reason'):text += '原因：' + str(row['failure_reason'])[:140] + '\n'
            if row.get('packet_url'):rows.append([Button.url(f'{index}. 查看原消息',row['packet_url'])])
            record_callback = callback(record_ref=row['id'][:16])
            rows.append([Button.inline(f'{index}. 回填中奖结果' if participated else f'{index}. 执行详情', record_callback)])
        nav=[]
        for label,offset,available in [('上一页',-1,paging['has_prev']),('下一页',1,paging['has_next'])]:
            if available:
                nav.append(Button.inline(label, callback(page=page + offset)))
        if nav:rows.append(nav)
        rows.append([Button.inline('刷新记录', callback(page=1, snapshot=0))])
        combined = self.full_location(location)
        rows.append([Button.inline('任务 / 群 / 日期组合筛选', self.view_callback('filters', location=combined))])
        other = list(combined); other[1:3] = [1, 0]; other[6] = not executions
        rows.append([Button.inline('查看已参与记录' if executions else '查看所有执行记录', self.record_callback(tuple(other)))])
        if task:
            rows[-1].append(Button.inline('返回任务', 'tp:task:' + scope))
        rows[-1].append(Button.inline('🏠 主菜单', b'menu_main'))
        text+=f'第 {paging["page"]}/{paging["total_pages"]} 页'
        await self.edit(event,text,rows)

    async def participation_result(self, event, record_ref, location=('all', 1, 0, None)):
        if self.wins is None:raise ValueError('参与记录暂不可用')
        row=self.wins.find(record_ref)
        scope = location[0]
        if scope != 'all' and self.find(scope)['id'] != row['task_id']:
            raise ValueError('参与记录与任务不匹配，请刷新')
        participated = row.get('participated', True)
        if not participated:
            links = [[Button.url('查看红包原消息', row['packet_url'])]] if row.get('packet_url') else []
            await self.edit(event, '执行详情 · ' + str(row['task_name'])[:80] + '\n未发起参与动作\n' + self.timeline_text(row),
                            links + [[Button.inline('返回执行记录', self.record_callback(location))]])
            return
        key = self.ticket(event, {'action': 'result_choice', 'id': row['id'], 'revision': row['revision'],
                                  'location': location})
        text = (f'回填参与结果 · {row["task_name"]}\n群：{row["chat_title"]}\n当前：{self.OUTCOMES[row["outcome"]]}\n\n'
                '只修改这条记录。后续自动回执将保留手动结果。')
        rows = [[Button.inline(label, f'tp:ps:{key}:{value}')] for value, label in self.OUTCOMES.items()]
        text += '\n\n' + self.timeline_text(row)
        if row.get('draw_url'):rows.append([Button.url('查看开奖原消息', row['draw_url'])])
        if row.get('packet_url'):rows.append([Button.url('查看红包原消息', row['packet_url'])])
        rows.append([Button.inline('返回参与记录', self.record_callback(location))])
        other = list(self.full_location(location)); other[6] = not other[6]
        rows.append([Button.inline('执行记录 / 参与记录', self.record_callback(tuple(other)))])
        await self.edit(event,text,rows)

    async def preview_result(self, event, parts):
        if self.wins is None:
            raise ValueError('参与记录暂不可用')
        if len(parts) == 5:  # Previously sent result buttons carry the revision inline.
            record_id, revision = parts[2], int(parts[3])
            location = ('all', 1, 0, None)
        else:
            choice = self.pending.get(parts[2])
            if (not choice or choice['action'] != 'result_choice' or choice['expires'] <= self.clock()
                    or choice['chat'] != event.chat_id or choice['message'] != event.message_id):
                raise ValueError('回填选项已过期，请重新打开记录')
            record_id, revision, location = choice['id'], choice['revision'], choice['location']
            self.pending.pop(parts[2])
        row = self.wins.find(record_id)
        value = parts[-1]
        if row['revision'] != revision or value not in self.OUTCOMES:
            raise ValueError('记录已变化，请重新打开')
        if not row.get('participated', True):raise ValueError('未参与的执行不能回填中奖结果')
        key = self.ticket(event, {'action': 'participation', 'id': row['id'], 'revision': revision,
                                  'outcome': value, 'location': location})
        back = self.record_callback(location, record_ref=row['id'][:16])
        await event.answer()
        await self.edit(event, f'确认把这条参与结果回填为「{self.OUTCOMES[value]}」？\n只修改这条记录。',
                        [[Button.inline('确认回填', 'tp:confirm:' + key)], [Button.inline('返回', back)]])

    async def history_page(self,event,task):
        if task.get('type','sign')=='grab' and self.wins is not None:
            await self.wins_page(event, self.ref(task), 1, 0, executions=True)
            return
        if task.get('type','sign')=='grab':
            records=self.grab_history(task) if self.grab_history else []
            text=f'🕘 抢红包近期记录 · {self.title(task)}\n\n'
            if not records:text+='暂无近期记录；启用任务后等待新消息匹配。'
            else:
                import datetime
                from task_editor import SH
                for row in records[:5]:
                    stamp=datetime.datetime.fromisoformat(row['time']).astimezone(SH).strftime('%m-%d %H:%M')
                    text+=stamp+' · '+str(row.get('reason') or row.get('state') or '状态更新')[:150]+'\n\n'
            text+='\n领取记录沿用原任务日志，服务重启前的内存记录不会保留。'
            await self.edit(event,text,[[Button.inline('刷新记录','tp:history:'+self.ref(task)),
                                        Button.inline('返回任务','tp:task:'+self.ref(task))]])
            return
        records = self.overview()['items'][str(task['id'])]['history']
        text = f'🕘 最近记录 · {self.title(task)} · 北京时间\n\n'
        if not records:
            text += '暂无执行记录。后续手动和定时执行会自动记录。'
        links = []
        for row in records:
            links += self.receipt_links(row)
            text += self.run_summary(row) + '\n'
            text += f'动作尝试 {row["attempted"]} 次 · 接口返回 {row["accepted"]} 次\n\n'
        text += '\n签到结果请以对方的实际回执为准。'
        await self.edit(event,text,links + [[Button.inline('刷新记录','tp:history:'+self.ref(task)),
                                   Button.inline('返回任务','tp:task:'+self.ref(task))]])

    async def handle(self, event):
        if not self.authorized(event):
            return
        try:
            data = event.data.decode('utf-8')
            parts = data.split(':')
            if len(parts) < 3 or parts[0] != 'tp':
                return
            action = parts[1]
            if action == 'view':
                view = self.views.get(parts[2])
                if not view or view['expires'] <= self.clock():raise ValueError('筛选页面已过期，请重新打开记录')
                self.cancel_editing()
                await event.answer()
                location = view['location']
                if view['action'] == 'wins':await self.wins_page(event, *location)
                elif view['action'] == 'record':await self.participation_result(event, view['record_ref'], location)
                elif view['action'] == 'filters':await self.filter_page(event, location, view.get('category'), view.get('page', 0))
                elif view['action'] == 'date':
                    self.inputs[event.sender_id] = dict(mode='wins_date', location=location, chat=event.chat_id, expires=self.clock()+300)
                    await self.edit(event, '请输入北京时间日期 YYYY-MM-DD；5分钟内有效。', [[Button.inline('取消', self.record_callback(location))]])
                return
            if action in self.OVERVIEW_TITLES and len(parts) == 3:
                page = int(parts[2])
                self.cancel_editing()
                await event.answer()
                await self.listing(event, action, page)
                return
            if action == 'pr':
                location = self.wins_location(parts[3:], record=True) if len(parts) > 3 else ('all', 1, 0, None)
                self.cancel_editing()
                await event.answer()
                await self.participation_result(event, parts[2], location)
                return
            if action == 'ps' and len(parts) in (4, 5):
                await self.preview_result(event, parts)
                return
            if action == 'wins':
                location = self.wins_location(parts[2:])
                self.cancel_editing()
                await event.answer()
                await self.wins_page(event, *location)
                return
            if action == 'new' and len(parts)==3:
                await event.answer();await self.creator.start(event,parts[2]);return
            if action == 'n':
                await self.creator.callback(event,parts);return
            if action in {'list','task','edit','steps','time','cancel','gf','gmenu','trial','history','keywords','kw','makeup'}:self.cancel_editing()
            if action == 'confirm':
                pending = self.pending.get(parts[2])
                if (not pending or pending['action'] not in ('run', 'batch', 'edit', 'participation')
                        or pending['expires'] <= self.clock() or pending['chat'] != event.chat_id
                        or pending['message'] != event.message_id):
                    raise ValueError('确认已使用或过期，请重新打开任务')
                self.pending.pop(parts[2])
                await self.confirm(event, pending)
                return
            if action=='retry':
                pending=self.pending.get(parts[2])
                if (not pending or pending.get('action')!='edit' or pending['expires']<=self.clock()
                        or pending['message']!=event.message_id or pending['chat']!=event.chat_id
                        or pending['generation']!=self.editor_generation):raise ValueError('草稿已过期，请重新编辑')
                task=self.find(pending['ref'],pending['revision'])
                await event.answer();await self.begin_input(event,task,pending['field'],pending['index'],pending['value'])
                return
            if action=='link':
                pending=self.pending.get(parts[2])
                if (not pending or pending.get('field')!='grab_claim' or pending['expires']<=self.clock()
                        or pending['message']!=event.message_id or pending['chat']!=event.chat_id
                        or pending['generation']!=self.editor_generation):raise ValueError('此预览已过期，请重新编辑领取词')
                task=self.find(pending['ref'],pending['revision'])
                if pending['rule_revision']!=self.rule_revision(self.rule_for(task)):raise ValueError('共享规则已修改，请重新预览')
                value=pending['value'];self.cancel_editing()
                await event.answer();await self.preview_draft(event,task,'grab_claim_linked',value)
                return
            if action == 'list' and len(parts) == 4:
                await event.answer()
                await self.listing(event, parts[2], int(parts[3]))
                return
            if action == 'batch' and len(parts) == 4:
                kind = parts[2]
                if kind not in ('sign','grab') or parts[3] not in ('0','1'):
                    raise ValueError('操作无效')
                tasks = [t for t in self.tasks() if t.get('type','sign') == kind]
                if not tasks: raise ValueError('此类型没有任务')
                key = self.ticket(event, {'action':'batch','kind':kind,'enabled':parts[3]=='1',
                    'revisions':{self.ref(t):self.revision(t) for t in tasks}})
                await event.answer()
                label = '签到' if kind=='sign' else '抢红包'
                await self.edit(event,f'确认{"启用" if parts[3]=="1" else "停用"}全部 {len(tasks)} 条{label}任务？\n仅修改此类型任务的启停状态。\n启用后将按原计划执行；已发出的动作不可撤回。',
                    [[Button.inline('确认', 'tp:confirm:'+key)], self.back(kind)])
                return
            task = self.find(parts[2], parts[3] if len(parts) >= 4 else None)
            kind = task.get('type','sign')
            if action == 'task':
                source, page = (parts[4], int(parts[5])) if len(parts) == 6 else (None, 0)
                await event.answer()
                await self.detail(event, task, source, page)
            elif action == 'set' and len(parts)==5 and parts[4] in ('0','1'):
                updated = self.set_field(task,'enabled',parts[4]=='1')
                await event.answer('任务启停已保存'); await self.detail(event,updated)
            elif action == 'time':
                await event.answer(); await self.time_picker(event,task)
            elif action == 'edit':
                await event.answer();await self.edit_page(event,task)
            elif action == 'keywords':
                await event.answer();await self.keywords_page(event, task)
            elif action in ('kw', 'kwclear') and len(parts) == 5:
                field = self.SIGN_FIELDS.get(parts[4])
                if not field:raise ValueError('关键词字段无效')
                if kind != 'sign':raise ValueError('只有签到任务可编辑关键词')
                self.cancel_editing();await event.answer()
                if action == 'kwclear':await self.preview_draft(event, task, field, '')
                else:await self.begin_input(event, task, field)
            elif action == 'makeup':
                if kind != 'sign':raise ValueError('仅签到任务可以补签')
                item = self.makeup_item(task)
                key = self.ticket(event, dict(action='run', ref=self.ref(task), revision=self.revision(task), makeup_key=item['makeup_key']))
                await event.answer()
                await self.edit(event, '确认补签「' + self.title(task) + '」？\n将向目标发送本任务配置的动作，只执行本次；确认时重新核验结果与权限。',
                                [[Button.inline('确认补签', 'tp:confirm:'+key)], [Button.inline('取消', 'tp:task:'+self.ref(task))]])
            elif action == 'gmenu' and len(parts)==5:
                await event.answer();await self.grab_menu(event,task,parts[4])
            elif action == 'gf' and len(parts)==5:
                field=CODES.get(parts[4])
                if not field:raise ValueError('配置字段无效')
                await event.answer();await self.open_grab_field(event,task,field)
            elif action == 'gc' and len(parts)==6:
                field=CODES.get(parts[4])
                if not field:raise ValueError('配置字段无效')
                spec=grab_spec(task,field,self.rule_for(task))
                value=parts[5]
                if ((field in ('grab_candidates','grab_quiz_words') and value=='clear')
                        or (field=='grab_bots' and value=='all') or (field=='grab_quiz_bot' and value=='follow')):value=''
                elif value not in [v for _,v in spec.get('choices',[])]:raise ValueError('选项无效')
                self.cancel_editing();await event.answer();await self.preview_draft(event,task,field,value)
            elif action == 'trial' and len(parts)==4:
                await event.answer();await self.begin_trial(event,task)
            elif action == 'empty' and len(parts)==6:
                pending=self.inputs.get(event.sender_id)
                expected='trial_text' if parts[4]=='text' else 'trial_buttons' if parts[4]=='buttons' else None
                if (not pending or pending['expires']<=self.clock() or pending['ref']!=self.ref(task)
                        or pending['revision']!=self.revision(task) or pending.get('nonce')!=parts[5]
                        or pending.get('mode')!=expected):raise ValueError('试算已过期，请重新开始')
                if pending['rule_revision']!=self.rule_revision(self.rule_for(task)):raise ValueError('共享规则已修改，请重新开始试算')
                await event.answer()
                if parts[4]=='text':await self.accept_trial_text(event,task,'',False)
                else:await self.finish_trial(event,task,[],False)
            elif action == 'steps' and len(parts)==5:
                await event.answer();await self.step_picker(event,task,int(parts[4]))
            elif action == 'input' and len(parts) in (5,6):
                index=int(parts[5]) if len(parts)==6 else None
                await event.answer();await self.begin_input(event,task,parts[4],index)
            elif action == 'sample' and len(parts)==6:
                pending=self.inputs.get(event.sender_id)
                index=int(parts[4])
                if (not pending or pending['expires']<=self.clock() or pending['ref']!=self.ref(task)
                        or pending['revision']!=self.revision(task) or pending['field']!='content' or pending['index']!=index):
                    raise ValueError('请先打开对应的签到内容编辑')
                value={'text':'签到','checkin':'/checkin'}.get(parts[5])
                if value is None:raise ValueError('模板无效')
                await event.answer();await self.preview_draft(event,task,'content',value,index)
            elif action == 'history':
                await event.answer();await self.history_page(event,task)
            elif action == 'clock' and len(parts)==5:
                if kind!='sign' or not re.fullmatch(r'(?:[01]\d|2[0-3])[0-5]\d',parts[4]):
                    raise ValueError('签到时间无效')
                self.cancel_editing()
                await event.answer();await self.preview_draft(event,task,'time',parts[4][:2]+':'+parts[4][2:])
            elif action == 'custom':
                if kind!='sign': raise ValueError('仅签到任务可修改时间')
                await event.answer()
                await self.begin_input(event,task,'time')
            elif action == 'cancel':
                await event.answer(); await self.detail(event,task)
            elif action == 'run':
                if kind!='sign':raise ValueError('此操作只支持签到任务')
                key=self.ticket(event,{'action':'run','ref':self.ref(task),'revision':self.revision(task)})
                await event.answer()
                await self.edit(event,f'⚡ 确认立即执行一次「{self.title(task)}」？\n目标：{str(task.get("target") or "")[:200]}\n会使用该账号发送任务中配置的指令和动作，不改变每日时间或启停状态。\n临近定时时间时请避免重复执行。',
                    [[Button.inline('确认立即签到', 'tp:confirm:'+key)], [Button.inline('取消','tp:task:'+self.ref(task))]])
            else:
                raise ValueError('操作无效，请刷新任务列表')
        except (ValueError, KeyError, IndexError) as exc:
            await event.answer(str(exc)[:160],alert=True)
        except Exception as exc:
            logger.warning('Telegram task control failed: %s',type(exc).__name__)
            await event.answer('操作未确认，请刷新查看实际状态；未自动重试。',alert=True)

    async def confirm(self,event,pending):
        if pending['action']=='participation':
            self.wins.update(pending['id'],pending['outcome'],pending['revision'])
            await event.answer('回填已保存')
            await self.wins_page(event, *pending['location'], after_save=True)
            return
        if pending['action']=='edit':
            if pending['generation']!=self.editor_generation:raise ValueError('此草稿已取消或被其他编辑取代')
            task=self.find(pending['ref'],pending['revision'])
            rule=self.rule_for(task) if pending['field'].startswith('grab_') else None
            if rule is not None and pending.get('rule_revision')!=self.rule_revision(rule):
                raise ValueError('账号共享规则已修改，请重新预览')
            edited=self.apply_value(task,pending['field'],pending['value'],pending['index'],rule)
            tasks=self.tasks()
            for i,current in enumerate(tasks):
                if current['id']==task['id']:tasks[i]=edited;break
            self.write(self.tasks_file,tasks)
            self.cancel_editing()
            await event.answer('已保存，仅修改选定项')
            await self.detail(event,edited)
            return
        if pending['action']=='batch':
            tasks=self.tasks();kind=pending['kind']
            matching=[t for t in tasks if t.get('type','sign')==kind]
            if {self.ref(t):self.revision(t) for t in matching}!=pending['revisions']:
                raise ValueError('任务列表已变化，请重新确认批量操作')
            for task in matching:self.find(self.ref(task),self.revision(task))
            for task in matching:task['enabled']=pending['enabled']
            self.write(self.tasks_file,tasks)
            await event.answer('此类型任务启停已保存')
            await self.listing(event,kind,0)
            return
        task=self.find(pending['ref'],pending['revision'])
        if task.get('type','sign')!='sign':raise ValueError('仅允许执行签到任务')
        client=self.clients().get(task.get('account_id'))
        if not client or not client.is_connected():raise ValueError('执行账号不在线，请先重连')
        makeup_key = pending.get('makeup_key')
        if makeup_key is not None:self.makeup_item(task, makeup_key)
        reference = self.reserve_run(task, makeup_key=makeup_key)
        try:
            await event.answer('已提交一次签到，不会重复提交')
            await self.edit(event,f'⏳ 已提交「{self.title(task)}」\n仅执行本次，原每日计划保持不变。执行结果稍后显示。',
                            [[Button.inline('查看任务','tp:task:'+reference)]])
        except BaseException:
            self.running.discard(reference)
            self.last_run.pop(reference,None)
            raise
        async def run():
            result_text='执行未确认，请查看网页日志；不要立即重复提交。'
            try:
                from monitor_policy import reference as normalize
                target=normalize(str(task.get('target') or ''))
                async with self.target_lock(task['account_id'],target):
                    current=self.find(reference,pending['revision'])
                    account=next(a for a in self.read(self.accounts_file,[]) if a.get('id')==task['account_id'])
                    clients = self.clients()
                    if clients.get(task['account_id']) is not client or not account_online(account, clients):
                        raise ValueError('账号连接已变化')
                    if makeup_key is not None:self.makeup_item(current, makeup_key)
                    if self.manual_blocked(current, makeup_key):
                        result_text = '等待期间已有签到排队或执行，本次手动签到已取消。'
                    else:
                        result = await self.execute(client, copy.deepcopy(current), is_test=True,
                                                    **({'makeup_key': makeup_key} if makeup_key is not None else {}))
                        sign_result = result.get('sign_result')
                        state = result.get('run_state')
                        # Transport submission is separate from the associated receipt result.
                        if isinstance(sign_result, str) and sign_result in self.SIGN_RESULTS:
                            result_text = self.SIGN_RESULTS[sign_result] + '。请查看本任务的最近记录。'
                        else:
                            result_text = (LABELS[state] + '。请查看本任务的最近记录。' if state in LABELS else
                                           '已执行配置动作，请结合机器人回执确认签到结果。' if result.get('status') == 'ok'
                                           else '执行返回失败或未确认，请查看任务最近记录。')
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning('Manual sign execution not confirmed: %s',type(exc).__name__)
            finally:
                self.running.discard(reference)
            try:
                await event.respond(f'📅 {self.title(task)}\n{result_text}',parse_mode=None,link_preview=False)
            except Exception as exc:
                logger.warning('Manual sign result delivery unconfirmed: %s',type(exc).__name__)
        self.spawn(run())

    async def handle_time_message(self,event):
        if not self.authorized(event):return
        if await self.handle_input_message(event):return
        await event.respond('请先在任务详情选择“编辑设置 → 签到时间 → 自定义时间”。',parse_mode=None)
