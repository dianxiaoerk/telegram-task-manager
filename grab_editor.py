"""Task-local grab configuration and pure text-only matching trials."""
import copy
import math
import re
from urllib.parse import urlsplit
from grab_workflow import layered_options, word_layer, preview_match
from monitor_policy import reference
from task_policy import words
from workflow_policy import validate_workflow

CODES={'kw':'grab_claim','cand':'grab_candidates','bots':'grab_bots','speak':'grab_prespeak',
       'pool':'grab_triggers','mode':'grab_mode','unlock':'grab_wait','retry':'grab_retry',
       'post':'grab_post_speak','pmsg':'grab_post_messages','del':'grab_delete','delay':'grab_delay',
       'quiz':'grab_quiz','qbot':'grab_quiz_bot','qfmt':'grab_quiz_format',
       'cwait':'grab_claim_delay','qtime':'grab_quiz_timeout','qlim':'grab_quiz_limit','qwords':'grab_quiz_words'}


def quiz_ai_state(config):
    """Whitelisted readiness state only; no network calls or secret-bearing text."""
    if not isinstance(config,dict):return 'unknown'
    if not isinstance(config.get('ai_vision_api_key'),str) or not config['ai_vision_api_key'].strip():return 'missing_key'
    base=config.get('ai_vision_api_base')
    try:
        parsed=urlsplit(base.strip() if isinstance(base,str) else '')
        if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:
            return 'invalid_endpoint'
        parsed.port  # Reject malformed ports without including endpoint in error text.
    except ValueError:return 'invalid_endpoint'
    model=config.get('ai_vision_model')
    if not isinstance(model,str) or not model.strip():return 'missing_model'
    return 'configured'


def require_grab(task):
    if task.get('type')!='grab':raise ValueError('此设置只用于抢红包任务')


def top(task,rule,key,default=None):
    return task[key] if key in task else (rule or {}).get(key,default)


def parse_words(value,maximum=50,length=200,empty=False):
    if not isinstance(value,str):raise ValueError('请发送文字列表')
    result=[]
    for item in re.split(r'[,，\n]',value):
        item=item.strip()
        if item and item not in result:result.append(item)
    if not result and not empty:raise ValueError('词库不能为空')
    if len(result)>maximum or any(len(word)>length for word in result):
        raise ValueError(f'最多 {maximum} 个词，每个最多 {length} 个字符；不会自动截短')
    return result


def grab_spec(task,field,rule=None):
    require_grab(task);rule=rule or {};opt=layered_options(task,rule)
    join=lambda items:'\n'.join(str(x) for x in items)
    boolean=lambda value:'开启' if value is True else '关闭'
    if field in ('grab_claim','grab_claim_linked'):
        return {'label':'领取按钮词'+('＋追加到候选词' if field.endswith('linked') else ''),
                'value':join(opt['button_keywords']), 'kind':'text',
                'hint':'每行或逗号分隔一个词，用来选择点哪个按钮。默认只改领取词；预览中可明确选择联动追加候选词。'}
    if field=='grab_candidates':
        return {'label':'按钮候选词','value':join(word_layer(opt,'candidate_button_words')),'kind':'text',
                'hint':'用于识别是否为红包候选。可在按钮中明确清空本层；领取按钮兜底、正文候选和排除规则保持。'}
    if field=='grab_bots':
        return {'label':'发包机器人限定','value':str(task.get('target_bot') or ''),'kind':'text',
                'hint':'每行或逗号分隔一个 @用户名、t.me 链接或正整数 ID。只校验格式；不限机器人需明确选择，范围会更大。'}
    if field=='grab_triggers':
        return {'label':'前置发言词库','value':join(words(top(task,rule,'trigger_words'),['1'])),'kind':'text',
                'hint':'每行或逗号分隔一条前置发言。只改本任务；不改变是否开启、发言时机、顺序/随机和撤回设置。'}
    if field in ('grab_prespeak','grab_delete'):
        key='enable_pre_speak' if field=='grab_prespeak' else 'enable_auto_delete'
        pool=words(top(task,rule,'trigger_words'),['1'])
        hint=('由执行账号在目标群发言；当前词库：'+(' / '.join(pool)[:120] or '（空，需先填写）')+'。'
              if field=='grab_prespeak' else '')
        return {'label':'前置发言' if field=='grab_prespeak' else '前置发言自动撤回',
                'value':boolean(top(task,rule,key,False)),'kind':'choice','choices':[('开启','on'),('关闭','off')],
                'hint':hint+'只影响本任务后续前置发言，不清理历史消息；已发送的操作不能撤回执行。'}
    if field=='grab_post_speak':
        return {'label':'后置发言开关','value':boolean(opt['post_speak_enabled']),'kind':'choice',
                'choices':[('开启','on'),('关闭','off')],
                'hint':'仅本次领取收到可确认属于本账号的成功回执后，在原红包群发一条。未确认/失败/已领过不发；不补发旧红包、不复用前置词库、不默认撤回。先填写后置内容，再开启。'}
    if field=='grab_post_messages':
        return {'label':'后置发言内容','value':join(opt['post_speak_messages']),'kind':'text',
                'hint':'每行或逗号分隔一句，最多40句，每句80字。单句固定发送，多句随机选一句；仅确认成功后发一次，失败/超时不补发。修改内容不自动开启开关。'}
    if field=='grab_mode':
        return {'label':'领取模式','value':'持续尝试' if opt['mode']=='continuous' else '单次尝试',
                'kind':'choice','choices':[('单次尝试','once'),('持续尝试','continuous')],
                'hint':f'持续模式按原重试规则运行，最多次数 {opt["max_attempts"]}、最长秒数 {opt["max_seconds"]}（0＝未另设）。不改变等待解锁或高级参数。'}
    if field=='grab_wait':
        return {'label':'等待发起人解锁','value':boolean(opt['wait_unlock']),'kind':'choice',
                'choices':[('开启等待','on'),('关闭等待','off')],
                'hint':'等待原消息解锁，不代替发起人解锁，也不改变领取模式。'}
    if field=='grab_claim_delay':
        return {'label':'首次领取前延迟（秒）','value':str(opt['claim_delay']),'kind':'text',
                'hint':'0–3600 秒，可小数；0不额外等待。每个红包首次识别到可领取动作后等待至少此时长，再回读状态并尝试领取。后续重试仍用原重试间隔。若前置发言设为“发现红包后”，发言仍可能先发送。'}
    if field=='grab_retry':
        return {'label':'持续尝试间隔（秒）','value':str(opt['retry_interval']),'kind':'text',
                'hint':'1–3600 秒，可输入小数。仅修改连续模式的间隔，不修改轮询、上限、答题或通知。'}
    if field=='grab_delay':
        return {'label':'前置发言撤回延迟（秒）','value':str(top(task,rule,'delete_delay',0)),'kind':'text',
                'hint':'0–3600 的整数；撤回开关和成功后/延时撤回时机保持。'}
    if field=='grab_quiz':
        return {'label':'自动答题开关','value':boolean(opt['quiz_enabled']),'kind':'choice',
                'choices':[('开启','on'),('关闭','off')],
                'hint':'开启后，本次领取关联的普通文字题及文字选项会提交至已配置 AI，并可能自动发送答案或点击答案选项；不保证答对。图片题、验证码及人机验证需手动。关闭后不自动答题，已发出的答案不可撤回。'}
    if field=='grab_quiz_bot':
        return {'label':'答题机器人','value':opt['quiz_bot'] or '跟随领取机器人（未单独指定）','kind':'text',
                'hint':'只填一个 @用户名、t.me 链接或正整数机器人 ID；仅校验格式。若与领取机器人相同，可明确选择跟随领取机器人；只处理本次领取关联的私聊，不是任意私聊。'}
    if field=='grab_quiz_format':
        return {'label':'答案格式','value':{'number':'数字','choice':'选项编号','short_text':'短文本'}[opt['quiz_format']],
                'kind':'choice','choices':[('数字','number'),('选项编号','choice'),('短文本','short_text')],
                'hint':'数字用于数值题；选项编号为单个字母或数字标号；短文本为单行答案。有选项时须唯一匹配可用的回调按钮，否则不提交。只改变格式，不开启答题。'}
    if field=='grab_quiz_timeout':
        return {'label':'私聊等待时间（秒）','value':str(opt['quiz_timeout']),'kind':'text',
                'hint':'5–300 的整数秒，等待关联机器人私聊题目/结果；不是 AI 请求超时，不延长红包有效期。'}
    if field=='grab_quiz_limit':
        return {'label':'每红包答题上限','value':str(opt['quiz_limit']),'kind':'text',
                'hint':'1–3 的整数，每个红包最多处理的题目数；不是单题重试次数，也不保证领取成功。'}
    if field=='grab_quiz_words':
        return {'label':'自定义识题词','value':join(opt['quiz_words']),'kind':'text',
                'hint':'每行或逗号分隔一个词，最多40个，每个80字；用于补充识题。清空仅去掉自定义词，内置问题/算式识别仍保留。不改变验证码识别或私聊关联限制。'}
    raise ValueError('不支持的抢红包设置')


def apply_grab_edit(task,field,value,rule=None):
    require_grab(task)
    if not isinstance(value,str):raise ValueError('设置值无效')
    result=copy.deepcopy(task);rule=rule or {}
    if field in ('grab_claim','grab_claim_linked'):
        result['button_keywords']=parse_words(value)
        if field=='grab_claim_linked':
            old=list(word_layer(layered_options(task,rule),'candidate_button_words'))
            combined=list(dict.fromkeys(old+result['button_keywords']))
            validated=validate_workflow({'candidate_button_words':combined})
            result['workflow']={**result.get('workflow',{}),**validated}
    elif field=='grab_candidates':
        parsed=parse_words(value,40,80,empty=True)
        result['workflow']={**result.get('workflow',{}),**validate_workflow({'candidate_button_words':parsed})}
    elif field=='grab_bots':
        parsed=parse_words(value,20,200,empty=True)
        result['target_bot']=','.join(dict.fromkeys(reference(item,bot=True) for item in parsed))
    elif field=='grab_triggers':result['trigger_words']=parse_words(value)
    elif field in ('grab_prespeak','grab_delete','grab_wait'):
        if value not in ('on','off'):raise ValueError('开关值无效')
        if field=='grab_wait':result['workflow']={**result.get('workflow',{}),'wait_unlock':value=='on'}
        else:
            key='enable_pre_speak' if field=='grab_prespeak' else 'enable_auto_delete'
            if field=='grab_prespeak' and value=='on' and not words(top(task,rule,'trigger_words'),['1']):
                raise ValueError('请先填写前置发言词库，再开启')
            result[key]=value=='on'
    elif field=='grab_post_speak':
        if value not in ('on','off'):raise ValueError('开关值无效')
        if value=='on' and not layered_options(task,rule)['post_speak_messages']:
            raise ValueError('请先填写后置发言内容，再开启')
        result['workflow']={**result.get('workflow',{}),**validate_workflow({'post_speak_enabled':value=='on'})}
    elif field=='grab_post_messages':
        result['workflow']={**result.get('workflow',{}),**validate_workflow({'post_speak_messages':parse_words(value,40,80)})}
    elif field=='grab_mode':
        result['workflow']={**result.get('workflow',{}),**validate_workflow({'mode':value})}
    elif field in ('grab_retry','grab_claim_delay'):
        try:number=float(value.strip())
        except ValueError:raise ValueError('请输入范围内的秒数') from None
        if not math.isfinite(number):raise ValueError('间隔必须是有限数字')
        result['workflow']={**result.get('workflow',{}),**validate_workflow({'claim_delay' if field=='grab_claim_delay' else 'retry_interval':number})}
    elif field=='grab_delay':
        if not re.fullmatch(r'\d{1,4}',value.strip()) or not 0<=int(value)<=3600:raise ValueError('撤回延迟应为 0–3600 整数秒')
        result['delete_delay']=int(value)
    elif field.startswith('grab_quiz'):
        if field=='grab_quiz':
            if value not in ('on','off'):raise ValueError('开关值无效')
            patch={'quiz_enabled':value=='on'}
        elif field=='grab_quiz_bot':patch={'quiz_bot':reference(value,bot=True) if value.strip() else ''}
        elif field=='grab_quiz_format':patch={'quiz_format':value}
        elif field in ('grab_quiz_timeout','grab_quiz_limit'):
            if not re.fullmatch(r'\d{1,3}',value.strip()):raise ValueError('请输入范围内的整数')
            patch={'quiz_timeout' if field=='grab_quiz_timeout' else 'quiz_limit':int(value)}
        elif field=='grab_quiz_words':patch={'quiz_words':parse_words(value,40,80,empty=True)}
        else:raise ValueError('不支持的答题设置')
        result['workflow']={**result.get('workflow',{}),**validate_workflow(patch)}
    else:raise ValueError('不支持的抢红包设置')
    return result


def trial_grab(task,text,buttons,rule=None):
    require_grab(task)
    if not isinstance(text,str) or len(text.encode('utf-16-le'))//2>4096:raise ValueError('正文最多 4096 字符单位')
    if (not isinstance(buttons,list) or len(buttons)>20
            or any(not isinstance(x,str) or not x.strip() or len(x)>200 for x in buttons)):
        raise ValueError('按钮最多 20 行，每行 1–200 个字符')
    result=preview_match(text,buttons,task,rule)
    result['wait_unlock']=layered_options(task,rule)['wait_unlock']
    result['enabled']=task.get('enabled',True) is True
    result['runnable_text_rule']=bool(result['enabled'] and result['candidate'] and not result['non_packet']
                                      and result['state']=='open' and (result['click'] or result['password_action']))
    return result


def trial_description(result):
    lines=['🧪 文字规则试算（未执行领取）',
           '任务状态：'+('启用' if result['enabled'] else '停用，实际不会运行'),
           '候选匹配：'+('命中' if result['candidate'] else '未命中'),
           '红包状态：'+{'open':'可尝试','locked':'锁定','ended':'结束/领完','preparing':'准备中','unknown':'未知'}.get(result['state'],result['state'])]
    if result['non_packet']:lines.append('结论：命中非红包/排除规则，不提交。')
    elif result['runnable_text_rule']:
        lines.append('结论：文字规则允许尝试领取，尚未验证真实按钮与权限。')
        lines.append('匹配按钮：'+str(result['click']) if result['click'] else '识别到正文口令动作（未发送）。')
    else:lines.append('结论：当前不满足运行/提交条件；试算没有执行领取。')
    if result['state']=='locked':lines.append('后续策略：'+('等待发起人解锁后再匹配。' if result['wait_unlock'] else '未开启等待解锁。'))
    lines.append('\n仅模拟安全回调按钮；未验证发包者、账号连接、群权限和真实按钮类型。没有向目标发送、点击或保存任务。')
    return '\n'.join(lines)
