#!/usr/bin/env python3
"""Sort every open pull request into one maintenance lane from its real diff.

Maintainer tool, not part of the release package. Lanes, first match wins:

  lane:owner  a GitHub workflow file changes
  lane:deep   a critical path (including privacy calls, manifest or digest pins and test
              discovery changes in the diff), 5+ files, 128+ changed lines, a file touched by 3+
              open PRs, a runtime code change with no test file added or modified, a removed
              assertion or an added skip in an existing test file
  lane:fast   everything else

It also groups PRs into families (one bug class, found by explainable title and path
keywords) and lists, per hot file, the PRs touching it oldest first.

Input is live (`gh pr list` and `gh api --paginate .../pulls/N/files`, read-only) or a
pre-fetched `--from-json` file of the same shape. Nothing is written anywhere unless
`--apply-labels` (adds the lane label with `gh pr edit --add-label`, never removes one) or
`--save-input FILE` is given.
"""
import argparse
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import unicodedata


ROOT = Path(__file__).resolve().parents[1]

LANES = ('owner', 'deep', 'fast')
LABEL_PREFIX = 'lane:'

# Thresholds come from the open queue of 6 Dec 2026 (80 PRs): changed files median 2, upper
# quartile 4, so 5+ files is "above the upper quartile"; changed lines (additions + deletions)
# median 58, upper quartile 128. Together they select 25 of the 80 PRs.
MANY_FILES = 5
MANY_LINES = 128
# On 6 Dec 2026 scripts/beyin_v3.py had 11, scripts/beyin_entry.py 10 and
# tests/v3_note_edit_test.py 6 open PRs; 3+ is where the maintenance standard asks for a
# deliberate merge order instead of a fast train.
HOT_FILE_PRS = 3

WORKFLOW_PREFIX = '.github/workflows/'
LEGACY_HOOK_PREFIX = 'template/.claude/hooks/'
CRITICAL_FILES = frozenset((
    'scripts/install_v3.py', 'scripts/build_v3_release.py', 'scripts/verify_v3_release.py',
    'scripts/beyin_entry.py', 'after-update.json',
))
ENGINE_SCRIPTS_PREFIX = 'template/.claude/scripts/'
CRITICAL_MODULE_WORDS = ('hook', 'sync', 'update', 'secret', 'preferences', 'exclusions')
TEST_DISCOVERY_FILES = frozenset(('scripts/run_v3_tests.py', 'tests/__init__.py'))
FROZEN_FIXTURE = re.compile(r'^tests/fixtures/v3/semantic_scenarios\.[^/]+$')
HOLDOUT = re.compile(r'holdout', re.IGNORECASE)
HASH_PIN = re.compile(r'^tests/fixtures/.+\.sha256$')

CODE_SUFFIXES = frozenset(('.py', '.ps1', '.psm1', '.sh', '.bash', '.js', '.mjs', '.cjs', '.ts',
                           '.cmd', '.bat'))
TEST_NAME = re.compile(r'(?:^test_.+|.+_test|^Test-.+)\.[A-Za-z0-9]+$')

# Patterns read from changed (added or removed) diff lines only, never from context lines.
# A call or definition of a privacy, visibility, redaction, exclusion or secret helper, or of the
# engine's live source filter. The name must be followed directly by an opening parenthesis, so
# prose such as "sensitive (remote)" does not count.
PRIVACY_CALL = re.compile(r'\b(?=\w++\()\w*(?:privacy|private|redact|sensitive|secret|visibility'
                          r'|source_(?:filter|allowed)|exclu(?:de|ded|sion|sions))\w*\(', re.IGNORECASE)
# The release or install manifest, or a pinned digest file such as search_benchmark.sha256.
# Plain hashlib use (content ids, cache keys) is everywhere in the engine and is not a pin.
MANIFEST_OR_HASH = re.compile(r'\bmanifest\b|(?<!hashlib)\.sha256\b(?!\()', re.IGNORECASE)
DISCOVERY_CALL = re.compile(r'\bload_tests\b|\bTestLoader\b|\bdefaultTestLoader\b|\.discover\(')
ASSERTION = re.compile(r'\bassert(?:[A-Z]\w*|_\w+)?\b')
SKIP = re.compile(r'@unittest\.(?:skip\w*|expectedFailure)\b|@(?:skip|skipIf|skipUnless|expectedFailure)\b'
                  r'|\bself\.skipTest\(|\bunittest\.SkipTest\b|\bpytest\.(?:skip|xfail)\b')
COMMENT_OR_BLANK = re.compile(r'^\s*(?:(?:#|//|REM\b|::).*)?$')

# Families: one bug class across several PRs. Matched against the folded title first (lower
# case, accents and Turkish dotless i removed), then against file paths where a path pattern
# exists. First matching family wins; a family needs at least two PRs to be reported.
FAMILIES = (
    ('utf8-bom', 'UTF-8 byte order mark handling', r'\bbom\b|byte order mark', r'(?:^|[_/])bom(?:[_.]|$)'),
    ('crlf-line-endings', 'CRLF and line ending preservation', r'\bcrlf\b|satir sonu|line ending', r'line_endings'),
    ('text-decoding', 'malformed UTF-8 or UTF-16 input', r'utf-?8|utf-?16|vekil karakter|surrogate', None),
    ('future-timestamp', 'future-dated or broken timestamps', r'ileri tarihli|future[- ]dated', None),
    ('timezone-parsing', 'timezone offsets in dates', r'saat dilimi|timezone|time zone', None),
    ('backtick-links', 'backtick and code fence link parsing', r'ters tirnak|backtick', None),
    ('secret-masking', 'secret masking', r'\(secrets?\)|maskele|\bmask(?:ing)? secret', None),
    ('macos-file-metadata', 'macOS extended attributes and app access', r'com\.apple\.|\bmacos\b', None),
    ('dead-code-cleanup', 'dead code and simplification sweeps', r'olu (?:kod|css)|dead code|sadeles', None),
    ('stacked-chain', 'stacked PR chain', r'\bchain \d+/\d+|\bafter #\d+', None),
    ('perf-sweep', 'performance sweep', r'^perf\(', None),
)


def fold(text):
    """Lower case without accents; the Turkish dotless i becomes i, so 'Ölü' matches 'olu'."""
    decomposed = unicodedata.normalize('NFKD', text.replace('ı', 'i').replace('İ', 'I'))
    return ''.join(char for char in decomposed if not unicodedata.combining(char)).casefold()


# ---------------------------------------------------------------------------- input shape

def normalize_file(raw):
    return {
        'filename': raw['filename'],
        'previous_filename': raw.get('previous_filename') or None,
        'status': raw.get('status', 'modified'),
        'additions': int(raw.get('additions') or 0),
        'deletions': int(raw.get('deletions') or 0),
        'patch': raw.get('patch'),
    }


def normalize_pull(raw):
    """Accept `gh pr list --json` field names (headRefOid, createdAt, ...) or the snake_case ones."""
    author = raw.get('author')
    raw_files = raw.get('files')
    if not isinstance(raw_files, list):
        raise ValueError(f"#{raw['number']}: incomplete file list")
    changed_files = raw.get('changedFiles', raw.get('changed_files', len(raw_files)))
    if changed_files != len(raw_files):
        raise ValueError(f"#{raw['number']}: incomplete file list")
    files = [normalize_file(item) for item in raw_files]
    if len({item['filename'] for item in files}) != len(files):
        raise ValueError(f"#{raw['number']}: duplicate file entries")
    additions = raw.get('additions')
    deletions = raw.get('deletions')
    return {
        'number': int(raw['number']),
        'title': raw.get('title') or '',
        'author': author.get('login') if isinstance(author, dict) else author,
        'head_sha': raw.get('headRefOid') or raw.get('head_sha') or '',
        'created_at': raw.get('createdAt') or raw.get('created_at') or '',
        'is_fork': bool(raw.get('isCrossRepository', raw.get('is_fork', False))),
        'is_draft': bool(raw.get('isDraft', raw.get('is_draft', False))),
        'labels': sorted(label['name'] if isinstance(label, dict) else label for label in raw.get('labels') or []),
        'additions': int(additions) if additions is not None else sum(item['additions'] for item in files),
        'deletions': int(deletions) if deletions is not None else sum(item['deletions'] for item in files),
        'files': files,
    }


# ---------------------------------------------------------------------- pure classification

def paths_of(pull):
    """Every path the PR touches, including the old name of a renamed file."""
    paths = set()
    for item in pull['files']:
        paths.add(item['filename'])
        if item['previous_filename']:
            paths.add(item['previous_filename'])
    return sorted(paths)


def oldest_first(pulls):
    return sorted(pulls, key=lambda pull: (pull['created_at'], pull['number']))


def hot_files(pulls, threshold=HOT_FILE_PRS):
    """{path: [PR numbers, oldest first]} for every path touched by `threshold`+ open PRs."""
    touching = {}
    for pull in oldest_first(pulls):
        for path in paths_of(pull):
            touching.setdefault(path, []).append(pull['number'])
    return {path: numbers for path, numbers in sorted(touching.items()) if len(numbers) >= threshold}


def is_test_file(path):
    if path.startswith('tests/fixtures/'):
        return False
    name = path.rsplit('/', 1)[-1]
    suffix = PurePosixPath(name).suffix
    return suffix in CODE_SUFFIXES and (path.startswith('tests/') or '/tests/' in path or bool(TEST_NAME.match(name)))


def is_runtime_code(path):
    name = path.rsplit('/', 1)[-1]
    return (PurePosixPath(name).suffix in CODE_SUFFIXES and not path.startswith('.github/')
            and not path.startswith('tests/') and not is_test_file(path))


def changed_lines(patch):
    """(removed, added) line texts of a unified diff, without the +/- marker."""
    removed, added = [], []
    lines = (patch or '').replace('\r\n', '\n').split('\n')
    # GitHub's per-file patch starts at the first hunk; a full diff has ---/+++ headers before it.
    in_hunk = not any(line.startswith('@@') for line in lines)
    for line in lines:
        if line.startswith('@@'):
            in_hunk = True
        elif not in_hunk:
            continue
        elif line.startswith('-'):
            removed.append(line[1:])
        elif line.startswith('+'):
            added.append(line[1:])
    return removed, added


def critical_path_reasons(path):
    """Deep-lane reasons a path alone triggers."""
    name = path.rsplit('/', 1)[-1]
    if path.startswith(LEGACY_HOOK_PREFIX):
        return [f'legacy-hook-touched:{path}']
    if path in CRITICAL_FILES:
        return [f'critical-path:{path}']
    if path.startswith(ENGINE_SCRIPTS_PREFIX) and any(word in name.lower() for word in CRITICAL_MODULE_WORDS):
        return [f'critical-path:{path}']
    if FROZEN_FIXTURE.match(path) or HOLDOUT.search(path):
        return [f'critical-path:{path}']
    if HASH_PIN.match(path):
        return [f'manifest-or-hash:{path}']
    if path in TEST_DISCOVERY_FILES:
        return [f'test-discovery:{path}']
    return []


def file_content_reasons(item):
    """Deep-lane reasons read from one file's changed diff lines."""
    path = item['filename']
    removed, added = changed_lines(item['patch'])
    changed = removed + added
    reasons = []
    if is_runtime_code(path):
        if any(PRIVACY_CALL.search(line) for line in changed):
            reasons.append(f'privacy-call:{path}')
        if any(MANIFEST_OR_HASH.search(line) for line in changed):
            reasons.append(f'manifest-or-hash:{path}')
    if (PurePosixPath(path).suffix in CODE_SUFFIXES and not path.startswith('tests/fixtures/')
            and any(DISCOVERY_CALL.search(line) for line in changed)):
        reasons.append(f'test-discovery:{path}')
    if is_test_file(path):
        if item['patch'] is None and item['status'] != 'added' and (item['additions'] or item['deletions']):
            # GitHub omits the patch of very large or binary files; assertions cannot be checked.
            reasons.append(f'test-patch-unavailable:{path}')
        elif path.endswith('.py'):
            removed = [line for line in removed if not line.lstrip().startswith('#')]
            added = [line for line in added if not line.lstrip().startswith('#')]
            if sum(bool(ASSERTION.search(line)) for line in removed) > sum(bool(ASSERTION.search(line)) for line in added):
                reasons.append(f'assertion-removed:{path}')
            # A platform gate in a brand-new test file weakens nothing; a skip added to an
            # existing test file can switch off coverage that used to run.
            if item['status'] != 'added' and any(SKIP.search(line) for line in added):
                reasons.append(f'skip-added:{path}')
    return reasons


def changes_behaviour(item):
    """A runtime code file whose diff changes more than comments and blank lines."""
    if not is_runtime_code(item['filename']):
        return False
    if item['status'] == 'removed':
        return True
    if not (item['additions'] or item['deletions']):
        return False  # a pure rename
    if item['patch'] is None:
        return True
    removed, added = changed_lines(item['patch'])
    return any(not COMMENT_OR_BLANK.match(line) for line in removed + added)


def classify(pull, hot_paths=frozenset()):
    """(lane, reasons, hot files) of one normalized PR. Pure: no I/O.

    `hot_paths` is the set of paths touched by HOT_FILE_PRS or more open PRs. Every reason that
    applies is listed (owner reasons first); the lane is the first lane that has a reason."""
    paths = paths_of(pull)
    owner = [f'workflow-file:{path}' for path in paths if path.startswith(WORKFLOW_PREFIX)]

    deep = []
    for path in paths:
        deep.extend(critical_path_reasons(path))
    for item in sorted(pull['files'], key=lambda entry: entry['filename']):
        deep.extend(file_content_reasons(item))
    count = len(pull['files'])
    lines = pull['additions'] + pull['deletions']
    if count >= MANY_FILES:
        deep.append(f'many-files:{count}')
    if lines >= MANY_LINES:
        deep.append(f'many-lines:{lines}')
    hot = [path for path in paths if path in hot_paths]
    deep.extend(f'hot-file:{path}' for path in hot)
    behaviour = any(changes_behaviour(item) for item in pull['files'])
    tested = any(is_test_file(item['filename']) and item['status'] != 'removed'
                 and (item['status'] == 'added' or item['additions'] or item['deletions']) for item in pull['files'])
    if behaviour and not tested:
        deep.append('runtime-change-without-test')

    reasons = list(dict.fromkeys(owner + deep))
    lane = 'owner' if owner else 'deep' if deep else 'fast'
    return lane, reasons, hot


def family_of(pull):
    title = fold(pull['title'])
    for name, _, title_pattern, _ in FAMILIES:
        if re.search(title_pattern, title):
            return name
    paths = [fold(path) for path in paths_of(pull)]
    for name, _, _, path_pattern in FAMILIES:
        if path_pattern and any(re.search(path_pattern, path) for path in paths):
            return name
    return None


def families(pulls):
    """[{name, description, pulls (oldest first)}] for every family with 2+ PRs."""
    members = {}
    for pull in oldest_first(pulls):
        name = family_of(pull)
        if name:
            members.setdefault(name, []).append(pull['number'])
    descriptions = {name: description for name, description, _, _ in FAMILIES}
    return [{'name': name, 'description': descriptions[name], 'pulls': numbers}
            for name, numbers in sorted(members.items()) if len(numbers) >= 2]


def triage(pulls, repo=None):
    """The whole report from normalized PRs. Pure and deterministic: no I/O, no clock."""
    hot = hot_files(pulls)
    grouped = families(pulls)
    family_by_number = {number: group['name'] for group in grouped for number in group['pulls']}
    records = []
    for pull in sorted(pulls, key=lambda entry: entry['number']):
        lane, reasons, pull_hot = classify(pull, frozenset(hot))
        label = LABEL_PREFIX + lane
        records.append({
            'number': pull['number'],
            'title': pull['title'],
            'created_at': pull['created_at'],
            'head_sha': pull['head_sha'],
            'is_fork': pull['is_fork'],
            'is_draft': pull['is_draft'],
            'additions': pull['additions'],
            'deletions': pull['deletions'],
            'lane': lane,
            'reasons': reasons,
            'files': paths_of(pull),
            'hot_files': pull_hot,
            'family': family_by_number.get(pull['number']),
            'labels': pull['labels'],
            'label_to_add': None if label in pull['labels'] else label,
            'stale_lane_labels': [name for name in pull['labels'] if name.startswith(LABEL_PREFIX) and name != label],
        })
    lanes = {lane: sum(record['lane'] == lane for record in records) for lane in LANES}
    size_rule = sum(len(pull['files']) >= MANY_FILES or pull['additions'] + pull['deletions'] >= MANY_LINES
                    for pull in pulls)
    return {
        'repo': repo,
        'thresholds': {'many_files': MANY_FILES, 'many_lines': MANY_LINES, 'hot_file_prs': HOT_FILE_PRS},
        'summary': {'total': len(records), 'lanes': lanes, 'size_rule': size_rule,
                    'legacy_hook_pulls': [record['number'] for record in records
                                          if any(reason.startswith('legacy-hook-touched:') for reason in record['reasons'])]},
        'families': grouped,
        'hot_files': hot,
        'pulls': records,
    }


# --------------------------------------------------------------------------------- output

def render_json(report):
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n'


def _cell(text):
    return str(text).replace('\\', '\\\\').replace('|', '\\|').replace('\n', ' ')


def _short(text, limit=72):
    return text if len(text) <= limit else text[:limit - 3].rstrip() + '...'


def render_table(report):
    summary = report['summary']
    lanes = summary['lanes']
    out = [f"# Triage: {report['repo'] or 'current repository'}, {summary['total']} open PRs", '',
           f"Lanes: owner {lanes['owner']}, deep {lanes['deep']}, fast {lanes['fast']}. "
           f"Size rule alone (>={MANY_FILES} files or >={MANY_LINES} lines): {summary['size_rule']}.", '',
           '| PR | Lane | Files | +/- | Family | Reasons | Title |', '|---|---|---|---|---|---|---|']
    order = {lane: index for index, lane in enumerate(LANES)}
    for record in sorted(report['pulls'], key=lambda entry: (order[entry['lane']], entry['number'])):
        reasons = ', '.join(record['reasons']) or '-'
        out.append(f"| #{record['number']} | {record['lane']} | {len(record['files'])} | "
                   f"+{record['additions']}/-{record['deletions']} | {record['family'] or '-'} | "
                   f"{_cell(reasons)} | {_cell(_short(record['title']))} |")
    out += ['', '## Families', '']
    if report['families']:
        out += [f"- {group['name']} ({group['description']}): "
                + ', '.join(f'#{number}' for number in group['pulls']) for group in report['families']]
    else:
        out.append('- none')
    out += ['', f'## Hot files ({HOT_FILE_PRS}+ open PRs, oldest first)', '']
    if report['hot_files']:
        ranked = sorted(report['hot_files'].items(), key=lambda entry: (-len(entry[1]), entry[0]))
        out += [f"- `{path}` ({len(numbers)}): " + ', '.join(f'#{number}' for number in numbers)
                for path, numbers in ranked]
    else:
        out.append('- none')
    if summary['legacy_hook_pulls']:
        out += ['', '## Legacy hook PRs (to be closed per the standard)', '',
                '- ' + ', '.join(f'#{number}' for number in summary['legacy_hook_pulls'])]
    return '\n'.join(out) + '\n'


# ----------------------------------------------------------------------------- GitHub I/O

class GhError(RuntimeError):
    pass


class RateLimited(GhError):
    pass


def run_gh(args, runner=subprocess.run):
    result = runner(['gh', *args], capture_output=True, text=True, encoding='utf-8', cwd=ROOT, check=False)
    if result.returncode != 0:
        message = (result.stderr or result.stdout or '').strip()
        if 'rate limit' in message.lower() or 'http 429' in message.lower():
            raise RateLimited(f'GitHub API rate limit reached; not retrying: {message}')
        raise GhError(f"gh {' '.join(args[:3])} failed: {message}")
    return result.stdout


def parse_pages(text):
    """`gh api --paginate` prints one JSON array per page; join them into one list."""
    decoder, items, index = json.JSONDecoder(), [], 0
    while True:
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            return items
        page, index = decoder.raw_decode(text, index)
        items.extend(page if isinstance(page, list) else [page])


PR_FIELDS = 'number,title,author,headRefOid,createdAt,labels,isCrossRepository,isDraft,additions,deletions,changedFiles'


_REPO_PATTERN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$')
_SAFE_LABEL_PATTERN = re.compile(r'^[^\s\x00-\x1f\x7f].{0,99}$')


def _validate_repo(repo):
    if not isinstance(repo, str) or not _REPO_PATTERN.fullmatch(repo):
        raise ValueError(f'invalid repository name: {repo!r}')
    owner, name = repo.split('/', 1)
    if owner in ('.', '..') or name in ('.', '..'):
        raise ValueError(f'invalid repository name: {repo!r}')
    return repo


def _validate_pr_number(number):
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        raise ValueError(f'invalid pull request number: {number!r}')
    return number


def _validate_label(label):
    if not isinstance(label, str) or label.startswith('-') or not _SAFE_LABEL_PATTERN.fullmatch(label):
        raise ValueError(f'invalid label name: {label!r}')
    return label


def fetch_live(repo=None, runner=subprocess.run, limit=1000):
    """Raw open PRs, each with its full file list. Read-only gh calls only."""
    if repo is not None:
        repo = _validate_repo(repo)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError(f'invalid limit: {limit!r}')
    repo_args = ['--repo', repo] if repo else []
    pulls = json.loads(run_gh(['pr', 'list', *repo_args, '--state', 'open', '--limit', str(limit),
                               '--json', PR_FIELDS], runner))
    api_repo = repo or '{owner}/{repo}'  # gh fills the placeholders from the current checkout
    for pull in pulls:
        pr_num = _validate_pr_number(pull.get('number'))
        pull['files'] = parse_pages(run_gh(['api', '--paginate',
                                            f"repos/{api_repo}/pulls/{pr_num}/files?per_page=100"], runner))
    return pulls


def resolve_repo(runner=subprocess.run):
    return run_gh(['repo', 'view', '--json', 'nameWithOwner', '--jq', '.nameWithOwner'], runner).strip() or None


def apply_labels(report, repo=None, runner=subprocess.run):
    """Add missing lane labels and return failures. Stop with RateLimited on a rate limit."""
    if repo is not None:
        repo = _validate_repo(repo)
    repo_args = ['--repo', repo] if repo else []
    failures = []
    for record in report['pulls']:
        label = record['label_to_add']
        if not label:
            continue
        pr_num = _validate_pr_number(record.get('number'))
        label = _validate_label(label)
        try:
            run_gh(['pr', 'edit', str(pr_num), *repo_args, '--add-label', label], runner)
            print(f"#{pr_num}: added {label}", file=sys.stderr)
        except RateLimited as error:
            raise RateLimited(f"#{pr_num}: could not add {label}: {error}") from error
        except GhError as error:
            failures.append(pr_num)
            print(f"#{pr_num}: could not add {label}: {error}", file=sys.stderr)
    return failures


def load_input(path):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if isinstance(data, list):
        return None, data
    if not isinstance(data, dict):
        raise ValueError('input must be a PR list or an object with pulls')
    repo = data.get('repo')
    if repo is not None and not isinstance(repo, str):
        raise ValueError('the repository in the input file must be a string')
    return repo, data['pulls']


def save_input(path, repo, pulls):
    path = Path(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        with tempfile.NamedTemporaryFile(mode='w', dir=directory, delete=False, encoding='utf-8', newline='\n') as staged:
            json.dump({'repo': repo, 'pulls': pulls}, staged, ensure_ascii=False, indent=1)
        Path(staged.name).replace(path)


def main(argv=None, runner=subprocess.run):
    parser = argparse.ArgumentParser(description='Sort open pull requests into maintenance lanes '
                                                 '(lane:owner, lane:deep, lane:fast) from their real diffs. Read-only by default.')
    parser.add_argument('--repo', help='OWNER/NAME; default: the repository of this checkout')
    parser.add_argument('--from-json', metavar='FILE',
                        help='pre-fetched input instead of live gh calls: a list of PRs, or {"repo", "pulls"}; '
                             'each PR carries gh pr list fields plus "files" from the pulls/N/files API')
    parser.add_argument('--format', choices=('json', 'table'), default='table', help='output format (default: table)')
    parser.add_argument('--save-input', metavar='FILE', help='also write the fetched input to FILE for a later --from-json run')
    parser.add_argument('--apply-labels', action='store_true',
                        help='add missing lane labels; offline input needs a repository in the file or --repo')
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')

    try:
        if args.from_json:
            repo, raw = load_input(args.from_json)
            if (args.apply_labels or args.save_input) and repo and args.repo and repo.casefold() != args.repo.casefold():
                raise ValueError('--repo does not match the repository in the input file')
            repo = args.repo or repo
            if args.apply_labels and not repo:
                raise ValueError('--apply-labels requires a repository for --from-json')
        else:
            repo = args.repo or resolve_repo(runner)
            raw = fetch_live(repo, runner)
        report = triage([normalize_pull(pull) for pull in raw], repo)
        if args.save_input:
            save_input(args.save_input, repo, raw)
        sys.stdout.write(render_json(report) if args.format == 'json' else render_table(report))
        return 1 if args.apply_labels and apply_labels(report, repo, runner) else 0
    except RateLimited as error:
        print(error, file=sys.stderr)
        return 3
    except (GhError, OSError, ValueError, KeyError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
