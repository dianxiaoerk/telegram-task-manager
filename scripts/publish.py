"""Main-only publisher. No shell interpolation or execution of downloaded files."""
import json
import os
from pathlib import Path
import subprocess
import sys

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


def publish(version, sha, tags):
    tag = 'v' + version
    files = {p.name: p.read_bytes() for p in OUT.iterdir() if p.is_file() and not p.is_symlink()}
    verify(files, version, sha, os.environ['RECEIPT'])
    if tag not in tags:
        api('git/refs', '-f', f'ref=refs/tags/{tag}', '-f', f'sha={sha}')
    target = api(f'git/ref/tags/{tag}')['object']
    require(target['type'] == 'commit' and target['sha'] == sha)
    releases = api('releases?per_page=100')
    release = next((r for r in releases if r['tag_name'] == tag), None)
    flags = ['--repo', REPO]
    if not release:
        subject = git('show', '-s', '--format=%s', sha).replace('@', '＠').replace('<', '＜')
        notes = f'## 更新记录\n\n- {subject}\n- 前端和后端来自同一提交 `{sha}`。\n- 下载 {filename(version)} 后按 SHA256SUMS 校验。'
        gh('release', 'create', tag, *flags, '--verify-tag', '--draft', '--title', f'任务管理器 {tag}',
           '--notes', notes)
        release = next(r for r in api('releases?per_page=100') if r['tag_name'] == tag)
    require(not release['prerelease'] and release['tag_name'] == tag)
    present = {item['name']: item['digest'] for item in release['assets']}
    require(all(name in files and value == 'sha256:' + digest(files[name]) for name, value in present.items()),
            '已有同名资产不一致，禁止覆盖')
    if not release['draft']:
        require(present.keys() == files.keys())
        return
    for name in files.keys() - present.keys():
        gh('release', 'upload', tag, str(OUT / name), *flags)
    require(api('git/ref/heads/main')['object']['sha'] == sha)
    gh('release', 'edit', tag, *flags, '--draft=false', '--latest')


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
