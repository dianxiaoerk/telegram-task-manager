"""Identity checks for work which crosses an asynchronous client operation."""
from ..models import DomainError


def find_account(store, account_id):
    try:
        return store.get_account(account_id)
    except DomainError as error:
        if error.status != 404:
            raise
        return None


def same_binding(current, expected):
    # A new scan of the same Telegram user starts at revision 1 again.
    return current is not None and all(
        current.get(field) == expected.get(field) for field in ('id', 'created_at', 'mode', 'session_path')
    )


def same_revision(current, expected):
    return same_binding(current, expected) and current['revision'] == expected['revision']
