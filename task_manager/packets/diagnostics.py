"""Fixed, synthetic connection checks that cannot relay mailbox data."""
import secrets
import struct
import time
import zlib

from aiohttp import web

from ..http_support import RUNTIME, body, exact
from ..models import DomainError


def _chunk(label, data):
    return struct.pack('>I', len(data)) + label + data + struct.pack('>I', zlib.crc32(label + data))


def color_sample():
    colors = {'红色': b'\xe2\x19\x10', '绿色': b'\x16\xba\x4a',
              '蓝色': b'\x17\x2a\xf3', '黄色': b'\xff\xe0\x00'}
    expected = secrets.choice(list(colors))
    color = colors[expected]
    pixels = b''.join(b'\0' + b''.join(color if (x-80)**2+(y-80)**2 < 55**2 else b'\xff\xff\xff'
                                        for x in range(160)) for y in range(160))
    header = struct.pack('>IIBBBBB', 160, 160, 8, 2, 0, 0, 0)
    image = (b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', header)
             + _chunk(b'IDAT', zlib.compress(pixels)) + _chunk(b'IEND', b''))
    return '看图猜物：图中是什么？', [color + '圆形' for color in colors], expected + '圆形', image


async def test_ai(request):
    rt = request.app[RUNTIME]
    data = await body(request)
    exact(data, {'kind'})
    kind = data.get('kind')
    if kind not in ('text', 'vision'):
        raise DomainError('invalid_sample', '请选择文字或图片测试')
    provider = rt.ai
    if not provider or (kind == 'vision' and not provider.vision):
        raise DomainError('ai_unavailable', '尚未配置这种 AI 能力', 409)
    if rt.ai_testing:
        raise DomainError('ai_busy', '已有测试在进行，请稍后再试', 429)
    if kind == 'vision':
        text, labels, expected, image = color_sample()
    else:
        text = '常识题：地球绕哪个天体公转？'
        labels, expected, image = ['月球', '太阳', '金星'], '太阳', None
    start = time.monotonic()
    rt.ai_testing = True
    try:
        answer = await provider.choose(text, labels, image)
        rt.auth.require(request)
        return web.json_response({'ok': answer == expected, 'elapsed_ms': round((time.monotonic() - start) * 1000)})
    finally:
        rt.ai_testing = False
