"""Native clickable wrappers around the single installed updater."""
import os
from pathlib import Path
import shlex
import sys


# PowerShell treats curly single quotes as delimiters even inside ASCII delimiters.
_PS_QUOTES = "'‘’‚‛"
_PS_ESCAPE = str.maketrans({quote: quote * 2 for quote in _PS_QUOTES})


def _powershell_literal(value):
    return "'" + str(value).translate(_PS_ESCAPE) + "'"


def _cmd_quote(value):
    value = str(value)
    if any(char in value for char in '\r\n\x00"'):
        raise ValueError('Unsupported launcher path')
    return '"' + value.replace('%', '%%') + '"'


def _desktop_quote(value):
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%') + '"'


def _desktop_argument(value):
    """A quoted Exec argument: the quoting rule first, then the escapes of a .desktop string value."""
    return _desktop_quote(value).replace('\\', '\\\\')


def windows_shortcut(entry, python, launcher):
    """The .cmd that starts the updater. entry is beyin.py's present path; %~dp0 (the folder of the .cmd)
    finds it again after the vault was renamed.

    ASCII content avoids cmd.exe's legacy codepage for Unicode paths; PowerShell's UTF-16 encoded script
    carries exact path characters. The update this file starts rewrites it, and cmd.exe resumes at the old
    byte offset. So the line after PowerShell starts where releases up to 3.33.0, which held the whole
    path, put it: the shorter text is padded, and a path too short to make room keeps the older form."""
    import base64

    def run(found):
        script = '& ' + _powershell_literal(python) + ' ' + found + '; exit $LASTEXITCODE'
        encoded = base64.b64encode(script.encode('utf-16le')).decode('ascii')
        return _cmd_quote(launcher) + ' -NoProfile -NonInteractive -EncodedCommand ' + encoded

    head = '@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
    whole = head + run(_powershell_literal(entry) + " 'update'")
    beside = head + 'set "K=%~dp0"\r\n' + run("($env:K+'beyin.py') update")
    body = (beside.ljust(len(whole)) if len(beside) <= len(whole) else whole) + (
        '\r\nset "BEYIN_UPDATE_EXIT=%errorlevel%"\r\npause\r\nexit /b %BEYIN_UPDATE_EXIT%\r\n')
    return body.encode('ascii')


def plan_launchers(vault, state):
    """Return only native launcher bytes; the installer owns permissions/journaling.

    Each finds beyin.py beside itself, so a renamed vault keeps a working shortcut. Python's own path
    stays absolute: a double click has no PATH to rely on."""
    if not sys.executable:
        raise ValueError('python-executable-missing')
    vault = Path(vault).resolve()
    if any(char in str(vault) + sys.executable for char in '\r\n\x00'):
        raise ValueError('Unsupported launcher path')
    if os.name == 'nt':
        system = os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or r'C:\Windows'
        launcher = Path(system) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        return {'Beyni Guncelle.cmd': windows_shortcut(vault / 'beyin.py', sys.executable, launcher)}
    name = 'Beyni Güncelle.command' if sys.platform == 'darwin' else 'Beyni Güncelle.sh'
    shell = ('#!/bin/sh\nkasa=$(dirname -- "$0")\n' + shlex.quote(sys.executable) + ' "$kasa/beyin.py" update' +
             '\nbeyin_update_exit=$?\nprintf "\\nKapatmak icin Enter tusuna basin. "\n' +
             'read -r beyin_update_reply || true\nexit "$beyin_update_exit"\n')
    files = {name: shell.encode('utf-8')}
    if sys.platform.startswith('linux'):
        # %k is this file's own location; a desktop that leaves it empty gets the path of today.
        beside = 'f=$(dirname -- "$1")/' + shlex.quote(name) + '; [ -f "$f" ] || f=$0; exec /bin/sh "$f"'
        desktop = ('[Desktop Entry]\nType=Application\nName=Beyni Güncelle\n' +
                   'Comment=Kurulu beyni resmi yeni surume guncelle\nTerminal=true\n' +
                   'Exec=/bin/sh -c ' + _desktop_argument(beside) + ' ' + _desktop_argument(vault / name) +
                   ' %k\nIcon=system-software-update\n')
        files['Beyni Güncelle.desktop'] = desktop.encode('utf-8')
    return files
