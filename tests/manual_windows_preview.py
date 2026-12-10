"""Explicit Windows probe for the Yakala image preview (#1076). It never writes a card.

It shows the two decoders apart: the GDI+ path and the Tk fallback, each with a real decoder, and with
--show the real preview window, closed by a physical Esc. Point --scripts at an installed vault's
.claude/scripts to probe the installed copy instead of this repo's template.

  py -3.13 tests/manual_windows_preview.py --out preview-probe
  py -3.13 tests/manual_windows_preview.py --image shot.png --out preview-probe
  py -3.13 tests/manual_windows_preview.py --show
  py -3.13 tests/manual_windows_preview.py --scripts "%USERPROFILE%\\Beyin\\.claude\\scripts" --show
"""
import argparse
import importlib
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import time
import zlib

ROOT = Path(__file__).resolve().parents[1]


def synthetic_png(width=2560, height=1440):
    """One-pixel stripes and a checker band: what text looks like to a scaler, without any font."""
    rows = []
    for row in range(height):
        line = bytearray()
        for column in range(width):
            if row < height // 2:
                value = 0x20 if column % 3 == 0 else 0xF0
            else:
                value = 0x20 if (column // 2 + row // 2) % 2 else 0xF0
            line += bytes((value, value, value))
        rows.append(b'\x00' + bytes(line))

    def chunk(kind, body):
        return len(body).to_bytes(4, 'big') + kind + body + zlib.crc32(body, zlib.crc32(kind)).to_bytes(4, 'big')
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(b''.join(rows), 6)) + chunk(b'IEND', b''))


def decode(y, root, picture, scale, gdi):
    """Run the preview decoder once; `gdi=False` makes GDI+ fail so the Tk fallback runs."""
    real, calls = y._win_resize_png, []

    def spy(data, width, height):
        out = real(data, width, height) if gdi else None
        calls.append({'target': [width, height], 'ok': out is not None})
        return out
    y._win_resize_png = spy
    try:
        start = time.perf_counter()
        image = y._preview_photo(root, dict(picture), scale)
        elapsed = round((time.perf_counter() - start) * 1000, 1)
    finally:
        y._win_resize_png = real
    return image, {'gdi_calls': calls, 'size': [image.width(), image.height()] if image else None, 'ms': elapsed,
                   'path': 'gdi+' if calls and calls[0]['ok'] else 'tk'}


def show(y, root, picture, timeout):
    """The real preview over a draft with a selection; the user presses Esc. Reports what survived."""
    import tkinter as tk
    root.deiconify()
    root.geometry('420x80+80+80')
    entry = tk.Entry(root, width=40)
    entry.pack(padx=12, pady=20)
    entry.insert(0, 'taslak not')
    entry.select_range(0, 6)
    entry.focus_force()
    root.update()
    close = y._image_preview(root, picture, entry)
    if close is None:
        return {'error': 'Önizleme açılamadı.'}
    print('Önizleme açık. Klavyeden Esc tuşuna basın (en çok %d sn).' % timeout, flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and any(isinstance(w, tk.Toplevel) for w in root.winfo_children()):
        root.update()
        time.sleep(0.02)
    closed = not any(isinstance(w, tk.Toplevel) for w in root.winfo_children())
    if not closed:
        close()
    root.update()
    selection = [entry.index('sel.first'), entry.index('sel.last')] if entry.selection_present() else None
    return {'closed_by_user': closed, 'draft': entry.get(), 'selection': selection,
            'focus_is_draft': root.focus_get() is entry,
            'ok': closed and entry.get() == 'taslak not' and selection == [0, 6] and root.focus_get() is entry}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Yakala önizlemesi: GDI+ ve Tk yolu ayrı ayrı, isteğe bağlı gerçek Esc')
    parser.add_argument('--scripts', type=Path, default=ROOT / 'template/.claude/scripts',
                        help='beyin_v3_yakala.py klasörü (kurulu kasa için <kasa>\\.claude\\scripts)')
    parser.add_argument('--image', type=Path, help='Bir PNG; yoksa yapay 2560x1440 desen')
    parser.add_argument('--out', type=Path, help='gdi.png ve tk.png bu klasöre yazılır')
    parser.add_argument('--show', action='store_true', help='Gerçek önizlemeyi aç; Esc ile siz kapatın')
    parser.add_argument('--timeout', type=int, default=60)
    args = parser.parse_args(argv)
    if os.name != 'nt':
        parser.error('Bu komut gerçek Windows masaüstü gerektirir.')
    sys.path.insert(0, str(args.scripts.resolve()))
    y = importlib.import_module('beyin_v3_yakala')
    import tkinter as tk

    work = Path(tempfile.mkdtemp(prefix='beyin-onizleme-probe-'))
    try:
        data = args.image.read_bytes() if args.image else synthetic_png()
        info = y.png_info(data)
        if not info:
            parser.error('PNG okunamadı ya da yakalama sınırlarını aşıyor.')
        shot = work / 'shot.png'
        shot.write_bytes(data[:info[2]])  # a capture's own temp copy, as the popup has it
        picture = {'path': str(shot), 'width': info[0], 'height': info[1]}
        root = tk.Tk()
        root.withdraw()
        try:
            room_w, room_h = int(root.winfo_screenwidth() * 0.75), int(root.winfo_screenheight() * 0.75) - 30
            scale = y._preview_fit(info[0], info[1], room_w, room_h)
            if scale >= 1:
                scale = 0.4  # the probe is about shrinking: GDI+ only runs below 100%
            report = {'module': str(Path(y.__file__).resolve()), 'python': sys.version.split()[0],
                      'tk': root.tk.call('info', 'patchlevel'), 'image': [info[0], info[1]], 'scale': scale}
            gdi_image, report['gdi'] = decode(y, root, picture, scale, gdi=True)
            tk_image, report['tk_fallback'] = decode(y, root, picture, scale, gdi=False)
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                for name, image in (('gdi.png', gdi_image), ('tk.png', tk_image)):
                    if image is not None:
                        image.write(str(args.out / name), format='png')
                report['outputs'] = str(args.out.resolve())
            if args.show:
                report['esc'] = show(y, root, picture, args.timeout)
        finally:
            root.destroy()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    ok = report['gdi']['path'] == 'gdi+' and report['tk_fallback']['path'] == 'tk' and report['tk_fallback']['size']
    return 0 if ok and report.get('esc', {}).get('ok', True) else 2


if __name__ == '__main__':
    sys.exit(main())
