#!/usr/bin/env python3
"""Installed-ZIP optionality proof, with a verified real 3.1.0 baseline. No provider I/O."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import zipfile

from verify_v3_release import verified, verify
from v3_package_helpers import isolated_env, run_python


def check(candidate, baseline):
    candidate, baseline = Path(candidate).expanduser().resolve(), Path(baseline).expanduser().resolve()
    new, old = verified(candidate), verified(baseline)
    if old['version'] != '3.1.0':
        raise ValueError('This regression requires the released 3.1.0 baseline')
    lifecycle = verify(candidate, baseline)  # Same bytes: install, update, rollback, interrupted recovery.
    checks = []
    with tempfile.TemporaryDirectory(prefix='beyin-jev-package-') as tmp:
        root = Path(tmp)
        for name, package in (('old', baseline), ('new', candidate)):
            with zipfile.ZipFile(package) as archive:
                archive.extractall(root / name)
        env = isolated_env(root / 'home')  # Deliberately no TypeSafe key or inherited provider environment.
        env['TYPESAFE_ENV_FILE'] = str(root / 'must-not-read.env')

        def install(vault_name, state_name, package='old', settings=env):
            vault = root / vault_name
            vault.mkdir()
            state = root / state_name
            script = root / package / 'scripts/install_v3.py'
            result = run_python(script, ['--vault', vault, '--state', state], root, settings)
            assert result.returncode == 0, result.stderr

            def cli(*args, payload=None, refused=None):
                response = run_python(vault / 'beyin.py', args, root, settings, payload)
                if refused:
                    assert response.returncode == 1, response.stderr
                    assert json.loads(response.stderr)['message'] == refused, response.stderr
                    return
                assert response.returncode == 0, response.stderr
                return json.loads(response.stdout)

            return state, cli

        for saved in ('off', 'shadow', 'on'):
            state, cli = install('Installed ' + saved, 'state-' + saved)
            path = state / 'jev.json'
            cli('jev', saved, '--disable', 'auto_context')
            config = json.loads(path.read_text(encoding='utf-8'))
            config.update(model='jev-1.13.0', rubric_version='installed-proof', timeout=1)
            path.write_text(json.dumps(config), encoding='utf-8')
            original = path.read_bytes()
            assert cli('update', '--package', candidate)['status'] == 'updated'
            assert path.read_bytes() == original
            status = cli('jev', 'status')
            assert status['mode'] == saved and not status['automatic_model_calls']
            cli('jev', 'off')
            disabled = path.read_bytes()
            status = cli('jev', 'status')
            assert status['mode'] == 'off' and not status['key_checked']
            cli('note-create', '--file', '-', payload=dict(source='notes/proof.md',
                text='Quartz kararı kesinleşti.', metadata=dict(id='proof', kind='fact', project='demo',
                aliases=['proof-alias'], remote_allowed=False)))
            found = cli('context', 'proof-alias', '--project', 'demo')
            record = next(r for r in found['records'] if r['id'] == 'proof')
            assert record['remote_allowed'] is False
            proposal = dict(status='proposed', project='demo', claim='Quartz kararı kesinleşti.', evidence=[dict(
                record_id='proof', source_sha256=record['source_sha256'], quote='Quartz kararı kesinleşti.')])
            verdict = cli('jev-memory', '--project', 'demo', '--file', '-', payload=proposal)
            assert verdict['mechanical_verified'] and verdict['diagnostics'] == ['semantic_off']
            assert not any(verdict[k] for k in ('approved', 'memory_written', 'task_created', 'task_completed'))
            assert not (state / '.cache/jev').exists()
            assert cli('rollback')['status'] == 'rolled_back'
            assert path.read_bytes() == disabled
            assert cli('jev', 'status')['mode'] == 'off'
            assert cli('update', '--package', candidate)['status'] == 'updated'
            assert cli('jev', 'status')['mode'] == 'off'
            assert path.read_bytes() == disabled
            checks.append(dict(initial_mode=saved, mode_after_upgrade=saved, mode_after_disable_rollback_update='off',
                               advanced_config_preserved=True, installed_memory_command=True,
                               markdown_alias_policy_roundtrip=True, provider_cache_created=False))
        # A rolled-back client must disable an unknown provider, even with a TypeSafe key.
        marker = 'MARKER-NOT-A-REAL-KEY'
        for provider, mode in (('laya', 'shadow'), ('openrouter', 'on')):
            settings = dict(env, TYPESAFE_API_KEY=marker)
            state, cli = install('Installed ' + provider, 'state-' + provider, settings=settings)
            path = state / 'jev.json'
            assert cli('update', '--package', candidate)['status'] == 'updated'
            chosen = cli('jev', mode, '--provider', provider, '--disable', 'auto_context')
            assert chosen['provider'] == provider and chosen['config_valid'] and chosen['mode'] == mode
            configured = path.read_bytes()
            fields = set(json.loads(configured)[provider])
            if provider == 'laya':
                assert 'warning' not in chosen and chosen['shadow_only'] is True
                assert chosen['laya']['base_url'].startswith('http://127.0.0.1:')
                assert chosen['laya']['model'] == 'multilingual' and fields == {'base_url', 'model'}
                refusal = 'laya_shadow_only'
                cli('jev', 'on', refused=refusal)
                text = 'Laya geri alma kaniti.'
                details = dict(on_refused=refusal)
            else:
                assert chosen['key_variable'] == 'OPENROUTER_API_KEY' and not chosen['key_present']
                assert 'OPENROUTER_API_KEY' in chosen['warning']
                assert chosen['openrouter']['model'] == 'typesafe/jev-1.14-20261014'
                assert chosen['calibration'] == 'measured' and fields == {'model'}
                refusal = 'openrouter_model_invalid'
                cli('jev', 'on', '--model', 'english', refused=refusal)
                text = 'OpenRouter geri alma kaniti.'
                details = dict(invalid_model_refused=refusal, missing_key_degraded='credentials_missing')
            assert path.read_bytes() == configured
            if provider == 'openrouter':
                probe = cli('jev', 'status', '--check')
                assert probe['server']['reason'] == 'not_applicable'

            ident = provider + '-proof'
            alias = ident + '-alias'
            metadata = dict(id=ident, kind='fact', project='demo', aliases=[alias])
            cli('note-create', '--file', '-', payload=dict(source=f'notes/{ident}.md', text=text, metadata=metadata))
            assert cli('rollback')['status'] == 'rolled_back'
            assert path.read_bytes() == configured
            status = cli('jev', 'status')
            assert status['config_valid'] is False and status['mode'] == 'off' and not status['automatic_model_calls']
            query = ('context', alias, '--project', 'demo', '--jev')
            found = cli(*query)
            assert found['jev']['mode'] == 'off' and found['jev']['diagnostics'] == ['config_invalid']
            assert [r['id'] for r in found['records']] == [ident]
            cache = state / '.cache/jev'
            log = state / 'jev-calls.jsonl'
            assert not cache.exists() and not log.exists()
            assert cli('update', '--package', candidate)['status'] == 'updated'
            restored = cli('jev', 'status')
            assert restored['config_valid'] and restored['provider'] == provider and restored['mode'] == mode
            if provider == 'openrouter':
                degraded = cli(*query)
                assert degraded['jev']['degraded'] is True and 'credentials_missing' in degraded['jev']['diagnostics']
                assert [r['id'] for r in degraded['records']] == [ident]
                assert not cache.exists() or not any(cache.glob('*.json'))
                raw = log.read_text(encoding='utf-8')
                rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
                assert len(rows) == 1 and rows[0]['provider'] == provider and rows[0]['code'] == 'credentials_missing'
                assert rows[0]['network_requests'] == 0 and marker not in raw
            back = cli('jev', 'off', '--provider', 'typesafe')
            assert back['provider'] == 'typesafe' and provider in json.loads(path.read_text(encoding='utf-8'))
            checks.append(dict(initial_mode=mode, provider=provider, **details, mode_after_rollback='off',
                               config_valid_after_rollback=False, provider_cache_created=False,
                               restored_after_update=True))

        state, cli = install('Clean', 'clean-state', 'new')
        status = cli('jev', 'status')
        assert status['mode'] == 'off' and not status['key_checked'] and not status['automatic_model_calls']
        assert not (state / '.cache/jev').exists()
    return dict(status='passed', platform=sys.platform, python=sys.version.split()[0],
                baseline_version=old['version'], candidate_version=new['version'],
                baseline_sha256=hashlib.sha256(baseline.read_bytes()).hexdigest(),
                candidate_sha256=hashlib.sha256(candidate.read_bytes()).hexdigest(),
                lifecycle=lifecycle, saved_mode_checks=checks, clean_install_default='off',
                live_provider_calls=0, desktop_cold_session='not_run')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, required=True)
    parser.add_argument('--baseline', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(check(args.package, args.baseline), indent=2))
