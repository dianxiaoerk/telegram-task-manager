"""Only synthetic releases, isolated workspaces and fake service managers."""
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from deploy.check import check
from deploy.host import Deployment, Host, exclusive, notify, shared_owner, systemctl
from deploy.release import (BUILD, LOCK, MANIFEST, REPO, WORKFLOW, assets, digest, encode, filename,
                            pack, select, unpack, verify)
from deploy.source import GitHub
from scripts import publish
from scripts.check_repository import private_path
from task_manager.api import create_app
from task_manager.backup import create_snapshot, restore_snapshot
from task_manager.config import Settings
from task_manager.runtime import Runtime
from task_manager.store import Store

SHA = 'a' * 40
V = '3.0.0'


def files(version=V, sha=SHA):
    root = Path(__file__).resolve().parents[1]
    result = {path.relative_to(root).as_posix(): path.read_bytes()
              for path in (root / 'task_manager').rglob('*.py')}
    result.update({BUILD: encode(dict(commit=sha, version=version)), LOCK: (root / LOCK).read_bytes(),
                   'scripts/backup_v3.py': (root / 'scripts/backup_v3.py').read_bytes(),
                   'web/dist/index.html': b'"/assets/fixture.js" "/assets/fixture.css"',
                   'web/dist/favicon.svg': b'<svg/>', 'web/dist/assets/fixture.js': b'export {}',
                   'web/dist/assets/fixture.css': b'body{}'})
    return result


class ReleaseTests(unittest.TestCase):
    def test_increment_floor_and_idempotence(self):
        tags = {'v2.18.1-beat.24cfd0e-security.15': SHA, 'v3.2.1-rc': SHA}
        self.assertEqual(select(V, SHA, tags), V)
        tags.update({'v3.0.9': 'b' * 40, 'v3.0.10': 'c' * 40})
        self.assertEqual(select(V, SHA, tags), '3.0.11')
        self.assertEqual(select('3.1.0', SHA, tags), '3.1.0')
        tags['v3.0.11'] = SHA
        self.assertEqual(select(V, SHA, tags), '3.0.11')
        with self.assertRaises(ValueError):
            select(V, 'b' * 40, tags)
        with self.assertRaises(ValueError):
            select(V, SHA, tags | {'v3.0.12': SHA})
        for base in ('v3.0.1', '20261223', '3.0.01', '3.1.1;echo'):
            with self.assertRaises(ValueError):
                select(base, SHA, {})

    def test_archive_round_trip_and_exclusions(self):
        data = files()
        archive = pack(data, V, SHA)
        self.assertEqual(archive, pack(dict(reversed(data.items())), V, SHA))
        self.assertEqual(unpack(archive, V, SHA), data)
        for path in ('app.py', '.git/config', '.env', 'web/dist/assets/a.js.map', 'sessions/a.session',
                     'task_manager/__pycache__/runtime.pyc', 'scripts/backup_v3_live_restic.py', 'deploy/host.py'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                pack(data | {path: b'missing'}, V, SHA)
        for change in ({LOCK: b'pkg==1'}, {BUILD: b'{}'}, {'web/dist/index.html': b'no assets'}):
            with self.assertRaises(ValueError):
                pack(data | change, V, SHA)

    def test_bad_tar_members(self):
        for name, kind in (('../task_manager/a.py', tarfile.REGTYPE), ('/task_manager/a.py', tarfile.REGTYPE),
                           ('task_manager/a.py', tarfile.SYMTYPE), ('task_manager/a.py', tarfile.LNKTYPE),
                           ('task_manager/a.py', tarfile.FIFOTYPE), (LOCK, tarfile.REGTYPE)):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
                for _ in range(2):
                    info = tarfile.TarInfo(name)
                    info.type = kind
                    info.size = 1
                    archive.addfile(info, io.BytesIO(b'x'))
            with self.subTest(name=name, kind=kind), self.assertRaisesRegex(ValueError, '异常路径'):
                unpack(buffer.getvalue(), V, SHA)

    def test_replacement_manifest_and_corrupt_download(self):
        bundle = assets(V, SHA, pack(files(), V, SHA))
        receipt = digest(bundle[MANIFEST])
        for forged in (assets(V, SHA, b'evil'), bundle | {filename(V): b'corrupt'},
                       assets(V, 'b' * 40, bundle[filename(V)])):
            with self.assertRaises(ValueError):
                verify(forged, V, SHA, receipt)
        wrong = bundle | {MANIFEST: bundle[MANIFEST].replace(REPO.encode(), b'owner/other')}
        with self.assertRaises(ValueError):
            verify(wrong, V, SHA, digest(wrong[MANIFEST]))

    def test_asset_redirect_drops_token_and_blocks_untrusted_destinations(self):
        source = GitHub('fixture-only')
        origin, cdn = Mock(), Mock()
        response = origin.getresponse.return_value
        response.status = 302
        response.getheader.return_value = 'https://release-assets.githubusercontent.com/file?fixture=1'
        cdn.getresponse.return_value.status = 200
        cdn.getresponse.return_value.read.return_value = b'artifact'
        with patch('deploy.source.HTTPSConnection', side_effect=[origin, cdn]) as connect:
            self.assertEqual(source.request('releases/assets/1', binary=True), b'artifact')
            self.assertEqual([call.args[0] for call in connect.call_args_list],
                             ['api.github.com', 'release-assets.githubusercontent.com'])
        self.assertEqual(origin.request.call_args.kwargs['headers']['Authorization'], 'Bearer fixture-only')
        self.assertNotIn('Authorization', cdn.request.call_args.kwargs['headers'])
        for url in ('http://objects.githubusercontent.com/file', 'https://objects.githubusercontent.com.bad.test/',
                    'https://objects.githubusercontent.com@bad.test/', 'https://api.github.com/'):
            response.getheader.return_value = url
            with patch('deploy.source.HTTPSConnection', return_value=origin) as connect, self.assertRaises(ValueError):
                source.request('releases/assets/1', binary=True)
            self.assertEqual(connect.call_count, 1)

    def test_example_configuration_is_not_exempt_from_scanning(self):
        for name in ('.env.example', 'web/.env.example', 'example.env', 'private/.env'):
            self.assertTrue(private_path(name))

    def test_shared_lock_contract_matches_tmpfiles_and_units(self):
        base = Path(__file__).resolve().parents[1] / 'deploy'
        lock = '/run/lock/oci-app-deploy.lock'
        self.assertEqual((base / 'oci-app-deploy.conf').read_text().strip(),
                         f'f {lock} 0660 root oci-app-deploy -')
        for name in ('live-backup', 'pull'):
            unit = (base / 'systemd' / f'tgm-v3-{name}.service').read_text()
            self.assertIn('SupplementaryGroups=oci-app-deploy', unit)
            self.assertIn(lock, next(line for line in unit.splitlines() if line.startswith('ReadWritePaths=')))
        with patch('deploy.host.grp.getgrnam', return_value=Mock(gr_gid=42)):
            info = dict(st_mode=0o100660, st_gid=42, st_uid=0)
            shared_owner(Mock(**info))
            for change in (dict(st_mode=0o100666), dict(st_gid=1), dict(st_uid=1)):
                with self.assertRaises(ValueError):
                    shared_owner(Mock(**(info | change)))

    def test_independent_actions_receipt_required(self):
        source = GitHub('')
        bundle = assets(V, SHA, pack(files(), V, SHA))
        receipt = digest(bundle[MANIFEST])
        objects = list(bundle.values())
        entries = [dict(id=i, name=k, size=len(v), state='uploaded', digest='sha256:' + digest(v))
                   for i, (k, v) in enumerate(bundle.items())]
        run = dict(id=7, run_attempt=2, status='completed', head_branch='main', path=WORKFLOW, event='push', conclusion='success',
                   head_sha=SHA, repository=dict(full_name=REPO), head_repository=dict(full_name=REPO))
        job = dict(name='V3 receipt ' + receipt, status='completed', conclusion='success',
                   head_sha=SHA, run_id=7, run_attempt=2)
        publication = job | dict(name='V3 release')

        def request(path, binary=False):
            if binary:
                return objects[int(path.split('/')[-1])]
            if path.startswith('releases/'):
                return dict(tag_name='v' + V, draft=False, prerelease=False, assets=entries)
            if path.startswith('actions/workflows/'):
                return {'workflow_runs': [run]}
            return {'jobs': [job, publication]}

        source.request = request
        self.assertEqual(source.fetch(V, SHA), files())
        for value in (None, 'sha256:' + '0' * 64):
            with patch.dict(entries[0], digest=value), self.assertRaises(ValueError):
                source.fetch(V, SHA)
        for target, changes in ((run, dict(event='pull_request')), (run, dict(head_branch='other')),
                                (run, dict(path='fake.yml')), (job, dict(name='V3 receipt ' + '0' * 64)),
                                (job, dict(name='V3 receipt ${{ needs.frontend.outputs.receipt }}')),
                                (job, dict(run_attempt=1)), (job, dict(run_id=6)),
                                (publication, dict(conclusion='skipped')), (job, dict(conclusion='skipped')),
                                (publication, dict(status='in_progress')), (run, dict(status='queued')),
                                (job, dict(conclusion='failure')), (job, dict(head_sha='b' * 40))):
            with patch.dict(target, changes), self.assertRaises(ValueError):
                source.fetch(V, SHA)

    def test_notification_uses_only_event_and_version(self):
        with patch('deploy.host.socket.socket') as channel, patch('builtins.print'):
            notify('rolled_back', V)
            data, address = channel.return_value.__enter__.return_value.sendto.call_args.args
            self.assertEqual(address, '/run/tgm-notify/events.sock')
            self.assertEqual(json.loads(data), dict(application='telegram-task-manager', event='rolled_back', version=V))

    def test_upload_pins_github_host_and_release_id_and_never_redirects(self):
        with patch('scripts.publish.HTTPSConnection') as connect, patch.dict('os.environ', GH_TOKEN='fixture'):
            client = connect.return_value
            client.getresponse.return_value.status = 302
            with self.assertRaises(OSError):
                publish.upload(42, MANIFEST, b'example')
            connect.assert_called_once_with('uploads.github.com', timeout=60)
            client.request.assert_called_once()
            self.assertEqual(client.request.call_args.args[:3],
                             ('POST', f'/repos/{REPO}/releases/42/assets?name={MANIFEST}', b'example'))
            client.close.assert_called_once()

    def test_tag_must_match_main(self):
        source = GitHub('')
        ref = dict(type='commit', sha=SHA)
        source.request = Mock(side_effect=[{'object': ref}, [{'ref': 'refs/tags/v' + V,
                                                               'object': dict(type='commit', sha='b' * 40)}]])
        self.assertIsNone(source.head())


class PublisherTests(unittest.TestCase):
    """Exercise the publisher without a token, repository writes or network calls."""

    def setUp(self):
        self.bundle = assets(V, SHA, pack(files(), V, SHA))
        self.bot = dict(login='github-actions[bot]', id=41898282)
        self.release = dict(id=42, tag_name='v' + V, target_commitish=SHA, draft=True,
                            prerelease=False, name='任务管理器 v' + V, author=self.bot, assets=[],
                            body=f'## 更新记录\n\n- 测试\n- 前端和后端来自同一提交 `{SHA}`。\n'
                                 f'- 下载 {filename(V)} 后按 SHA256SUMS 校验。')
        self.listings = [[self.release]]
        self.pages = []
        self.created = self.patched = 0
        self.uploads = []
        self.reads = 0
        self.main = self.tag = SHA
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(publish, 'OUT', Path(tmp)))
        self.enterContext(patch.dict('os.environ', RECEIPT=digest(self.bundle[MANIFEST])))
        self.enterContext(patch.object(publish, 'git', return_value='测试'))
        self.enterContext(patch.object(publish, 'gh', side_effect=AssertionError('unexpected gh call')))
        self.enterContext(patch.object(publish, 'api', side_effect=self.api))
        self.enterContext(patch.object(publish, 'upload', side_effect=self.upload))
        self.enterContext(patch('time.sleep'))
        for name, data in self.bundle.items():
            (Path(tmp) / name).write_bytes(data)

    def asset(self, name):
        data = self.bundle[name]
        return dict(name=name, digest='sha256:' + digest(data), size=len(data), state='uploaded',
                    uploader=self.bot)

    def api(self, path, *args):
        if path == 'git/refs':
            self.assertIn('ref=refs/tags/v' + V, args)
            self.assertIn('sha=' + SHA, args)
            if getattr(self, 'lost_tag', False):
                raise subprocess.CalledProcessError(1, 'gh')
            return {}
        if path == 'git/ref/tags/v' + V:
            return {'object': dict(type='commit', sha=self.tag)}
        if path == 'git/ref/heads/main':
            return {'object': dict(type='commit', sha=self.main)}
        if path == 'releases?per_page=100':
            self.assertEqual(args, ('--paginate', '--slurp'))
            return self.pages.pop(0) if self.pages else self.listings
        if path == 'releases':
            self.created += 1
            self.assertIn('draft=true', args)
            self.assertIn('target_commitish=' + SHA, args)
            if getattr(self, 'lost_create', False):
                raise subprocess.CalledProcessError(1, 'gh')
            return self.release.copy()
        self.assertEqual(path, 'releases/42')
        if args:
            self.assertIn('PATCH', args)
            self.assertIn('draft=false', args)
            self.assertEqual(len(self.release['assets']), 3)
            self.patched += 1
            self.release['draft'] = False
            if getattr(self, 'lost_edit', False):
                raise subprocess.CalledProcessError(1, 'gh')
        else:
            self.reads += 1
            if self.reads == 1 and getattr(self, 'miss', False):
                raise subprocess.CalledProcessError(1, 'gh')
        return self.release.copy()

    def upload(self, release_id, name, data):
        self.assertEqual(release_id, 42)
        self.assertEqual(self.bundle[name], data)
        self.uploads.append(name)
        self.release['assets'].append(self.asset(name))
        if getattr(self, 'lost_upload', False):
            raise OSError('response lost')

    def run_publish(self):
        publish.publish(V, SHA, {'v' + V: SHA})

    def test_published_rerun_does_not_edit_release(self):
        self.release.update(target_commitish='main', draft=False,
                            assets=[self.asset(name) for name in self.bundle])
        self.run_publish()
        self.assertEqual((self.created, self.patched, self.uploads), (0, 0, []))

    def test_creation_uses_response_id_when_list_never_updates(self):
        self.listings = [[]]
        self.miss = True
        publish.publish(V, SHA, {})
        self.assertEqual((self.created, self.patched), (1, 1))
        self.assertCountEqual(self.uploads, self.bundle)
        self.assertGreaterEqual(self.reads, 3)

    def test_paginated_partial_draft_and_idempotent_rerun(self):
        self.listings = [[dict(tag_name='v2.0.0')], [self.release]]
        self.release['assets'] = [self.asset(MANIFEST)]
        self.run_publish()
        self.run_publish()
        self.assertEqual((self.created, self.patched), (0, 1))
        self.assertCountEqual(self.uploads, self.bundle.keys() - {MANIFEST})

    def test_lost_create_and_upload_responses_reconcile_by_id(self):
        self.lost_tag = self.lost_create = self.lost_upload = self.lost_edit = True
        self.pages = [[[]]] * 4
        publish.publish(V, SHA, {})
        self.assertEqual((self.created, self.patched), (1, 1))
        self.assertCountEqual(self.uploads, self.bundle)

    def test_temporarily_missing_draft_does_not_create_a_second_release(self):
        self.pages = [[[]], [[]]]
        self.run_publish()
        self.assertEqual((self.created, self.patched), (0, 1))

    def test_unconfirmed_upload_and_late_conflict_never_publish(self):
        with patch.object(publish, 'upload', side_effect=OSError()) as send, self.assertRaises(ValueError):
            self.run_publish()
        send.assert_called_once()
        self.pages = [self.listings, [[self.release | dict(id=77)]]]
        with self.assertRaises(ValueError):
            self.run_publish()
        self.assertEqual(self.patched, 0)

    def test_ambiguous_or_untrusted_draft_is_never_used(self):
        for change in (dict(author=dict(login='other', id=1)), dict(target_commitish='b' * 40),
                       dict(body='other commit'), dict(prerelease=True), dict(id='42'), dict(name='other')):
            with patch.dict(self.release, change), self.assertRaises(ValueError):
                self.run_publish()
        self.listings = [[self.release], [self.release | dict(id=43)]]
        with self.assertRaises(ValueError):
            self.run_publish()
        self.assertEqual((self.created, self.patched, self.uploads), (0, 0, []))

    def test_wrong_asset_or_partial_public_release_refused(self):
        entry = self.asset(MANIFEST)
        for bad in ([entry, entry], [entry | dict(digest='sha256:' + '0' * 64)],
                    [entry | dict(name='unexpected')], [entry | dict(uploader=dict(login='other', id=1))]):
            with patch.dict(self.release, assets=bad), self.assertRaises(ValueError):
                self.run_publish()
        self.release.update(draft=False, assets=[entry])
        with self.assertRaises(ValueError):
            self.run_publish()
        self.assertEqual((self.created, self.patched, self.uploads), (0, 0, []))

    def test_main_or_tag_moves_before_publication(self):
        for attr in ('main', 'tag'):
            self.release['assets'] = []
            with patch.object(self, attr, SHA):
                def move(*args):
                    self.upload(*args)
                    setattr(self, attr, 'b' * 40)
                with patch.object(publish, 'upload', side_effect=move), self.assertRaises(ValueError):
                    self.run_publish()
        self.assertEqual(self.patched, 0)


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lock = self.root / 'shared.lock'
        self.lock.touch()
        # Test uid/group differ from the privileged tmpfiles owner.
        self.enterContext(patch('deploy.host.shared_owner'))
        (self.root / 'releases').mkdir()
        self.data = self.root / 'external.sqlite3'
        self.data.write_bytes(b'old')
        self.source = Mock()
        self.source.fetch.side_effect = files
        self.host = Mock()
        self.report = Mock()
        self.deployment = Deployment(self.source, self.host, root=self.root, lock=self.lock, report=self.report)
        self.source.head.return_value = (V, SHA)
        self.deployment.run(bootstrap=True)
        self.host.reset_mock()
        self.report.reset_mock()
        self.target(1)

    def target(self, patch_number):
        self.source.head.return_value = (f'3.0.{patch_number}', f'{patch_number:040x}')

    def current(self):
        return self.deployment.current.resolve(strict=True).name

    def test_shared_lock_excludes_and_dry_run_does_not_mutate(self):
        with exclusive(self.lock), self.assertRaises(BlockingIOError):
            self.deployment.run()
        self.assertEqual(self.deployment.run(dry=True), 'verified')
        self.assertEqual(self.current(), V)
        self.assertFalse(self.host.mock_calls)
        self.report.assert_not_called()

    def test_backup_failure_preserves_service(self):
        self.host.backup.side_effect = RuntimeError('private detail')
        with self.assertRaises(RuntimeError):
            self.deployment.run()
        self.host.stop.assert_not_called()
        self.assertEqual(self.current(), V)
        self.assertFalse(self.deployment.drain.exists())
        self.report.assert_called_once_with('failed', '3.0.1')

    def test_failed_start_or_acceptance_rolls_back_and_preserves_new_writes(self):
        def wait(version, record, draining):
            if version == '3.0.1':
                self.data.write_bytes(b'new')
                raise RuntimeError('bad startup')
        self.host.wait.side_effect = wait
        with self.assertRaises(RuntimeError):
            self.deployment.run()
        self.assertEqual(self.current(), V)
        self.assertEqual(self.data.read_bytes(), b'new')
        self.assertEqual(self.host.wait.call_args.args[0], V)
        self.report.assert_any_call('rolled_back', '3.0.1')
        self.assertEqual(self.deployment.run(), 'skip')

    def test_start_failure_and_interrupted_recovery(self):
        self.host.start.side_effect = [RuntimeError(), RuntimeError(), None]
        with self.assertRaises(RuntimeError):
            self.deployment.run()
        self.assertTrue(self.deployment.drain.exists())
        self.deployment.run()
        self.assertEqual(self.current(), V)
        self.assertFalse(self.deployment.drain.exists())
        self.assertEqual(self.deployment.run(), 'skip')

    def test_stale_during_backup(self):
        self.source.head.side_effect = [self.source.head.return_value, None]
        self.assertEqual(self.deployment.run(), 'stale')
        self.host.stop.assert_not_called()
        self.assertEqual(self.current(), V)

    def test_retention_and_manual_rollback_reject_expired_and_tampered(self):
        for index in range(1, 9):
            self.target(index)
            self.deployment.run()
        self.assertEqual({p.name for p in self.deployment.releases.iterdir()}, {f'3.0.{i}' for i in range(3, 9)})
        self.report.assert_called_with('deployed', '3.0.8')
        self.deployment.run(rollback='3.0.5')
        self.assertEqual(self.current(), '3.0.5')
        self.report.assert_called_with('manual_rollback', '3.0.5')
        self.assertEqual(self.deployment.run(), 'skip')
        self.target(2)
        self.assertEqual(self.deployment.run(), 'skip')
        (self.deployment.path('3.0.8') / BUILD).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            self.deployment.run(rollback='3.0.8')
        self.assertEqual(self.current(), '3.0.5')
        self.assertEqual(self.data.read_bytes(), b'old')

    def test_offline_failure_has_fixed_non_sensitive_payload(self):
        self.source.head.side_effect = OSError('private details')
        with self.assertRaises(OSError):
            self.deployment.run()
        self.report.assert_called_once_with('failed', 'unknown')
        self.host.stop.assert_not_called()
        self.report.reset_mock()
        with self.assertRaises(OSError):
            self.deployment.run(dry=True)
        self.report.assert_not_called()

    def test_retry_requires_same_failed_version_and_commit_and_new_backup(self):
        target = '3.0.1'
        self.host.start.side_effect = [RuntimeError('startup'), None]
        with self.assertRaises(RuntimeError):
            self.deployment.run()
        self.host.start.side_effect = None
        self.host.reset_mock()
        self.source.fetch.reset_mock()
        self.assertEqual(self.deployment.run(), 'skip')
        with self.assertRaises(ValueError):
            self.deployment.run(retry='3.0.2')
        self.source.head.return_value = (target, 'c' * 40)
        with self.assertRaises(ValueError):
            self.deployment.run(retry=target)
        self.source.fetch.assert_not_called()
        self.host.stop.assert_not_called()
        self.target(1)
        self.host.backup.side_effect = RuntimeError('unavailable')
        with self.assertRaises(RuntimeError):
            self.deployment.run(retry=target)
        self.host.stop.assert_not_called()
        self.assertEqual(self.deployment.run(), 'skip')
        self.host.backup.side_effect = None
        self.assertEqual(self.deployment.run(retry=target), 'deployed')
        self.assertEqual(self.current(), target)
        self.assertEqual(self.source.fetch.call_count, 2)
        self.assertEqual(self.host.backup.call_count, 3)
        self.assertNotIn(target, self.deployment.state['failed'])
        with self.assertRaises(ValueError):
            self.deployment.run(retry=target)

    def test_enabled_account_offline_rolls_back_and_disabled_is_exempt(self):
        runtime = Runtime(Settings())
        runtime.store, runtime.gateway, runtime.engine, runtime.qr = Mock(), Mock(), Mock(), Mock()
        runtime.engine.idle, runtime.qr.busy = True, False
        account = dict(enabled=True, status='online', id='fixture')
        runtime.store.list_accounts.return_value = [account, dict(enabled=False, status='offline')]
        runtime.gateway.is_connected.return_value = False
        self.assertFalse(runtime.health()['ready'])
        runtime.gateway.is_connected.return_value = True
        self.assertTrue(runtime.health()['ready'])
        with patch.dict(account, status='offline'):
            self.assertFalse(runtime.health()['ready'])
        runtime.settings = Settings(control_bot_token='fixture')
        self.assertFalse(runtime.health()['ready'])
        runtime.control_bot = Mock(online=True)
        self.assertTrue(runtime.health()['ready'])

        def wait(version, record, draining):
            if version != '3.0.1':
                return
            runtime.gateway.is_connected.return_value = False
            response = runtime.health() | dict(status='ok', version=version, commit=record['commit'],
                                              draining=draining, mode='live')
            with patch('deploy.host.systemctl'), patch('deploy.host.get', return_value=encode(response)):
                Host().wait(version, record, draining=draining, seconds=0)

        self.host.wait.side_effect = wait
        with self.assertRaisesRegex(RuntimeError, '验收失败'):
            self.deployment.run()
        self.assertEqual(self.current(), V)
        self.report.assert_any_call('rolled_back', '3.0.1')
        self.assertEqual(self.deployment.run(), 'skip')

    def test_unit_allowlist_and_health(self):
        with self.assertRaises(ValueError):
            systemctl('start', 'other.service')
        report = dict(mode='live', version=V, commit=SHA, ready=True, idle=True, status='ok', draining=True)
        record = self.deployment.state['known'][V]
        with patch('deploy.host.systemctl'), patch('deploy.host.get', return_value=encode(report)):
            for invalid in (dict(mode='demo'), dict(ready=False), dict(idle=False),
                            dict(commit='b' * 40), dict(version='3.0.1'), dict()):
                with patch('deploy.host.get', return_value=encode(report | invalid)), self.assertRaises(RuntimeError):
                    Host().wait(V, record, draining=True, seconds=0)


class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_drain_blocks_new_api_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / 'drain'
            async with TestClient(TestServer(create_app(Settings(data_dir=root, drain_file=marker)))) as client:
                marker.touch()
                self.assertEqual((await client.post('/api/auth/demo')).status, 503)
                status = await (await client.get('/api/health')).json()
                self.assertTrue(status['draining'] and status['idle'])
                marker.unlink()
                self.assertEqual((await client.post('/api/auth/demo')).status, 200)

    async def test_readonly_preflight_and_bot_wal_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live = root / 'live'
            live.mkdir()
            (live / '.instance.lock').touch()
            store = Store(live / 'app.sqlite3', mode='live')
            store.close()
            settings = Settings(data_dir=live, mode='live', control_bot_token='fixture')
            with self.assertRaises(ValueError):
                check(settings)
            bot = sqlite3.connect(live / 'control-bot.session')
            self.addCleanup(bot.close)
            bot.execute('PRAGMA journal_mode=WAL')
            bot.execute('CREATE TABLE sessions (auth_key BLOB)')
            bot.execute("INSERT INTO sessions VALUES (x'1234')")
            bot.commit()
            check(settings)
            create_snapshot(live, root / 'snapshot')
            restore_snapshot(root / 'snapshot', root / 'restored')
            copy = sqlite3.connect(root / 'restored/control-bot.session')
            self.addCleanup(copy.close)
            self.assertEqual(copy.execute('SELECT * FROM sessions').fetchone(), (b'\x12\x34',))
            conn = sqlite3.connect(live / 'app.sqlite3')
            conn.execute('PRAGMA user_version=3')
            conn.close()
            with self.assertRaises(ValueError):
                check(settings)
