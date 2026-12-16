"""Offline receipt parsing. Caller must establish freshness, bot and chat ownership."""
import re

KEYWORD_FIELDS = ('sign_success_keywords', 'sign_failure_keywords', 'sign_repeat_keywords')
DEFAULTS = {
    'success': ('签到成功', '打卡成功', '簽到成功', 'check-in successful', 'checked in successfully'),
    'failed': ('签到失败', '打卡失败', '簽到失敗', 'check-in failed'),
    'already': ('已经签到', '已签到', '已經簽到', '重复签到', '今日已签', 'already checked in'),
}


def validate_keywords(task):
    """Raise ValueError for invalid literal newline keywords; return normalized fields."""
    output = {}; seen = {}
    for field in KEYWORD_FIELDS:
        value = task.get(field, '')
        if not isinstance(value, str):
            raise ValueError('回执关键词必须是换行分隔的文字')
        lines = [s.strip() for s in value.splitlines() if s.strip()]
        if len(lines) > 20 or len(value) > 2000:
            raise ValueError('每类回执关键词最多20行、总长2000字')
        for line in lines:
            if len(line) > 80 or any(ord(c) < 32 for c in line):
                raise ValueError('每条回执关键词最多80字，不能含控制字符')
            folded = line.casefold()
            if folded in seen:
                raise ValueError('回执关键词不能重复或跨结果冲突')
            seen[folded] = field
        output[field] = '\n'.join(lines)
    return output


def safe_excerpt(text):
    """Redact sensitive identifiers and credentials before applying the 400-char cap."""
    text = str(text or '')
    text = re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)', '[密钥已隐藏]', text, flags=re.S)
    text = re.sub(r'https?://\S+', '[链接已隐藏]', text, flags=re.I)
    text = re.sub(r'(?i)(?:bearer\s+)[\w.\-/+=]+', '[凭据已隐藏]', text)
    text = re.sub(r'(?i)(?:api[_ -]?key|access[_ -]?key|token|password|passwd|secret|密码|密钥|验证码)\s*[=:：]\s*[\"\']?[^\s,，;；\"\']+', '[凭据已隐藏]', text)
    text = re.sub(r'\b\d{6,12}:[A-Za-z0-9_-]{20,}\b', '[凭据已隐藏]', text)
    text = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[邮箱已隐藏]', text)
    text = re.sub(r'(?<!\w)\+?\d[\d ()-]{8,}\d(?!\w)', '[号码已隐藏]', text)
    text = re.sub(r'(?<!\w)@[A-Za-z][A-Za-z0-9_]{3,}', '[用户已隐藏]', text)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)
    return text[:400]


def classify_receipt(task, text):
    """Return result/points/streak/reason; ambiguous or negated evidence stays unknown."""
    result = {'result':'unknown', 'points':None, 'streak':None, 'reason':'回执不足以确认签到结果'}
    try:
        fields = validate_keywords(task)
    except ValueError:
        result['reason'] = '回执关键词配置无效，请核对'
        return result
    text = str(text or '').casefold()
    # Instructions, questions and third-party reports never establish our result.
    if re.search(r'[?？]|如果|假如|若|是否|了吗|了么|他人|别人|其他用户|对方|某人|示例|例如|教程|(?:成功|完成)后|\b(?:if|would|whether|example|someone)\b', text):
        result['reason'] = '回执含条件、疑问或他人结果，请核对'
        return result
    matches = set()
    for kind, field in zip(('success', 'failed', 'already'), KEYWORD_FIELDS):
        words = (*DEFAULTS[kind], *fields[field].splitlines())
        for word in words:
            for match in re.finditer(re.escape(word.casefold()),text):
                prefix=text[max(0,match.start()-16):match.start()]
                if re.search(r'(?:未|不|没|沒有|没有|并非|並非|不是|尚未|不能|无法|not\s+)(?:能|曾|有|确认|確認|显示|表示)?\s*$',prefix):
                    result['reason']='回执关键词带否定语义，请核对'
                    return result
                matches.add(kind)
    if len(matches) != 1:
        if matches:result['reason'] = '回执包含冲突结果，请核对'
        return result
    kind = matches.pop()
    if kind == 'success' and re.search(r'(?:未|没有|并未|不算|尚未|并非|不是|not\s+)(?:能|曾|能夠|能成功)?\s*(?:签到成功|打卡成功|簽到成功|check)', text):
        result['reason'] = '回执含否定语义，请核对'
        return result
    result.update(result=kind, reason={'success':'回执确认签到成功','already':'回执确认今日已签到','failed':'回执明确签到失败'}[kind])
    if kind in ('success', 'already'):
        number = r'([+-]?\d+(?:\.\d+)?)'
        # Only explicit awards; balances and totals are not rewards.
        awards = re.findall(r'(?:获得|獲得|奖励|獎勵|增加|earned|awarded)\s*[:：]?\s*' + number + r'\s*(?:积分|積分|points?)(?![A-Za-z])', text)
        days = re.findall(r'(?:连续(?:签到|簽到|打卡)?|連續(?:簽到)?|streak)\s*[:：]?\s*([+-]?\d+(?:\.\d+)?)\s*(?:天|日|days?)?', text)
        if len(awards)==1 and re.fullmatch(r'\+?\d{1,12}(?:\.\d{1,8})?',awards[0]):
            result['points'] = awards[0].lstrip('+')
        if len(days)==1 and re.fullmatch(r'\d{1,6}',days[0]) and 0<int(days[0])<=100000:
            result['streak'] = int(days[0])
    return result
