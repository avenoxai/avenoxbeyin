"""The Defuddle helper: fail-closed consent, and the warning when its text misses parts of the page.

No real package or external network is used; every source is synthetic.
"""
from contextlib import nullcontext
from email.message import Message
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.request

from local_server import ThreadingHTTPServer
from v3_in_process import beyin_here
from v3_package_helpers import ScratchDirectory, inherited_env, isolate_user_state, isolated_path, run_installer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yakala as y
isolate_user_state(y)  # card locks stay out of the real user state root


class TerminalInput(io.StringIO):
    """Synthetic human terminal input; real persistence and gate remain in use."""
    def isatty(self):
        return True


def approved_test_state(test):
    """Explicit synthetic consent for tests whose subject is an already-approved helper."""
    tmp = tempfile.TemporaryDirectory(prefix='approved-helper-state-')
    test.addCleanup(tmp.cleanup)
    state = Path(tmp.name)
    with patch('sys.stdin', TerminalInput('yes\n')), patch('sys.stderr', io.StringIO()):
        test.assertTrue(y._prompt_defuddle_approval(state))
    return state


class DefuddleConsentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='defuddle-consent-')
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        self.path = y._defuddle_approval_path(self.state)
        self.path.parent.mkdir(parents=True)
        self.record = {'schema': 1, 'approved': True, 'version': y.DEFUDDLE}
        for p in (patch.object(y, '_HelperNetwork', side_effect=lambda: nullcontext()),
                  patch.object(socket, 'getaddrinfo', return_value=[
                      (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]),
                  patch.object(socket, 'create_connection', side_effect=AssertionError('offline fixture')),
                  patch('sys.stderr', io.StringIO())):
            p.start()
            self.addCleanup(p.stop)

    def write(self, record):
        self.path.write_text(json.dumps(record), encoding='utf-8')

    def invoke(self, state):
        info = {}
        text = y.via_defuddle('https://example.com/article', {'npx': 'synthetic-npx'}, info, state=state)
        return text, info

    def assert_denied(self, stream):
        with patch('sys.stdin', stream), patch.object(y, '_run') as run:
            self.assertIsNone(self.invoke(self.state)[0])
            run.assert_not_called()

    def test_only_explicit_boolean_and_supported_integer_schema_grant(self):
        invalid = [[], None, True, 1, 'yes', {}]
        invalid += [dict(self.record, approved=v) for v in ('false', 'true', 1, 0, [], {}, None, False)]
        invalid += [dict(self.record, schema=v) for v in (True, 1.0, '1', 0, 2, None, [], {})]
        invalid += [{k: v for k, v in self.record.items() if k != missing}
                    for missing in ('approved', 'schema', 'version')]
        invalid += [dict(self.record, version='defuddle@0.0.0')]
        for record in invalid:
            with self.subTest(record=record):
                self.write(record)
                before = self.path.read_bytes()
                self.assertFalse(y._defuddle_approval_granted(self.state))
                self.assert_denied(TerminalInput('no\n'))
                self.assertEqual(self.path.read_bytes(), before)

    def test_malformed_unreadable_and_missing_records_deny(self):
        for raw in (b'{', b'\xff', b'', b'[' * 1100 + b']' * 1100, b' ' * 4097):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                self.assertFalse(y._defuddle_approval_granted(self.state))
        with patch.object(os, 'open', side_effect=PermissionError('synthetic unreadable file')):
            self.assertFalse(y._defuddle_approval_granted(self.state))
        self.path.unlink()
        self.assertFalse(y._defuddle_approval_granted(self.state))
        self.path.mkdir()
        self.assertFalse(y._defuddle_approval_granted(self.state))

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO')
    def test_fifo_and_regular_file_replaced_by_fifo_never_block(self):
        for replace in (False, True):
            with self.subTest(replace=replace):
                if replace:
                    self.write(self.record)
                else:
                    os.mkfifo(self.path)
                code = ("import sys, os; from pathlib import Path; "
                        f"sys.path.insert(0, {str(ROOT / 'template/.claude/scripts')!r}); "
                        "import beyin_v3_yakala as y\n"
                        "real_open = os.open\n"
                        "def replaced(path, flags):\n"
                        "    Path(path).unlink()\n"
                        "    os.mkfifo(path)\n"
                        "    return real_open(path, flags)\n"
                        + ("os.open = replaced\n" if replace else "")
                        + f"print(y._defuddle_approval_granted(Path({str(self.state)!r})))")
                result = subprocess.run([sys.executable, '-c', code], capture_output=True,
                                        text=True, env=inherited_env(), timeout=5)
                self.assertEqual((result.returncode, result.stdout.strip()), (0, 'False'), result.stderr)
                self.path.unlink()

    def test_linked_approval_is_not_accepted(self):
        target = self.path.with_name('target.json')
        target.write_text(json.dumps(self.record), encoding='utf-8')
        try:
            self.path.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assertFalse(y._defuddle_approval_granted(self.state))
        self.assertEqual(json.loads(target.read_text()), self.record)

    def test_approved_record_is_reused_without_reading_stdin_or_rewriting(self):
        self.write(self.record)
        before = self.path.read_bytes(), self.path.stat().st_mtime_ns
        with patch('sys.stdin', None), patch.object(y, '_prompt_defuddle_approval', side_effect=AssertionError('cached')), \
                patch.object(y, '_run', return_value=(0, json.dumps({'content': 'article ' * 30}), '')) as run:
            self.assertIsNotNone(self.invoke(self.state)[0])
        run.assert_called_once()
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)

    def test_missing_state_never_prompts_runs_or_selects_implicit_state(self):
        with patch('sys.stdin', TerminalInput('yes\n')), patch.object(y, '_run') as run, \
                patch.object(y, '_prompt_defuddle_approval') as prompt, \
                patch.object(y, 'resolve_state', side_effect=AssertionError('no implicit state')):
            result, info = self.invoke(None)
        self.assertIsNone(result)
        self.assertIn('state', info['uyari'])
        run.assert_not_called()
        prompt.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_noninteractive_input_is_never_read_even_if_yes_is_ready(self):
        for stream in (None, io.StringIO('yes\n'), Mock(isatty=Mock(return_value=False)),
                       Mock(isatty=Mock(side_effect=OSError('no terminal')))):
            with self.subTest(stream=type(stream).__name__):
                self.assert_denied(stream)
                if isinstance(stream, Mock):
                    stream.readline.assert_not_called()
                elif stream is not None:
                    self.assertEqual(stream.tell(), 0)
        closed = io.StringIO('yes\n')
        closed.close()
        with patch('sys.stdin', closed):
            self.assertFalse(y._prompt_defuddle_approval(self.state))
        self.assertFalse(self.path.exists())

    def test_interactive_denial_eof_interrupt_and_read_error_never_grant(self):
        for response in ('no\n', '', 'yesterday\n', 'yes please\n', '\n', 'yes' + ' ' * 130 + '\n'):
            with self.subTest(response=response):
                self.assert_denied(TerminalInput(response))
        for error in (EOFError(), KeyboardInterrupt(), OSError('read failure'), ValueError('closed stream')):
            with self.subTest(error=type(error).__name__):
                self.assert_denied(Mock(isatty=Mock(return_value=True), readline=Mock(side_effect=error)))
        self.assertFalse(self.path.exists())

    def test_interactive_explicit_consent_persists_original_schema(self):
        for reply in ('e\n', 'EVET\n', ' yes \n', 'Y\n'):
            with self.subTest(reply=reply), patch('sys.stdin', TerminalInput(reply)), \
                    patch.object(y, '_run', return_value=(0, json.dumps({'content': 'article ' * 30}), '')) as run:
                self.assertIsNotNone(self.invoke(self.state)[0])
                run.assert_called_once()
                self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), self.record)
                self.path.unlink()

    def test_cannot_save_consent_never_runs_helper(self):
        with patch('beyin_v3_sync.atomic', side_effect=PermissionError('read-only state')):
            self.assert_denied(TerminalInput('yes\n'))
        self.assertFalse(self.path.exists())

    def test_open_empty_or_partial_stdin_pipe_returns_without_waiting_for_eof(self):
        code = ('import sys; from pathlib import Path; '
                f'sys.path.insert(0, {str(ROOT / "template/.claude/scripts")!r}); '
                'import beyin_v3_yakala as y; '
                f'print(y._prompt_defuddle_approval(Path({str(self.state)!r})))')
        for pending in (b'', b'y', b'yes\n'):
            with self.subTest(pending=pending):
                child = subprocess.Popen([sys.executable, '-c', code], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=inherited_env())
                try:
                    if pending:
                        child.stdin.write(pending)
                        child.stdin.flush()
                    child.wait(timeout=5)  # stdin deliberately remains OPEN, unlike communicate(input=...)
                    self.assertEqual(child.returncode, 0)
                    self.assertEqual(child.stdout.read().decode().strip(), 'False')
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)
                    for stream in (child.stdin, child.stdout, child.stderr):
                        stream.close()
        self.assertFalse(self.path.exists())


HEADINGS = [f'How does synthetic topic {number} work?' for number in range(10)]
WORDS = 'This is a synthetic explanation of the captured topic. ' * 5


def source(headings=HEADINGS, tag='main'):
    return f'<html><{tag}>' + ''.join(f'<section><h3>{title}</h3><p>{WORDS}</p></section>'
                                    for title in headings) + f'</{tag}></html>'


def extracted(headings=HEADINGS):
    return '\n\n'.join(f'### {title}\n\n{WORDS}' for title in headings).strip()


class Response(io.BytesIO):
    def __init__(self, html, content_type='text/html; charset=utf-8'):
        super().__init__(html.encode() if isinstance(html, str) else html)
        self.headers = Message()
        self.headers['Content-Type'] = content_type
        self.read_sizes, self.delivered = [], 0

    def read(self, size=-1):
        self.read_sizes.append(size)
        return super().read(size)

    def read1(self, size=-1):
        self.read_sizes.append(size)
        part = super().read1(size)
        self.delivered += len(part)
        return part


class CompletenessTest(unittest.TestCase):
    def setUp(self):
        work = ScratchDirectory(prefix='yakala-completeness-')
        self.addCleanup(work.cleanup)
        self.vault = Path(work.name)
        self.saved = y.capture(self.vault, url='https://example.com/article')
        self.found = {key: None for key in ('npx', 'yt_dlp', 'whisper', 'pdftotext', 'ffmpeg')}
        self.found['npx'] = 'fixture-npx'
        self.opener = Mock()
        self.mock_tools = patch.object(y, 'tools', return_value=self.found)
        self.mock_tools.start()
        self.addCleanup(self.mock_tools.stop)
        dns = patch.object(y, '_safe_network_url', side_effect=lambda url: url)
        dns.start()
        self.addCleanup(dns.stop)

    def serve(self, answer):
        """A loopback site; `answer(request)` handles one GET. -> its port"""
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                answer(self)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 10)
        self.addCleanup(server.shutdown)
        return server.server_port

    def redirect(self, request, location):
        request.send_response(302)
        request.send_header('Location', location)
        request.end_headers()

    def assert_check(self, html, markdown, expected):
        self.assertEqual(y._completeness_check(html, markdown), expected)

    def run_capture(self, html, markdown, *, error=None, content_type='text/html; charset=utf-8'):
        state = approved_test_state(self)
        response = Response(html, content_type)
        self.opener.reset_mock()
        self.opener.open.return_value = response
        self.opener.open.side_effect = error
        with patch.object(y, '_run', return_value=(0, json.dumps({'content': markdown}), '')), \
                patch.object(y, '_public_opener', return_value=self.opener):
            result = y.process(self.vault, [self.saved['id']], state=state)
        card = y.find_card(self.vault, self.saved['id'])
        return result['kartlar'][0], card['meta'], (self.vault / card['meta']['ham']).read_text(), response

    def test_missing_sections_warn_in_result_card_and_human_output_without_appending_source(self):
        text = extracted(HEADINGS[:6])
        entry, meta, raw, response = self.run_capture(source(), text)
        self.assertEqual(entry['durum'], 'cikarildi')
        self.assertEqual(entry['yontem'], 'defuddle')
        self.assertIn('uyari', meta)
        self.assertEqual(meta['uyari'], entry['not'])
        self.assertIn('10', entry['not'])
        self.assertIn('4', entry['not'])
        self.assertIn('eksik olabilir', entry['not'])
        self.assertIn(entry['not'], y.human({'kartlar': [entry]}, 'isle'))
        self.assertIn(text, raw)
        self.assertNotIn(HEADINGS[-1], raw)
        self.opener.open.assert_called_once()
        self.assertEqual(set(response.read_sizes), {65536})  # bounded chunks, each checked against the deadline

    def test_heading_formatting_case_entities_duplicates_and_boilerplate_do_not_warn(self):
        card = y.find_card(self.vault, self.saved['id'])
        y.write_card(card['path'], dict(card['meta'], uyari='Previous section warning'), card['body'])
        titles = ['Error Analysis &amp; Data Collection', '<em>Choosing</em> a Useful Metric',
                  'When to <code>review</code> results', 'Reading [literal] brackets',
                  'Collecting data for a useful evaluation', 'Using a stable comparison dataset']
        html = source(titles + titles)
        noise = source(HEADINGS, 'div')
        for wrapper in ('nav', 'aside', 'header', 'footer', 'template'):
            html = html.replace('</main>', f'<{wrapper}>{noise}</{wrapper}></main>')
        for attrs in ('hidden', 'aria-hidden="true"', 'style="display: none"',
                      'style="visibility:hidden"', 'role="navigation"', 'class="sidebar"'):
            html = html.replace('</main>', f'<div {attrs}>{noise}</div></main>')
        md = ('ERROR ANALYSIS & Data Collection\n===============================\n\n'
              '## [Choosing a Useful Metric](https://example.com/metric)\n\n'
              'When to `review` results\n----------------------\n\n'
              '### Reading [literal] brackets\n\n'
              '## Collecting **data** for a useful evaluation\n\n'
              '## Using a stable comparison dataset\n\n' + WORDS)
        entry, meta, _, _ = self.run_capture(html, md)
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)

    def test_small_or_ambiguous_evidence_never_claims_incompleteness(self):
        fixtures = [(source(), extracted(HEADINGS[:8])),  # fewer than 3 missing
                    (source(HEADINGS[:4]), extracted(HEADINGS[:2])),  # too few source headings
                    (source(), extracted(['Unrelated topic on another response'])),  # no overlap
                    (source(tag='div'), extracted(HEADINGS[:6])),  # no semantic region
                    (source(tag='article') * 2, extracted(HEADINGS[:6])),  # multiple articles
                    (source() * 2, extracted(HEADINGS[:6]))]  # multiple main regions
        for html, md in fixtures:
            with self.subTest(html=html[:30], md=md[:30]):
                entry, meta, _, _ = self.run_capture(html, md)
                self.assertNotIn('uyari', meta)
                self.assertNotIn('not', entry)

    def test_retries_preserve_warning_when_unverifiable_and_clear_when_headings_present(self):
        first, meta, _, _ = self.run_capture(source(), extracted(HEADINGS[:6]))
        self.assertIn('uyari', meta)
        for html, error in (('', OSError('offline')), ('<html>no comparable structure</html>', None)):
            with self.subTest(error=error):
                entry, current, raw, _ = self.run_capture(html, extracted(), error=error)
                self.assertEqual(entry['durum'], 'cikarildi')
                self.assertEqual(current['uyari'], meta['uyari'])
                self.assertEqual(entry['not'], current['uyari'])
                self.assertIn(extracted(), raw)
        entry, meta, _, _ = self.run_capture(source(), extracted())
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)

    def test_fetch_failure_and_non_html_keep_extracted_content_without_new_warning(self):
        for error, content_type in ((OSError('offline'), 'text/html'), (None, 'application/json')):
            with self.subTest(error=error, content_type=content_type):
                entry, meta, raw, _ = self.run_capture(source(), extracted(HEADINGS[:6]),
                                                      error=error, content_type=content_type)
                self.assertEqual(entry['durum'], 'cikarildi')
                self.assertNotIn('uyari', meta)
                self.assertIn(extracted(HEADINGS[:6]), raw)
                self.opener.open.assert_called_once()

    def test_oversize_source_does_not_clear_existing_warning_from_partial_evidence(self):
        _, before, _, _ = self.run_capture(source(), extracted(HEADINGS[:6]))
        html = source(HEADINGS[:6]) + '<!--' + 'x' * 5_000_000
        entry, meta, _, response = self.run_capture(html, extracted(HEADINGS[:6]))
        self.assertEqual(meta['uyari'], before['uyari'])
        self.assertEqual(entry['not'], meta['uyari'])
        self.assertEqual(set(response.read_sizes), {65536})
        self.assertLessEqual(response.delivered, 5_000_000 + 65536)  # stops once the limit is passed

    def test_failed_defuddle_reuses_single_stdlib_fetch(self):
        entry, _, raw, _ = self.run_capture(source(), '')
        self.assertEqual(entry['yontem'], 'http')
        self.assertIn(HEADINGS[-1], raw)
        self.opener.open.assert_called_once()

    def test_heading_spellings_that_survive_extraction_are_not_missing(self):
        # Defuddle (Turndown) writes code spans, escapes "<" in prose and turns bare links into autolinks.
        links = ['https://example.com/one', 'https://example.com/two', 'person@example.com']
        cases = {
            'generic types in code': (
                ['Using List&lt;T&gt; safely', 'Using Map&lt;K,V&gt; safely', 'Using Set&lt;T&gt; safely'],
                ['Using `List<T>` safely', 'Using ``Map<K,V>`` safely', 'Using `Set<T>` safely']),
            'link syntax in code': ([f'Literal [option]({n}) syntax' for n in range(3)],
                                    [f'Literal `[option]({n})` syntax' for n in range(3)]),
            'escaped tags': (
                ['Styling the &lt;details&gt; element', 'Using &lt;canvas&gt; for charts',
                 'Wrapping text in &lt;pre&gt; blocks', 'Reading [literal] brackets safely'],
                ['Styling the \\<details> element', 'Using \\<canvas\\> for charts',
                 'Wrapping text in \\<pre> blocks', 'Reading \\[literal\\] brackets safely']),
            'autolinks': (['Documentation for ' + link for link in links],
                          ['Documentation for <' + link + '>' for link in links]),
            'line breaks': ([f'How does<br>topic {n} work?' for n in range(3)],
                            [f'How does topic {n} work?' for n in range(3)]),
        }
        for name, (titles, written) in cases.items():
            with self.subTest(name):
                self.assert_check(source(HEADINGS[:3] + titles), extracted(HEADINGS[:3] + written), {'uyari': None})

    def test_uncomparable_sources_are_unknown_not_complete(self):
        few, main, article = extracted(HEADINGS[:3]), source(HEADINGS[:3]), source(HEADINGS[:6], 'article')
        cases = {tag: (main.replace('</main>', f'<{tag}>' + source(HEADINGS[3:6], 'div') + f'</{tag}></main>'), few)
                 for tag in ('textarea', 'xmp', 'iframe', 'title')}
        cases.update({
            'article after main': (main + article, few), 'article before main': (article + main, few),
            'too deep': ('<div>' * 257 + source() + '</div>' * 257, extracted()),
            'too many headings': (source([f'Synthetic heading number {n}' for n in range(513)]), extracted()),
            'too many elements': (source(HEADINGS * 205), extracted()),
            'unclosed heading': ('<main><h3>Unclosed source heading', extracted()),
            'text larger than any source': (source(), 'x' * 5_000_001)})
        for name, (html, markdown) in cases.items():
            with self.subTest(name):
                self.assert_check(html, markdown, {})

    def test_article_inside_main_wins_over_outer_headings(self):
        html = '<main><h2>Other page-level material to ignore</h2>' + source(tag='article') + '</main>'
        entry, meta, _, _ = self.run_capture(html, extracted(HEADINGS[:6]))
        self.assertIn('uyari', meta)
        self.assertIn('10', entry['not'])

    def test_threshold_requires_both_count_and_fraction_and_matching_context(self):
        titles = [f'How does synthetic topic {number} work?' for number in range(13)]
        for total, retained, warns in ((12, 9, True), (13, 10, False), (6, 3, True), (6, 2, False)):
            with self.subTest(total=total, retained=retained):
                check = y._completeness_check(source(titles[:total]), extracted(titles[:retained]))
                self.assertEqual(bool(check.get('uyari')), warns)

    def test_revalidation_failure_preserves_extraction_and_never_opens_socket(self):
        card = y.find_card(self.vault, self.saved['id'])
        with patch.object(y, 'via_defuddle', return_value=extracted(HEADINGS[:6])), \
                patch.object(y, '_safe_network_url', side_effect=[card['meta']['url'], ValueError('private DNS')]), \
                patch.object(y, '_public_opener') as opener:
            text, method, warning = y.extract(self.vault, card, self.found)
        self.assertEqual((text, method, warning), (extracted(HEADINGS[:6]), 'defuddle', None))
        opener.assert_not_called()

    def test_any_failure_inside_the_optional_check_keeps_the_extracted_page(self):
        # html.parser raises AssertionError (3.11 before 3.11.14) or NotImplementedError on some
        # malformed declarations; such pages must still be captured, just without new evidence.
        for error in (AssertionError('unknown status keyword'), NotImplementedError('error()'), RecursionError()):
            with self.subTest(error=type(error).__name__), patch.object(y, '_completeness_check', side_effect=error):
                entry, meta, raw, _ = self.run_capture(source(), extracted(HEADINGS[:6]))
                self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'defuddle'))
                self.assertNotIn('uyari', meta)
                self.assertIn(extracted(HEADINGS[:6]), raw)

    def test_markup_stripping_stays_linear_on_hostile_page_text(self):
        # Unbounded patterns took ~14 s each on these 12k-character lines (quadratic backtracking).
        size = 12_000
        for md in ('[' * size, '`' * 2_000 + 'a' * size, '[a](' * (size // 4), '<' * size, '<a@' * (size // 3)):
            with self.subTest(md=md[:8]):
                started = time.monotonic()
                self.assertEqual(y._completeness_check(source(), extracted(HEADINGS[:6]) + '\n\n' + md)['uyari'][:20],
                                 'Metin eksik olabilir')
                self.assertLess(time.monotonic() - started, 2)

    def test_slow_source_cannot_hold_isle_past_the_check_budget(self):
        html, seen, pause = source().encode(), [], 0.2
        step = len(html) // 20 + 1

        def answer(request):
            seen.append(request.path)
            if request.path.startswith('/hop/'):  # each redirect is quick enough alone, the chain is not
                time.sleep(0.4)
                hop = int(request.path.rsplit('/', 1)[1])
                return self.redirect(request, f'/hop/{hop + 1}' if hop < 6 else '/slow')
            request.send_response(200)
            request.send_header('Content-Type', 'text/html; charset=utf-8')
            request.end_headers()
            try:  # every byte arrives well within the per-read timeout, the whole page takes far longer than the budget
                for start in range(0, len(html), step):
                    request.wfile.write(html[start:start + step])
                    request.wfile.flush()
                    time.sleep(pause)
            except OSError:
                pass

        port = self.serve(answer)
        dns, connect = socket.getaddrinfo, socket.create_connection

        def resolve(host, port, *args, **kwargs):
            if host == 'example.com':
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', port))]
            return dns(host, port, *args, **kwargs)

        def local_transport(address, timeout=30, source_address=None):
            self.assertEqual(address[0], '8.8.8.8')
            return connect(('127.0.0.1', port), timeout, source_address)

        card = {'meta': {'url': f'http://example.com:{port}/slow'}, 'body': ''}
        with patch.object(socket, 'getaddrinfo', side_effect=resolve), \
                patch.object(socket, 'create_connection', side_effect=local_transport), \
                patch.object(urllib.request, 'getproxies', return_value={}), \
                patch.object(y, 'CHECK_BUDGET', 0.5), patch.object(y, 'CHECK_TIMEOUT', 1), \
                patch.object(y, 'via_defuddle', return_value=extracted(HEADINGS[:6])):
            started = time.monotonic()
            info = {}
            self.assertEqual(y.extract(self.vault, card, self.found, info=info),
                             (extracted(HEADINGS[:6]), 'defuddle', None))
            self.assertLess(time.monotonic() - started, 2.5)
            self.assertNotIn('uyari', info)  # an unfinished read is unknown, not evidence either way
            pause = 0.05  # still twice the check budget: the fallback keeps its own limits
            self.assertIn(HEADINGS[-1], y.via_stdlib(card['meta']['url']))
            seen.clear()
            started = time.monotonic()
            self.assertIsNone(y._fetch_html(card['meta']['url'].replace('/slow', '/hop/0'), complete=True,
                                            budget=y.CHECK_BUDGET))
            self.assertLess(time.monotonic() - started, 2)
            self.assertLess(len(seen), 5)  # no further redirect is followed once the budget is spent

    def test_a_page_that_names_its_charset_only_in_meta_is_compared_and_saved_as_text(self):
        page = ('<html><head><meta charset="windows-1254"><title>Işık Şirketi</title></head><body><article>'
                '<h2>Çalışma saatleri</h2><p>' + 'Öğleden önce açığız, şimdi yazın. ' * 20 + '</p></article></body></html>')
        self.opener.open.side_effect = lambda *args, **kwargs: Response(page.encode('cp1254'), 'text/html')
        with patch.object(y, '_public_opener', return_value=self.opener):
            self.assertEqual(y._fetch_html('https://example.com/article', complete=True, budget=y.CHECK_BUDGET), page)
            text = y.via_stdlib('https://example.com/article')
        self.assertIn('# Işık Şirketi', text)
        self.assertIn('Çalışma saatleri', text)
        self.assertNotIn('\ufffd', text)

    # Defuddle 0.19.4 removes every class token ending in ":hidden", so a Tailwind note box with
    # "empty:hidden" (visible whenever it has content) vanishes even though all headings survive.
    NOTES = ['Keep each question atomic: one decision per question in the evaluator.',
             'If the provider refuses any question the run fails and writes no scores.',
             'Pin a version such as jev-1.13.0 when an evaluation threshold should stay stable.']

    def with_notes(self, headings=HEADINGS, notes=NOTES, cls='text-secondary prose empty:hidden', tag='div'):
        html = source(headings)
        for note in notes:
            html = html.replace('</p></section>', f'</p><{tag} class="{cls}"><p>{note}</p></{tag}></section>', 1)
        return html

    def test_lost_empty_hidden_notes_warn_even_when_every_heading_survives(self):
        card = y.find_card(self.vault, self.saved['id'])
        y.write_card(card['path'], dict(card['meta'], uyari='Previous section warning'), card['body'])
        entry, meta, raw, _ = self.run_capture(self.with_notes(), extracted())
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'defuddle'))
        self.assertIn('empty:hidden', meta['uyari'])
        self.assertIn(' 3 metin blogu', meta['uyari'])
        self.assertNotIn('h2/h3', meta['uyari'])
        self.assertEqual(entry['not'], meta['uyari'])
        self.assertIn(extracted(), raw)
        self.assertNotIn(self.NOTES[0], raw)
        # Defuddle's own retry can keep hidden elements: then the notes are present and the warning clears.
        md = extracted() + '\n\n' + '\n\n'.join('> **Note:** ' + note.replace('jev-1.13.0', '`jev-1.13.0`')
                                               for note in self.NOTES)
        entry, meta, _, _ = self.run_capture(self.with_notes(), md)
        self.assertNotIn('uyari', meta)
        self.assertNotIn('not', entry)

    def test_both_signals_are_reported_together(self):
        check = y._completeness_check(self.with_notes(), extracted(HEADINGS[:6]))
        self.assertIn('10 farkli h2/h3 basliginin 4 tanesi', check['uyari'])
        self.assertIn('(empty:hidden) 3 metin blogu', check['uyari'])
        self.assertEqual(check['uyari'].count('Metin eksik olabilir'), 1)

    def test_notes_alone_need_same_page_evidence_and_follow_defuddles_class_rule(self):
        few = HEADINGS[:4]
        self.assertIn('empty:hidden', y._completeness_check(self.with_notes(few), extracted(few))['uyari'])
        self.assertEqual(y._completeness_check(self.with_notes(few), extracted(few[:2])), {})  # other page?
        self.assertEqual(y._completeness_check(self.with_notes(few), extracted(['Unrelated heading elsewhere'])), {})
        for cls, tag in (('empty:hidden md:block', 'div'),  # a responsive show class: Defuddle keeps it
                         ('[&:empty]:hidden', 'div'),  # arbitrary variant: Defuddle keeps it
                         ('md:hidden', 'div'),  # viewport copies are often duplicates: not claimed
                         ('Empty:Hidden', 'div'),  # Defuddle compares class tokens case-sensitively
                         ('empty:hidden', 'aside'), ('empty:hidden', 'nav')):  # boilerplate is not compared
            with self.subTest(cls=cls, tag=tag):
                self.assertEqual(y._completeness_check(self.with_notes(cls=cls, tag=tag), extracted()),
                                 {'uyari': None})
        short = ['Copy', 'Was this page useful?', 'Edit on GitHub']  # fewer than five words
        self.assertEqual(y._completeness_check(self.with_notes(notes=short), extracted()), {'uyari': None})
        outside = source().replace('</main>', '</main><div class="empty:hidden"><p>' + self.NOTES[0] + '</p></div>')
        self.assertEqual(y._completeness_check(outside, extracted()), {'uyari': None})

    def test_note_blocks_compare_per_paragraph_and_list_item(self):
        items = ''.join(f'<li>{note}</li>' for note in self.NOTES)
        html = source().replace('</main>', f'<div class="empty:hidden"><p>Before you start, read these rules '
                                f'carefully.</p><ol>{items}</ol></div></main>')
        md = extracted() + '\n\nBefore you start, read these rules carefully.\n\n' + '\n'.join(
            f'{n}. {note}' for n, note in enumerate(self.NOTES, 1))
        self.assertEqual(y._completeness_check(html, md), {'uyari': None})  # list numbers do not split a match
        self.assertIn('(empty:hidden) 4 metin blogu', y._completeness_check(html, extracted())['uyari'])
        nested = source().replace('</main>', '<div class="empty:hidden"><p>Keep each <code>question</code> '
                                  'atomic, with <a href="/x">one decision</a> per question.</p></div></main>')
        md = extracted() + '\n\nKeep each `question` atomic, with [one decision](/x) per question.'
        self.assertEqual(y._completeness_check(nested, md), {'uyari': None})

    def test_info_is_optional_but_warning_is_still_returned(self):
        card = y.find_card(self.vault, self.saved['id'])
        with patch.object(y, 'via_defuddle', return_value=extracted(HEADINGS[:6])), \
                patch.object(y, '_fetch_html', return_value=source()):
            text, method, warning = y.extract(self.vault, card, self.found)
        self.assertEqual((text, method), (extracted(HEADINGS[:6]), 'defuddle'))
        self.assertIn('eksik olabilir', warning)

    @unittest.skipUnless(os.name == 'posix', 'the installed npx stand-in is a shell wrapper')
    def test_real_installed_cli_warns_with_one_guarded_source_retrieval(self):
        vault, state, bin_dir = (self.vault / name for name in ('installed-vault', 'state', 'bin'))
        vault.mkdir()
        bin_dir.mkdir()
        env = inherited_env(HOME=str(self.vault / 'home'), APPDATA=str(self.vault / 'appdata'),
                            BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        # The fixture serves only synthetic HTML over loopback. No configured proxy or external
        # network can be used by this subprocess. Production URL/DNS/redirect guards still run.
        for key in list(env):
            if key.lower().endswith('_proxy'):
                env.pop(key)
        installed = run_installer(vault, state, env, timeout=120, text=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        (bin_dir / 'answer.json').write_text(json.dumps({'content': extracted(HEADINGS[:6])}))
        helper = bin_dir / 'helper.py'
        helper.write_text("import sys\nfrom pathlib import Path\n"
                          "root = Path(__file__).parent\n"
                          "with (root / 'calls.txt').open('a') as calls: calls.write(repr(sys.argv[1:]) + '\\n')\n"
                          "print((root / 'answer.json').read_text())\n")
        npx = bin_dir / 'npx'
        npx.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, str(helper)]) + ' "$@"\n')
        npx.chmod(0o755)
        seen, html = [], source().encode()

        def answer(request):
            seen.append(request.path)
            if request.path == '/article':
                return self.redirect(request, '/final')
            request.send_response(200)
            request.send_header('Content-Type', 'text/html; charset=utf-8')
            request.send_header('Content-Length', str(len(html)))
            request.end_headers()
            request.wfile.write(html)

        port = self.serve(answer)
        (bin_dir / 'sitecustomize.py').write_text(
            "import socket, sys\nsys.stdin.isatty = lambda: True\nreal_connect = socket.create_connection\nreal_dns = socket.getaddrinfo\n"
            "def dns(host, port, *args, **kwargs):\n"
            "    if host == '127.0.0.1': return real_dns(host, port, *args, **kwargs)\n"
            "    assert host == 'example.com', host\n"
            "    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', port))]\n"
            "def connect(address, timeout=30, source_address=None):\n"
            "    assert address[0] == '8.8.8.8', address\n"
            f"    return real_connect(('127.0.0.1', {port}), timeout, source_address)\n"
            "socket.getaddrinfo = dns\nsocket.create_connection = connect\n")
        env.update(PYTHONPATH=str(bin_dir), PATH=isolated_path(bin_dir))

        added = json.loads(beyin_here(vault, env, 'yakala', 'ekle', f'http://example.com:{port}/article').stdout)
        self.assertEqual(seen, [])
        # This fixture exercises an approved synthetic helper, not the HTTP fallback.
        result = subprocess.run([sys.executable, str(vault / 'beyin.py'), 'yakala', 'isle', added['id']], cwd=vault,
                                env=env, input='yes\n', capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = json.loads(result.stdout)['kartlar'][0]
        self.assertTrue(y._defuddle_approval_granted(state))
        self.assertEqual((entry['durum'], entry['yontem']), ('cikarildi', 'defuddle'))
        self.assertIn('not', entry)
        self.assertEqual(seen, ['/article', '/final'])
        self.assertEqual(len((bin_dir / 'calls.txt').read_text().splitlines()), 1)
        meta = y.find_card(vault, added['id'])['meta']
        self.assertEqual(entry['not'], meta['uyari'])
        self.assertIn('eksik olabilir', entry['not'])
        self.assertIn(entry['not'], y.human({'kartlar': [entry]}, 'isle'))
        self.assertNotIn(HEADINGS[-1], (vault / entry['ham']).read_text())

    def test_no_html_check_for_video_clipped_text_or_files(self):
        selections = [('text', {'text': WORDS}), ('file', {}),
                      ('video', {'url': 'https://www.youtube.com/watch?v=fixture'})]
        file = self.vault / 'fixture.txt'
        file.write_text(WORDS)
        selections[1][1]['files'] = [file]
        with patch.object(y, '_public_opener', side_effect=AssertionError('unexpected fetch')), \
                patch.object(y, 'via_youtube', return_value=(WORDS, 'defuddle', None)):
            for _, args in selections:
                card = y.find_card(self.vault, y.capture(self.vault, **args)['id'])
                self.assertTrue(y.extract(self.vault, card, self.found, info={})[0])
            clipped = y.find_card(self.vault, self.saved['id'])
            clipped['body'] = '## Icerik\n\n' + WORDS
            self.assertEqual(y.extract(self.vault, clipped, self.found, info={})[1], 'web-clipper')


if __name__ == '__main__':
    unittest.main()
