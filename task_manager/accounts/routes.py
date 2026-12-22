"""Account and QR login operations."""
import secrets

from aiohttp import web

from ..http_support import RUNTIME, SESSION, body, clean, exact, revision
from ..models import DomainError
from .binding import find_account, same_revision

SAFE_ACCOUNT = {'id', 'name', 'username', 'enabled', 'status', 'revision', 'created_at', 'updated_at', 'mode'}


async def accounts(request):
    rt = request.app[RUNTIME]
    return web.json_response({'items': [clean(a, SAFE_ACCOUNT) for a in rt.store.list_accounts()]})


async def dialogs(request):
    rt = request.app[RUNTIME]
    account_id = request.match_info['id']
    account = rt.store.get_account(account_id)
    if not account['enabled'] or account['status'] != 'online' or not rt.gateway.is_connected(account_id):
        raise DomainError('account_offline', '请先启用并连接账号', 409)
    generation = rt.gateway.generation(account_id)

    def verify_access():
        rt.auth.require(request)
        current = find_account(rt.store, account_id)
        if (not same_revision(current, account) or not current['enabled'] or current['status'] != 'online'
                or generation != rt.gateway.generation(account_id) or not rt.gateway.is_connected(account_id)):
            raise DomainError('account_changed', '账号或连接已变化，请重新加载会话', 409)

    return web.json_response(await rt.gateway.list_dialogs(account_id, guard=verify_access))


async def demo_account(request):
    rt = request.app[RUNTIME]
    if rt.settings.mode != 'demo':
        raise DomainError('demo_unavailable', '正式环境不可创建虚拟账号', 404)
    data = await body(request)
    exact(data, {'name'})
    name = data.get('name', '')
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise DomainError('name_required', '请输入 1–80 字的账号名称', 422)
    account = rt.store.create_account(name.strip(), 'demo_' + secrets.token_hex(3))
    await rt.sync_account(account['id'])
    return web.json_response(clean(rt.store.get_account(account['id']), SAFE_ACCOUNT), status=201)


async def change_account(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    rev = revision(data)
    account_id = request.match_info['id']
    if request.method == 'DELETE':
        exact(data, {'revision'})
        await rt.connections.delete(account_id, rev)
        return web.json_response({'ok': True})
    exact(data, {'revision', 'name', 'enabled'})
    updated = rt.store.update_account(account_id, rev, {k: v for k, v in data.items() if k != 'revision'})
    if updated['revision'] != rev:
        await rt.engine.invalidate(account_id=account_id)
        if not same_revision(find_account(rt.store, account_id), updated):
            raise DomainError('conflict', '账号已更新，请刷新后核对状态', 409)
    await rt.sync_account(account_id)
    current = find_account(rt.store, account_id)
    if not same_revision(current, updated):
        raise DomainError('conflict', '账号已更新，请刷新后核对状态', 409)
    return web.json_response(clean(current, SAFE_ACCOUNT))


async def qr_create(request):
    rt = request.app[RUNTIME]
    return web.json_response(await rt.qr.create(request[SESSION]['id']), status=201)


async def qr_change(request):
    rt = request.app[RUNTIME]
    owner, challenge_id = request[SESSION]['id'], request.match_info['id']
    if request.method == 'DELETE':
        await rt.qr.cancel(owner, challenge_id)
        return web.json_response({'ok': True})
    if request.method == 'POST':
        data = await body(request)
        exact(data, {'password'})
        password = data.get('password')
        if not isinstance(password, str) or not password or len(password) > 1024:
            raise DomainError('password_required', '请输入两步验证密码', 422)
        result = await rt.qr.password(owner, challenge_id, password)
    else:
        result = await rt.qr.get(owner, challenge_id)
    return web.json_response(result)


routes = [
    web.get('/api/accounts', accounts), web.post('/api/accounts/demo', demo_account),
    web.get('/api/accounts/{id}/dialogs', dialogs, allow_head=False),
    web.post('/api/accounts/qr', qr_create), web.get('/api/accounts/qr/{id}', qr_change),
    web.delete('/api/accounts/qr/{id}', qr_change), web.post('/api/accounts/qr/{id}/password', qr_change),
    web.patch('/api/accounts/{id}', change_account), web.delete('/api/accounts/{id}', change_account),
]
