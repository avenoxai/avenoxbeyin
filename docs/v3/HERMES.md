# Hermes Agent harness

[Hermes Agent](https://github.com/NousResearch/hermes-agent) is the fourth supported client
after Codex, Claude Code and Antigravity. It has no project-local hook file; it loads plugins from
`~/.hermes/plugins/<name>/` and calls `register(ctx)` once at startup. V3 therefore ships the
implementation inside the vault and lets the installer plan a two-file shim that the user links
into that directory once.

## What the installer writes

| File | Owner | Purpose |
| --- | --- | --- |
| `.claude/scripts/beyin_v3_hermes.py` | managed | Hook implementation; runs `beyin_v3_hook.py --harness hermes` as a bounded subprocess |
| `.claude/hermes-plugin/__init__.py` | managed | Shim that pins this machine's vault path and imports the module above |
| `.claude/hermes-plugin/plugin.yaml` | managed | Hermes plugin manifest (`pre_llm_call`, `on_session_finalize`) |

All three roll back with `beyin.py rollback` / `--uninstall` like every other managed file.

## Linking the plugin (one time per machine)

Hermes loads user plugins only after they are explicitly enabled, so linking alone is not
enough. `HERMES_HOME` must be the profile of the Hermes process you actually run
(`~/.hermes` by default on macOS/Linux, `%LOCALAPPDATA%\hermes` on native Windows; a named
profile needs `hermes -p PROFILE` for the enable step).

```sh
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
VAULT="/absolute/path/to/vault"
mkdir -p "$HERMES_HOME/plugins"
ln -s "$VAULT/.claude/hermes-plugin" "$HERMES_HOME/plugins/beyin-v3"
hermes plugins enable beyin-v3
hermes plugins list        # beyin-v3 must show "enabled"
```

```powershell
$hermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA 'hermes' }
$vault = 'C:\absolute\path\to\vault'
New-Item -ItemType Directory -Force -Path (Join-Path $hermesHome 'plugins') | Out-Null
New-Item -ItemType Junction -Path (Join-Path $hermesHome 'plugins\beyin-v3') -Target (Join-Path $vault '.claude\hermes-plugin')
hermes plugins enable beyin-v3
hermes plugins list
```

Then restart the Hermes process that uses this profile (`hermes serve`, the gateway or the
CLI). `BEYIN_VAULT` in that process' environment overrides the pinned path, which is what a
shared plugin directory on a multi-vault machine would use. The installer never touches
`HERMES_HOME`; linking, enabling and removing the link on uninstall are operator steps.

## Event mapping

| Hermes hook | V3 event | Context returned |
| --- | --- | --- |
| `pre_llm_call` with `is_first_turn=True` | `SessionStart` | companion continuity + ranked context |
| `pre_llm_call` afterwards | `UserPromptSubmit` (`prompt` = user message) | ranked context for that turn, companion when the query asks for it |
| `on_session_finalize` | `SessionEnd` | none; queues the checkpoint for receipt-gap tracking |

Bir tur bunları yalnız olumlu bir kanıtla alır: Hermes'in bildirdiği çalışma dizini vault'un
içindedir ya da tur bir mesajlaşma kanalından gelir. Kanıtı olmayan tur (vault dışı veya
bilinmeyen dizin, boş platform) hiçbir şey almaz ve kuyruğa olay yazmaz; ayrıntı aşağıda *Hook
çalışma dizini* bölümünde.

`pre_llm_call` returning `{"context": text}` is the only Hermes channel that injects text into a
turn; the plugin uses nothing else. `on_session_end` is a *turn* outcome in Hermes, not a chat
close, so it is deliberately not bound.

### Gateway and Desktop session boundaries

For tracked sessions, Beyin queues `SessionEnd` only when Hermes delivers
`on_session_finalize`; it does not close remote sessions itself. Closing a tab, starting a new chat, losing a
WebSocket or leaving a session idle is not a portable guarantee that this callback
has already run.

In Hermes Agent [v0.23.2 (`ae2a81ccc00e`)](https://github.com/NousResearch/hermes-agent/blob/ae2a81ccc00e9b7c06301523e5bb09608397149c/gateway/session_viewer_close.py),
an explicit viewer close completes when the last viewer has left and the session's
work queue is idle. A viewer that reattaches can cancel the pending close. Orphan
cleanup after a disconnect has a configurable grace period; setting it to zero
disables that cleanup. Resource-only idle cache eviction is not the same as ending
a durable conversation. Reset and shutdown paths can finalize sessions, but their
delivery depends on the client, gateway and profile in use.

These are pinned upstream source semantics, not verification of a particular
Desktop client paired with a remote gateway. To diagnose a missing boundary,
record the client/gateway versions, whether another viewer remains, and sanitized
hook event names/timing. Do not assume a universal six-hour timeout or manufacture
`SessionEnd` events from elapsed time. See the upstream
[finalization contract](https://github.com/NousResearch/hermes-agent/blob/ae2a81ccc00e9b7c06301523e5bb09608397149c/website/docs/user-guide/features/hooks.md#on_session_finalize).

The doctor report separately counts prompted Hermes sessions with no terminal checkpoint
for the latest observed turn. This is an observation gap, not a count of active sessions
or missing receipts, and does not enter receipt coverage or trigger reminders.

### Unattended sessions

Hermes passes `platform` to `pre_llm_call`. Sessions on platforms nobody sits in front of
(`a2a`, `cron`, `telegram`, `discord`, `slack`, `whatsapp`, `signal`, `matrix`, `email`,
`sms`, `webhook`; see `DEFAULT_UNATTENDED_PLATFORMS`) still receive context, but their finalize does **not**
queue `SessionEnd`. Those sessions never submit receipts, so counting them as checkpoints would
make every later interactive start warn about "missing receipts". The platform is remembered
from the first admitted turn because Hermes reports a generic value at finalize. Other
admitted sessions are tracked normally; a session with no admitted turn queues nothing (see
*Hook çalışma dizini*).

#### Customizing platforms (`state/hermes-platforms.json`)

If Hermes is used with Slack (or another chat channel) as the primary interactive personal assistant,
that channel can be marked as attended so 15-turn receipt reminders and `SessionEnd` checkpoint tracking are active:

```bash
# Treat Slack as attended/interactive:
python3 beyin.py preferences --hermes-attended-platform slack

# Treat a custom bot platform as unattended:
python3 beyin.py preferences --hermes-unattended-platform custom-bot

# Reset platform overrides to default:
python3 beyin.py preferences --hermes-reset-platforms
```

The setting is stored in `state/hermes-platforms.json` (machine-local and rollback-safe; never touches `.beyin-preferences.json`).

### Receipt reminder

Every `REMINDER_EVERY` (15) user turns of an interactive session the plugin appends a one-line
`[Hafıza]` reminder to write a receipt — the same cadence the V2 Hermes adapter used. It is
plain text inside the injected context, not an instruction the adapter enforces.

The reminder neither writes a receipt nor blocks a turn from finishing.

### Durable turn state

`state/hermes-turns.json` stores only a SHA-256 session key, count, first known platform
and last-turn timestamp. It stores neither the raw session ID nor prompt. Hashing is
pseudonymization, not encryption or protection against guessing a known ID. Both disk and
process-local fallback retain at most 200 sessions, with a seven-day inactivity limit;
expired, future-dated and invalid timestamps are not resumed. Finalize removes the disk
record while persistence is available. A missing platform on a later `is_first_turn`
callback does not erase a known platform; an explicitly supplied first-turn platform still
updates it. Attended/unattended overrides and the 15-turn reminder remain unchanged.

A stable `hermes-turns.lock` serializes the entire read/modify/write across processes, using
the same OS-lock pattern as the learning ledger. The JSON is fsynced and atomically replaced;
the lock file is deliberately not deleted. Lock acquisition waits at most one second before
falling back, in addition to the adapter subprocess budget. This does not change the main
memory database or add a dependency/service.

On a lock/read/write error the plugin logs only the exception class and continues from a
bounded in-process counter. Failed increments are added to the latest committed count when
that session next succeeds, so a stale readable file cannot repeatedly trigger turn 15.
Healthy cached state does not recreate a session another process finalized. A failed finalize
retains a local reset boundary until the same session next succeeds, without suppressing a
newer disk record. It cannot durably delete anything while storage is unavailable. If the
process exits before recovery, uncommitted turns and failed finalize deletions are lost;
concurrent fallback processes cannot promise a globally exact reminder cadence. Catch-up
does not replay reminders for earlier turns. Corrupt or unreadable files are left untouched
rather than overwritten with an empty state; repair the file before relying on restart recovery.

Schema 1 was used by the unmerged #821 trial, not a released format. Its raw keys are hashed
in memory on read and replaced by schema 2 on the next successful mutation; temporary files
also contain hashes only. The old file remains if persistence fails, so that existing raw-ID
copy cannot be claimed erased. Stop all older Hermes plugin processes before upgrading a
trial installation: old and new writers must not share this file. Rolling back to the prior
main/release ignores this state and resumes process-local counting; no preference migration
or user-note change is involved. Rolling back to the intermediate schema-1 trial writer is
not supported against the schema-2 file.

Retrieval semantics are identical to the other harnesses (`tests/v3_hermes_test.py` asserts the
Claude and Hermes outputs for the same query are byte-equal). Preferences (`beyin.py preferences`)
apply unchanged: `context_mode`, `context_chars`, `interval_minutes` and `auto_sync` all govern the
Hermes turns too.

## Failure behaviour

The subprocess waits at most `HOOK_TIMEOUT` (6 s POSIX / 20 s Windows, inside Hermes' default
30 s hook budget). Two failure classes are reported in two places:

- Failures the adapter handles itself (sync conflicts, degraded sources, invalid payloads) are
  written to the adapter's `hook-error.json` and surfaced by `beyin.py doctor`.
- Transport failures (interpreter missing, timeout, non-zero exit, unparsable stdout) happen
  before or outside the adapter, so they cannot reach `hook-error.json`. They return no context
  for that turn and are logged as warnings through Hermes' plugin logger (`beyin_v3_hermes`),
  without the prompt, payload or child output.

A vault without `.beyin-runtime.json` registers no hooks at all so Hermes stays usable when the
vault is unmounted. A damaged runtime file (invalid JSON, missing or relative `state`) also
registers nothing and logs the exception class only; fix the file and restart to re-enable.

Hook metadata files carry the event name, harness and a hashed session id, never the prompt.

## Receipts

Agents running inside Hermes submit receipts with `--harness hermes`; `doctor` lists `hermes`
under `lifecycle`. The `beyin` skill's receipt step already says "choose the current client", so no
skill text changes were needed beyond naming the fourth option.

### Interpreting missing lifecycle observations

A `receipt_checkpoints` row with `at = 0` means Beyin has not recorded a terminal
checkpoint for it. That alone does not prove the session is still open, that work
was completed, or that a receipt is missing. Current coverage and gap calculation
exclude those rows, and also exclude rows whose latest recorded turn is newer than their
last terminal checkpoint. They are not an extra missing-receipt denominator; there
is currently no separate open-session count in that output.

Hermes does not yet map write-tool completion events, so `edit_at = 0` is not
evidence of a read-only conversation. An elapsed-time cleanup or a retroactive
receipt cannot repair unobserved lifecycle events or establish source attribution
by itself. Keep unknown lifecycle state distinct from a closed checkpoint with no
matching structured receipt.

## Not covered

This adapter does not map compaction or tool-completion events. Hermes exposes `post_tool_call`,
but selective write-tool mapping is outside this change's scope. Prompts longer than the
adapter's 1 000 000-character stdin limit are rejected by the adapter itself (logged in
`hook-error.json`) and produce no queue event; Hermes turns are far below that.

The unittest suite drives the installed shim and the hook mapping with a fake plugin context;
it does not establish live model or remote Desktop delivery. Sanitized operator `doctor`
output for a real Hermes profile is attached to the pull request separately and is not part
of the synthetic CI canaries.

### Hook çalışma dizini

Her callback aynı kuraldan geçer (`make_hooks` içindeki `admit`). Tam vault bağlamı için iki
olumlu kanıttan biri gerekir:

1. **Vault içinde bilinen dizin.** Turun dizini (hook payload'ındaki açık `cwd`, yoksa
   `PluginContext.session_cwd()`) vault'un içinde, bu kullanıcının listeleyip girebildiği gerçek
   bir klasördür. İçerme yazımla değil dosya sistemi kimliğiyle ölçülür (klasörün kendisi veya
   bir üst klasörü vault'un kendisi mi); büyük/küçük harf farkı ne yanlış bir kardeş klasörü içeri
   alır ne de aynı klasörün başka yazımını dışarıda bırakır.
2. **Mesajlaşma kanalı.** Turun platformu (callback'in bildirdiği, boşsa
   `PluginContext.session_surface()`) Hermes'in yerleşik mesajlaşma kanallarından biridir
   (`telegram`, `discord`, `slack`, `mattermost`, `matrix`, `signal`, `whatsapp`, `email`, `sms`,
   `webhook`, `api_server` ve diğerleri; liste `MESSAGING_PLATFORMS`), `a2a` veya `cron`'dur ya
   da `hermes-platforms.json` içinde adı geçen bir kanaldır. Yerel bir etiket
   (`cli/tui/gui/desktop/acp/tool/oneshot/local`) hiçbir zaman kanal sayılmaz. Bir sohbetin
   çalışma alanı yoktur; Hermes onun için profilin terminal dizinini bildirir ve bu dizin yalnız
   proje etiketi olarak kullanılır. Dizin bildirmeyen kanal vault'u etiket olarak kullanır.

Başka her şey hiçbir şey almaz: boş veya hiç gelmeyen platform, yerel ya da tanınmayan bir yüzey,
bilinmeyen (`""`), okunamayan, göreli, eksik, dosya olan veya vault dışındaki dizin. Hermes
sürecinin kendi dizini hiçbir zaman bir oturumun dizini yerine geçmez; klasik CLI sürecinin
başlatıldığı dizini Hermes zaten `session_cwd()` ile bildirir. Karar her turda o turun
callback'ine göre verilir; önceki bir turdan hatırlanan platform (örneğin CLI'da devam ettirilen
bir Telegram sohbeti) yeni bir tura yetki vermez.

Kabul edilmeyen tur hiçbir iz bırakmaz: bağlam, makbuz hatırlatması, tur sayımı ve kuyruk olayı
yok. Katılım (makbuz hatırlatması ve `SessionEnd` takibi) oturumun ilk **kabul edilen** turunun
platformuyla belirlenir. Finalize yalnız kabul edilmiş bir turu olan oturum için `SessionEnd`
yazar: bu süreçte kabul edilmiş bir tur ya da `hermes-turns.json` içinde sayılmış bir tur gerekir.
Hiç yazılmamış, süresi dolmuş, taşmadan atılmış veya zaten tüketilmiş bir kayıt kanıt sayılmaz.
`SessionEnd` oturumun son kabul edilen dizinini taşır; finalize'da gelen açık bir dizin yalnız
kendisi de kabul edilecek bir dizinse onun yerine geçer. Bilinen bir dizin yoksa kanal
oturumları vault'u, diğerleri boş bir `cwd` gönderir; böylece Hermes sürecinin dizini hiçbir
zaman etiket olmaz. Bu kayıt yalnız eklenti sürecinin belleğindedir.

Neden: Claude, Codex, Antigravity ve OpenCode vault dışında global köprüden geçer; köprü yalnız
kullanıcının açıkça verdiği proje köklerinde çalışır ve orada da Companion, özel notlar ve
başka projelerin kayıtları verilmez. Hermes için böyle bir kök listesi yok. Liste olmadan hangi
klasörün izinli olduğu bilinemez; bu yüzden kapı yalnız olumlu kanıtla açılır.

#### Güncellemeden sonra kim bağlam kaybeder

Güncellemeden önce her Hermes oturumu tam bağlam alıyordu. Değişiklik, Hermes eklentiyi yeniden
yükleyince geçerli olur: güncellemeden sonra çalışan Desktop, gateway (`hermes serve`) ve CLI
süreçlerini yeniden başlat, yoksa kayıtlı hook'lar eski kodla çalışmaya devam eder. Sonra:

- **Vault dışındaki bir klasörde açılan CLI, TUI veya Desktop oturumu** bağlam almaz. İstiyorsan
  Hermes'i vault klasöründe başlat (`cd "VAULT_YOLU"`, sonra `hermes`) ya da Desktop'ta çalışma
  alanı olarak vault'u veya içindeki bir klasörü seç.
- **v0.22.3'ten eski Hermes** (2026-10-21 öncesi; `PluginContext.session_cwd()` yok): yerel
  oturumlar vault'ta başlatılsa bile bağlam almaz, çünkü eski Hermes'te gateway de `cli`/`tui`
  etiketli oturum çalıştırır ve sürecin dizini oturumun dizinini kanıtlamaz. Hermes'i güncelle.
  Mesajlaşma kanalları eskisi gibi çalışır.
- **Tek sorguluk `hermes-agent` girişi** platformu boş gönderir. Hermes bu oturum için vault
  içinde bir dizin bildirmiyorsa bağlam almaz; günlük kullanım için `hermes`'i vault klasöründe
  başlat.
- **Çalışma alanı bilinmeyen Desktop oturumu** (Hermes `""` bildirir) Hermes süreci vault'ta
  çalışsa bile bağlam almaz; çalışma alanı olarak vault'u seç.
- **Yerleşik listede olmayan bir eklenti mesajlaşma kanalı** (örneğin `irc`) vault içinde bir
  dizin bildirmiyorsa bağlam almaz. Kanalı tanıt:
  `python3 beyin.py preferences --hermes-attended-platform irc` (kişisel sohbet) ya da
  `--hermes-unattended-platform irc` (bot).
- **Hiç kabul edilmiş turu olmayan oturumun finalize'ı** artık `SessionEnd` yazmaz. Güncellemeden
  önce başlamış oturumların sayılmış turları kanıt sayılır, onlar normal kapanır.

Telegram, Discord, Slack, Mattermost gibi yerleşik kanallar ve `hermes-platforms.json`
içindeki kanallar eskisi gibi vault bağlamını alır.
