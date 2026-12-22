"""Local, fail-closed selection for ordinary arithmetic questions."""
import operator
import re
from fractions import Fraction


# Fold only known forms. NFKC would also turn circled markers and superscripts
# into ordinary digits, potentially changing the meaning of the question.
_FORMS = {
    **{code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)},
    **str.maketrans('　\u00a0×÷−➕➖✖➗', '  */-+-*/'),
    **str.maketrans('驗證減點擊輸發復', '验证减点击输发复'),
    **str.maketrans('請計問題紅領選擇確於幾數術結對並從項動', '请计问题红领选择确于几数术结对并从项动'),
}
_NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)')
_MARKER = re.compile(r'(?:[✅✔☑]\ufe0f?|\([A-Za-z]\)|[A-Za-z][.):、]|[①-⑳])[ \t]*')
_PRECEDENCE = ({'+': operator.add, '-': operator.sub}, {'*': operator.mul, '/': operator.truediv})

# Only these prompts may surround the expression, including on other lines.
# Human checks, login, credential requests and arbitrary instructions have no
# matching production. Never skip an unknown line to find an answerable one.
_EXPRESSION = re.compile(r'[0-9.()+*/-][0-9.()+*/ \t-]*')
_TITLE = (r'(?:红包|抽奖)?(?:数字验证|算术验证|数学验证|验证题)|答题红包|答题领取?红包|领取红包|红包活动|'
          r'(?:红包)?(?:数学题|计算题|算术题|题目|问题|答题|问答)')
_SELECT = r'请?(?:从下方)?(?:选择|点击)正确的?(?:答案|选项|数字)'
_REPLY = r'请?(?:直接)?(?:回复|输入|发送)(?:正确的?)?(?:数字|答案|结果|计算结果|数字答案)?'
_PICK = re.compile(
    r'(?:[🧧🎁🔢👉✅]\ufe0f?)?(?:(?:【数字验证】|数字验证)[:,!]?)?'
    r'请?(?:在下方|从下方)?(?:点击|选择)(?:下方)?(?:对应的?)?(?:数字|按钮):?'
    r'(?:「(?P<quote>[0-9]{1,3})」|【(?P<bracket>[0-9]{1,3})】|(?P<plain>[0-9]{1,3}))'
    r'(?:按钮)?(?:,?(?:即可)?(?:完成验证|领取红包|参与抽奖))?[!。]?(?:[👇✅]\ufe0f?)?'
)
# This bot supplies the options separately from the instructions. Only the
# complete known wrapper may surround the calculation, never arbitrary prose.
_PACKET_PREFIX = re.compile(r'🧠\ufe0f?答题领取?红包❓\ufe0f?')
_PACKET_SUFFIX = re.compile(r'=\?答对才能领取;答错要回群里重新点「领取红包」再拿新题。?')
_PREFIX = re.compile(
    r'(?:[🧧🎁🧮🔢✏❓]\ufe0f?)?'
    rf'(?:(?:【(?:{_TITLE})】|{_TITLE})[:!,。]?)?'
    rf'(?:(?:请问|请?计算|请?回答|{_SELECT}|{_REPLY})'
    r'(?:(?:以下|下列|下面)?的?(?:问题|题目|算式|数学题|计算题|算术题)(?:的?结果)?)?'
    rf'(?:领取红包|并{_SELECT})?[:!,。]?)?'
)
_SUFFIX = re.compile(
    r'(?:的?结果)?(?:=|等于|是)?(?:多少|几)?(?:[?。]|❓\ufe0f?)?'
    rf'(?:,?(?:{_SELECT}|{_REPLY}|答对(?:即可)?领取红包)[!。]?)?'
)


def _normalize(value: str) -> str:
    value = re.sub(r'([0-9])\ufe0f?\u20e3', r'\1', value)
    value = re.sub(r'([➕➖✖➗])\ufe0f', r'\1', value)
    return value.translate(_FORMS)


def _expression(text: str) -> str:
    text = _normalize(text)
    for word, symbol in (('加上', '+'), ('减去', '-'), ('乘以', '*'), ('除以', '/'),
                         ('加', '+'), ('减', '-'), ('乘', '*')):
        text = text.replace(word, symbol)
    match = _EXPRESSION.search(text)
    if not match:
        raise ValueError
    expression = match[0].rstrip(' \t')
    # Preserve whitespace inside the expression: "1 2" must never become "12".
    prefix = re.sub(r'[ \t\r\n]+', '', text[:match.start()])
    suffix = re.sub(r'[ \t\r\n]+', '', text[match.end():])
    if len(expression) > 80:
        raise ValueError
    if _PACKET_PREFIX.fullmatch(prefix) and _PACKET_SUFFIX.fullmatch(suffix):
        return expression
    if not _PREFIX.fullmatch(prefix) or not _SUFFIX.fullmatch(suffix):
        raise ValueError
    return expression


def _bounded(value: Fraction) -> Fraction:
    if abs(value) > 1_000_000_000:
        raise ValueError
    return value


def _number(literal: str) -> Fraction:
    if len(literal.lstrip('+-')) > 12 or not _NUMBER.fullmatch(literal):
        raise ValueError
    return _bounded(Fraction(literal))


def _calculate(expression: str) -> Fraction:
    tokens = iter(re.findall(r'[0-9.]+|\S', expression))
    current = next(tokens, '')
    operations = 0

    def take() -> str:
        nonlocal current
        previous, current = current, next(tokens, '')
        return previous

    def operand(depth: int) -> Fraction:
        negative = current == '-'
        if negative:
            take()
        if current == '(':
            if depth >= 8:
                raise ValueError
            take()
            value = parse(0, depth + 1)
            if take() != ')':
                raise ValueError
        else:
            value = _number(take())
        return -value if negative else value

    def parse(level: int, depth: int) -> Fraction:
        nonlocal operations
        if level == len(_PRECEDENCE):
            return operand(depth)
        operators = _PRECEDENCE[level]
        value = parse(level + 1, depth)
        while current in operators:
            operations += 1
            if operations > 12:
                raise ValueError
            apply = operators[take()]
            value = _bounded(apply(value, parse(level + 1, depth)))
        return value

    result = parse(0, 0)
    if current or not operations:
        raise ValueError
    return result


def numeric_question(text: str) -> Fraction | None:
    """Recognize a bounded calculation or an explicit short digit selection."""
    if not isinstance(text, str) or not 1 <= len(text) <= 256:
        return None
    try:
        normalized = _normalize(text)
        if re.search(r'[0-9][ \t\r\n]+[0-9]', normalized):
            return None
        pick = _PICK.fullmatch(re.sub(r'[ \t\r\n]+', '', normalized))
        return _number(pick[pick.lastgroup]) if pick else _calculate(_expression(text))
    except (ValueError, ZeroDivisionError):
        return None


def choose_arithmetic_option(text: str, labels: list[str]) -> str | None:
    """Return one unchanged label, or None if any part needs human review.

    Pass the entire prompt and all 2–20 options. Only complete decimal labels
    with optional markers are accepted.
    This function neither inspects nor authorizes Telegram actions.
    """
    answer = numeric_question(text)
    if answer is None or not isinstance(labels, list) or not 2 <= len(labels) <= 20:
        return None
    chosen = None
    try:
        for label in labels:
            if not isinstance(label, str) or not 1 <= len(label) <= 48:
                return None
            value = _normalize(label).strip(' \t')
            marker = _MARKER.match(value)
            if marker:
                value = value[marker.end():]
            if _number(value) == answer:
                if chosen is not None:
                    return None
                chosen = label
    except (ValueError, ZeroDivisionError):
        return None
    return chosen


def numeric_reply(text: str) -> str | None:
    """Only a complete ordinary expression with an exact short decimal answer."""
    value = numeric_question(text)
    # A button-only prompt may arrive before its keyboard edit.
    if value is None:
        return None
    normalized = re.sub(r'[ \t\r\n]+', '', _normalize(text))
    if _PACKET_PREFIX.match(normalized) or re.search(r'选择|点击|选项', normalized):
        return None
    # Never round a repeating fraction or send a free-form model response.
    scaled = value * 1_000_000
    if scaled.denominator != 1:
        return None
    whole, fraction = divmod(abs(scaled.numerator), 1_000_000)
    sign = '-' if value < 0 else ''
    return f'{sign}{whole}.{fraction:06d}'.rstrip('0').rstrip('.')
