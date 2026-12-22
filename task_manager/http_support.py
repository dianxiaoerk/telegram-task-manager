"""Shared HTTP keys, strict JSON and version checks for feature routes."""
import json

from aiohttp import web

from .models import DomainError
from .runtime import Runtime

RUNTIME = web.AppKey('runtime', Runtime)
SESSION = web.RequestKey('session', dict)


def clean(data, allowed):
    return {key: value for key, value in data.items() if key in allowed}


def strict_json(text):
    def reject(value):
        raise ValueError('non-finite number')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate field')
            result[key] = value
        return result
    return json.loads(text, parse_constant=reject, object_pairs_hook=unique)


async def body(request):
    if request.content_type != 'application/json':
        raise DomainError('json_required', '请提交 JSON 格式', 415)
    try:
        data = await request.json(loads=strict_json)
    except (ValueError, UnicodeDecodeError, RecursionError) as error:
        raise DomainError('invalid_json', '请求内容不是有效 JSON', 422) from error
    if not isinstance(data, dict):
        raise DomainError('object_required', '请求内容应为对象', 422)
    if SESSION in request and not request.app[RUNTIME].auth.is_active(request[SESSION]['id']):
        raise DomainError('unauthenticated', '登录已失效，请重新登录', 401)
    return data


def revision(data):
    value = data.get('revision')
    if type(value) is not int or value < 1:
        raise DomainError('revision_required', '缺少有效版本，请刷新后重试', 422)
    return value


def exact(data, allowed):
    if set(data) - set(allowed):
        raise DomainError('unknown_field', '请求包含不支持的字段', 422)
