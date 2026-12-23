"""Main-only publisher. No shell interpolation or execution of downloaded files."""
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from deploy.release import (BUILD, LOCK, MANIFEST, REPO, allowed, api_tags, assets, digest,
                            encode, filename, pack, require, select, verify)
from scripts.check_repository import TOKEN_PATTERNS, private_path

OUT = Path('releases')


def gh(*args):
    return subprocess.check_output(['gh', *args], text=True)


def api(path, *args):
    return json.loads(gh('api', f'repos/{REPO}/{path}', *args))


def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()


def collect(version, commit):
    sources = git('ls-files', '--', 'task_manager', LOCK, 'scripts/backup_v3.py').splitlines()
    files = {BUILD: encode(dict(version=version, commit=commit))}
    for path in [*map(Path, sources), *Path('web/dist').rglob('*')]:
        require(not path.is_symlink() and path.resolve() == path.absolute())
        if path.is_dir():
            continue
        name = path.as_posix()
        require(name != BUILD and allowed(name) and not private_path(name), '发现非发布文件')
        data = path.read_bytes()
        require(not any(pattern.search(data) for pattern in TOKEN_PATTERNS.values()), '制品未通过凭据扫描')
        files[name] = data
    return files


def output(**values):
    with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
        for key, value in values.items():
            print(f'{key}={value}', file=stream)


def prepare(version, sha):
    require(not git('status', '--porcelain', '--untracked-files=no'))
    bundle = assets(version, sha, pack(collect(version, sha), version, sha))
    receipt = digest(bundle[MANIFEST])
    verify(bundle, version, sha, receipt)
    OUT.mkdir()
    for name, content in bundle.items():
        (OUT / name).write_bytes(content)
    output(version=version, receipt=receipt)


def visible(read, *, optional=False):
    """Only retry reads. A write with a lost response may have succeeded."""
    for delay in (1, 2, 4):
        try:
            result = read()
            if result is not None:
                return result
        except subprocess.CalledProcessError:
            pass
        time.sleep(delay)
    result = read()
    require(optional or result is not None, '未能确认 GitHub 发布状态，停止写入')
    return result


def actions_bot(user):
    return user.get('login') == 'github-actions[bot]' and user.get('id') == 41898282


def upload(release_id, name, data):
    # Fixed host and validated ID. Do not resolve a draft by tag again or follow redirects.
    with closing(HTTPSConnection('uploads.github.com', timeout=60)) as connection:
        connection.request('POST', f'/repos/{REPO}/releases/{release_id}/assets?name={name}', data,
                           {'Authorization': 'Bearer ' + os.environ['GH_TOKEN'],
                            'Content-Type': 'application/octet-stream', 'User-Agent': 'tgm-v3-publisher'})
        response = connection.getresponse()
        if response.status != 201:
            raise OSError(f'上传资产失败 HTTP {response.status}')


def publish(version, sha, tags):
    tag = 'v' + version
    files = {p.name: p.read_bytes() for p in OUT.iterdir() if p.is_file() and not p.is_symlink()}
    verify(files, version, sha, os.environ['RECEIPT'])
    title = f'任务管理器 {tag}'
    subject = git('show', '-s', '--format=%s', sha).replace('@', '＠').replace('<', '＜')
    notes = f'## 更新记录\n\n- {subject}\n- 前端和后端来自同一提交 `{sha}`。\n- 下载 {filename(version)} 后按 SHA256SUMS 校验。'

    def check_refs():
        target = api(f'git/ref/tags/{tag}')['object']
        require(target['type'] == 'commit' and target['sha'] == sha, '目标标签不匹配')
        require(api('git/ref/heads/main')['object']['sha'] == sha, '主线已前进')

    def find():
        pages = api('releases?per_page=100', '--paginate', '--slurp')
        matches = [r for page in pages for r in page if r['tag_name'] == tag]
        require(len(matches) <= 1, '同名发布不唯一，需人工核对')
        return matches[0] if matches else None

    def validate(release):
        require(type(release['id']) is int and release['id'] > 0 and release['tag_name'] == tag
                and type(release['draft']) is bool and release['prerelease'] is False
                and actions_bot(release['author']) and release['name'] == title
                and release['target_commitish'] in (sha, 'main') and release['body'] == notes,
                '发布来源或目标提交不匹配')
        present = set()
        for item in release['assets']:
            name = item['name']
            require(name in files and name not in present and actions_bot(item['uploader'])
                    and item['state'] == 'uploaded' and item['size'] == len(files[name])
                    and item['digest'] == 'sha256:' + digest(files[name]),
                    '已有资产来源或摘要不一致，禁止覆盖')
            present.add(name)
        require(release['draft'] or present == files.keys(), '已公开发布缺少资产，禁止修改')
        return present

    created_tag = False
    if tag not in tags:
        try:
            api('git/refs', '-f', f'ref=refs/tags/{tag}', '-f', f'sha={sha}')
            created_tag = True
        except subprocess.CalledProcessError:
            # Reconcile a lost response or a concurrent tag creation below.
            pass
    check_refs()
    release = find() if created_tag else visible(find, optional=True)
    if release is None:
        check_refs()
        try:
            release = api('releases', '-X', 'POST', '-f', f'tag_name={tag}', '-f', f'target_commitish={sha}',
                          '-F', 'draft=true', '-f', f'name={title}', '-f', f'body={notes}')
        except subprocess.CalledProcessError:
            # A concurrent create or a lost response must not lead to another POST.
            release = visible(find)
        else:
            require(release['draft'] is True and release['target_commitish'] == sha)
    expected = validate(release)
    release_id = release['id']
    path = f'releases/{release_id}'

    def read():
        current = api(path)
        require(current['id'] == release_id, '发布编号不匹配')
        present = validate(current)
        return (current, present) if expected <= present else None

    current, present = visible(read)
    for name in sorted(files):
        if name in present:
            continue
        check_refs()
        try:
            upload(release_id, name, files[name])
        except (OSError, HTTPException):
            # A 422 or lost response is safe only if the exact asset is now visible.
            pass
        expected = present | {name}
        current, present = visible(read)
    check_refs()
    if current['draft']:
        # A second matching draft may have appeared during uploads. Missing list
        # entries are harmless because all writes are pinned to the verified ID.
        listed = find()
        require(listed is None or listed['id'] == release_id, '发布编号发生冲突')
        check_refs()
        try:
            result = api(path, '-X', 'PATCH', '-F', 'draft=false', '-f', 'make_latest=true')
        except subprocess.CalledProcessError:
            def published():
                item = api(path)
                return item if item['draft'] is False else None
            result = visible(published)
        require(result['id'] == release_id and result['draft'] is False)
        validate(result)
        check_refs()


def main():
    sha = os.environ['GITHUB_SHA']
    require(os.environ['GITHUB_REPOSITORY'] == REPO and os.environ['GITHUB_EVENT_NAME'] == 'push'
            and os.environ['GITHUB_REF'] == 'refs/heads/main' and git('rev-parse', 'HEAD') == sha)
    if api('git/ref/heads/main')['object']['sha'] != sha:
        print('主线已前进，跳过旧提交')
        return
    tags = api_tags(api)
    version = select(Path('VERSION').read_text().strip(), sha, tags)
    if sys.argv[1:] == ['prepare']:
        prepare(version, sha)
    else:
        require(sys.argv[1:] == ['publish'] and version == os.environ['PLANNED_VERSION'])
        publish(version, sha, tags)
        output(published='true')


if __name__ == '__main__':
    main()
