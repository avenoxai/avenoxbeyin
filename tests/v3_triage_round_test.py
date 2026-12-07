"""Maintainer triage (scripts/triage_round.py): lanes from real diffs, offline and read-only."""
import importlib.util
import io
import json
import os
from pathlib import Path, PureWindowsPath
import random
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/triage_round.py'
spec = importlib.util.spec_from_file_location('triage_round_under_test', SCRIPT)
triage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(triage)


ONE_LINE = '@@ -0,0 +1 @@\n+x = 1\n'


def f(name, additions=1, deletions=0, patch=ONE_LINE, status='modified', previous=None):
    """One pulls/N/files entry. patch=None models GitHub omitting the patch of a huge file."""
    item = {'filename': name, 'status': status, 'additions': additions, 'deletions': deletions}
    if patch is not None:
        item['patch'] = patch
    if previous:
        item['previous_filename'] = previous
    return item


def pr(number, files, title='docs: fix', created='2026-12-01T00:00:00Z', labels=(), additions=None, deletions=None):
    raw = {'number': number, 'title': title, 'createdAt': created, 'headRefOid': f'sha{number}',
           'author': {'login': 'contributor'}, 'isCrossRepository': True, 'labels': [{'name': name} for name in labels],
           'files': files}
    if additions is not None:
        raw['additions'], raw['deletions'] = additions, deletions or 0
    return raw


def classify(raw, hot=frozenset()):
    return triage.classify(triage.normalize_pull(raw), hot)


def codes(reasons):
    return [reason.split(':')[0] for reason in reasons]


ENGINE = 'template/.claude/scripts/beyin_v3_recap.py'
ENGINE_TEST = 'tests/v3_recap_test.py'


class LaneRuleTest(unittest.TestCase):
    def test_small_tested_fix_and_plain_docs_are_fast(self):
        self.assertEqual(classify(pr(1, [f(ENGINE), f(ENGINE_TEST)])), ('fast', [], []))
        self.assertEqual(classify(pr(2, [f('docs/v3/RUNTIME.md', 20, 3)]))[0], 'fast')

    def test_workflow_file_is_owner(self):
        lane, reasons, _ = classify(pr(1, [f('.github/workflows/v3.yml')]))
        self.assertEqual((lane, reasons), ('owner', ['workflow-file:.github/workflows/v3.yml']))

    def test_other_github_files_are_not_workflows(self):
        self.assertEqual(classify(pr(1, [f('.github/PULL_REQUEST_TEMPLATE.md')]))[0], 'fast')

    def test_each_critical_path_is_deep(self):
        cases = {
            'scripts/install_v3.py': 'critical-path', 'scripts/build_v3_release.py': 'critical-path',
            'scripts/verify_v3_release.py': 'critical-path', 'scripts/beyin_entry.py': 'critical-path',
            'after-update.json': 'critical-path',
            'template/.claude/scripts/beyin_v3_hook_done.py': 'critical-path',
            'template/.claude/scripts/beyin_v3_sync.py': 'critical-path',
            'template/.claude/scripts/beyin_v3_update.py': 'critical-path',
            'template/.claude/scripts/beyin_v3_secrets.py': 'critical-path',
            'template/.claude/scripts/beyin_v3_preferences.py': 'critical-path',
            'template/.claude/scripts/beyin_v3_exclusions.py': 'critical-path',
            'tests/fixtures/v3/semantic_scenarios.json': 'critical-path',
            'tests/fixtures/v3/semantic_scenarios.sha256': 'critical-path',
            'tests/fixtures/v3/holdout_expectations.json': 'critical-path',
            'tests/fixtures/v3/search_benchmark.sha256': 'manifest-or-hash',
            'scripts/run_v3_tests.py': 'test-discovery',
        }
        for path, code in cases.items():
            with self.subTest(path=path):
                lane, reasons, _ = classify(pr(1, [f(path), f(ENGINE_TEST)]))
                self.assertEqual(lane, 'deep')
                self.assertIn(f'{code}:{path}', reasons)

    def test_engine_modules_outside_the_word_list_are_not_critical(self):
        lane, reasons, _ = classify(pr(1, [f('template/.claude/scripts/beyin_v3_recap.py'), f(ENGINE_TEST)]))
        self.assertEqual((lane, reasons), ('fast', []))

    def test_legacy_hook_gets_its_own_flag(self):
        lane, reasons, _ = classify(pr(1, [f('template/.claude/hooks/session-start.sh'), f('tests/hooks_test.sh')]))
        self.assertEqual(lane, 'deep')
        self.assertIn('legacy-hook-touched:template/.claude/hooks/session-start.sh', reasons)

    def test_file_count_threshold(self):
        docs = [f(f'docs/{index}.md') for index in range(triage.MANY_FILES)]
        self.assertEqual(classify(pr(1, docs[:-1]))[0], 'fast')
        lane, reasons, _ = classify(pr(2, docs))
        self.assertEqual((lane, reasons), ('deep', [f'many-files:{triage.MANY_FILES}']))

    def test_line_threshold_counts_additions_plus_deletions(self):
        self.assertEqual(classify(pr(1, [f('docs/a.md', 100, 27)]))[0], 'fast')
        lane, reasons, _ = classify(pr(2, [f('docs/a.md', 100, 28)]))
        self.assertEqual((lane, reasons), ('deep', ['many-lines:128']))
        # The PR-level totals from gh pr list win over the per-file sums.
        self.assertEqual(classify(pr(3, [f('docs/a.md', 1)], additions=200, deletions=0))[1], ['many-lines:200'])

    def test_runtime_change_needs_a_test_file(self):
        lane, reasons, _ = classify(pr(1, [f(ENGINE)]))
        self.assertEqual((lane, reasons), ('deep', ['runtime-change-without-test']))
        self.assertEqual(classify(pr(2, [f(ENGINE), f(ENGINE_TEST, status='added')]))[0], 'fast')
        # A deleted test file is not a regression test.
        self.assertEqual(classify(pr(3, [f(ENGINE), f(ENGINE_TEST, 0, 9, status='removed')]))[1],
                         ['runtime-change-without-test'])
        # Fixtures are data, not tests.
        self.assertEqual(classify(pr(4, [f(ENGINE), f('tests/fixtures/v3/x.json')]))[1], ['runtime-change-without-test'])

    def test_only_renaming_a_test_does_not_cover_a_runtime_change(self):
        moved = f(ENGINE_TEST, 0, 0, status='renamed', previous='tests/old_recap_test.py')
        self.assertEqual(classify(pr(1, [f(ENGINE), moved]))[1], ['runtime-change-without-test'])

    def test_comment_only_change_and_pure_rename_are_not_behaviour(self):
        comment = '@@ -1,2 +1,2 @@\n-# old wording\n+# new wording\n \n'
        self.assertEqual(classify(pr(1, [f(ENGINE, 1, 1, comment)]))[0], 'fast')
        code = '@@ -1 +1 @@\n-x = 1\n+x = 2\n'
        self.assertEqual(classify(pr(2, [f(ENGINE, 1, 1, code)]))[1], ['runtime-change-without-test'])
        renamed = f('template/.claude/scripts/beyin_v3_new.py', 0, 0, status='renamed', previous=ENGINE)
        self.assertEqual(classify(pr(3, [renamed]))[0], 'fast')

    def test_removed_assertion_is_deep_but_a_reworded_one_is_not(self):
        removed = '@@ -1,3 +1,2 @@\n x = run()\n-        self.assertEqual(x, 1)\n-        assert x\n+        self.assertTrue(x)\n'
        lane, reasons, _ = classify(pr(1, [f(ENGINE_TEST, 1, 2, removed)]))
        self.assertEqual((lane, reasons), ('deep', [f'assertion-removed:{ENGINE_TEST}']))
        reworded = '@@ -1 +1 @@\n-        self.assertEqual(x, 1)\n+        self.assertEqual(x, 2)\n'
        self.assertEqual(classify(pr(2, [f(ENGINE_TEST, 1, 1, reworded)]))[0], 'fast')

    def test_skip_added_to_an_existing_test_file_is_deep(self):
        patch = "@@ -1 +1,2 @@\n+    @unittest.skipIf(os.name == 'nt', 'flaky')\n     def test_x(self):\n"
        lane, reasons, _ = classify(pr(1, [f(ENGINE_TEST, 1, 0, patch)]))
        self.assertEqual((lane, reasons), ('deep', [f'skip-added:{ENGINE_TEST}']))
        self.assertIn(f'skip-added:{ENGINE_TEST}', classify(pr(2, [f(ENGINE_TEST, 1, 0, '+        self.skipTest("no")\n')]))[1])
        # A platform gate in a brand-new test file is not a skip of existing coverage.
        self.assertEqual(classify(pr(3, [f('tests/v3_new_test.py', 1, 0, patch, status='added')]))[0], 'fast')
        # The word alone in a comment is not a skip.
        self.assertEqual(classify(pr(4, [f(ENGINE_TEST, 1, 0, '+    # skip the slow path\n')]))[0], 'fast')

    def test_missing_test_patch_is_deep(self):
        lane, reasons, _ = classify(pr(1, [f(ENGINE_TEST, 900, 900, patch=None)], additions=10, deletions=0))
        self.assertEqual((lane, reasons), ('deep', [f'test-patch-unavailable:{ENGINE_TEST}']))
        # A runtime file without a patch is assumed to change behaviour.
        self.assertEqual(classify(pr(2, [f(ENGINE, patch=None)]))[1], ['runtime-change-without-test'])

    def test_privacy_call_and_manifest_pin_in_changed_lines(self):
        privacy = '@@ -1 +1 @@\n-    rows = load(db)\n+    rows = [r for r in load(db) if not sensitive_source(r)]\n'
        lane, reasons, _ = classify(pr(1, [f(ENGINE, 1, 1, privacy), f(ENGINE_TEST)]))
        self.assertEqual((lane, reasons), ('deep', [f'privacy-call:{ENGINE}']))
        prose = '@@ -1 +1 @@\n-"""old"""\n+"""private, local-only or sensitive (remote_allowed)."""\n'
        self.assertEqual(classify(pr(2, [f(ENGINE, 1, 1, prose), f(ENGINE_TEST)]))[0], 'fast')
        pin = "@@ -1 +0,0 @@\n-DIGEST = ROOT / 'tests/fixtures/v3/search_benchmark.sha256'\n"
        self.assertIn(f'manifest-or-hash:{ENGINE}', classify(pr(3, [f(ENGINE, 0, 1, pin), f(ENGINE_TEST)]))[1])
        content_id = '@@ -1 +1 @@\n-x = 1\n+key = hashlib.sha256(raw).hexdigest()\n'
        self.assertEqual(classify(pr(4, [f(ENGINE, 1, 1, content_id), f(ENGINE_TEST)]))[0], 'fast')
        # Context lines (no +/- marker) never count.
        context = '@@ -1,2 +1,2 @@\n     redact(text, state)\n-x = 1\n+x = 2\n'
        self.assertEqual(classify(pr(5, [f(ENGINE, 1, 1, context), f(ENGINE_TEST)]))[0], 'fast')

    def test_test_discovery_change_in_a_diff(self):
        patch = '@@ -0,0 +1,2 @@\n+def load_tests(loader, tests, pattern):\n+    return tests\n'
        self.assertIn(f'test-discovery:{ENGINE_TEST}', classify(pr(1, [f(ENGINE_TEST, 2, 0, patch)]))[1])

    def test_documentation_about_test_discovery_is_fast(self):
        patch = '@@ -0,0 +1 @@\n+The runner uses TestLoader to discover tests.\n'
        self.assertEqual(classify(pr(1, [f('docs/testing.md', 1, 0, patch)])), ('fast', [], []))

    def test_github_code_can_change_test_discovery(self):
        path = '.github/check.py'
        patch = '@@ -0,0 +1 @@\n+loader = TestLoader()\n'
        self.assertEqual(classify(pr(1, [f(path, patch=patch)]))[1], [f'test-discovery:{path}'])

    def test_unicode_separator_in_context_is_not_a_diff_line(self):
        patch = '@@ -1 +1,2 @@\n  label = "first\u2028+redact(note)"\n+enabled = True\n'
        self.assertEqual(classify(pr(1, [f(ENGINE, 1, 0, patch), f(ENGINE_TEST)])), ('fast', [], []))

    def test_git_path_suffix_uses_posix_rules_on_windows(self):
        with mock.patch.object(triage, 'Path', PureWindowsPath):
            self.assertEqual(classify(pr(1, [f('scripts/x:.py')]))[1], ['runtime-change-without-test'])
            self.assertEqual(classify(pr(2, [f(ENGINE), f('tests/x:.py')]))[0], 'fast')

    def test_comments_cannot_replace_assertions_or_add_skips(self):
        patch = ('@@ -1 +1,2 @@\n-        self.assertTrue(value)\n'
                 '+        # assertTrue was removed\n+        # @unittest.skip could be used here\n')
        self.assertEqual(classify(pr(1, [f(ENGINE_TEST, 2, 1, patch)]))[1],
                         [f'assertion-removed:{ENGINE_TEST}'])


class OrderAndRenameTest(unittest.TestCase):
    def test_first_match_wins_but_every_reason_is_listed(self):
        files = [f('.github/workflows/v3.yml')] + [f(f'scripts/install_v3.py', 200)] + [f(f'docs/{i}.md') for i in range(4)]
        lane, reasons, _ = classify(pr(1, files))
        self.assertEqual(lane, 'owner')
        self.assertEqual(codes(reasons)[0], 'workflow-file')
        self.assertIn('critical-path:scripts/install_v3.py', reasons)
        self.assertIn('many-files:6', reasons)
        lane, reasons, _ = classify(pr(2, files[1:]))
        self.assertEqual(lane, 'deep')

    def test_rename_out_of_a_critical_path_still_counts(self):
        moved = f('template/.claude/scripts/beyin_v3_old_hook.py', 0, 0, status='renamed',
                  previous='template/.claude/hooks/lib.sh')
        lane, reasons, _ = classify(pr(1, [moved]))
        self.assertEqual(lane, 'deep')
        self.assertIn('legacy-hook-touched:template/.claude/hooks/lib.sh', reasons)
        self.assertEqual(triage.paths_of(triage.normalize_pull(pr(1, [moved]))),
                         ['template/.claude/hooks/lib.sh', 'template/.claude/scripts/beyin_v3_old_hook.py'])

    def test_previous_name_counts_toward_hot_files(self):
        shared = 'docs/v3/RUNTIME.md'
        pulls = [triage.normalize_pull(pr(1, [f(shared)])), triage.normalize_pull(pr(2, [f(shared)])),
                 triage.normalize_pull(pr(3, [f('docs/v3/RENAMED.md', 0, 0, status='renamed', previous=shared)]))]
        self.assertEqual(triage.hot_files(pulls), {shared: [1, 2, 3]})


class HotFileTest(unittest.TestCase):
    def test_threshold_and_oldest_first(self):
        shared = 'docs/v3/RUNTIME.md'
        two = [pr(10, [f(shared)], created='2026-12-03T00:00:00Z'), pr(11, [f(shared)], created='2026-12-01T00:00:00Z')]
        report = triage.triage([triage.normalize_pull(raw) for raw in two])
        self.assertEqual(report['hot_files'], {})
        self.assertTrue(all(record['lane'] == 'fast' for record in report['pulls']))
        three = two + [pr(9, [f(shared)], created='2026-12-02T00:00:00Z')]
        report = triage.triage([triage.normalize_pull(raw) for raw in three])
        self.assertEqual(report['hot_files'], {shared: [11, 9, 10]})
        for record in report['pulls']:
            self.assertEqual((record['lane'], record['reasons'], record['hot_files']),
                             ('deep', [f'hot-file:{shared}'], [shared]))


class FamilyTest(unittest.TestCase):
    def report(self, raws):
        return triage.triage([triage.normalize_pull(raw) for raw in raws])

    def test_bom_family_from_turkish_titles_and_singletons_dropped(self):
        raws = [pr(1328, [f('docs/a.md')], 'fix(eval): el yazımı varyant dosyalarında UTF-8 BOM kabul et', '2026-12-06T02:00:00Z'),
                pr(1321, [f('docs/b.md')], 'fix(exclusions): .beyin-exclusions.json dosyasında UTF-8 BOM desteği', '2026-12-06T01:00:00Z'),
                pr(1282, [f('docs/c.md')], 'fix(hygiene): Utf-8 bom önekli frontmatter', '2026-12-05T00:00:00Z'),
                pr(1290, [f('docs/d.md')], 'fix(docx): saat dilimi tek başına', '2026-12-05T00:00:00Z'),
                pr(1400, [f('docs/e.md')], 'fix: bombastic wording', '2026-12-07T00:00:00Z')]
        report = self.report(raws)
        groups = {group['name']: group['pulls'] for group in report['families']}
        self.assertEqual(groups['utf8-bom'], [1282, 1321, 1328])  # oldest first
        self.assertNotIn('timezone-parsing', groups)  # one PR is not a family
        by_number = {record['number']: record['family'] for record in report['pulls']}
        self.assertIsNone(by_number[1290])
        self.assertIsNone(by_number[1400])

    def test_turkish_folding(self):
        self.assertEqual(triage.fold('Ölü KOD İçin ŞIK ğ'), 'olu kod icin sik g')
        raws = [pr(1, [f('docs/a.md')], 'Ölü kod temizliği'), pr(2, [f('docs/b.md')], 'Olu kod temizligi dalga 2')]
        self.assertEqual(self.report(raws)['families'],
                         [{'name': 'dead-code-cleanup', 'description': 'dead code and simplification sweeps', 'pulls': [1, 2]}])

    def test_path_pattern_is_a_fallback(self):
        raws = [pr(1, [f('tests/v3_line_endings_test.py')], 'fix: keep endings'),
                pr(2, [f('docs/a.md')], 'fix(openbot): CRLF satır sonunu korusun')]
        self.assertEqual(self.report(raws)['families'][0]['pulls'], [1, 2])

    def test_stacked_chain(self):
        raws = [pr(1104, [f('docs/a.md')], 'feat(observation): one question (chain 3/4, after #1103)'),
                pr(1105, [f('docs/a.md')], 'feat(extras): tanima (chain 4/4, after #1104)')]
        self.assertEqual(self.report(raws)['families'][0]['name'], 'stacked-chain')


def gh_runner(pulls, files):
    """A fake subprocess.run for gh: records calls and answers the read-only ones."""
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[1:3] == ['repo', 'view']:
            out = 'example/repo\n'
        elif args[1:3] == ['pr', 'list']:
            out = json.dumps(pulls)
        elif args[1] == 'api':
            number = int(args[-1].split('/pulls/')[1].split('/')[0])
            page = files[number]
            out = json.dumps(page[:1]) + '\n' + json.dumps(page[1:])  # two pages, as --paginate prints
        else:
            out = ''
        return subprocess.CompletedProcess(args, 0, out, '')
    return run, calls


class CommandLineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pulls = [
            {'number': 7, 'title': 'fix(çekirdek): İğdır ışığı şöyle gösterilsin', 'author': {'login': 'a'},
             'headRefOid': 'abc', 'createdAt': '2026-12-02T00:00:00Z', 'labels': [{'name': 'lane:deep'}],
             'isCrossRepository': True, 'additions': 2, 'deletions': 0},
            {'number': 5, 'title': 'ci: x | y', 'author': {'login': 'b'}, 'headRefOid': 'def',
             'createdAt': '2026-12-01T00:00:00Z', 'labels': [{'name': 'lane:owner'}, {'name': 'other'}],
             'isCrossRepository': False, 'additions': 1, 'deletions': 0},
        ]
        self.files = {7: [f(ENGINE), f(ENGINE_TEST)], 5: [f('.github/workflows/v3.yml')]}

    def saved_input(self):
        path = self.root / 'input.json'
        data = [dict(pull, files=self.files[pull['number']]) for pull in self.pulls]
        path.write_text(json.dumps({'repo': 'example/repo', 'pulls': data}, ensure_ascii=False), encoding='utf-8')
        return path

    def run_main(self, argv, runner):
        with mock.patch('sys.stdout', new_callable=io.StringIO) as stdout, \
                mock.patch('sys.stderr', new_callable=io.StringIO):
            code = triage.main(argv, runner=runner)
        return code, stdout.getvalue()

    def test_from_json_runs_no_subprocess(self):
        runner = mock.Mock(side_effect=AssertionError('no subprocess in --from-json mode'))
        with mock.patch.object(subprocess, 'run', runner):
            code, out = self.run_main(['--from-json', str(self.saved_input()), '--format', 'json'], runner)
        self.assertEqual(code, 0)
        runner.assert_not_called()
        report = json.loads(out)
        self.assertEqual([record['number'] for record in report['pulls']], [5, 7])
        self.assertEqual(report['pulls'][1]['label_to_add'], 'lane:fast')
        self.assertEqual(report['pulls'][1]['stale_lane_labels'], ['lane:deep'])

    def test_live_read_only_without_apply_labels(self):
        runner, calls = gh_runner(self.pulls, self.files)
        code, out = self.run_main(['--format', 'json'], runner)
        self.assertEqual(code, 0)
        self.assertTrue(calls)
        self.assertFalse([call for call in calls if 'edit' in call], calls)
        self.assertTrue(all(call[1] in ('repo', 'pr', 'api') and (call[1] != 'pr' or call[2] == 'list') for call in calls))
        report = json.loads(out)
        self.assertEqual(report['repo'], 'example/repo')
        self.assertEqual(report['pulls'][1]['files'], [ENGINE, ENGINE_TEST])  # both pages joined
        self.assertEqual(report['pulls'][1]['head_sha'], 'abc')

    def test_apply_labels_only_adds_a_missing_label(self):
        runner, calls = gh_runner(self.pulls, self.files)
        code, _ = self.run_main(['--from-json', str(self.saved_input()), '--apply-labels'], runner)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [['gh', 'pr', 'edit', '7', '--repo', 'example/repo', '--add-label', 'lane:fast']])
        self.assertFalse([call for call in calls if any('remove' in part for part in call)])

    def test_rate_limit_stops_without_retry(self):
        calls = []

        def runner(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, '', 'HTTP 403: API rate limit exceeded for user')
        code, _ = self.run_main(['--repo', 'example/repo'], runner)
        self.assertEqual(code, 3)
        self.assertEqual(len(calls), 1)

    def test_label_rate_limit_returns_three_and_stops(self):
        for message in ('HTTP 403: API rate limit exceeded', 'gh: Too Many Requests (HTTP 429)'):
            with self.subTest(message=message):
                path = self.saved_input()
                data = json.loads(path.read_text(encoding='utf-8'))
                data['pulls'][1]['labels'] = []
                path.write_text(json.dumps(data), encoding='utf-8', newline='\n')
                runner = mock.Mock(return_value=subprocess.CompletedProcess([], 1, '', message))
                code, _ = self.run_main(['--from-json', str(path), '--apply-labels'], runner)
                self.assertEqual(code, 3)
                runner.assert_called_once()
                self.assertEqual(runner.call_args.args[0][1:4], ['pr', 'edit', '5'])

    def test_offline_labels_require_the_snapshot_repository(self):
        path = self.saved_input()
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
        data = json.loads(path.read_text(encoding='utf-8'))
        for payload, extra in ((data, ['--repo', 'other/repo']), (data['pulls'], [])):
            with self.subTest(extra=extra):
                path.write_text(json.dumps(payload), encoding='utf-8', newline='\n')
                code, _ = self.run_main(['--from-json', str(path), '--apply-labels', *extra], runner)
                self.assertEqual(code, 2)
        runner.assert_not_called()

    def test_incomplete_live_diff_cannot_label_pulls(self):
        pulls = [dict(self.pulls[0], changedFiles=3)]
        runner, calls = gh_runner(pulls, self.files)
        code, out = self.run_main(['--repo', 'example/repo', '--apply-labels'], runner)
        self.assertEqual((code, out), (2, ''))
        self.assertFalse(any(call[1:3] == ['pr', 'edit'] for call in calls), calls)

    def test_duplicate_files_from_live_pages_cannot_label_pulls(self):
        file = self.files[7][0]
        runner, calls = gh_runner([dict(self.pulls[0], changedFiles=2)], {7: [file, file]})
        self.assertEqual(self.run_main(['--repo', 'example/repo', '--apply-labels'], runner), (2, ''))
        self.assertFalse(any(call[1:3] == ['pr', 'edit'] for call in calls), calls)

    def test_incomplete_snake_case_snapshot_cannot_label_pulls(self):
        path = self.saved_input()
        data = json.loads(path.read_text(encoding='utf-8'))
        data['pulls'][0]['changed_files'] = 3
        path.write_text(json.dumps(data), encoding='utf-8', newline='\n')
        runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
        self.assertEqual(self.run_main(['--from-json', str(path), '--apply-labels'], runner), (2, ''))
        runner.assert_not_called()

    def test_save_cannot_reassign_a_snapshot_to_another_repo(self):
        path = self.saved_input()
        output = self.root / 'output.json'
        runner = mock.Mock()
        args = ['--from-json', str(path), '--repo', 'other/repo', '--save-input', str(output)]
        self.assertEqual(self.run_main(args, runner), (2, ''))
        self.assertFalse(output.exists())
        runner.assert_not_called()

    def test_snapshot_repository_must_be_a_string(self):
        path = self.saved_input()
        data = json.loads(path.read_text(encoding='utf-8'))
        data['repo'] = {'name': 'example/repo'}
        path.write_text(json.dumps(data), encoding='utf-8', newline='\n')
        runner = mock.Mock()
        args = ['--from-json', str(path), '--repo', 'example/repo', '--apply-labels']
        self.assertEqual(self.run_main(args, runner), (2, ''))
        runner.assert_not_called()

    def test_save_failure_preserves_the_previous_snapshot(self):
        path = self.root / 'output.json'
        original = b'{"pulls": []}\n'
        path.write_bytes(original)
        runner = mock.Mock()
        with mock.patch.object(Path, 'replace', side_effect=OSError('replace failed')):
            code, out = self.run_main(['--from-json', str(self.saved_input()), '--save-input', str(path)], runner)
        self.assertEqual((code, out), (2, ''))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(sorted(entry.name for entry in self.root.iterdir()), ['input.json', 'output.json'])
        runner.assert_not_called()

    @unittest.skipUnless(os.name == 'posix', 'POSIX file permissions')
    def test_save_does_not_broaden_private_snapshot_permissions(self):
        path = self.root / 'output.json'
        path.touch(mode=0o600)
        runner = mock.Mock()
        previous_umask = os.umask(0o022)
        try:
            code, _ = self.run_main(['--from-json', str(self.saved_input()), '--save-input', str(path)], runner)
        finally:
            os.umask(previous_umask)
        self.assertEqual(code, 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        runner.assert_not_called()

    def test_output_is_stable_for_any_input_order(self):
        raws = [pr(n, [f(f'docs/{n % 3}.md'), f(ENGINE), f(ENGINE_TEST)], f'fix: UTF-8 BOM {n}',
                   f'2026-12-0{1 + n % 5}T00:00:00Z', labels=('z', 'a')) for n in range(20, 32)]
        first = triage.render_json(triage.triage([triage.normalize_pull(raw) for raw in raws]))
        shuffled = list(raws)
        random.Random(4).shuffle(shuffled)
        for raw in shuffled:
            random.Random(raw['number']).shuffle(raw['files'])
        second = triage.render_json(triage.triage([triage.normalize_pull(raw) for raw in shuffled]))
        self.assertEqual(first, second)
        report = json.loads(first)
        self.assertEqual([record['number'] for record in report['pulls']], sorted(range(20, 32)))
        self.assertEqual(report['pulls'][0]['labels'], ['a', 'z'])

    def test_script_prints_turkish_titles_intact_in_both_formats(self):
        path = self.saved_input()
        for fmt in ('json', 'table'):
            with self.subTest(fmt=fmt):
                result = subprocess.run([sys.executable, str(SCRIPT), '--from-json', str(path), '--format', fmt],
                                        capture_output=True, env=inherited_env(), timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr)
                text = result.stdout.decode('utf-8')
                self.assertIn('fix(çekirdek): İğdır ışığı şöyle gösterilsin', text)
        self.assertIn('ci: x \\| y', text)  # a pipe in a title cannot break the Markdown table
        self.assertIn('Lanes: owner 1, deep 0, fast 1.', text)

    def test_parse_pages_joins_concatenated_arrays(self):
        self.assertEqual(triage.parse_pages('[1, 2]\n[3][]\n'), [1, 2, 3])
        self.assertEqual(triage.parse_pages(''), [])


class SourceHygieneTest(unittest.TestCase):
    def test_no_em_or_en_dash_and_stdlib_only(self):
        text = SCRIPT.read_text(encoding='utf-8')
        for dash in (chr(0x2014), chr(0x2013)):  # em dash, en dash
            self.assertNotIn(dash, text)
        import ast
        modules = {alias.name.split('.')[0] for node in ast.walk(ast.parse(text)) if isinstance(node, ast.Import)
                   for alias in node.names}
        modules |= {node.module.split('.')[0] for node in ast.walk(ast.parse(text))
                    if isinstance(node, ast.ImportFrom) and node.module}
        self.assertEqual(sorted(name for name in modules if name not in sys.stdlib_module_names), [])


if __name__ == '__main__':
    unittest.main()
