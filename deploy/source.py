"""Read-only GitHub client. Trust Actions job metadata independently of Release assets."""
from http.client import HTTPSConnection
import json
import re
from urllib.parse import urlsplit

from .release import (MANIFEST, MAX_SIZE, REPO, SHA, SUMS, WORKFLOW, api_tags, digest,
                      filename, number, require, verify)


class GitHub:
    def __init__(self, token):
        self.token = token

    def request(self, path, *, binary=False):
        headers = {'User-Agent': 'tgm-v3', 'Accept': 'application/octet-stream' if binary
                   else 'application/vnd.github+json'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        host = 'api.github.com'
        target = f'/repos/{REPO}/{path}'
        for attempt in range(2):
            connection = HTTPSConnection(host, timeout=30)
            try:
                connection.request('GET', target, headers=headers.copy())
                response = connection.getresponse()
                if response.status == 302 and binary and not attempt:
                    url = urlsplit(response.getheader('Location'))
                    require(url.scheme == 'https' and url.netloc in {
                        'release-assets.githubusercontent.com', 'objects.githubusercontent.com'})
                    host, target = url.netloc, url.path + '?' + url.query
                    headers.pop('Authorization', None)
                    continue
                require(response.status == 200, 'GitHub 响应异常')
                data = response.read(MAX_SIZE + 1)
                require(len(data) <= MAX_SIZE)
                return data if binary else json.loads(data)
            finally:
                connection.close()

    def head(self):
        main = self.request('git/ref/heads/main')['object']
        require(main['type'] == 'commit' and re.fullmatch(SHA, main['sha']))
        tags = api_tags(self.request)
        if not tags:
            return None
        tag = max(tags, key=lambda t: number(t[1:]))
        if tags[tag] != main['sha']:
            return None
        return tag[1:], main['sha']

    def attested(self, sha, receipt):
        query = f'actions/workflows/rebuild.yml/runs?branch=main&event=push&status=success&head_sha={sha}&per_page=100'
        for run in self.request(query)['workflow_runs']:
            if (run['path'] != WORKFLOW or run['head_sha'] != sha or run['event'] != 'push'
                    or run['head_branch'] != 'main' or run['status'] != 'completed' or run['conclusion'] != 'success'
                    or run['repository']['full_name'] != REPO or run['head_repository']['full_name'] != REPO):
                continue
            jobs = self.request(f"actions/runs/{int(run['id'])}/jobs?filter=latest&per_page=100")['jobs']
            successes = {j['name'] for j in jobs if j['status'] == 'completed' and j['conclusion'] == 'success'
                         and j['head_sha'] == sha and j['run_id'] == run['id']
                         and j['run_attempt'] == run['run_attempt']}
            if {'V3 release', f'V3 receipt {receipt}'} <= successes:
                return True
        return False

    def fetch(self, version, sha):
        tag = 'v' + version
        release = self.request('releases/tags/' + tag)
        require(release['tag_name'] == tag and not release['draft'] and not release['prerelease'])
        expected = {filename(version), MANIFEST, SUMS}
        entries = release['assets']
        require(len(entries) == 3 and {a['name'] for a in entries} == expected)
        bundle = {}
        for asset in entries:
            require(asset['state'] == 'uploaded' and 0 < asset['size'] <= MAX_SIZE)
            data = self.request(f"releases/assets/{int(asset['id'])}", binary=True)
            require(len(data) == asset['size'] and asset['digest'] == 'sha256:' + digest(data))
            bundle[asset['name']] = data
        receipt = digest(bundle[MANIFEST])
        require(self.attested(sha, receipt), '无法确认成功的主线发布任务和清单摘要')
        return verify(bundle, version, sha, receipt)
