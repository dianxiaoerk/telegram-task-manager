"""Pure release format shared by the CI packager and the separately installed host tool."""
import gzip
import hashlib
import io
import json
import re
import tarfile

REPO = 'dianxiaoerk/telegram-task-manager'
WORKFLOW = '.github/workflows/rebuild.yml'
VERSION = r'3\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'
SHA = r'[0-9a-f]{40}'
MANIFEST = 'release-manifest.json'
SUMS = 'SHA256SUMS'
LOCK = 'requirements-ubuntu.lock'
BUILD = 'task_manager/build.json'
REQUIRED = {LOCK, BUILD, 'task_manager/build.py', 'task_manager/__main__.py', 'task_manager/__init__.py',
            'task_manager/config.py', 'task_manager/database.py', 'task_manager/backup.py',
            'task_manager/accounts/sessions.py', 'scripts/backup_v3.py', 'web/dist/index.html',
            'web/dist/favicon.svg'}
MAX_SIZE = 32 * 1024 * 1024


def require(ok, reason='发布校验失败'):
    if not ok:
        raise ValueError(reason)


def number(version):
    require(re.fullmatch(VERSION, version), '版本号必须是第三版正式语义版本')
    return tuple(map(int, version.split('.')))


def select(base, commit, tags):
    """Reuse an existing lightweight tag even if the previous upload was interrupted."""
    number(base)
    require(re.fullmatch(SHA, commit))
    versions = {tag[1:]: sha for tag, sha in tags.items() if re.fullmatch('v' + VERSION, tag)}
    existing = [v for v, sha in versions.items() if sha == commit]
    require(len(existing) <= 1, '同一提交对应多个版本')
    if not versions:
        return base
    last = max(versions, key=number)
    if existing:
        require(existing == [last], '旧提交不能覆盖新版本')
        return last
    major, minor, patch = number(last)
    return max(base, f'{major}.{minor}.{patch + 1}', key=number)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()


def filename(version):
    number(version)
    return f'telegram-task-manager-v{version}.tar.gz'


def allowed(path):
    return (path in REQUIRED or re.fullmatch(r'task_manager/(?:[a-z][a-z0-9_]*/)*[a-z_][a-z0-9_]*\.py', path)
            or re.fullmatch(r'web/dist/assets/[a-zA-Z0-9_-]+\.(?:css|js)', path))


def verify_files(files, version, commit):
    number(version)
    require(re.fullmatch(SHA, commit))
    require(REQUIRED <= files.keys() and all(map(allowed, files)), '文件清单不符')
    require(files[BUILD] == encode(dict(version=version, commit=commit)))
    assets = re.findall(r'"(/assets/[^"]+)"', files['web/dist/index.html'].decode())
    require(all('web/dist' + path in files for path in assets))
    require(all(any(p.endswith(ext) for p in assets) for ext in ('.js', '.css')))
    lines = files[LOCK].decode().replace('\\\n', ' ').splitlines()
    pins = [line.strip() for line in lines if line.strip() and not line.strip().startswith('#')]
    require(pins and all(re.fullmatch(r'[\w.-]+==[\w.]+(?:\s+--hash=sha256:[0-9a-f]{64})+', line)
                         for line in pins), '依赖必须全部固定版本和哈希')


def pack(files, version, commit):
    verify_files(files, version, commit)
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode='wb', mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode='w', format=tarfile.USTAR_FORMAT) as archive:
            for path, content in sorted(files.items()):
                entry = tarfile.TarInfo(path)
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
    return output.getvalue()


def unpack(data, version, commit):
    """No filesystem extraction API, no implicit links, permissions or metadata."""
    require(len(data) <= MAX_SIZE)
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
        raw = compressed.read(MAX_SIZE + 1)
    require(len(raw) <= MAX_SIZE)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for entry in archive:
            require(entry.type == tarfile.REGTYPE and not entry.linkname and not entry.pax_headers
                    and not entry.sparse and 0 < entry.size <= MAX_SIZE
                    and allowed(entry.name) and entry.name not in files and len(files) < 2048,
                    '包含异常路径、链接或文件')
            files[entry.name] = archive.extractfile(entry).read()
    verify_files(files, version, commit)
    return files


def assets(version, commit, data):
    name = filename(version)
    manifest = encode(dict(repository=REPO, version=version, commit=commit, artifact=name, sha256=digest(data)))
    sums = f'{digest(data)}  {name}\n{digest(manifest)}  {MANIFEST}\n'.encode()
    return {name: data, MANIFEST: manifest, SUMS: sums}


def verify(bundle, version, commit, receipt):
    require(digest(bundle[MANIFEST]) == receipt, '清单与成功构建的摘要不符')
    data = bundle[filename(version)]
    require(bundle == assets(version, commit, data), '制品或来源不符')
    return unpack(data, version, commit)


def api_tags(api):
    tags = {}
    for ref in api('git/matching-refs/tags/v3.'):
        tag = ref['ref'].removeprefix('refs/tags/')
        if re.fullmatch('v' + VERSION, tag):
            require(ref['object']['type'] == 'commit', '正式版本必须为轻量标签')
            tags[tag] = ref['object']['sha']
    return tags
