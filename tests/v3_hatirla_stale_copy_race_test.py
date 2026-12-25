"""Regression tests for Hatirla's search/copy state machine (in-flight new query)."""
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hatirla as hatirla


def _result(ident, title, passage, *, private=False):
    return {
        'id': ident,
        'kaynak': f'notes/{ident}.md',
        'surum': 'a' * 64,
        'revizyon': 1,
        'ozel': private,
        'baslik': title,
        'kaynak_satiri': f'{title} · notes/{ident}.md',
        'ozet': passage,
        'alinti': passage,
    }


def _fake_ui():
    palette = {
        'bg': '#000', 'line': '#111', 'text': '#fff', 'muted': '#888', 'soft': '#ccc',
        'faint': '#555', 'field': '#222', 'card': '#222', 'card_line': '#333',
        'accent': '#fa0', 'selected': '#444', 'key': '#222', 'key_line': '#333', 'ok': '#0f0',
    }
    return types.SimpleNamespace(
        PALETTE=palette,
        _win_dpi=lambda: None,
        _popup_bounds=lambda _work: (600, 460),
        _popup_position=lambda _work, _w, _h: (100, 100),
        _win_managed_chrome=lambda _root: None,
        _win_place=lambda _root, _x, _y: None,
        _style_mac=lambda **_kw: None,
        _serif=lambda _size: ('serif', _size),
        _font=lambda _size, _weight='normal': ('sans', _size, _weight),
        _typed_char=lambda char, _sym: char,
    )


def _fake_tk(driver):
    made = []

    class TclError(Exception):
        pass

    class Widget:
        def __init__(self, master=None, **options):
            self.options = dict(options)
            self.handlers = {}
            made.append(self)

        def configure(self, **options):
            self.options.update(options)

        config = configure

        def bind(self, sequence, handler, add=None):
            self.handlers[sequence] = handler

        def __getattr__(self, name):
            if name.startswith('__'):
                raise AttributeError(name)
            return lambda *args, **options: None

    class Frame(Widget):
        pass

    class Label(Widget):
        pass

    class Entry(Widget):
        def __init__(self, master=None, **options):
            super().__init__(master, **options)
            self.text = ''

        def get(self):
            return self.text

        def insert(self, _index, text):
            self.text += text

    class Listbox(Widget):
        def __init__(self, master=None, **options):
            super().__init__(master, **options)
            self.items = []
            self.chosen = ()

        def insert(self, _index, text):
            self.items.append(text)

        def delete(self, *_args):
            self.items = []

        def curselection(self):
            return self.chosen

        def selection_set(self, index):
            self.chosen = (index,)

        def selection_clear(self, *_args):
            self.chosen = ()

    class Tk(Widget):
        def __init__(self):
            super().__init__()
            self.timers = []
            self.alive = True

        def winfo_screenwidth(self):
            return 1440

        def winfo_screenheight(self):
            return 900

        def after(self, _delay, handler, *args):
            self.timers.append((handler, args))

        def destroy(self):
            self.alive = False

        def drain(self):
            pending, self.timers = self.timers, []
            for handler, args in pending:
                if self.alive:
                    handler(*args)

        def mainloop(self):
            entry = next(w for w in made if isinstance(w, Entry))
            listing = next(w for w in made if isinstance(w, Listbox))
            copy_button = next(w for w in made if isinstance(w, Label) and w.options.get('text') == 'Kopyala')
            status = next(w for w in made if isinstance(w, Label) and w.options.get('text') == 'Yaz, Enter ile ara.')
            driver(self, entry, listing, copy_button, status)
            self.destroy()

    return types.SimpleNamespace(
        TclError=TclError, Frame=Frame, Label=Label, Entry=Entry, Listbox=Listbox, Tk=Tk
    )


def _wait_for(predicate, timeout=2.0):
    deadline = threading.Event()
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return True
        deadline.wait(0.01)
    return predicate()


class HatirlaStaleCopyRaceTest(unittest.TestCase):
    def test_double_enter_while_new_query_is_searching_never_copies_previous_results(self):
        alpha = _result('alpha', 'Alpha Secret', 'alpha private passage', private=True)
        beta = _result('beta', 'Beta Public', 'beta public passage', private=False)
        beta_started = threading.Event()
        beta_release = threading.Event()
        searches = []
        copied = []

        def fake_search(_vault, _state, query):
            searches.append(query)
            if query == 'alpha':
                return {'status': 'tamam', 'sonuclar': [alpha]}
            beta_started.set()
            beta_release.wait(2.0)
            return {'status': 'tamam', 'sonuclar': [beta]}

        def fake_copy(_vault, _state, result):
            copied.append(result['id'])
            return {'status': 'kopyalandi', 'kaynak': result['kaynak'], 'yontem': 'test'}

        observed = {}

        def driver(root, entry, listing, _copy_button, status):
            entry.text = 'alpha'
            root.handlers['<Return>'](None)
            self.assertTrue(_wait_for(lambda: searches == ['alpha']))
            for _ in range(20):
                root.drain()
                if listing.items:
                    break
                threading.Event().wait(0.01)
            self.assertEqual(len(listing.items), 1)
            self.assertIn('Alpha Secret', listing.items[0])

            entry.text = 'beta'
            root.handlers['<Return>'](None)
            self.assertTrue(beta_started.wait(2.0))
            observed['status_during_search'] = status.options.get('text')
            observed['rows_during_search'] = list(listing.items)

            # Pressing Enter again while 'beta' is still searching must not release 'alpha'
            # or start a redundant duplicate search for 'beta'.
            root.handlers['<Return>'](None)
            beta_release.set()
            for _ in range(30):
                root.drain()
                if listing.items and 'Beta Public' in listing.items[0]:
                    break
                threading.Event().wait(0.01)
            observed['rows_after_beta'] = list(listing.items)

        with patch.dict(sys.modules, {'tkinter': _fake_tk(driver)}), \
                patch.object(hatirla, 'refresh', return_value={'status': 'guncel'}), \
                patch.object(hatirla, 'search', side_effect=fake_search), \
                patch.object(hatirla, 'copy', side_effect=fake_copy):
            hatirla.window(Path('.'), Path('.'), _fake_ui())

        self.assertEqual(copied, [], f'stale note copied while new query was searching: {copied}')
        self.assertEqual(searches.count('beta'), 1, f'duplicate search started for in-flight query: {searches}')
        self.assertEqual(observed['rows_during_search'], [])
        self.assertEqual(observed['status_during_search'], 'Aranıyor…')
        self.assertEqual(len(observed['rows_after_beta']), 1)
        self.assertIn('Beta Public', observed['rows_after_beta'][0])

    def test_copy_button_while_new_query_is_searching_never_copies_previous_results(self):
        alpha = _result('alpha', 'Alpha Secret', 'alpha private passage', private=True)
        beta = _result('beta', 'Beta Public', 'beta public passage', private=False)
        beta_started = threading.Event()
        beta_release = threading.Event()
        copied = []

        def fake_search(_vault, _state, query):
            if query == 'alpha':
                return {'status': 'tamam', 'sonuclar': [alpha]}
            beta_started.set()
            beta_release.wait(2.0)
            return {'status': 'tamam', 'sonuclar': [beta]}

        def fake_copy(_vault, _state, result):
            copied.append(result['id'])
            return {'status': 'kopyalandi', 'kaynak': result['kaynak'], 'yontem': 'test'}

        def driver(root, entry, listing, copy_button, _status):
            entry.text = 'alpha'
            root.handlers['<Return>'](None)
            for _ in range(20):
                root.drain()
                if listing.items:
                    break
                threading.Event().wait(0.01)
            self.assertEqual(len(listing.items), 1)

            entry.text = 'beta'
            root.handlers['<Return>'](None)
            self.assertTrue(beta_started.wait(2.0))
            copy_button.handlers['<Button-1>'](None)
            listing.handlers['<Double-Button-1>'](None)
            beta_release.set()
            for _ in range(30):
                root.drain()
                if listing.items and 'Beta Public' in listing.items[0]:
                    break
                threading.Event().wait(0.01)

        with patch.dict(sys.modules, {'tkinter': _fake_tk(driver)}), \
                patch.object(hatirla, 'refresh', return_value={'status': 'guncel'}), \
                patch.object(hatirla, 'search', side_effect=fake_search), \
                patch.object(hatirla, 'copy', side_effect=fake_copy):
            hatirla.window(Path('.'), Path('.'), _fake_ui())

        self.assertEqual(copied, [], f'stale note copied via button/double-click: {copied}')

    def test_refresh_search_keeps_current_results_visible_until_answer_arrives(self):
        alpha = _result('alpha', 'Alpha Note', 'alpha passage')
        refresh_done = threading.Event()
        search_calls = []

        def fake_refresh(_vault, _state):
            refresh_done.wait(2.0)
            return {'status': 'guncel'}

        def fake_search(_vault, _state, query):
            search_calls.append(query)
            return {'status': 'tamam', 'sonuclar': [alpha]}

        observed = {}

        def driver(root, entry, listing, _copy_button, _status):
            entry.text = 'alpha'
            root.handlers['<Return>'](None)
            for _ in range(20):
                root.drain()
                if listing.items:
                    break
                threading.Event().wait(0.01)
            self.assertEqual(len(listing.items), 1)
            self.assertEqual(listing.curselection(), (0,))

            # Release background refresh so it triggers run_search(found['query']) (again=True).
            refresh_done.set()
            for _ in range(20):
                root.drain()
                if len(search_calls) >= 2:
                    break
                threading.Event().wait(0.01)
            observed['rows_during_refresh'] = list(listing.items)
            observed['selection_during_refresh'] = listing.curselection()
            for _ in range(20):
                root.drain()
                threading.Event().wait(0.01)

        with patch.dict(sys.modules, {'tkinter': _fake_tk(driver)}), \
                patch.object(hatirla, 'refresh', side_effect=fake_refresh), \
                patch.object(hatirla, 'search', side_effect=fake_search):
            hatirla.window(Path('.'), Path('.'), _fake_ui())

        self.assertEqual(search_calls, ['alpha', 'alpha'])
        self.assertEqual(len(observed['rows_during_refresh']), 1)
        self.assertEqual(observed['selection_during_refresh'], (0,))


if __name__ == '__main__':
    unittest.main()
