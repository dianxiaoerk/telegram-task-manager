"""Single-use browser sign-in. No credentials in URLs sent to the server."""
import base64
import hashlib
import re

from aiohttp import web

from .auth import COOKIE, SESSION_TTL
from .config import SSO_HOST, SSO_ORIGIN
from .http_support import RUNTIME, strict_json

SCRIPT = """(() => {
  let ticket = location.hash.slice(1);
  const query = location.href.split('#', 1)[0].includes('?');
  try { history.replaceState(null, '', '/sso'); } catch { return; }
  window.addEventListener('hashchange', () => {
    ticket = '';
    try { history.replaceState(null, '', '/sso'); } catch {}
  });
  if (query || self !== top || location.origin !== 'https://tg.zhangzk.cn' ||
      ticket.length !== 43 || !/^[A-Za-z0-9_-]+$/.test(ticket)) {
    ticket = '';
    return;
  }

  const status = document.getElementById('status');
  const retry = status.textContent;
  async function activate() {
    if (!ticket || document.prerendering || document.visibilityState !== 'visible') return;
    const body = JSON.stringify({ticket});
    ticket = '';
    status.textContent = '正在登录…';
    try {
      const response = await fetch('/api/auth/sso/consume', {
        method: 'POST', mode: 'cors', credentials: 'same-origin',
        redirect: 'manual', cache: 'no-store',
        headers: {'Content-Type': 'application/json'}, body
      });
      if (response.type === 'opaqueredirect') {
        location.replace('/');
        return;
      }
    } catch {}
    status.textContent = retry;
  }
  window.addEventListener('pagehide', () => { ticket = ''; }, {once: true});
  document.addEventListener('visibilitychange', activate);
  document.addEventListener('prerenderingchange', activate);
  activate();
})();"""
SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode('ascii')
CSP = (f"default-src 'none'; script-src 'sha256-{SCRIPT_HASH}'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HTML = f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>工作台登录</title>
<p id="status">请从控制台重新打开，或使用密码登录。</p>
<a href="/">密码登录</a>
<script>{SCRIPT}</script></html>"""

JSON_TYPE = re.compile(r'application/json(?:[ \t]*;[ \t]*charset=(?:utf-8|"utf-8"))?', re.I | re.ASCII)
PREFETCH = {'purpose', 'sec-purpose', 'x-purpose', 'x-moz', 'x-requested-purpose'}


async def landing(request):
    # Even invalid links must run the same fragment-clearing script.
    return web.Response(text=HTML, content_type='text/html')


async def read_object(request):
    """Bound both bridge and browser POSTs before decoding any JSON."""
    headers = request.headers
    if '?' in request.raw_path or 'Transfer-Encoding' in headers or 'Content-Encoding' in headers:
        raise web.HTTPBadRequest()
    types = headers.getall('Content-Type', [])
    if len(types) != 1 or not JSON_TYPE.fullmatch(types[0]):
        raise web.HTTPUnsupportedMediaType()
    if len(headers.getall('Content-Length', [])) != 1:
        raise web.HTTPBadRequest()
    if request.content_length > 256:
        raise web.HTTPRequestEntityTooLarge(max_size=256, actual_size=request.content_length)
    try:
        data = strict_json((await request.read()).decode('utf-8'))
    except (ValueError, RecursionError):
        raise web.HTTPBadRequest() from None
    if not isinstance(data, dict):
        raise web.HTTPBadRequest()
    return data


async def consume(request):
    rt = request.app[RUNTIME]
    if not rt.settings.sso_available:
        raise web.HTTPNotFound()
    headers = request.headers
    if (headers.getall('Host', []) != [SSO_HOST]
            or headers.getall('Origin', []) != [SSO_ORIGIN]
            or headers.getall('Sec-Fetch-Site', []) not in ([], ['same-origin'])
            or any(key.lower() in PREFETCH or key.lower().startswith('access-control-request-')
                   for key in headers)):
        raise web.HTTPForbidden()
    data = await read_object(request)
    ticket = data.get('ticket')
    if set(data) != {'ticket'} or not isinstance(ticket, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', ticket):
        raise web.HTTPBadRequest()
    session = rt.auth.consume_ticket(ticket, request)
    response = web.Response(status=302, headers={'Location': '/'})
    if session:
        response.set_cookie(COOKIE, session['id'], httponly=True, samesite='Lax',
                            secure=True, max_age=SESSION_TTL, path='/')
    return response
