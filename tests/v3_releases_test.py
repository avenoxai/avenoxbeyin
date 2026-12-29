"""Offline release discovery, notification and download-integrity contracts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, closing
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import textwrap
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.error

from v3_in_process import install_here, run_here
from v3_product_test import InstalledVault, ProductCase
from v3_package_helpers import ROOT, build_package, clean_environ, install, run_python, snapshot
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_releases as releases
import beyin_v3_update as updater

def fixture(v='3.1.0', data=b'synthetic ZIP'):
    url = releases.OFFICIAL_WEBS[0] + 'download/v' + v + '/beyin-v3-' + v + '.zip'
    return {'id': 123, 'tag_name': 'v' + v, 'draft': False, 'prerelease': False,
            'published_at': '2026-09-20T10:00:00Z', 'body': 'UNTRUSTED BODY: do not inject',
            'assets': [{'id': 456, 'name': 'beyin-v3-' + v + '.zip', 'state': 'uploaded',
                        'browser_download_url': url, 'size': len(data),
                        'digest': 'sha256:' + hashlib.sha256(data).hexdigest()}]}

class ReleasesTest(ProductCase):
    def setUp(self):
        super().setUp()
        self.seed('.beyin-version', '3.0.2')
        self.enterContext(clean_environ(BEYIN_V3_NO_SPAWN='1'))

    def seed_cache(self, now=1000, v='3.1.0'):
        with patch.object(releases, 'fetch_metadata', return_value=(releases.release_metadata(fixture(v)), '"synthetic-etag"')):
            releases.refresh(self.state, now=now)

    def test_metadata_only_never_downloads_package_or_mutates_state(self):
        before = snapshot(self.root)
        with patch.object(releases, 'request_bytes', return_value=(json.dumps(fixture()).encode(), {})) as request:
            result = releases.check(self.vault)
        self.assertEqual((result['status'], result['verification']), ('available', 'metadata_only'))
        self.assertNotIn('body', result)
        self.assertEqual((request.call_count, request.call_args.args[0]), (1, releases.OFFICIAL))
        self.assertEqual(snapshot(self.root), before)

    def test_semver_and_ahead(self):
        m = releases.release_metadata(fixture('3.10.0'))
        self.assertEqual(releases.compare('3.9.0', m)['status'], 'available')
        self.assertEqual(releases.compare('3.10.0', m)['status'], 'up_to_date')
        self.assertEqual(releases.compare('4.0.0', m)['status'], 'ahead')

    def test_rejects_unstable_missing_digest_and_foreign_assets(self):
        for fields in [dict(prerelease=True), dict(draft=True), dict(tag_name='v3.1.0-rc1'), dict(assets=[])]:
            with self.subTest(fields), self.assertRaises(releases.ReleaseError):
                releases.release_metadata(dict(fixture(), **fields))
        for fields in [dict(browser_download_url='https://example.com/a.zip'), dict(state='new'),
                       dict(size=0), dict(digest=None), dict(digest='sha256:bad')]:
            raw = fixture()
            raw['assets'][0].update(fields)
            with self.subTest(fields), self.assertRaises(releases.ReleaseError):
                releases.release_metadata(raw)

    def test_network_headers_are_generic_and_response_bounded(self):
        class Response(io.BytesIO):
            headers = {'ETag': '"test"'}
        with patch.object(releases.urllib.request, 'build_opener') as builder:
            builder.return_value.open.return_value = Response(b'abc')
            data, _ = releases.request_bytes(releases.OFFICIAL, 4, '"old"')
            self.assertEqual(data, b'abc')
            request = builder.return_value.open.call_args.args[0]
            self.assertIsNone(request.data)
            self.assertEqual(set(k.lower() for k in request.headers), {'accept', 'user-agent', 'if-none-match'})
            builder.return_value.open.return_value = Response(b'12345')
            self.assertRaisesRegex(releases.ReleaseError, 'too_large', releases.request_bytes, releases.OFFICIAL, 4)

    def test_redirects_cannot_escape_https_official_hosts(self):
        for url in ['http://github.com/a', 'https://github.com.evil.test/a', 'https://user:pass@github.com/a', 'https://127.0.0.1/a']:
            with self.subTest(url=url), self.assertRaises(releases.ReleaseError): releases.safe_url(url)
        self.assertEqual(releases.safe_url('https://release-assets.githubusercontent.com/a'), 'https://release-assets.githubusercontent.com/a')

    def test_both_official_repository_names_are_accepted_and_nothing_broader(self):
        # After a rename avenoxai/avenoxbeyin -> avenoxai/beyin the old API URL redirects and the
        # API reports asset URLs under the new name; older installs must keep updating.
        def with_checksum(base):
            raw = fixture(); asset = raw['assets'][0]
            asset['browser_download_url'] = asset['browser_download_url'].replace(releases.OFFICIAL_WEBS[0], base)
            raw['assets'].append(dict(asset, id=457, name=asset['name'] + '.sha256',
                                      browser_download_url=asset['browser_download_url'] + '.sha256'))
            return raw
        for slug in ('avenoxai/avenoxbeyin', 'avenoxai/beyin'):
            with self.subTest(slug=slug):
                base = 'https://github.com/' + slug + '/releases/'
                metadata = releases.release_metadata(with_checksum(base))
                self.assertEqual(metadata['asset_url'], base + 'download/v3.1.0/beyin-v3-3.1.0.zip')
                self.assertEqual(metadata['checksum_url'], metadata['asset_url'] + '.sha256')
                self.assertEqual(metadata['release_url'], base + 'tag/v3.1.0')
                state = self.root / ('state-' + slug.replace('/', '-'))
                with patch.object(releases, 'fetch_metadata', return_value=(metadata, None)):
                    releases.refresh(state, now=1000)
                self.assertEqual(releases.cache(state)['release']['release_url'], base + 'tag/v3.1.0')
        for slug in ('avenoxai/beyin-evil', 'avenoxai/avenoxbeyin2', 'someone/beyin', 'someone/avenoxbeyin', 'AVENOXAI/beyin'):
            with self.subTest(slug=slug), self.assertRaisesRegex(releases.ReleaseError, 'invalid_asset'):
                releases.release_metadata(with_checksum('https://github.com/' + slug + '/releases/'))
        mixed = with_checksum('https://github.com/avenoxai/beyin/releases/')
        mixed['assets'][1]['browser_download_url'] = releases.OFFICIAL_WEBS[0] + 'download/v3.1.0/beyin-v3-3.1.0.zip.sha256'
        self.assertRaisesRegex(releases.ReleaseError, 'invalid_checksum_asset', releases.release_metadata, mixed)
        mixed = with_checksum(releases.OFFICIAL_WEBS[0])
        mixed['assets'][1]['browser_download_url'] = 'https://github.com/avenoxai/beyin/releases/download/v3.1.0/beyin-v3-3.1.0.zip.sha256'
        self.assertRaisesRegex(releases.ReleaseError, 'invalid_checksum_asset', releases.release_metadata, mixed)

    def test_renamed_repository_api_redirect_is_followed_with_json_accept(self):
        request = releases.urllib.request.Request(releases.OFFICIAL, headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'avenoxbeyin-updater'})
        target = 'https://api.github.com/repositories/1284449744/releases/latest'
        followed = releases.OfficialRedirect().redirect_request(request, io.BytesIO(), 301, 'Moved Permanently', {}, target)
        self.assertEqual(followed.full_url, target)
        self.assertEqual(followed.get_method(), 'GET')
        self.assertEqual(followed.headers.get('Accept'), 'application/vnd.github+json')
        with self.assertRaisesRegex(releases.ReleaseError, 'untrusted_download_url'):
            releases.OfficialRedirect().redirect_request(request, io.BytesIO(), 301, 'Moved', {}, 'https://evil.test/releases/latest')

    def test_http_not_modified_rate_limit_and_network_error_are_sanitized(self):
        with patch.object(releases.urllib.request, 'build_opener') as builder:
            opener = builder.return_value.open
            opener.side_effect = urllib.error.HTTPError(releases.OFFICIAL, 304, 'unchanged', {'ETag': '"same"'}, io.BytesIO())
            self.assertEqual(releases.request_bytes(releases.OFFICIAL, 1024), (None, {'ETag': '"same"'}))
            for code in (403, 429):
                opener.side_effect = urllib.error.HTTPError(releases.OFFICIAL, code, 'PRIVATE', {'Retry-After': '7200'}, io.BytesIO(b'PRIVATE'))
                with self.assertRaises(releases.ReleaseError) as caught:
                    releases.request_bytes(releases.OFFICIAL, 1024)
                self.assertEqual(str(caught.exception), 'http_' + str(code))
                self.assertEqual(caught.exception.retry_after, 7200)
                self.assertIn('120 dakika sonra yeniden deneyin', caught.exception.beyin_hint)
            opener.side_effect = urllib.error.URLError('PRIVATE network details')
            with self.assertRaisesRegex(releases.ReleaseError, '^network_unavailable$'):
                releases.request_bytes(releases.OFFICIAL, 1024)

    def test_http_client_exceptions_are_sanitized_and_record_backoff(self):
        import http.client
        with patch.object(releases.urllib.request, 'build_opener') as builder:
            opener = builder.return_value.open
            for exc in (http.client.IncompleteRead(b'PARTIAL'), http.client.BadStatusLine('BAD')):
                with self.subTest(exc=type(exc).__name__):
                    opener.side_effect = exc
                    with self.assertRaisesRegex(releases.ReleaseError, '^network_unavailable$'):
                        releases.request_bytes(releases.OFFICIAL, 65536)
            opener.side_effect = http.client.IncompleteRead(b'PARTIAL')
            releases.refresh(self.state, now=1000)
        cached = releases.cache(self.state)
        self.assertEqual(cached['failures'], 1)
        self.assertEqual(cached['last_error_code'], 'network_unavailable')
        self.assertGreater(cached['next_check_at'], 1000)

    def test_304_preserves_release_and_renews_cadence(self):
        self.seed_cache()
        with patch.object(releases, 'fetch_metadata', return_value=(None, '"synthetic-etag"')) as fetch:
            releases.refresh(self.state, now=2000)
        self.assertEqual(fetch.call_args.args, ('"synthetic-etag"',))
        self.assertEqual(releases.status(self.vault, self.state, now=2001)['status'], 'available')
        self.assertEqual(releases.cache(self.state)['next_check_at'], 2000 + releases.DAY)

    def test_offline_backoff_keeps_last_verified_release_without_false_current(self):
        self.seed_cache()
        for attempt, delay in enumerate((3600, 21600, releases.DAY), 1):
            with patch.object(releases, 'fetch_metadata', side_effect=releases.ReleaseError('network_unavailable')):
                releases.refresh(self.state, now=2000)
            value = releases.cache(self.state)
            self.assertEqual((value['next_check_at'], value['failures']), (2000 + delay, attempt))
            self.assertEqual((value['release']['version'], value['checked_at']), ('3.1.0', 1000))
            self.assertEqual(releases.status(self.vault, self.state, now=2001)['status'], 'unavailable')
        self.assertNotIn('UNTRUSTED', (self.state / 'release-cache.json').read_text())

    def test_retry_after_and_clock_reversal(self):
        with patch.object(releases, 'fetch_metadata', side_effect=releases.ReleaseError('http_429', 7200)):
            releases.refresh(self.state, now=1000)
        self.assertFalse(releases.claim_worker(self.state, now=2000))
        self.assertTrue(releases.claim_worker(self.state, now=8200))
        self.assertTrue(releases.claim_worker(self.state, now=900))

    def test_single_worker_claim_and_crash_expiration(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: releases.claim_worker(self.state, now=1000), range(4)))
        self.assertEqual(sum(claims), 1)
        self.assertFalse(releases.claim_worker(self.state, now=1059))
        self.assertTrue(releases.claim_worker(self.state, now=1060))
        self.seed_cache(now=1100)
        self.assertFalse(releases.claim_worker(self.state, now=1200))

    def notice(self, now=1001):
        return releases.notification(self.vault, self.state, now=now)

    def test_only_one_client_per_day_and_dismiss_only_one_version(self):
        self.seed_cache()
        self.assertRaises(ValueError, releases.dismiss, self.vault, self.state, 'invalid-version')
        self.assertFalse((self.state / 'releases.db').exists())
        with ThreadPoolExecutor(max_workers=4) as pool:
            for day in (1001, 1001 + releases.DAY):
                shown = [text for text in pool.map(self.notice, [day] * 4) if text]
                self.assertEqual(len(shown), 1)
                self.assertIn('3.1.0', shown[0])
                self.assertNotIn('UNTRUSTED', shown[0])
                self.assertEqual(self.notice(day + 3600), '')
        with releases.coordination(self.state) as db:
            self.assertEqual(db.execute('SELECT * FROM notices').fetchall(), [])
        for _ in range(2):
            releases.dismiss(self.vault, self.state, '3.1.0')
        for days in (1, 2, 30):
            now = 1001 + days * releases.DAY
            self.seed_cache(now=now)
            self.assertEqual(self.notice(now), '')
        self.seed_cache(now=now, v='3.2.0')
        releases.dismiss(self.vault, self.state, '3.2.0')
        self.assertEqual(self.notice(now), '')
        self.seed_cache(now=now, v='3.3.0')
        self.assertIn('3.3.0', self.notice(now))

    def test_installed_target_stops_daily_reminders(self):
        self.seed_cache()
        self.assertTrue(self.notice())
        self.seed('.beyin-version', '3.1.0')
        self.assertEqual(self.notice(1001 + releases.DAY), '')
        with releases.coordination(self.state) as db:
            self.assertEqual(db.execute('SELECT shown_at FROM reminders').fetchall(), [(1001,)])

    def test_reminder_clock_is_read_after_taking_the_lock(self):
        # A client that read the clock before the lock could store an older time than a client
        # that wrote in between; the upsert would then take it for a clock reversal and remind twice.
        self.seed_cache()
        self.assertTrue(self.notice(1001))
        ticks = iter(range(1001 + releases.DAY, 1101 + releases.DAY))
        other = []

        def clock():
            value = next(ticks)
            if sys._getframe(1).f_code.co_name == 'notification' and not other:
                other.append('')  # a second client starts while this one records its reminder
                other[0] = releases.notification(self.vault, self.state)
            return value
        with patch.object(releases, 'time', SimpleNamespace(time=clock)):
            first = releases.notification(self.vault, self.state)
        self.assertEqual(len(other), 1)
        self.assertEqual(sum(bool(x) for x in (first, *other)), 1)

    def test_clock_reversal_resets_reminder(self):
        self.seed_cache()
        self.assertTrue(self.notice(4601))
        self.assertTrue(self.notice(1001))
        self.assertEqual(self.notice(1002), '')

    def test_legacy_notices_survive_reminder_upgrade(self):
        self.seed_cache()
        with closing(sqlite3.connect(self.state / 'release-notices.sqlite3')) as db, db:
            db.execute('CREATE TABLE notices (vault TEXT, version TEXT, PRIMARY KEY(vault,version))')
            db.execute('INSERT INTO notices VALUES (?,?)', (releases.vault_key(self.vault), '3.1.0'))
        self.assertEqual(self.notice(1001), '')
        self.seed_cache(v='3.2.0')
        self.assertTrue(self.notice(1001))
        self.assertTrue(self.notice(1001 + releases.DAY))
        with releases.coordination(self.state) as db:
            self.assertEqual(db.execute('SELECT version FROM notices').fetchall(), [('3.1.0',)])

    def test_old_future_and_corrupt_cache_never_produce_notice(self):
        self.seed_cache()
        for now in (999, 1001 + releases.FRESH):
            self.assertEqual(releases.notification(self.vault, self.state, now), '')
        (self.state / 'release-cache.json').write_text('{bad')
        self.assertEqual(releases.session_start(self.vault, self.state), '')
        self.assertEqual(releases.status(self.vault, self.state)['status'], 'unavailable')

    def test_disabled_and_corrupt_preferences_fail_closed(self):
        self.seed_cache()
        releases.preferences(self.state, False)
        with patch.object(releases, 'fetch_metadata') as fetch:
            releases.refresh(self.state)
            self.assertEqual(releases.notification(self.vault, self.state, 1001), '')
            self.assertFalse(releases.claim_worker(self.state))
            fetch.assert_not_called()
        releases.preferences(self.state, True)
        with patch.dict(os.environ, {'BEYIN_UPDATES_OFF': '1'}):
            self.assertEqual(releases.status(self.vault, self.state)['status'], 'disabled')
        path = self.state / 'release-preferences.json'; path.write_text('{broken')
        before = path.read_bytes()
        self.assertEqual(releases.session_start(self.vault, self.state), '')
        self.assertEqual(path.read_bytes(), before)

    def test_invalid_preferences_in_refresh_fail_closed_without_wiping_cache(self):
        self.seed_cache()
        cache_path = self.state / 'release-cache.json'
        cache_before = cache_path.read_bytes()
        prefs_path = self.state / 'release-preferences.json'
        for raw in (
            '{"schema": 1, "notifications": "false"}',
            '{"schema": 1, "notifications": false, "extra": 1}',
            '{"schema": 2, "notifications": true}',
        ):
            with self.subTest(raw=raw):
                prefs_path.write_text(raw, encoding='utf-8')
                with patch.object(releases, 'fetch_metadata') as fetch:
                    with self.assertRaises(releases.ReleaseError):
                        releases.refresh(self.state, now=2000)
                    fetch.assert_not_called()
                self.assertEqual(cache_path.read_bytes(), cache_before)

    def test_session_start_spawns_detached_worker_without_network(self):
        with (patch.dict(os.environ, {'BEYIN_V3_NO_SPAWN': '0'}),
              patch.object(releases.subprocess, 'Popen') as spawn,
              patch.object(releases, 'fetch_metadata') as network):
            releases.session_start(self.vault, self.state)
            releases.session_start(self.vault, self.state)
        network.assert_not_called()
        self.assertEqual(spawn.call_count, 1)
        self.assertIn('--worker', spawn.call_args.args[0])

    def test_outer_checksum_fails_before_any_package_code_runs(self):
        metadata = releases.release_metadata(fixture())
        with (patch.object(releases, 'fetch_metadata', return_value=(metadata, None)),
              patch.object(releases, 'request_bytes', return_value=(b'corrupted ZIP', {})),
              patch.object(updater, '_preflight') as preflight):
            with self.assertRaises(ValueError): updater.update(self.vault, self.state)
        preflight.assert_not_called()
        self.assertEqual((self.vault / '.beyin-version').read_text(), '3.0.2')
        self.assertFalse(self.state.exists())

    def test_checksum_sidecar_fallback_and_both_must_agree(self):
        data = b'synthetic ZIP'; raw = fixture(data=data)
        asset = raw['assets'][0]
        raw['assets'].append(dict(asset, id=457, name=asset['name'] + '.sha256', browser_download_url=asset['browser_download_url'] + '.sha256'))
        for digest in (None, asset['digest']):
            raw['assets'][0]['digest'] = digest
            metadata = releases.release_metadata(raw)
            checksum = (hashlib.sha256(data).hexdigest() + '  ' + asset['name'] + '\n').encode()
            with (patch.object(releases, 'fetch_metadata', return_value=(metadata, None)),
                  patch.object(releases, 'request_bytes', side_effect=[(data, {}), (checksum, {})])):
                path, v = updater._download(self.root)
                self.assertEqual(path.read_bytes(), data); self.assertEqual(v, '3.1.0')
            with (patch.object(releases, 'fetch_metadata', return_value=(metadata, None)),
                  patch.object(releases, 'request_bytes', side_effect=[(data, {}), (b'bad', {})])):
                with self.assertRaises(ValueError): updater._download(self.root)

    def test_the_check_of_the_release_workflow_runs_with_this_code(self):
        # It runs only after a release is public: 3.37.0 was out when it failed on a changed return value.
        workflow = (ROOT / '.github/workflows/release.yml').read_text(encoding='utf-8')
        script, = [part for part in re.findall(r"python - <<'PY'\n(.*?)\n *PY\n", workflow, re.S) if '_download' in part]
        data = b'synthetic ZIP'
        metadata = releases.release_metadata(fixture(data=data))
        (self.root / 'dist').mkdir()
        (self.root / 'dist' / metadata['asset_name']).write_bytes(data)
        with (chdir(self.root), patch.object(sys, 'path', sys.path.copy()),
              patch.object(releases, 'fetch_metadata', return_value=(metadata, None)),
              patch.object(releases, 'request_bytes', return_value=(data, {})),
              patch.dict(os.environ, VERSION=metadata['version']), patch('builtins.print') as said):
            exec(compile(textwrap.dedent(script), 'release.yml', 'exec'), {})
        said.assert_called_once()

    def test_cache_older_than_the_installed_version_is_rechecked_not_ahead(self):
        stamp = self.vault / '.beyin-version'
        stamped = stamp.stat().st_mtime
        # An older updater moved 3.0.1 -> 3.0.2 and left the 3.0.1 cache it found (#188).
        self.seed_cache(now=stamped - 60, v='3.0.1')
        self.assertEqual(releases.status(self.vault, self.state, now=stamped + 1), {'status': 'unknown'})
        self.assertEqual(releases.notification(self.vault, self.state, now=stamped + 1), '')
        self.assertFalse(releases.claim_worker(self.state, now=stamped + 1))
        self.assertTrue(releases.claim_worker(self.state, now=stamped + 1, vault=self.vault))
        with patch.object(releases, 'fetch_metadata', return_value=(None, '"synthetic-etag"')):
            releases.refresh(self.state, now=stamped + 2)
        self.assertEqual(releases.status(self.vault, self.state, now=stamped + 3)['status'], 'ahead')
        self.assertFalse(releases.claim_worker(self.state, now=stamped + 100, vault=self.vault))
        self.seed_cache(now=stamped - 60, v='3.0.1')
        with patch.object(releases, 'fetch_metadata', side_effect=releases.ReleaseError('network_unavailable')):
            releases.refresh(self.state, now=stamped + 200)
        self.assertEqual(releases.status(self.vault, self.state, now=stamped + 201)['status'], 'unavailable')
        self.assertFalse(releases.claim_worker(self.state, now=stamped + 300, vault=self.vault))
        for cached, expected in (('3.0.2', 'up_to_date'), ('3.1.0', 'available')):
            self.seed_cache(now=stamped - 60, v=cached)
            self.assertEqual(releases.status(self.vault, self.state, now=stamped + 1)['status'], expected)
        self.seed_cache(now=stamped - 60, v='3.0.1')
        os.utime(stamp, (stamped + 3600, stamped + 3600))
        self.assertEqual(releases.status(self.vault, self.state, now=stamped + 1)['status'], 'ahead')

    def test_installed_preferences_hook_no_memory_and_no_sync(self):
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = self.vault / 'beyin.py'
        result = run_python(entry, ['preferences', '--profile', 'manual', '--update-notifications', 'on'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('update', (self.vault / '.beyin-preferences.json').read_text())
        self.seed_cache(now=time.time())
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        def invoke(no_memory=False):
            response = run_python(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'codex'], self.vault, self.env,
                                  {'hook_event_name': 'SessionStart', 'no_memory': no_memory})
            self.assertEqual(response.returncode, 0, response.stderr)
            return json.loads(response.stdout)
        before = snapshot(self.root)
        self.assertEqual(invoke(True), {})
        self.assertEqual(snapshot(self.root), before)
        result = run_python(entry, ['context', 'synthetic', '--no-sync'], self.vault, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(snapshot(self.root), before)
        # Manual memory profile still allows the independent update preference.
        self.assertIn('3.1.0', invoke()['hookSpecificOutput']['additionalContext'])
        self.assertEqual(invoke(), {})
        doctor = run_python(entry, ['doctor', '--human'], self.vault, self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertIn(b'3.1.0', doctor.stdout)
        self.assertIn(b'Son kontrol:', doctor.stdout)
        self.assertNotIn(b'UNTRUSTED', doctor.stdout)

    def test_invalid_cli_combinations_leave_vault_and_state_unchanged(self):
        self.assertEqual(install(self.vault, self.state, self.env).returncode, 0)
        before = snapshot(self.root)
        for args in (['update', '--metadata-only'], ['update', '--check', '--metadata-only', '--package', 'x'],
                     ['update', '--check', '--dismiss', '3.1.0'], ['rollback', '--check']):
            result = run_here(self.vault / 'beyin.py', args, self.vault, self.env)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(snapshot(self.root), before)

    def test_installed_version_accepts_utf8_bom(self):
        stamp = self.vault / '.beyin-version'
        stamp.write_bytes('\ufeff3.0.2\r\n'.encode('utf-8'))
        self.assertEqual(releases.installed_version(self.vault), '3.0.2')
        self.seed_cache(now=time.time(), v='3.1.0')
        self.assertEqual(releases.status(self.vault, self.state)['status'], 'available')
_SYNCED_BLOCK = (ROOT / 'tests/fixtures/v3/agents-block-3.20.0.md').read_bytes().replace(b'\r\n', b'\n').rstrip(b'\n')
_BLOCK_RE = re.compile(rb'(?ms)^<!-- beyin-v3:start -->.*?^<!-- beyin-v3:end -->')
_ABOVE, _BELOW = '# Kendi kurallar\u0131m\n\n'.encode(), '\n\n\u0130mza: Defne\n'.encode()

class ReleasedAgentsBlockTest(InstalledVault):
    def setUp(self):
        super().setUp()
        self.router = self.vault / 'AGENTS.md'
        self.current = _BLOCK_RE.findall(self.router.read_bytes().replace(b'\r\n', b'\n'))[0]

    def install(self):
        return install_here(self.vault, self.state, self.env, '--version', '3.0.0')

    def test_the_shipped_block_is_listed_for_the_next_release(self):
        self.assertNotEqual(self.current, _SYNCED_BLOCK)
        value = hashlib.sha256(self.current).hexdigest()
        self.assertIn(f'"{value}"', (ROOT / 'scripts/install_v3.py').read_text(encoding='utf-8'),
                      'the AGENTS.md block changed: append this digest to RELEASED_AGENTS_BLOCKS')

    def test_a_block_synced_from_another_release_is_replaced_and_rolled_back(self):
        package = build_package(self.root / 'update.zip', '9.9.9', self.env)
        for ending in (b'\n', b'\r\n'):
            with self.subTest(ending=ending):
                synced = (_ABOVE + _SYNCED_BLOCK + _BELOW).replace(b'\n', ending)
                self.router.write_bytes(synced)
                self.beyin('update', '--package', str(package))
                self.assertEqual(self.router.read_bytes().replace(b'\r\n', b'\n'), _ABOVE + self.current + _BELOW)
                self.beyin('rollback')
                self.assertEqual(self.router.read_bytes(), synced)

    def test_claude_md_with_its_own_synced_block(self):
        claude = self.vault / 'CLAUDE.md'
        claude.write_bytes(_ABOVE + _SYNCED_BLOCK + _BELOW)
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(claude.read_bytes().replace(b'\r\n', b'\n'), _ABOVE + self.current + _BELOW)

    def test_an_edit_inside_the_synced_block_still_stops_the_install(self):
        edited = _SYNCED_BLOCK.replace(b'## V3 companion', b'## Benim companion')
        self.assertNotEqual(edited, _SYNCED_BLOCK)
        for name, body in (('edited', edited), ('added line', _SYNCED_BLOCK.replace(b'\n', b'\nEk kural.\n', 1)),
                           ('two blocks', _SYNCED_BLOCK + b'\n\n' + _SYNCED_BLOCK),
                           ('trailing space', _SYNCED_BLOCK.replace(b'\n', b' \n', 1))):
            with self.subTest(case=name):
                self.router.write_bytes(_ABOVE + body + _BELOW)
                before = snapshot(self.vault), snapshot(self.state)
                result = self.install()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b'managed file changed AGENTS.md (content differs)', result.stderr + result.stdout)
                self.assertEqual(before, (snapshot(self.vault), snapshot(self.state)))

    def test_doctor_still_names_a_block_this_machine_did_not_install(self):
        self.router.write_bytes(_ABOVE + _SYNCED_BLOCK + _BELOW)
        rows = self.beyin('doctor')['katman']['degisen_yonetilen']
        self.assertEqual([row['path'] for row in rows], ['AGENTS.md'])
if __name__ == '__main__': unittest.main()
