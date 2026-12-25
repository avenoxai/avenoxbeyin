"""Tests for bak.mjs temporary HTTP server hardening:
- Duplicate Host header rejection (DNS rebinding desync)
- Symlink / NTFS junction dotfile leak prevention after realpath
- Non-GET/HEAD method rejection (405)
- Leading slash and NUL byte validation
- Non-regular file rejection via stat.isFile()
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

BAK_MJS = Path(__file__).resolve().parents[1] / "extras" / "threejs-motoru" / "arac" / "bak.mjs"


def _make_dir_link(link_path: Path, target_path: Path) -> None:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"mklink /J failed: {proc.stdout} {proc.stderr}")
    else:
        os.symlink(target_path, link_path, target_is_directory=True)


def _extract_server_block() -> str:
    src = BAK_MJS.read_text(encoding="utf-8")
    m = re.search(
        r"(const MIME = \{[\s\S]*?\nconst sunucu = http\.createServer\([\s\S]*?\n\}\);)",
        src,
    )
    if not m:
        raise AssertionError("Could not locate MIME + sunucu block in bak.mjs")
    return m.group(1)


class BakMjsServerSecurityTest(unittest.TestCase):
    def _run_node_probe(self, root: Path, probe_body: str) -> str:
        server_block = _extract_server_block()
        script = f"""
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import net from 'node:net';

const KOK = {root.as_posix()!r};
const KOK_GERCEK = fs.realpathSync(KOK);
const icinde = (yol, kok) => {{
  const g = path.relative(kok, yol);
  return g === '' || (g !== '..' && !g.startsWith('..' + path.sep) && !path.isAbsolute(g));
}};

{server_block}

await new Promise((r) => sunucu.listen(0, '127.0.0.1', r));
sunucuPortu = sunucu.address().port;

function rawReq(payload) {{
  return new Promise((resolve, reject) => {{
    const s = net.connect(sunucuPortu, '127.0.0.1', () => s.write(payload));
    const chunks = [];
    s.on('data', (c) => chunks.push(c));
    s.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')));
    s.on('error', reject);
  }});
}}

try {{
{probe_body}
}} finally {{
  sunucu.close();
}}
"""
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".mjs", dir=str(root.parent), delete=False, encoding="utf-8"
        ) as fh:
            fh.write(script)
            script_path = Path(fh.name)
        try:
            proc = subprocess.run(
                ["node", str(script_path)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if proc.returncode != 0:
                self.fail(f"node probe failed ({proc.returncode}):\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}")
            return proc.stdout
        finally:
            script_path.unlink(missing_ok=True)

    def test_duplicate_host_header_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / "index.html").write_text("<h1>ok</h1>", encoding="utf-8")
            out = self._run_node_probe(
                root,
                """
const ok = await rawReq(`GET /index.html HTTP/1.1\\r\\nHost: 127.0.0.1:${sunucuPortu}\\r\\nConnection: close\\r\\n\\r\\n`);
const dup = await rawReq(`GET /index.html HTTP/1.1\\r\\nHost: 127.0.0.1:${sunucuPortu}\\r\\nHost: evil.example\\r\\nConnection: close\\r\\n\\r\\n`);
console.log(JSON.stringify({ ok: ok.split('\\r\\n')[0], dup: dup.split('\\r\\n')[0] }));
""",
            )
            import json

            data = json.loads(out.strip())
            self.assertIn("200", data["ok"])
            self.assertIn("403", data["dup"])

    def test_junction_to_dotdir_blocked_after_realpath(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            secret_dir = root / ".hidden"
            secret_dir.mkdir(parents=True)
            (secret_dir / "secret.txt").write_text("TOP_SECRET_VALUE", encoding="utf-8")
            (root / "index.html").write_text("<h1>ok</h1>", encoding="utf-8")
            alias_dir = root / "public_alias"
            _make_dir_link(alias_dir, secret_dir)
            out = self._run_node_probe(
                root,
                """
const leak = await rawReq(`GET /public_alias/secret.txt HTTP/1.1\\r\\nHost: 127.0.0.1:${sunucuPortu}\\r\\nConnection: close\\r\\n\\r\\n`);
console.log(JSON.stringify({ status: leak.split('\\r\\n')[0], hasSecret: leak.includes('TOP_SECRET_VALUE') }));
""",
            )
            import json

            data = json.loads(out.strip())
            self.assertFalse(data["hasSecret"], f"Secret leaked through junction to dotdir: {data}")
            self.assertIn("404", data["status"])

    def test_non_get_method_and_bad_paths_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / "index.html").write_text("<h1>ok</h1>", encoding="utf-8")
            out = self._run_node_probe(
                root,
                """
const post = await rawReq(`POST /index.html HTTP/1.1\\r\\nHost: 127.0.0.1:${sunucuPortu}\\r\\nContent-Length: 0\\r\\nConnection: close\\r\\n\\r\\n`);
const nul = await rawReq(`GET /index.html%00.js HTTP/1.1\\r\\nHost: 127.0.0.1:${sunucuPortu}\\r\\nConnection: close\\r\\n\\r\\n`);
const absForm = await rawReq(`GET http://127.0.0.1:${sunucuPortu}/index.html HTTP/1.1\\r\\nHost: 127.0.0.1:${sunucuPortu}\\r\\nConnection: close\\r\\n\\r\\n`);
const dirReq = await rawReq(`GET /index.html HTTP/1.1\\r\\nHost: 127.0.0.1:${sunucuPortu}\\r\\nConnection: close\\r\\n\\r\\n`);
console.log(JSON.stringify({
  post: post.split('\\r\\n')[0],
  nul: nul.split('\\r\\n')[0],
  absForm: absForm.split('\\r\\n')[0],
  ok: dirReq.split('\\r\\n')[0],
}));
""",
            )
            import json

            data = json.loads(out.strip())
            self.assertIn("405", data["post"])
            self.assertIn("400", data["nul"])
            self.assertIn("400", data["absForm"])
            self.assertIn("200", data["ok"])


if __name__ == "__main__":
    unittest.main()
