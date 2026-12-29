"""Atomic write tests for extras/kapak-uretimi/uret.py (API PNG, AGY PNG, gallery HTML)."""
from argparse import Namespace
import base64
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT

spec = importlib.util.spec_from_file_location('uret', ROOT / 'extras/kapak-uretimi/uret.py')
uret = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uret)
# A synthetic four by four PNG.
IMAGE = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAIAAAAmkwkpAAAAEElEQVR4nGMQ0bCBIwbiOADAtAeBXFuxlwAAAABJRU5ErkJggg==')


class KapakAtomicWriteTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_api_accepts_auto_size_and_empty_usage(self):
        uret.check_size('auto')
        self.assertEqual(uret.cost({}), 0)

    def test_paid_image_and_gallery_are_replaced_and_a_retry_is_free(self):
        prompt = self.root / ('istanbul-' * 26 + 'ışık.txt')
        prompt.write_text('Boğazda gün doğumu', encoding='utf-8')
        out = self.root / 'kapak'
        args = ['api', '--prompts', str(prompt), '--out', str(out)]
        image = out / (prompt.stem + '.png')
        response = {'data': [{'b64_json': base64.b64encode(IMAGE).decode()}]}
        with (patch.object(uret, 'api_key', return_value=None),
              patch.object(uret, 'api_call', return_value=(response, None)) as call,
              patch.object(uret, 'donusturucu', return_value=(None, None)),
              patch.object(os, 'replace', wraps=os.replace) as replace):
            self.assertEqual(uret.main(args), 0)
            self.assertEqual(image.read_bytes(), IMAGE)
            replaced = {Path(c.args[1]) for c in replace.call_args_list}
            self.assertLessEqual({image, out / 'index.html'}, replaced)
            self.assertEqual(uret.main(args), 0)
            call.assert_called_once()

    def test_failed_png_replacement_leaves_the_previous_image(self):
        src, dst = self.root / 'src.png', self.root / 'dst.png'
        src.write_bytes(IMAGE)
        dst.write_bytes(b'previous')
        with patch.object(os, 'replace', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                uret.png_yap(src, dst)
        self.assertEqual(dst.read_bytes(), b'previous')
        ok, error = uret.png_yap(src, dst)
        self.assertTrue(ok, error)
        self.assertEqual(dst.read_bytes(), IMAGE)

    def test_windows_manifest_is_read_by_writer_and_audit(self):
        job = dict(id='kapak-1', dosya='kapak-1.png', durum='tamam', istek_hash='abc123')
        data = dict(kosular=[dict(yol='api', tarih='2026-12-25')], isler=[job])
        (self.root / 'manifest.json').write_text(json.dumps(data), encoding='utf-8-sig')
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            output = uret.Cikti(self.root, 'api')
            self.assertIn('kapak-1', output.rows)
            self.assertEqual(len(output.runs), 1)
            uret.cmd_denetle(Namespace(klasor=str(self.root), json=False))
        self.assertNotIn('manifest.json okunamadı', err.getvalue())

    def test_surec_oldur_taskkill_has_timeout_and_falls_back_to_kill(self):
        import subprocess
        from unittest.mock import Mock
        proc = Mock(pid=4242)
        proc.poll.return_value = None
        with (patch.object(uret.os, 'name', 'nt'),
              patch.object(uret.subprocess, 'run',
                           side_effect=subprocess.TimeoutExpired('taskkill', 10)) as run):
            uret.surec_oldur(proc)
        self.assertGreater(run.call_args.kwargs.get('timeout', 0), 0)
        proc.kill.assert_called_once()


if __name__ == '__main__':
    unittest.main()
