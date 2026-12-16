"""Attributable bot receipts and Telegram message links."""
import re


async def trusted_sender(client, message):
    if message is None or getattr(message, 'out', False):
        return False
    try:
        sender = await message.get_sender() if callable(getattr(message, 'get_sender', None)) else await client.get_entity(message.sender_id)
        return getattr(sender, 'bot', False) is True and getattr(sender, 'id', None) == getattr(message, 'sender_id', None)
    except Exception:
        return False


def message_link(target, message):
    message_id = getattr(message, 'id', None)
    if type(message_id) is not int or message_id <= 0:
        return None
    chat = str(getattr(message, 'chat_id', None) or target)
    if chat.startswith('-100') and chat[4:].isdigit():
        return f'https://t.me/c/{chat[4:]}/{message_id}'
    if chat.lstrip('-').isdigit():
        return None
    username = str(target).lstrip('@')
    if re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{3,31}', username):
        return f'https://t.me/{username}/{message_id}'
    return None
