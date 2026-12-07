# Hermes Agent harness

[Hermes Agent](https://github.com/NousResearch/hermes-agent) is the fourth supported client
after Codex, Claude Code and Antigravity. Its gateway loads enabled profile plugins from
`$HERMES_HOME/plugins/<name>/` and calls `register(ctx)` when loading a plugin. V3 ships the
implementation inside the vault and lets the installer plan a two-file shim that the user links
into that directory once.

## What the installer writes

| File | Owner | Purpose |
| --- | --- | --- |
| `.claude/scripts/beyin_v3_hermes.py` | managed | Hook implementation; runs `beyin_v3_hook.py --harness hermes` as a bounded subprocess |
| `.claude/hermes-plugin/__init__.py` | managed | Shim that pins this machine's vault path and imports the module above |
| `.claude/hermes-plugin/plugin.yaml` | managed | Hermes plugin manifest (`pre_llm_call`, `on_session_finalize`) |
| `.claude/scripts/beyin_v3_hermes_compat.py` and `.claude/hermes-compat/` | managed | Local CLI/TUI setup tool, version-specific patches and upstream license |

Beyin rollback and uninstall manage the files in the vault. Use the compatibility tool’s
`remove` command before uninstalling Beyin if you also want to restore the Hermes checkout.

## Enable automatic context in the local CLI and TUI

Run these commands from your installed **vault**, using the absolute path to the Git
checkout that runs your Hermes CLI, TUI, and local gateway. The package supports
Hermes `0.22.2+1692.g22063fc` (commit `22063fc099ec`) and `v0.23.5` (commit
`a428f5344f77`). Use that checkout’s Node version and its installed frontend dependencies.
For a new source checkout, install the frontend dependencies from the Hermes repository
root first. For `22063fc` use `npm ci`. For `v0.23.5` activate the Hermes toolchain and
run `pnpm install --frozen-lockfile`.

```sh
python3 .claude/scripts/beyin_v3_hermes_compat.py check --checkout "/path/to/hermes-agent"
python3 .claude/scripts/beyin_v3_hermes_compat.py apply --checkout "/path/to/hermes-agent"
```

On Windows, use `py -3` in place of `python3`. The tool checks the exact Git revision
and the affected source files, then builds Hermes’s native TUI. If Hermes normally selects a bundled TUI, set `HERMES_TUI_DIR` to the checkout’s
`ui-tui` directory for both setup and subsequent launches. A remote gateway or a
standalone binary without a source checkout needs a distribution that supplies the
per-message directory interface. Enable the plugin below and restart the gateway and both
clients from the selected checkout. Your model configuration and tools carry over.
Messaging channels need only the enabled plugin.

After setup, launch `hermes` or its normal TUI inside the vault or a subdirectory.
Each local submission can receive Beyin context there. A terminal opened outside
the vault can resume the same conversation and receives no **new** context.
Earlier messages remain in that conversation’s history.

On a Hermes revision the package does not support, the plugin still serves messaging channels, but the local CLI and TUI receive no automatic context. The plugin notes this when Hermes loads it, and `py -3 beyin.py doctor` (`--human` too) then reports on the Hermes line that the local CLI/TUI automatic context is off while messaging channels are unaffected. Run `check` above against the checkout for the exact revision and the supported builds.

To undo the Hermes change, run the following from the vault and restart Hermes. Do this
before changing Hermes revisions. After an upgrade, use `check` on the new checkout
to see whether this Beyin package supports it.

```sh
python3 .claude/scripts/beyin_v3_hermes_compat.py remove --checkout "/path/to/hermes-agent"
```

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
| `on_session_finalize` for a counted, attended session | `SessionEnd` | queues the checkpoint for receipt-gap tracking |

Yerel terminalden gelen her mesaj kendi dizinine göre değerlendirilir. Mesajlaşma kanalı turlarında callback'in `platform` etiketi kullanılır. Ayrıntılar aşağıda *Hook çalışma dizini* bölümündedir.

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
record while persistence is available. A callback with a missing platform skips the turn counter.
An admitted callback marked `is_first_turn` updates the remembered platform.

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

The unittest suite drives the installed shim and the hook mapping with a fake plugin context.
Live model delivery and remote Desktop routing require separate verification.

### Hook çalışma dizini

Yerel CLI/TUI turlarında `make_hooks` o mesajı gönderen istemcinin dizinini denetler. Mesajlaşma kanalı turlarında callback'in kendi `platform` değeri kullanılır. Kanal sayılanlar: Hermes'in yerleşik sohbet
kanalları (`telegram`, `discord`, `slack`, `mattermost`, `matrix`, `signal`, `whatsapp`, `email`,
`sms`, `dingtalk`, `feishu`, `wecom`, `weixin`, `yuanbao` ve diğerleri; liste
`MESSAGING_PLATFORMS`), `a2a`, `cron`, `webhook` ve `hermes-platforms.json` içinde adı geçen
kanallar. Yerel bir etiket (`cli/tui/gui/desktop/acp/tool/oneshot/local`) ayarla da kanal
yapılamaz.

Varsayılan ayarda, mesajın gönderen dizinini vermeyen bir yerel istemci ek bağlam almaz. Desktop'ta çalışma alanı olarak kasanın seçilmesi veya oturumun kasada oluşturulmuş olması bu dizinin kanıtı sayılmaz.

Uyarlama kurulmadan önceki davranış Hermes `22063fc` üzerinde incelendi. Bu sürümde klasik CLI ve `chat -q` turlarını da gateway yürütür.
`PluginContext.session_cwd()` hem açıkça seçilen dizini hem varsayılan dizini aynı biçimde
bildirebilir. SSH ve konteyner yolları başka bir dosya sistemine ait olabilir.
Gateway özel yerel bağlantı üzerinden istemcinin aynı makinede olduğunu doğrulayabilir.
`pre_llm_call` bu doğrulamayı, çalışma alanının nasıl seçildiğini veya terminalin hangi
makinede çalıştığını eklentiye iletmez. Profil bazında eklenti seçimi de tek başına oturumun
vault içinde açıldığını göstermez.
[CLI yönlendirmesi](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/hermes_cli/main.py#L2895-L2900),
[yerel bağlantı ve proje eklentileri](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/gateway/session_local.py#L182-L220),
[callback alanları](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/agent/turn_context.py#L809-L823).

Aynı CLI oturumu vault dışında başka bir terminalden `--resume` ile açıldığında
`active_policy().cwd` ve `session_cwd()` hâlâ oturumun oluşturulduğu vault'u
gösterebilir. Yamasız Hermes `prompt.submit` isteğinde gönderen terminalin dizinini
kabul etmez. İlk mesajı da sonradan bağlanan bir istemci gönderebilir.
Dolayısıyla standart CLI ve TUI'de klasöre göre otomatik bağlam verebilmek için
Hermes'in **her mesajı gönderen istemcinin yerel çalışma dizinini** o turla
birlikte eklentiye iletmesi gerekir. Varsayılan ayarda bu bilgi sağlanana kadar yerel tura bağlam verilmez.
[Oturumu sürdürme](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/hermes_cli/gateway_chat.py#L127-L134),
[mesaj kabul alanları](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/gateway/session_controls.py#L680-L699),
[oturum dizininin tura bağlanması](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/gateway/session_policy.py#L888-L912).

#### Mesajı gönderen terminalin dizini

Beyin eklentisi, paketle gelen uyarlamanın sağladığı iki Hermes çağrısını kullanır. `ctx.is_viewer_submission()`
açık olan turun bir istemci mesajından geldiğini belirler. Bu durumda yalnızca
`ctx.submission_cwd()` ile o mesaja bağlanan yerel CLI/TUI dizini değerlendirilir. Çözülen
dizin mevcut olmalı ve kasa köküne ya da altına düşmelidir. Yeni oturumun ilk mesajı
`SessionStart`, devam mesajları `UserPromptSubmit` kancasını çalıştırır. Dizini eksik bir
istemci mesajı, oturumun eski kanal etiketi olsa bile ek bağlam almaz. Yerel dizin
`SessionEnd` için saklanmaz. Mesajlaşma kanalından gelen gerçek turların mevcut makbuz ve
kapanış takibi sürer. Bu iki çağrıyı sunmayan standart Hermes ile aşağıdaki deneme sonuçları geçerlidir.

#### Yerel oturum denemesi

Linux'ta paketten kurulan uyarlama, deneme kasası, yerel model uç noktası ve gerçek Hermes
CLI/TUI istemcileriyle sınandı. `22063fc` ve `v0.23.5` sürümlerinin her birinde 15 model
isteği ve aynı oturuma eşzamanlı bağlı 8 istemci çifti incelendi.

| Yeni mesajın kaynağı | Modele giden o tur |
| --- | --- |
| Kasa kökünde veya alt klasöründe açılmış CLI/TUI | Kasanın deneme notu geldi. |
| Dışarıdaki terminalden aynı oturuma yeniden bağlanma | Yeni mesaj yalnız yazılan metni içerdi. Eski mesajların içeriği konuşma geçmişinde kaldı. |
| Dışarıda başlamış oturuma kasadaki terminalden yeniden bağlanma | Kasanın deneme notu yeni mesaja eklendi. |
| İmzalı yerel webhook | Mesaj kabul edildi ve kaynaklı bağlam modele ulaştı. |

Araç listeleri, uyarlamadan önceki aynı istemcilerle eşleşti. Bu deneme uzak
mesajlaşma servislerini veya macOS ve Windows üzerinde canlı Hermes oturumunu kapsamıyor.

Aşağıdaki tablo **uyarlama kurulmadan önceki** karşılaştırmadır. Linux'ta Hermes `0.22.2+1692.g22063fc` ile deneme kasasına kurulu eklenti gerçek CLI, TUI ve yerel webhook üzerinden çalıştırıldı. Yerel model uç noktası modele gönderilecek rol ve mesajları kaydetti.

| Giriş | Bu turda modele gönderilen yeni Beyin bağlamı |
| --- | --- |
| Kasa kökünde yeni CLI veya TUI | İki istemcide de yok. Otomatik açılış koşulu karşılanmadı. |
| Kasanın alt klasöründe yeni CLI veya TUI | İki istemcide de yok. Alt klasör koşulu karşılanmadı. |
| Dış klasörde yeni CLI veya TUI | İki istemcide de yok. |
| Kasada başlayan CLI oturumuna dışarıdan CLI veya TUI ile devam | Yeni mesaj yalnız girilen metni içerdi. Eklenti hâlâ kasanın dizinini gördü. |
| Yerel webhook ile yeni kanal mesajı | Yeni mesaj kasaya özgü deneme metnini ve kaynaklı arama sonucunu içerdi. |

Dışarıdan sürdürülen CLI konuşmasında önceki yanıtın işaret metni model isteğinin eski asistan mesajında görüldü. Böylece geçmişten gelen metinle yeni mesaja yapılan ekleme ayrı ölçüldü. TUI, CLI oturumuna dışarıdan bağlandığında eklenti oturum yüzeyini yine `cli` olarak gördü.

Etkileşimli CLI'da ilk istemci açıkken ikinci bir terminalden aynı oturuma bağlanmak da aynı sonucu verdi. İkinci istemci dış klasörden mesaj gönderdiğinde kanca ilk istemcinin kasa dizinini gördü. İki istemci de açıktı ve model isteğinde 21 araç vardı. Harici mesajlaşma hizmetleri bu denemeye dahil değildi.

Callback'teki `platform`, turu yürüten ajanın etiketidir. Bazı Hermes yolları açıkça verilen
kaynak etiketini korur. Beyin bu etiket üzerinden kanalın sahibini, sohbeti, göndereni veya
çalışma alanını doğrulamaz. Örneğin `telegram` kabul edildiğinde bu kuralın kendisi özel sohbet
ile grup arasında ayrım yapmaz. `a2a`, `cron` ve `webhook` da varsayılan olarak bağlam alır.
[Hermes kaynak etiketi çözümlemesi](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/tui_gateway/agent_factory.py#L27-L41).

Eklenti, kabul edilen kanal turunda Hermes'in bildirdiği dizini proje etiketi olarak kullanır.
Dizin bildirmeyen kanalda proje etiketi vault'tur. Her yeni tur kendi platform etiketiyle değerlendirilir.

Makbuz hatırlatması ve `SessionEnd` takibi için eklenti saydığı turla birlikte platformu
saklar. Finalize bu kayda ve güncel katılım ayarlarına bakar. Sayılmış turu olan, kayıtlı
platformu hâlâ kabul edilen ve katılımlı sayılan oturum için `SessionEnd` yazar.
Kayıt normalde disktedir, depolama hatasında süreç belleğinden de gelebilir. Yerel bir platformla kaydedilmiş satır
(eski sürüm her turu sayıyordu), hiç yazılmamış, süresi dolmuş ya da başka bir süreçte zaten
kapanmış kayıt sessizce biter. `SessionEnd` finalize'da gelen açık dizini, yoksa oturumun son
turunun etiketini, o da yoksa vault'u taşır. Bu etiket yalnız eklenti sürecinin belleğindedir.
Finalize, kuyruk olayı üretmediğinde de paylaşılan sayaç dosyasını kilitleyip yeniden yazabilir.

#### Güncellemeden sonra yerel oturumlar ve kanallar

- **Normal CLI ve TUI.** Yukarıdaki uyarlamayı kullandığın Hermes kaynak kopyasına uygula.
  Profili kullanan gateway ve istemcileri yeniden başlat. Kasada veya altında açtığın
  terminal otomatik bağlam alır. Aynı konuşmaya dışarıdan yeniden bağlanırsan o terminalin
  yeni mesajına Beyin bağlamı eklenmez.
- **Gönderen dizini bulunmayan yerel turlar.** Uyarlamasız CLI/TUI, Desktop ve ACP gibi
  istemcilerde yeni otomatik bağlam verilmez. Elle arama için kasada
  `python3 beyin.py context "konu" --harness hermes` çalıştırabilirsin. Mevcut indeksten
  okumak için `--no-sync` ekle. Makbuz için `beyin.py receipt --harness hermes` kullanılır.
  İstersen aşağıdaki isteğe bağlı oturum dizini ayarını açabilirsin.
- **`api_server` ve `msgraph_webhook`** bağlam almaz. Hermes bunları mesajlaşma kanalı saymaz;
  `api_server`'ı herhangi bir klasördeki yerel bir araç çağırabilir. Kimin kullandığını biliyorsan
  tanıt: `python3 beyin.py preferences --hermes-unattended-platform api_server`.
- **Yerleşik listede olmayan bir eklenti mesajlaşma kanalı** (örneğin `irc`) bağlam almaz.
  Kanalı tanıt: `python3 beyin.py preferences --hermes-attended-platform irc` (kişisel sohbet) ya
  da `--hermes-unattended-platform irc` (bot).
- **Sayılmış turu kalmamış oturumun finalize'ı** (hiç görülmemiş, süresi dolmuş, başka bir
  süreçte kapanmış) artık `SessionEnd` yazmaz. Güncellemeden önce başlamış yerel oturumlar da
  `SessionEnd` yazmaz; `doctor` bunları son turu kapanmamış oturum olarak sayabilir. Bu bir gözlem
  boşluğudur, eksik makbuz değildir.

Telegram, Discord, Slack, Mattermost ve Hermes'in diğer yerleşik kanalları, `a2a`, `cron`,
`webhook` ve `hermes-platforms.json` içindeki kanallar eskisi gibi vault bağlamını alır. Bir kanal
sohbeti için Hermes vault dışında bir dizin bildirse bile bağlam alması da eskisi gibidir.

#### İsteğe bağlı: oturum dizini ile yerel bağlam

Uyarlamanın desteklemediği bir Hermes sürümünde ya da Desktop'ta (Bots sohbetleri dahil) yerel
turlara bağlam vermek için makineye özgü bir ayar açılabilir ([#1178](https://github.com/avenoxai/avenoxbeyin/issues/1178)):

```sh
python3 beyin.py preferences --hermes-session-cwd on    # kapatmak için: off
```

Ayar varsayılan olarak kapalıdır ve runtime klasöründeki `hermes-session-cwd.json` dosyasında
durur; `.beyin-preferences.json` şemasına girmez, rollback güvenlidir. Açıkken yalnız şu turlar
bağlam alır:

- Hermes `submission_cwd` sağlamıyor. Uyarlama kuruluysa yukarıdaki sıkı kural geçerli kalır ve
  bu ayar hiçbir şey eklemez.
- Callback'in `platform` değeri yerel bir yüzey (`cli`, `tui`, `desktop`, ...).
- `ctx.session_cwd()` mutlak, var olan ve çözüldükten sonra vault kökünde ya da altında bir dizin.

Bu dizin, oturumun kayıtlı çalışma alanıdır; çalışma alanı seçmemiş oturumda profilin
`terminal.cwd` değeridir. Ayarı açmak bu yüzden bir güven kararıdır:

- Vault'ta başlamış bir oturum başka bir terminalden ya da uzaktan bağlanan bir istemciden
  sürdürülürse bağlam almaya devam eder. Hermes bu farkı eklentiye bildirmez.
- Profilin `terminal.cwd` değeri vault ise, çalışma alanı seçmeden açılan her yerel oturum
  bağlam alır. Desktop'ta Bots sohbetlerinin bağlam alması için kullanılan yol budur.
- Uzak bir terminal backend'inde (SSH, konteyner) aynı yazılışta yerel bir dizin varsa ayrım
  yapılamaz. Ayarı yalnız yerel terminal backend'iyle aç.

Yerel turlar tur sayacına girmez: makbuz hatırlatması gelmez ve eklenti `SessionEnd` yazmaz.
Adaptör her kabul edilen turu kaydettiği için `doctor` bu oturumları kapanış sinyali eksik
oturum olarak sayabilir; bu bir gözlem boşluğudur, eksik makbuz değildir. Ayar açıkken
`doctor` desteklenmeyen sürüm için yerel bağlamın kapalı olduğu uyarısını göstermez.

#### Bilinen sınır: geçmişten tekrar

Hermes, kullandığı istek yoluna göre bir turda eklenen bağlamı o mesajla birlikte saklayabilir
ve sonraki isteklerde konuşma geçmişinin parçası olarak modele yeniden gönderebilir
([saklama](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/agent/turn_context.py#L940-L956),
[tekrar](https://github.com/NousResearch/hermes-agent/blob/22063fc099ec9ad8357d7f8f6e6248a0400680d3/agent/turn_context.py#L1305-L1312)).
Eklenti yalnız yeni turun bağlamına karar verir; Hermes'in sakladığı geçmişi değiştirmez. Bu
yüzden:

- Oturum dizini ayarı kapalıyken, bir mesajlaşma kanalında vault bağlamı almış bir sohbet CLI veya Desktop'ta yerel etiketle
  devam ettirilirse yeni turda Beyin bağlam eklemez. Önceki turların saklanan vault metni
  geçmişle birlikte yine modele gidebilir.
- Bu güncellemeden önce vault dışındaki bir klasörde başlamış yerel bir sohbet devam ettirilirse
  eski sürümün eklediği bağlam da aynı şekilde geçmişte kalır.

Vault içeriğinin o işe gitmesini istemiyorsan sohbeti devam ettirme, yeni bir sohbet aç (`/new`).
