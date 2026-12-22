"""Identify pending executions whose source message has been edited."""
from ..models import match_message


def event_key(task, event):
    return f"event:{task['kind']}:{task['account_id']}:{task['target'].casefold()}:{event['message_id']}"


def matches(task, event):
    if task['target'].casefold() != str(event.get('target', '')).casefold():
        return False
    sender = event.get('sender')
    if (task['match'].get('sender') or '').startswith('@') and event.get('sender_username'):
        sender = '@' + event['sender_username'].lstrip('@')
    return match_message(task, event.get('text', ''), event.get('buttons', []), sender)['matched']


def refresh_pending(entries, account_id, event):
    key = (account_id, str(event.get('target', '')).casefold())
    updates = []
    for pending in entries:
        source = pending.event
        if (source and not pending.following and pending.target == key and source['message_id'] == event['message_id']
                and (event.get('edited') or not source.get('edited'))):
            updated = {**source, **event}
            updates.append((pending, updated))
    return updates
