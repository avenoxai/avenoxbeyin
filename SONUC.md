# SONUC: Windows audit without a Windows machine

Base `fda80860` (3.34.0). Nothing ran on real Windows or on PowerShell 5.1. "Sure" = how sure I am without Windows.

**Do not take `b2616440` or `d93aef90` as they are.** See "Left for the maintainer".

## In

| Commit | Problem for the user | Sure |
| --- | --- | --- |
| `835138fc` kapi | Going from Python 3.11 to 3.12+ made every linked folder "stale" (volume serial 32 or 64 bits) | high on NTFS, ReFS unknown |
| `d93aef90` launcher | After a Python upgrade `beyin` stayed bound to the old Python; `repair` did nothing. **Needs diff B** | high |
| `b2616440` state | `\\?\C:\` state path (Claude desktop app) on Python 3.11-3.13: no hook context, `doctor` and `update` fail. **Needs diff A** | high on the failure, medium on how many people |
| `915ecd34` extras | hivemind `git` and the kulak-goz check waited forever after the time limit | high on the mechanism |
| `1d50ac8b` extras | A second three.js server or usage panel could take a port in use | high |
| `e404144f` ruya | Scheduled tasks did not run on battery and opened a console window. Old tasks must be registered again (README) | battery high, `pythonw` medium |
| `269a2e29` ruya | The printed close command broke on backslashes and on a space in the user name | high |
| `6b054620` uzun-cikti | The hook always used `py -3`, also where there is no `py` | high, except a Python path with spaces under PowerShell |
| `7767ee4d` doktor (V2) | `"$env:USERNAME:(F)"` expands to `(F)`, so `icacls` grants nobody | high (expansion seen in pwsh 7.4) |
| `2eab666b` | New tests leave no `__pycache__`; the panel no longer fails on a `\\?\UNC\` path | high |

## Numbers and tests

- 370 closed issues since 12 November, 194 mention Windows; five read-only audits, one independent attempt to break the first eight commits.
- Full suite on `b2616440` (532 modules, Python 3.13, Linux): 4 modules failed. Two also fail on the base (`v3_extras_kapak_codex_sandbox_test`, `v3_uninstall_user_text_test`). **Two are mine** (`v3_cli_context_test`, `v3_extras_web_kopru_test`) and stay red until diff A.
- **No full suite after that.** For the later commits I ran only the modules they touch, all green. On Linux 5 of 6 Rüya scheduler tests skip; under pwsh 7.4 with an adapted copy 5 of 6 passed, the other fails there on the Linux path separator.
- `v3_file_uri_test` also ran on 3.11. Not run: 3.12, 3.14, macOS, `evaluate_v3.py`.

## Left out, and why

- Edits under `template/.claude/` started to ask for an approval that nobody can give; two calls stayed unanswered. The three commits above that touch that folder were made before this.
- `yakala kur` or `launcher install --add-path` from Store Python or the Claude desktop app: the links and `beyin.exe` probably land in the app's private folder, and success is reported. Needs one look on Windows (`shell:startup`).
- Rüya opens SQLite with raw `as_uri()` in 10 places (`corpus`, `delivery`, `queue_store`, `trial`, `strategy`, `center`): same `\\?\` problem, not fixed.
- video-motoru and three.js checks have the same endless wait, but only with a hanging `npx`/`npm`.
- Already in open pull requests: BOM files, short file locks (#1931), Turkish Python path in `schedule.ps1` (#1964).
- Not checked: real OneDrive placeholders, UNC state, ACLs, antivirus locks, Task Scheduler, Credential Manager.

No pull requests or issues were assigned, so there is no `replies/`.

## Left for the maintainer

- **`b2616440` is broken without diff A.** `beyin_v3.py` loaded alone fails with `No module named 'beyin_v3_file_uri'`, on every system; web-köprü then silently leaves out all workspace homepages. The two red modules above are its tests.
- **`d93aef90` should not go out without diff B.** On a full disk `repair` deletes the working `beyin` command, and a Python without pip makes `repair` fail.

All four diffs pass `git apply --check` on this branch. The code of A, B and C ran from copies outside the repository (26 tests green); D was not run. Save a block to a file and use `git apply`.

### A. State path, runtime alone (`beyin_v3.py`). Required with `b2616440`

```diff
--- a/template/.claude/scripts/beyin_v3.py
+++ b/template/.claude/scripts/beyin_v3.py
@@ -2362,4 +2362,5 @@
         if self.read_only:
-            from beyin_v3_file_uri import file_uri
-            db = sqlite3.connect(file_uri(self.database.resolve()) + "?mode=ro", uri=True, timeout=timeout)
+            # Same rule as beyin_v3_file_uri; this file must also work without the modules beside it.
+            plain = Path(re.sub(r'^\\\\\?\\(?=[A-Za-z]:\\)', '', str(self.database.resolve())))
+            db = sqlite3.connect(plain.as_uri() + "?mode=ro", uri=True, timeout=timeout)
             db.execute("PRAGMA query_only=ON")
```

### B. Keep the old command until the new one is there (`beyin_v3_user_launcher.py` and its test). Required with `d93aef90`

```diff
--- a/template/.claude/scripts/beyin_v3_user_launcher.py
+++ b/template/.claude/scripts/beyin_v3_user_launcher.py
@@ -346,13 +346,13 @@
         data['add_path'] = True
-    content = None
+    content, old, before = None, directory / '.beyin-launcher-old', dict(data)
     if command.exists() and opt.action in ('install', 'repair'):
         # The command names its Python in full. After a Python upgrade that one may be gone.
-        content = wrapper(vault)
-        if content == command.read_bytes():
+        try:
+            content = wrapper(vault)
+            if content == command.read_bytes():
+                content = None
+            else:
+                os.replace(command, old)
+        except (PermissionError, ValueError):  # the command is running, or this Python has no console stub
             content = None
-        else:
-            try:
-                command.unlink()
-            except PermissionError:  # Windows: the command is running right now, so its Python still works
-                content = None
     if not command.exists():
@@ -369,4 +369,14 @@
         # Record ownership before publishing the complete file. Repair can resume either step.
-        save(config, data)
-        write_file(command, content, create=True)
+        try:
+            save(config, data)
+            write_file(command, content, create=True)
+        except OSError:
+            if old.exists():  # a full disk must not cost the user the command that was there
+                os.replace(old, command)
+                save(config, dict(data, sha256=before['sha256']))
+            raise
+        try:
+            old.unlink(missing_ok=True)
+        except OSError:  # Windows: still running
+            pass
     else:
--- a/tests/v3_user_launcher_test.py
+++ b/tests/v3_user_launcher_test.py
@@ -173,10 +173,14 @@
                     # Windows refuses to delete a command that is running; it stays, and stays ours.
-                    unlink = Path.unlink
-
-                    def running(path, missing_ok=False):
-                        if path == command:
+                    replace = os.replace
+
+                    def running(source, target):
+                        if source == command:
                             raise PermissionError('in use')
-                        unlink(path, missing_ok=missing_ok)
-                    with patch.object(Path, 'unlink', running):
+                        replace(source, target)
+                    with patch.object(self.launcher.os, 'replace', running):
                         self.launcher.manage(home, action, report=False)
+                    self.assertEqual(command.read_bytes(), b'python 3.12')
+                    with patch.object(os, 'link', side_effect=OSError('disk full')):
+                        with self.assertRaisesRegex(OSError, 'disk full'):
+                            self.launcher.manage(home, action, report=False)
                     self.assertEqual(command.read_bytes(), b'python 3.12')
```

### C. Yakala: `Claude.exe` in WindowsApps is the desktop app, not Claude Code; a BOM in the `--ayar` file is accepted (with a test for the first)

```diff
--- a/template/.claude/scripts/beyin_v3_yakala.py
+++ b/template/.claude/scripts/beyin_v3_yakala.py
@@ -1522,3 +1522,3 @@
 
-def _which(*names):
+def _which(*names, skip=''):
     """The first of `names` found in an absolute PATH folder, as a full path; None without one.
@@ -1534,2 +1534,4 @@
         folder = folder.strip().strip('"') if windows else folder
+        if skip and Path(folder).name.lower() == skip:
+            continue
         if folder and os.path.isabs(folder) and folder not in folders:
@@ -10997,3 +10999,3 @@
             raise ValueError('Ajan ayar dosyasi cok buyuk.')
-        updates = json.loads(path.read_text(encoding='utf-8'))
+        updates = json.loads(path.read_text(encoding='utf-8-sig'))
         if not isinstance(updates, dict):
@@ -12370,3 +12372,4 @@
         names = (client + '.exe', client + '.cmd', client) if windows else (client,)
-        found = _which(*names)  # PATH folders only, never the current folder
+        # PATH folders only, never the current folder. Claude.exe in WindowsApps is the desktop app.
+        found = _which(*names, skip='windowsapps' if windows and client == 'claude' else '')
     if not found:
--- a/tests/v3_yakala_ajan_test.py
+++ b/tests/v3_yakala_ajan_test.py
@@ -2103,2 +2103,16 @@
 
+    def test_the_claude_desktop_alias_is_not_claude_code(self):
+        alias = self.file('Microsoft/WindowsApps/claude.exe')
+        shim = self.file('npm/claude.cmd')
+        native = self.file('npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe')
+        ext = os.pathsep.join(('.EXE', '.CMD'))
+        for path in (alias, shim, native):
+            path.chmod(0o700)
+        with mock.patch.object(yakala.sys, 'platform', 'win32'), \
+                mock.patch.object(yakala.shutil, 'which', lambda name: name if Path(name).is_file() else None):
+            with mock.patch.dict(os.environ, PATH=os.pathsep.join((str(alias.parent), str(shim.parent))), PATHEXT=ext):
+                self.assertEqual(yakala._agent_executable('claude'), [str(native)])
+            with mock.patch.dict(os.environ, PATH=str(alias.parent), PATHEXT=ext), self.assertRaises(FileNotFoundError):
+                yakala._agent_executable('claude')
+
     def test_custom_executable_is_one_absolute_path(self):
```

### D. V2 only: Antigravity hook output as ASCII (emoji crashed it on cp1254); no console window for each background child. No test

```diff
--- a/template/.claude/scripts/antigravity_hooks.py
+++ b/template/.claude/scripts/antigravity_hooks.py
@@ -334,3 +334,3 @@
         output = {} if args.action == "pre-invocation" else {"decision": "stop"}
-    print(json.dumps(output, ensure_ascii=False))
+    print(json.dumps(output))  # ASCII: a redirected Windows stdout uses the ANSI code page
     return 0
--- a/template/.claude/scripts/_portalock.py
+++ b/template/.claude/scripts/_portalock.py
@@ -47,3 +47,3 @@
         flags = subprocess.CREATE_NEW_PROCESS_GROUP
-        flags |= getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
+        flags |= subprocess.CREATE_NO_WINDOW  # DETACHED_PROCESS gives each console child its own window
         return {"creationflags": flags}
```
