"""Regression tests for Hatirla's search/copy state machine (in-flight new query)."""
from pathlib import Path
import sys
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


class HatirlaStaleCopyRaceTest(unittest.TestCase):
    def setUp(self):
        # Complete the searches and the initial index refresh in the order the user sees them.
        pending = self.pending = []

        class Worker:
            def __init__(self, *, target, **kwargs):
                self.run = target

            def start(self):
                pending.append(self)

            def is_alive(self):
                return self in pending

            def join(self):
                if self.is_alive():
                    pending.remove(self)
                    self.run()

        results = {'alpha': _result('alpha', 'Alpha Secret', 'private passage', private=True),
                   'beta': _result('beta', 'Beta Public', 'public passage')}

        def search(_vault, _state, query):
            return {'status': 'tamam', 'sonuclar': [results[query]]}

        self.enterContext(patch.object(hatirla, 'threading', types.SimpleNamespace(Thread=Worker)))
        self.enterContext(patch.object(hatirla, 'refresh', return_value={'status': 'guncel'}))
        self.search = self.enterContext(patch.object(hatirla, 'search', side_effect=search))
        self.copy = self.enterContext(patch.object(hatirla, 'copy', return_value={'status': 'kopyalandi'}))

    def window(self, driver):
        with patch.dict(sys.modules, {'tkinter': _fake_tk(driver)}):
            hatirla.window(Path('.'), Path('.'), _fake_ui())

    def finish(self, root):
        self.pending[-1].join()
        root.drain()

    def change_query(self, root, entry, listing):
        self.finish(root)  # initial index refresh
        entry.text = 'alpha'
        root.handlers['<Return>'](None)
        self.finish(root)
        self.assertIn('Alpha Secret', listing.items[0])
        self.assertEqual(listing.curselection(), (0,))
        entry.text = 'beta'
        root.handlers['<Return>'](None)

    def test_double_enter_while_new_query_is_searching_never_copies_previous_results(self):
        def driver(root, entry, listing, _button, status):
            self.change_query(root, entry, listing)
            root.handlers['<Return>'](None)
            self.copy.assert_not_called()
            self.assertEqual(listing.items, [])
            self.assertEqual(status.options['text'], 'Aranıyor…')
            self.assertEqual(len(self.pending), 1)
            self.finish(root)
            self.assertIn('Beta Public', listing.items[0])
            root.handlers['<Return>'](None)
            self.copy.assert_called_once()
            self.assertEqual(self.copy.call_args.args[-1]['id'], 'beta')

        self.window(driver)

    def test_copy_button_while_new_query_is_searching_never_copies_previous_results(self):
        def driver(root, entry, listing, button, _status):
            self.change_query(root, entry, listing)
            button.handlers['<Button-1>'](None)
            listing.handlers['<Double-Button-1>'](None)
            self.copy.assert_not_called()
            # Clearing the query while the answer is in flight cancels it.
            entry.text = ''
            root.handlers['<Return>'](None)
            self.finish(root)
            self.assertEqual(listing.items, [])

        self.window(driver)

    def test_refresh_search_keeps_current_results_visible_until_answer_arrives(self):
        def driver(root, entry, listing, _button, _status):
            entry.text = 'alpha'
            root.handlers['<Return>'](None)
            self.finish(root)  # first search beats the index refresh
            self.assertEqual(listing.curselection(), (0,))
            self.finish(root)  # the refreshed index starts the search again
            self.assertIn('Alpha Secret', listing.items[0])
            self.assertEqual(listing.curselection(), (0,))
            self.finish(root)
            self.assertEqual([call.args[-1] for call in self.search.call_args_list], ['alpha', 'alpha'])

        self.window(driver)


if __name__ == '__main__':
    unittest.main()
