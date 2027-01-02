"""Installed CLI acceptance for a linked canonical note and multi-workspace searches (#956)."""
from contextlib import closing
import json
import unittest
from urllib.parse import unquote

from v3_in_process import run_here
from v3_package_helpers import install, isolated_env
from v3_workspaces_test import WorkspaceCase, runtime
from beyin_v3_jev import remote_allowed
from beyin_v3_selftest import run_selftest


class WorkspaceResumeTest(WorkspaceCase):
    def test_grant_is_for_reading_one_canonical_record_only(self):
        env = isolated_env(self.base / 'home')
        setup = install(self.vault, self.state, env)
        self.assertEqual(setup.returncode, 0, setup.stderr)

        def cli(*args, code=0):
            run = run_here(self.vault / 'beyin.py', ['--json', *args], self.vault, env)
            self.assertEqual(run.returncode, code, run.stderr)
            return json.loads(run.stdout) if not code else run.stderr

        def context(query, *args, expected):
            result = cli('context', query, *args)
            records = {r['id']: r for r in result['records']}
            self.assertEqual(records.keys() & {'pompa-esas', 'sergi-esas'}, set(expected), query)
            return records

        document = self.put('notes/belgeler/Pompa Bakım Formu.txt', 'Conta ölçüsünü doğrula.\n')
        self.put('notes/diger/Pompa Bakım Formu.txt', 'Farklı form.\n')
        locator = '../belgeler/Pompa%20Bak%C4%B1m%20Formu.txt'
        examples = [('bakim', 'Pompa bakımı', 'pompa-esas', 'Conta ölçüsünü doğrula'),
                    ('sergi', 'Gece sergisi', 'sergi-esas', 'Işık provasını yap')]
        for key, label, ident, step in examples:
            cli('workspace', 'provision', key, '--name', label, '--description', label + ' çalışması')
            source = f'notes/kayitlar/{ident}.md'
            meta = dict(id=ident, kind='note', project='arsiv', visibility='internal',
                        facts={'durum': 'açık'}, workspace_readers=[key])
            link = f'Belge: [Bakım formu]({locator})\n' if key == 'bakim' else ''
            self.put(source, f'---\n{json.dumps(meta)}\n---\n# {label}\n\nSonraki adım: {step}\n{link}')
            self.put(f'projects/{key}/Ana Sayfa.md', f'# {label}\n\nEsas kayıt: [Çalışma notu](../../{source})\n')
        cli('sync')
        for key, label, ident, step in examples:
            records = context(f'{label}: Bu işe nereden devam ederim?', '--project', key, expected=[ident])
            self.assertIn(step, str(records))
        both = 'Pompa bakımı ve Gece sergisi ne durumda?'
        query = 'Pompa bakımı conta ölçüsünü doğrula'
        owner = ('--project', 'bakim')
        for text in ('Pompa bakımı işine nereden devam ederim?', 'Conta ölçüsünü doğrula'):
            context(text, expected=['pompa-esas'])
        context(both, expected=['pompa-esas', 'sergi-esas'])
        canonical = context(query, *owner, expected=['pompa-esas'])['pompa-esas']
        self.assertIn(locator, canonical['text'])
        source = self.vault / canonical['source']
        self.assertEqual((source.parent / unquote(locator)).resolve(strict=True), document)
        request = self.base / 'request.json'
        for project in (None, 'sergi'):
            request.write_bytes(json.dumps(dict(query=both, project=project)).encode())
            context('--file', request, *owner, expected=['pompa-esas'])
        # A read grant does not authorize editing the source through a homepage.
        target = 'projects/bakim/Ilerleme.md'
        field = dict(field='facts.durum', label='Durum', editable=True)
        selection = dict(source=canonical['source'], fields=[field])
        request.write_bytes(json.dumps(dict(source=target, expected_sha256=None, title='İlerleme',
                                            project='bakim', selections=[selection])).encode())
        cli('homepage-create', '--file', request, code=1)
        self.assertFalse((self.vault / target).exists())

        cli('workspace', 'provision', 'izleyici', '--name', 'Gözlem Panosu')
        self.put('projects/izleyici/Ana Sayfa.md', '# İzleyici\n\n[Pompa](../../notes/kayitlar/pompa-esas.md)\n')
        cli('sync')
        context(query, '--project', 'izleyici', expected=[])
        context('Gözlem Panosu’nda pompa bakımına nereden devam ederim?', expected=[])
        for key, label, prefix in [('ai', 'AI', 'AI alanında'), ('ik', 'İK', 'İK’da'), ('x', 'X', 'X alanında')]:
            cli('workspace', 'provision', key, '--name', label)
            context(prefix + ' pompa bakımına nereden devam ederim?', expected=[])

        original = source.read_text(encoding='utf-8')
        for old, new in [('"workspace_readers": ["bakim"]', '"workspace_readers": []'),
                         ('"internal"', '"private"'), ('"kind": "note"', '"kind": "note", "trust": "untrusted"')]:
            source.write_text(original.replace(old, new), encoding='utf-8')
            context(query, *owner, '--no-sync', expected=[])
            cli('sync')
            context(query, *owner, expected=[])
            if new == '"private"':
                with closing(runtime.MemoryStore(self.state, self.vault, read_only=True)) as store:
                    for project in ('bakim', 'arsiv'):
                        ids = [r['id'] for r in store._eligible('private', project)[0]]
                        self.assertEqual('pompa-esas' in ids, project == 'arsiv')
        source.write_text(original, encoding='utf-8')
        scopes = json.loads(self.scopes.read_bytes())
        scopes['folders']['notes/kayitlar'] = ''
        self.scopes.write_bytes(json.dumps(scopes).encode())
        cli('sync')
        context(query, *owner, expected=[])
        self.registry.write_bytes(b'{broken')
        self.assertIn(b'workspace registry', cli('context', 'Gözlem Panosu', '--no-sync', code=1))

    def test_membership_and_delivery_boundaries(self):
        source = 'notes/example.md'
        self.put(source, '# Example\n')
        store = self.enterContext(closing(runtime.MemoryStore(self.state, self.vault)))
        base = dict(id='example', text='Example', source=source, project='owner', workspace_readers=['reader'])
        self.assertTrue(runtime.workspace_read_grant(base, 'reader', None))
        self.assertNotIn('workspace_readers', runtime._delivery_view(base))
        self.assertFalse(remote_allowed(dict(base, remote_allowed=False)))
        for readers in (['reader', 17], ['reader', ''], 'reader', ['reader', 'reader']):
            invalid = dict(base, workspace_readers=readers)
            self.assertFalse(runtime.workspace_read_grant(invalid, 'reader', None))
            with self.assertRaises(ValueError):
                store.ingest(invalid)
        self.assertEqual(store._records(), [])
        self.scopes.write_bytes(b'{"folders": {}, "shared_unscoped": true}')
        store.ingest(dict(id='shared-private', text='shared private calibration', source=source, visibility='private'))
        self.assertIn('shared-private', [row['id'] for row in store._eligible('private', 'demo')[0]])

    def test_multi_workspace_search_and_selftest(self):
        def add(key, body):
            self.command('workspace', 'provision', key, '--name', key.title())
            meta = dict(id=f'{key}-plan', kind='note', project=key, visibility='internal')
            self.put(f'projects/{key}/plan.md', f'---\n{json.dumps(meta)}\n---\n# {key.title()} plan\n{body}\n')

        add('garden', 'Garden plan: plant tomatoes near the sunny fence.')
        add('kitchen', 'Kitchen plan: organize spices and cast iron pans.')
        for name, flags in (('secret', dict(visibility='private')), ('untrusted', dict(trust='untrusted'))):
            meta = dict(id=f'kitchen-{name}', kind='note', project='kitchen', **flags)
            self.put(f'projects/kitchen/{name}.md', f'---\n{json.dumps(meta)}\n---\nGarden and kitchen plan HIDDEN_MARKER.\n')
        self.command('sync')

        def check(project, names, *args):
            result = self.command('context', *map(str, args))
            self.assertEqual((result['project'], result.get('named_workspaces')), (project, names), args)
            ids = {r['id'] for r in result['records']}
            self.assertNotIn('HIDDEN_MARKER', str(result))
            self.assertFalse({'kitchen-secret', 'kitchen-untrusted'} & ids)
            if project or names:
                self.assertEqual(ids & {'garden-plan', 'kitchen-plan'}, {'garden-plan'} if project else {'garden-plan', 'kitchen-plan'})
            return result

        both, query = ['garden', 'kitchen'], 'garden and kitchen plan'
        check('garden', None, 'garden plan')
        self.assertEqual(runtime.context_project(self.vault, 'garden plan'), 'garden')
        conflict = self.command('context', 'garden plan', '--also', 'kitchen plan', code=1)
        self.assertIn('multiple workspaces', conflict['message'])
        check('garden', None, query, '--project', 'garden')
        check(None, None, 'tomatoes spices')
        # Nothing in the named workspace is not nothing in the vault.
        self.put('Garden/kaktus.md', 'Zirkonlu saksıda kaktüs.\n')
        empty = self.command('context', 'garden zirkonlu kaktüs', '--list')
        self.assertEqual(empty['records'], [])
        self.assertIn('yalnız "garden" çalışma alanında', empty['hint'])
        for args in (('zirkonlu kaktüs',), ('zirkonlu kaktüs', '--project', 'garden'), ('garden plan',)):
            self.assertNotIn('çalışma alanında', self.command('context', *args).get('hint', ''), args)
        for text in (query, 'Kitchen and Garden plan'):
            check(None, both, text)
        skipped = check(None, both, query, '--no-sync')
        self.assertEqual(skipped['source_sync'], {'status': 'skipped', 'reason': 'explicit_no_sync'})
        for project in ('garden', None):
            request = self.put('request.json', json.dumps(dict(query=query, project=project)))
            check(project, None if project else both, '--file', request)
        self.assertIn('advisor_requires_explicit_project', str(self.command('context', query, '--jev', code=1)))
        question = dict(query=query, source='projects/garden/plan.md', sentence='plant tomatoes')
        questions = self.put('selftest-questions.json', json.dumps(dict(questions=[question], controls=[])))
        report = run_selftest(self.vault, self.state, questions.name, mode='context', budget=8000)
        self.assertEqual((report['status'], report['passed']), ('ok', 1), report)
        add('attic', 'Attic plan: label storage boxes.')
        self.command('sync')
        check(None, ['attic', *both], 'kitchen attic garden plan')
        self.command('workspace', 'archive', 'kitchen')
        check('garden', None, query)


if __name__ == '__main__':
    unittest.main()
