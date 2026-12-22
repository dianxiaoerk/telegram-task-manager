"""Parse direct Telegram message links without opening URLs."""
import re

from ..models import DomainError


_MESSAGE_LINK = re.compile(
    r'(?:https?://)?t\.me/(c/[1-9][0-9]{0,9}|[a-z][a-z0-9_]{0,31})/'
    r'(?:[1-9][0-9]{0,9}/)?([1-9][0-9]{0,9})/?', re.IGNORECASE | re.ASCII,
)
_QUERY_FIELD = re.compile(r'single(?:=1)?|thread=[1-9][0-9]{0,9}')


def parse_message_link(value):
    if isinstance(value, str) and len(value) <= 512:
        path, separator, query = value.strip().partition('?')
        match = _MESSAGE_LINK.fullmatch(path)
        if match:
            chat, message_id = match.groups()
            chat, message_id = chat.lower(), int(message_id)
            fields = query.split('&') if separator else []
            if any(field.startswith('comment=') for field in fields):
                raise DomainError('invalid_message_link', '请在讨论群中复制该条评论的消息链接', 422)
            if (chat not in {'c', 's', 'joinchat'} and message_id < 2 ** 31
                    and all(_QUERY_FIELD.fullmatch(field) for field in fields)):
                if chat.startswith('c/'):
                    # Telegram's marked channel IDs include the channel type offset.
                    return str(-(10 ** 12 + int(chat[2:]))), message_id
                return '@' + chat, message_id
    raise DomainError('invalid_message_link', '请在 Telegram 中复制具体消息的 t.me 链接', 422)
