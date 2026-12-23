"""Exercise the built workbench over loopback using only synthetic demo state."""
import asyncio
from pathlib import Path
import re
import tempfile

from aiohttp.test_utils import TestClient, TestServer

from task_manager.api import create_app
from task_manager.config import Settings


async def smoke():
    with tempfile.TemporaryDirectory() as directory:
        settings = Settings(data_dir=Path(directory))
        async with TestClient(TestServer(create_app(settings))) as client:
            health = await client.get('/api/health')
            assert health.status == 200 and (await health.json())['mode'] == 'demo'
            shell = await (await client.get('/')).text()
            assert 'Telegram' in shell
            assert await (await client.get('/tasks/bookmark?mode=edit')).text() == shell
            assets = re.findall(r'"(/assets/[^"]+)"', shell)
            assert any(p.endswith('.js') for p in assets) and any(p.endswith('.css') for p in assets)
            for asset in assets:
                response = await client.get(asset)
                assert response.status == 200 and await response.read() == (settings.web_dir / asset[1:]).read_bytes()
            assert (await client.get('/api/overview')).status == 401
            assert (await client.post('/api/auth/demo', headers={'Origin': 'https://other.invalid'})).status == 403
            login = await client.post('/api/auth/demo')
            assert login.status == 200 and (await client.get('/api/overview')).status == 200
            assert (await client.post('/api/auth/logout')).status == 403
            headers = {'X-CSRF-Token': (await login.json())['csrf_token']}
            assert (await client.post('/api/auth/logout', headers=headers)).status == 200
            assert (await client.get('/api/overview')).status == 401


if __name__ == '__main__':
    asyncio.run(smoke())
