import asyncio
import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from task_manager.api import RUNTIME, create_app
from task_manager.auth import Auth, COOKIE
from task_manager.config import Settings
from task_manager.gateway import FakeGateway
from task_manager.sso import consume

ISSUE = '/api/bridge/sso/ticket'
CONSUME = '/api/auth/sso/consume'
BRIDGE = {'Host': '127.0.0.1:20228', 'X-Bridge-Token': 'synthetic-bridge'}
WEB = {'Host': 'tg.zhangzk.cn', 'Origin': 'https://tg.zhangzk.cn', 'Sec-Fetch-Site': 'same-origin'}


def live_settings(directory):
    return Settings(mode='live', data_dir=Path(directory), seed_demo=False,
                    admin_password='synthetic-test-password', drain_file=Path(directory) / 'drain',
                    public_origin=WEB['Origin'], secure_cookie=True,
                    bridge_token=BRIDGE['X-Bridge-Token'], sso_enabled=True)


class SsoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = live_settings(temp.name)
        self.app = create_app(self.settings, FakeGateway())
        self.rt = self.app[RUNTIME]
        self.client = TestClient(TestServer(self.app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()
        self.auth = self.rt.auth

    def secure(self, response):
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(response.headers['Referrer-Policy'], 'no-referrer')
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response.headers['X-Frame-Options'], 'DENY')
        self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])
        self.assertNotIn('Access-Control-Allow-Origin', response.headers)

    async def issue(self, status=200):
        response = await self.client.post(ISSUE, headers=BRIDGE, json={})
        self.secure(response)
        self.assertEqual(response.status, status)
        if status == 200:
            return (await response.json())['ticket']
        self.assertNotIn('ticket', await response.json())

    async def redeem(self, ticket, status=302, *, headers=WEB):
        response = await self.client.post(CONSUME, json={'ticket': ticket}, headers=headers,
                                          allow_redirects=False)
        self.secure(response)
        self.assertEqual(response.status, status)
        if status == 302:
            self.assertEqual(response.headers['Location'], '/')
            self.assertEqual(await response.read(), b'')
        else:
            self.assertNotIn('Set-Cookie', response.headers)
            self.assertNotIn(ticket, await response.text())
        return response

    async def test_disabled_and_config_mismatches(self):
        env = dict(TGM_ADMIN_PASSWORD='p' * 24, TGM_API_ID='123', TGM_API_HASH='a' * 32,
                   TGM_BRIDGE_TOKEN='test', TGM_PUBLIC_ORIGIN=WEB['Origin'])
        with patch.dict(os.environ, env, clear=True):
            self.assertFalse(Settings.from_env().sso_available)
            os.environ['TGM_SSO_ENABLED'] = 'true'
            self.assertTrue(Settings.from_env().sso_available)
            self.assertFalse(Settings.from_env(demo=True).sso_available)
        ticket = await self.issue()
        for change in (dict(mode='demo'), dict(secure_cookie=False), dict(bridge_token=''),
                       dict(public_origin=None), dict(public_origin='http://tg.zhangzk.cn'),
                       dict(public_origin=WEB['Origin'] + ':443'), dict(sso_enabled=False)):
            self.rt.settings = replace(self.settings, **change)
            self.auth.settings = self.rt.settings
            await self.issue(404)
            await self.redeem(ticket, 404, headers={'Host': WEB['Host']})
        self.rt.settings = self.auth.settings = self.settings
        await self.redeem(ticket)

    async def test_expiry_cap_digest_and_restart(self):
        with patch('task_manager.auth.time') as clock:
            clock.monotonic.return_value = 100
            tickets = [await self.issue() for _ in range(8)]
            self.assertEqual(self.auth._tickets,
                             {hashlib.sha256(t.encode()).digest(): 130 for t in tickets})
            await self.issue(429)
            clock.monotonic.return_value = 129.999
            await self.redeem(tickets[0])
            clock.monotonic.return_value = 130
            expired = await self.redeem(tickets[1], 401)
            self.assertFalse(self.auth._tickets)
            fresh = await self.issue()
            self.rt.auth = Auth(self.settings)
            for old in (fresh, tickets[0], 'z' * 43):
                unknown = await self.redeem(old, 401)
                self.assertEqual(await expired.json(), await unknown.json())
            self.assertFalse(self.rt.auth.sessions)

    async def test_issue_prunes_at_deadline_and_redemption_is_atomic(self):
        with patch('task_manager.auth.time') as clock:
            clock.monotonic.return_value = 0
            for _ in range(8):
                await self.issue()
            clock.monotonic.return_value = 30
            ticket = await self.issue()
            self.assertEqual(len(self.auth._tickets), 1)
            responses = await asyncio.gather(*(
                self.client.post(CONSUME, headers=WEB, json={'ticket': ticket}, allow_redirects=False)
                for _ in range(12)))
        self.assertEqual(sorted(r.status for r in responses), [302] + [401] * 11)
        self.assertEqual(len(self.auth.sessions), 1)
        for response in responses:
            self.secure(response)

    async def test_read_only_landing_and_unsupported_methods(self):
        ticket = await self.issue()
        for _ in range(2):
            for method in ('GET', 'HEAD'):
                response = await self.client.request(method, '/sso', headers={'Purpose': 'prefetch'})
                self.assertEqual(response.status, 200)
                self.secure(response)
                csp = response.headers['Content-Security-Policy']
                for directive in ("default-src 'none'", "connect-src 'self'", "base-uri 'none'", "form-action 'none'"):
                    self.assertIn(directive, csp)
                if method == 'HEAD':
                    self.assertEqual(await response.read(), b'')
                    continue
                html = await response.text()
                self.assertNotIn(ticket, html)
                script, = re.findall(r'<script>(.*?)</script>', html, re.S)
                digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
                self.assertIn(f"script-src 'sha256-{digest}'", csp)
                self.assertNotIn('unsafe-inline', csp)
        for method in ('GET', 'HEAD', 'OPTIONS', 'PUT', 'DELETE'):
            response = await self.client.request(method, CONSUME, headers=WEB)
            self.assertGreaterEqual(response.status, 400)
            self.secure(response)
        rejected = await self.client.post(CONSUME, headers=WEB | {'Expect': 'unsupported'})
        self.assertEqual(rejected.status, 417)
        self.secure(rejected)
        await self.redeem(ticket)

    async def test_reject_cross_origin_preflight_and_prefetch_before_pop(self):
        ticket = await self.issue()
        await self.redeem(ticket, 403, headers={'Host': WEB['Host']})
        for origin in ('', 'null', 'http://tg.zhangzk.cn', WEB['Origin'] + '/', 'https://notify.zhangzk.cn'):
            await self.redeem(ticket, 403, headers=WEB | {'Origin': origin})
        for host in ('tg.zhangzk.cn:443', '127.0.0.1:20228', 'TG.zhangzk.cn', 'tg.zhangzk.cn.'):
            await self.redeem(ticket, 403, headers=WEB | {'Host': host})
        for key in ('Origin', 'Sec-Fetch-Site'):
            await self.redeem(ticket, 403, headers=[*WEB.items(), (key, WEB[key])])
        duplicate = make_mocked_request('POST', CONSUME, headers=[*WEB.items(), ('Host', WEB['Host'])], app=self.app)
        with self.assertRaises(web.HTTPForbidden):
            await consume(duplicate)
        for site in ('same-site', 'cross-site', 'none', ''):
            await self.redeem(ticket, 403, headers=WEB | {'Sec-Fetch-Site': site})
        for key in ('Purpose', 'Sec-Purpose', 'X-Purpose', 'X-Moz', 'X-Requested-Purpose', 'Access-Control-Request-Method'):
            await self.redeem(ticket, 403, headers=WEB | {key: 'prefetch'})
        await self.redeem(ticket, headers={'Host': WEB['Host'], 'Origin': WEB['Origin']})

    async def test_invalid_payloads_do_not_burn(self):
        ticket = await self.issue()
        headers = WEB | {'Content-Type': 'application/json'}
        valid = json.dumps({'ticket': ticket})
        invalid = ['null', '[]', '{}', 'false', '{"ticket":1}', '{"ticket":null}', b'\xff',
                   '{"ticket":"%s","ticket":"%s"}' % (ticket, ticket),
                   *[json.dumps({'ticket': ticket, key: ''}) for key in ('next', 'initData', 'username')],
                   *[json.dumps({'ticket': value}) for value in (ticket[:-1], ticket + 'a', ticket + '\n', '+' * 43)]]
        for raw in invalid:
            result = await self.client.post(CONSUME, data=raw, headers=headers, allow_redirects=False)
            self.secure(result)
            self.assertEqual(result.status, 400)
        for params, status in [
            ({'params': {'next': '/'}}, 400), ({'chunked': True}, 400),
            ({'headers': headers | {'Content-Encoding': 'identity'}}, 400),
            ({'headers': headers | {'Content-Type': 'application/json; charset=utf-16'}}, 415),
            ({'headers': headers | {'Content-Type': 'text/plain'}}, 415),
            ({'data': valid.ljust(257)}, 413),
        ]:
            options = {'headers': headers, 'data': valid, 'allow_redirects': False} | params
            response = await self.client.post(CONSUME, **options)
            self.assertEqual(response.status, status)
            self.secure(response)
        # aiohttp rejects duplicate singleton headers before routing the request.
        with self.assertLogs('task_manager.api', 'ERROR') as logs:
            duplicate = [*headers.items(), ('Content-Type', 'application/json')]
            result = await self.client.post(CONSUME, headers=duplicate, data=valid, allow_redirects=False)
        self.assertEqual(result.status, 400)
        self.assertNotIn(ticket, str(logs.output))
        response = await self.client.post(CONSUME, headers=headers, data=valid.ljust(256), allow_redirects=False)
        self.assertEqual(response.status, 302)

    async def test_cookie_csrf_logout_and_no_session_substitute(self):
        self.assertEqual((await self.client.get('/api/overview')).status, 401)
        ticket = await self.issue()
        response = await self.redeem(ticket, headers=WEB | {'Cookie': COOKIE + '=forged'})
        cookie = response.cookies[COOKIE]
        self.assertNotEqual(cookie.value, 'forged')
        self.assertTrue(cookie['httponly'] and cookie['secure'])
        self.assertEqual((cookie['samesite'], cookie['path'], cookie['domain'], cookie['max-age']),
                         ('Lax', '/', '', '43200'))
        headers = WEB | {'Cookie': COOKIE + '=' + cookie.value}
        await self.redeem(ticket, 401, headers=headers | {'X-Bridge-Token': BRIDGE['X-Bridge-Token']})
        self.assertEqual((await self.client.get('/api/overview', headers=headers)).status, 200)
        session = await (await self.client.get('/api/session', headers=headers)).json()
        self.assertTrue(session['authenticated'])
        self.assertNotEqual(session['csrf_token'], cookie.value)
        logout = '/api/auth/logout'
        self.assertEqual((await self.client.post(logout, headers=headers)).status, 403)
        headers['X-CSRF-Token'] = session['csrf_token']
        self.assertEqual((await self.client.post(logout, headers=headers)).status, 200)
        self.assertEqual((await self.client.get('/api/overview', headers=headers)).status, 401)

    async def test_no_renewal_and_password_reserve(self):
        with patch('task_manager.auth.time') as clock:
            clock.monotonic.return_value = 100
            old = self.auth.create_session()
            original = dict(old)
            headers = WEB | {'Cookie': COOKIE + '=' + old['id']}
            for _ in range(118):
                self.auth.create_session()
            await self.redeem(await self.issue())
            burned = await self.issue()
            await self.redeem(burned, 429)
            await self.redeem(burned, 401)
            for _ in range(8):
                login = await self.client.post('/api/auth/login', json={
                    'username': 'admin', 'password': self.settings.admin_password})
                self.assertEqual(login.status, 200)
                self.assertEqual(login.cookies[COOKIE]['samesite'], 'Strict')
            self.assertEqual(len(self.auth.sessions), 128)
            clock.monotonic.return_value = 43299
            ticket = await self.issue()
            reused = await self.redeem(ticket, headers=headers)
            self.assertNotIn('Set-Cookie', reused.headers)
            self.assertEqual(original, self.auth.sessions[old['id']])
            await self.redeem(ticket, 401, headers=headers)
            clock.monotonic.return_value = 43300
            self.assertEqual((await self.client.get('/api/overview', headers=headers)).status, 401)
            new = await self.redeem(await self.issue(), headers=headers)
            self.assertNotEqual(new.cookies[COOKIE].value, old['id'])
            self.assertEqual(len(self.auth.sessions), 1)

    async def test_drain_inflight_and_error_redaction(self):
        ticket = await self.issue()
        self.settings.drain_file.touch()
        await self.issue(503)
        await self.redeem(ticket, 503)
        self.settings.drain_file.unlink()
        digest = hashlib.sha256(ticket.encode()).hexdigest()
        secrets = (ticket, digest, BRIDGE['X-Bridge-Token'], 'private-cookie', 'private-auth')
        headers = WEB | {'Cookie': COOKIE + '=private-cookie', 'Authorization': 'private-auth'}

        def fail():
            self.assertEqual(self.rt.inflight, 1)
            raise RuntimeError(' '.join(secrets))

        with self.assertLogs('task_manager.api', 'ERROR') as logs, patch.object(self.auth, 'create_session', fail):
            error = await self.redeem(ticket, 500, headers=headers)
        self.assertEqual(self.rt.inflight, 0)
        for value in secrets:
            self.assertNotIn(value, str(logs.output) + await error.text())
        await self.redeem(ticket, 401)


async def serve_https():
    """Loopback fixture for Playwright. Stop and remove all state on pipe close."""
    import ssl
    import subprocess
    import sys

    with tempfile.TemporaryDirectory() as directory:
        key, cert = (Path(directory) / name for name in ('key.pem', 'cert.pem'))
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-keyout', key, '-out', cert, '-subj', '/CN=localhost'],
                       check=True, stderr=subprocess.DEVNULL)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server = TestServer(create_app(live_settings(directory), FakeGateway()))
        await server.start_server(ssl=context)
        try:
            print(server.port, flush=True)
            await asyncio.to_thread(sys.stdin.read)
        finally:
            await server.close()
