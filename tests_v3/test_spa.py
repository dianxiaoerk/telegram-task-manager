import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from task_manager.api import create_app
from task_manager.config import Settings


class SpaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.web = root / 'web'
        (self.web / 'assets').mkdir(parents=True)
        (self.web / 'index.html').write_text('<html>workbench</html>')
        (self.web / 'assets' / 'app.js').write_text('export {}')
        (self.web / 'favicon.svg').write_text('<svg/>')
        settings = Settings(data_dir=root / 'data', web_dir=self.web, seed_demo=False)
        self.client = TestClient(TestServer(create_app(settings)))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    async def test_pages_and_deep_links_serve_the_same_shell(self):
        for path in ('/', '/login', '/overview', '/tasks', '/runs', '/accounts', '/settings',
                     '/tasks/t1?mode=edit', '/runs/r1', '/accounts/a1', '/settings/profile'):
            for method in ('GET', 'HEAD'):
                with self.subTest(path=path, method=method):
                    response = await self.client.request(method, path)
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.content_type, 'text/html')
                    self.assertEqual(response.headers['Cache-Control'], 'no-cache')
                    self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
                    self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])
                    self.assertEqual(await response.text(), '<html>workbench</html>' if method == 'GET' else '')
        self.assertEqual((await self.client.post('/tasks/t1')).status, 405)

    async def test_unknown_api_paths_always_return_json_404(self):
        for authenticated in (False, True):
            if authenticated:
                self.assertEqual((await self.client.post('/api/auth/demo')).status, 200)
            for path in ('/api', '/api/', '/api/unknown', '/api/unknown/deep'):
                for method in ('GET', 'HEAD'):
                    with self.subTest(authenticated=authenticated, path=path, method=method):
                        response = await self.client.request(method, path)
                        self.assertEqual(response.status, 404)
                        self.assertEqual(response.content_type, 'application/json')
                        if method == 'GET':
                            self.assertEqual((await response.json())['error']['code'], 'http_error')

    async def test_assets_and_missing_files_never_fall_back(self):
        script = await self.client.get('/assets/app.js')
        self.assertEqual(await script.text(), 'export {}')
        self.assertIn('immutable', script.headers['Cache-Control'])
        self.assertEqual(await (await self.client.get('/favicon.svg')).text(), '<svg/>')
        outside = self.web.parent / 'outside'
        outside.write_text('private')
        (self.web / 'escape').symlink_to(outside)
        for path in ('/assets', '/assets/', '/assets/missing', '/assets/nested/missing',
                     '/assets%2Fmissing', '/assets/missing.js', '/tasks/missing.css', '/app.js.map', '/missing.svg',
                     '/missing.png', '/favicon.ico', '/.hidden/path', '/escape', '/tasks/..%2Foutside'):
            for method in ('GET', 'HEAD'):
                with self.subTest(path=path, method=method):
                    response = await self.client.request(method, path)
                    self.assertEqual(response.status, 404)
                    self.assertNotEqual(response.content_type, 'text/html')

    async def test_fallback_rejects_index_outside_web_root(self):
        index = self.web / 'index.html'
        index.unlink()
        outside = self.web.parent / 'outside.html'
        outside.write_text('private')
        index.symlink_to(outside)
        self.assertEqual((await self.client.get('/tasks')).status, 404)
