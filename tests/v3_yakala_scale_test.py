"""Yakala, its image preview and Hatırla at the monitor's own DPI (#1672), with a fake user32 on every platform."""
import ctypes
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / name) for name in ('tests', 'template/.claude/scripts')]
import beyin_v3_hatirla as hatirla  # noqa: E402
import beyin_v3_yakala as y  # noqa: E402
import v3_hatirla_test as recall  # noqa: E402  (scripted tkinter stand-ins)
import v3_yakala_pano_test as pano  # noqa: E402

SOURCE, WORK, NOWHERE = 42, (0, 0, 3840, 2100), Path('olmayan-kasa')


def desktop(target, primary=96):
    """(call log, WinDLL) of a primary monitor and the one that shows window SOURCE."""
    log, user, shcore = [], Mock(), Mock()
    user.SetThreadDpiAwarenessContext.side_effect = lambda context: log.append('aware') or 1
    user.MonitorFromWindow.side_effect = lambda hwnd, flags: target if hwnd == SOURCE else primary

    def read(monitor, _kind, across, down):
        log.append('dpi')
        across._obj.value = down._obj.value = monitor
    shcore.GetDpiForMonitor.side_effect = read
    return log, patch.object(ctypes, 'WinDLL', {'user32': user, 'shcore': shcore}.__getitem__, create=True)


class Canvas(pano.Canvas):  # the scripted canvas plus each item's kind and place; counts writes to `coords`
    def __init__(self, root, **options):
        super().__init__(root, **options)
        self.kinds, self.places, self.moves = {}, {}, 0
        root.canvases = vars(root).get('canvases', []) + [self]

    def _add(kind):
        def create(self, *place, **options):
            item = self._create(**options)
            self.kinds[item], self.places[item] = kind, list(place[0] if isinstance(place[0], list) else place)
            return item
        return create
    create_text, create_polygon, create_line = _add('text'), _add('polygon'), _add('line')
    create_window, create_image, create_rectangle = _add('window'), _add('image'), _add('rectangle')
    find_all, type = lambda self: list(self.items), lambda self, item: self.kinds[item]
    cget = lambda self, option: str(self.options[option])
    itemcget = lambda self, item, option: str(self.items[item].get(option, 0))

    def coords(self, item, *place):
        if place:
            self.places[item], self.moves = list(place), self.moves + 1
        return self.places[item]


class ScaleTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, y, 'UI_SCALE', 1)

    def popup(self, dpi, primary=96, system='nt'):
        (log, dll), root, images, place = desktop(dpi, primary), pano.Root([]), [], Mock()
        root.tk = types.SimpleNamespace(call=lambda *args: log.append(args))
        fake, fake.font = types.ModuleType('tkinter'), types.ModuleType('tkinter.font')
        fake.Tk, fake.TclError = lambda: log.append('Tk') or root, RuntimeError
        fake.Canvas, fake.Entry, fake.Label, fake.StringVar = Canvas, pano.Entry, pano.Label, pano.StringVar
        fake.PhotoImage = lambda master, width, height: images.append((width, height)) or Mock()
        fake.font.Font = lambda **_options: types.SimpleNamespace(measure=lambda text: len(text) * 6 * y.UI_SCALE)
        sources = [dict(kind='text', value='uzun metin ' * 20, label='Pano metni', on=on, key=key) for on, key in ((1, 'm'), (0, 'n'))]
        ready = dict(context={'hwnd': SOURCE}, clip='', image=None, shot=None, sources=sources, sequence=None)
        answers = dict(_win_monitor=WORK, _win_managed_chrome=None, _win_focus=True, _win_hwnd=7, _style_mac=None,
                       _win_escape_guard=lambda: None, agent_settings={'client': 'kapali'}, _windows_prepare=ready,
                       _clipboard='', clipboard_image=None, _font=('Fake', 12))
        with patch.dict(sys.modules, {'tkinter': fake, 'tkinter.font': fake.font}), dll, patch.multiple(
                y, _win_place=place, os=types.SimpleNamespace(**{**vars(os), 'name': system, 'environ': {}}),
                **{name: Mock(return_value=value) for name, value in answers.items()}):
            y.popup(NOWHERE, {}, state=NOWHERE)
        return types.SimpleNamespace(log=log, images=images, place=place, size=root.size, canvases=root.canvases)

    def test_popup_keeps_its_layout_at_every_scale(self):
        plain = self.popup(96)
        height = int(plain.size.removeprefix('600x'))
        self.assertEqual((plain.images, [c.moves for c in plain.canvases]), ([(544, 56)] * 2, [0, 0]))  # untouched
        for dpi, wide, field in ((120, 750, (680, 70)), (144, 900, (816, 84)), (192, 1200, (1088, 112))):
            with self.subTest(dpi=dpi):
                now, size = self.popup(dpi), (wide, round(height * dpi / 96))
                self.assertEqual((now.size, now.images), ('%dx%d' % size, [field] * 2))
                x, _top, *placed = now.place.call_args.args[1:]
                self.assertEqual((x, *placed), ((3840 - wide) // 2, *size))
                for canvas, before in zip(now.canvases, plain.canvases, strict=True):
                    self.assertEqual(canvas.texts(), before.texts())  # the same words fit
                    for item, place in before.places.items():
                        for value, then in zip(canvas.places[item], place, strict=True):
                            self.assertIsInstance(value, int)  # half pixels bend a smoothed polygon
                            self.assertAlmostEqual(value, then * dpi / 96, delta=1)
                        if canvas.kinds[item] == 'window':
                            self.assertEqual(canvas.items[item]['width'], round(before.items[item]['width'] * dpi / 96))

    def test_awareness_precedes_tk_and_the_target_monitor_sets_the_points(self):
        for target, primary in ((120, 120), (96, 144), (192, 96)):
            with self.subTest(target=target, primary=primary):
                log = ['aware', 'Tk', 'dpi', ('tk', 'scaling', target / 72)]
                self.assertEqual((self.popup(target, primary).log, y.UI_SCALE), (log, target / 96))

    def test_nothing_is_scaled_off_windows(self):
        now = self.popup(192, 192, system='posix')
        self.assertEqual((y.UI_SCALE, now.log, now.images, [c.moves for c in now.canvases]), (1, ['Tk'], [], [0]))

    def test_preview_caption_room_follows_the_scale(self):
        for scale, room in ((1, 1545), (2, 1515)):
            with patch.multiple(y, UI_SCALE=scale, os=types.SimpleNamespace(name='posix'),
                                _preview_photo=Mock(return_value=None), _preview_fit=Mock(return_value=1.0)):
                y._image_preview(Mock(**{'winfo_screenwidth.return_value': 3840, 'winfo_screenheight.return_value': 2100}), {})
                self.assertEqual(y._preview_fit.call_args.args[2:], (2880, room))

    def test_recall_opens_beside_yakala_in_the_same_physical_pixels(self):
        for dpi, x, wide in ((96, 1016, 600), (120, 1020, 750), (192, 1032, 1200)):
            with self.subTest(dpi=dpi), patch.multiple(
                    y, _win_hwnd=Mock(return_value=SOURCE), _win_monitor=Mock(return_value=WORK), _style_mac=Mock(),
                    _win_managed_chrome=Mock(), _font=Mock(return_value=('Fake', 12))):
                env = y._recall_side_env(Mock(**{'winfo_rootx.return_value': 1000 - wide, 'winfo_rooty.return_value': 180,
                                                 'winfo_width.return_value': wide, 'winfo_height.return_value': 442}))
                calls, scripted = [], recall.Scripted(lambda window: window.root.destroy())
                scripted.module.Tk = type('Tk', (scripted.module.Tk,), {
                    'tk': Mock(), 'geometry': lambda self, value: calls.append(value),
                    'minsize': lambda self, *size: calls.append(size)})
                system = types.SimpleNamespace(**{**vars(os), 'name': 'nt', 'environ': env})
                with patch.dict(sys.modules, {'tkinter': scripted.module}), desktop(dpi)[1], patch.multiple(
                        hatirla, os=system, refresh=Mock(return_value={'status': 'guncel'})):
                    hatirla.window(NOWHERE, NOWHERE, y)
                self.assertEqual(calls, [(wide, 1), '+%d+180' % x])


if __name__ == '__main__':
    unittest.main()
