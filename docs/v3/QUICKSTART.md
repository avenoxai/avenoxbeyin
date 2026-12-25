# V3 local foundation quickstart

V3 is an **opt-in project-local installation**. The Python installer wires Claude,
Codex, Antigravity, Kiro, Hermes, OpenCode, OMP, and Pi to one source-backed engine
(optional adapters can be excluded with `--exclude-component`). It installs no system service,
connects no account, calls no model and does not enable Mem0. Existing legacy
installers are separate; run the V3 installer below to choose this runtime.

Use Python 3.11 or newer. No provider package or API key is required. Run the
commands below from this repository root. On Windows, `py -3` can replace
`python3`. All command arguments are portable; the longer smoke example uses
Python rather than shell-specific temporary directory commands.

## Initialize an existing vault

```text
python3 scripts/beyin_v3.py --vault /absolute/path/to/vault init
```

The vault must exist. State is stored outside it, in a per-vault directory under
`~/Library/Application Support/beyin-v3` on macOS, `$XDG_STATE_HOME/beyin-v3`
(or `~/.local/state/beyin-v3`) on Linux, and `%LOCALAPPDATA%/beyin-v3` on Windows.
Moving a vault changes the default state key. The database is bound to its
original vault root and refuses any other path. For an installed vault that was
moved, rerun the installer with the old `--state` and `--rebind-state`; it moves
the binding only when the old path is gone and backs the database up first (see
[MULTI-MACHINE.md](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)).
Otherwise rebuild fresh local state from Markdown. Do not put state in a synced
vault. `--state /absolute/local/state` overrides the default and is rejected if
it resolves inside the vault (or, on POSIX, if a Windows path such as
`E:\...`, `C:/...` or `\\server\...` is passed). Moving the state directory of an unchanged vault is
a different, supported operation: copy it, leave any `update-journal.json`
behind, and reinstall with the new `--state`; `doctor` reports the pinned and
effective roots under `state_location`. See [UPDATE.md](UPDATE.md). Global
`--vault` and `--state` options precede the command.

## Synthetic smoke, with no real vault

Save the following as a temporary Python file and run it from the repository
root. It creates only synthetic sources and state in a temporary directory,
asserts equivalent harness contexts, and removes those temporary files on exit.
It exercises this CLI, not installed Codex/Claude hook delivery.

```python
import json
from pathlib import Path
import subprocess
import sys
import tempfile

cli = Path("scripts/beyin_v3.py").resolve()
with tempfile.TemporaryDirectory(prefix="beyin-v3-smoke-") as temporary:
    base = Path(temporary)
    vault = base / "vault"
    (vault / "notes").mkdir(parents=True)
    (vault / "notes/demo.md").write_text(
        "---\n" + json.dumps({"id": "demo-task", "kind": "task", "project": "demo", "revision": 1,
                            "status": "active", "visibility": "public", "facts": {"owner": "Ada"}})
        + "\n---\nDemo launch owner is Ada. Prepare the checklist.\n", encoding="utf-8")

    def run(*args, payload=None):
        result = subprocess.run(
            [sys.executable, str(cli), "--vault", str(vault),
             "--state", str(base / "state"), *args],
            input=json.dumps(payload) if payload is not None else None,
            text=True, capture_output=True, check=True)
        return json.loads(result.stdout)

    run("init")
    run("sync")
    codex = run("context", "demo launch owner", "--project", "demo",
                "--harness", "codex")
    claude = run("context", "demo launch owner", "--project", "demo",
                 "--harness", "claude")
    assert codex == claude
    assert any(record["id"] == "demo-task" for record in codex["records"])
    receipt = {"event_id": "demo-smoke-receipt",
               "summary": "Prepared synthetic demo source.",
               "refs": ["notes/demo.md"]}
    run("receipt", payload=receipt)
    run("receipt", payload=receipt)  # Same event ID is an idempotent retry.
    run("task-update", payload={"id": "demo-task", "expected_revision": 1,
                                "changes": {"status": "done"}})
    history = run("history", "demo-task")
    assert len(history) == 2
    print("Synthetic CLI smoke passed; no hooks installed.")
```

## Read-only memory audit

`python3 beyin.py audit --human` compares eligible notes for overlap and possible
status contradictions without editing them. `audit knowledge/note.md` limits the
comparison to one note. Findings are advice, not independently verified facts.
The list stops at `--limit` (default 20). When it cuts findings, `findings_total`
and the `--human` header say how many there were.
The vault-wide scan skips archive and template folders, including numbered or decorated
names such as `📦 900-Archive` and `📋 Templates`.

Chronology comes from each note's own creation/update metadata, never file mtime.
ISO dates and timezone-free timestamps use UTC. Timestamps with `Z` or a signed
`HH:MM` or `HHMM` offset (such as `+03:00` or `+0300`) are compared as instants,
retaining fractional seconds. Equal or unknown dates do not establish a status
change. Invalid date values, including unrecognized trailing text, do not
establish chronology.

## JSON input and retrieval

`ingest`, `receipt`, and `task-update` accept `--file input.json`; omitting the
option reads JSON from stdin when no receipt field flags are supplied. `ingest`
accepts one record or a list; a list is processed sequentially and is not an
all-or-nothing transaction. Sources must
already exist as relative paths within the vault. A path establishes provenance,
not independent verification that the record's assertion is true.

```text
python3 scripts/beyin_v3.py --vault /absolute/vault ingest --file record.json
python3 scripts/beyin_v3.py --vault /absolute/vault context "launch owner" --project demo --audience public --harness claude
python3 scripts/beyin_v3.py --vault /absolute/vault context "launch owner" --project demo --no-sync
python3 scripts/beyin_v3.py --vault /absolute/vault context --file query.json --harness codex
python3 scripts/beyin_v3.py --vault /absolute/vault receipt --harness codex --event-id EVENT_ID --summary "Work result" --ref notes/source.md
python3 scripts/beyin_v3.py --vault /absolute/vault receipt --file receipt.json --harness codex
python3 scripts/beyin_v3.py --vault /absolute/vault task-update --file patch.json
python3 scripts/beyin_v3.py --vault /absolute/vault history demo-task
python3 scripts/beyin_v3.py --vault /absolute/vault recap --days 7 --limit 20
python3 scripts/beyin_v3.py --vault /absolute/vault recap --since 2026-09-24 --until 2026-09-24
```

Retrieval JSON accepts `query`, `project`, `audience`, `statuses`, `limit`,
`budget_chars`, and `share`. JSON fields override corresponding command-line
retrieval options, except `--project` and `--share`, where an explicit
command-line flag takes precedence over the JSON field. `audience` accepts only `internal` and `public`; any other value is
rejected. Command-line `--status` can be repeated. `--limit` defaults to 5 and
`--budget-chars` to 8000. Receipt JSON requires `event_id`, `summary`, and `refs`.
The `--harness` option takes precedence over the JSON `harness` field, and omitting
both uses `codex`, except that a request without `session` from a shell whose only
client ID is `CLAUDE_CODE_SESSION_ID` uses `claude`. Reuse an event ID only for the same outcome.
Prefer receipt flags to avoid preparing JSON: `--event-id`, exactly one of
`--summary` or `--summary-file PATH` (UTF-8), and at least one repeatable `--ref`.
`--session` (JSON `session`) is optional. A raw ID that is longer than 64 characters or
uses anything besides ASCII letters, digits, underscores, and hyphens (`telegram:42`) is
stored under the same 24-character session key as `checkpoint` and the hook. A blank one is refused.
`--link URL` (JSON `links`) names an external result such as
a pull request or a published page; it is repeatable, only http(s), never read and never
a vault source, so it adds to `--ref` rather than replacing it. A link with credentials or
a known secret pattern is refused. Summary text and line endings are preserved; literal
`\n` in `--summary` is not expanded. `--file` cannot be combined with these flags.
Task patch JSON requires `id`, `expected_revision`, and `changes`. A revision
conflict requires reading current state and reconciling the intended change.
`history RECORD_ID` synchronizes first, like `context`, and returns ordered revision
snapshots, including the original source synchronization, subsequent updates and a
final `delete` event for removed sources, so changes can be reviewed from local state.

`observation add --session SESSION --type TYPE --text TEXT --quote QUOTE` keeps what the
user showed in a session as a pending row of the machine-local `state/observations.jsonl`:
TYPE is `tendency`, `reaction` or `correction`, TEXT the agent's one-line reading (1-300
characters), QUOTE the user's exact words (1-500 characters; line breaks become one space).
SESSION is the hook's `Receipt session` value; without it the client session of this shell
is used. A text or quote with a known secret pattern is refused, never redacted; the same
input again returns the same id; at most 50 observations wait at a time. Pending rows are
local state like learning candidates: no receipt, note, context or other device sees them.
The ledger holds the user's words, so each write first proves that only this user can open
it (POSIX: owner, no group or other bits, no extended ACL; Windows: a protected access list
that grants only the user's account) and refuses to write where it cannot.
`observation list [--all]` shows the pending ones (id, day, type, text, quote, confirm).
`observation approve ID --confirm CODE` (CODE: the `confirm` value that list shows beside that
reading and quote) writes the user's yes as one `kind: inference` note,
`notes/gozlemler/ID.md` (`validity: current`, `approved_at`, text and quote copied from the
ledger after a fresh secret check). `observation reject ID --reason TEXT` only records the no
in the local ledger: the words of a refused reading never enter the vault. A malformed ID or
a missing ledger row produces an unknown observation error. The same decision again changes
nothing; the other decision is refused. To withdraw an approval later, set
`validity: rejected` with `note-edit` (the #91 fields); the note then leaves retrieval.

**Preview the local scope of one receipt.** Use the 64-digit filename stem from
`receipts/` when the event ID itself is sensitive. The shell may retain arguments
in its history.

```sh
python3 beyin.py receipt-forget-preview --hash HASH
python3 beyin.py receipt-forget-preview --event-id EVENT_ID
```

The JSON reports the canonical receipt path, whether a regular file exists there,
whether it has additional hard links, and the matching row count in this vault's
local `memory.sqlite3`. An uninitialized index gives `indexed_rows: null`.
A zero means the inspected index had no matching row. File and row counts are
independent. Event IDs use exact case and Unicode spelling. Hash lookup also
works on older indexes by hashing their stored IDs locally.

For a dated row, `candidate_views_from_index` names the daily file in both supported
layouts (using this machine's local day) and the outcomes index. It describes
possible projection destinations. A flat daily can be handwritten, historical
receipts can be excluded, and the outcomes index has a size limit. An undated
legacy row yields an empty candidate list. Stale views can survive loss of the row.

The preview reads file metadata and the bound index. It does not open Markdown
files, resolve note aliases, scan past note versions, archives, backups or Git,
or inspect other devices. It performs no sync, repair or deletion. Redirected
receipt paths, unsupported index formats and SQLite journal sidecars produce
an error. With sidecars present, retry when the index is idle. Counts describe
the inspected locations only. The original report and preview proposal came
from EmreTekir in [#948](https://github.com/avenoxai/avenoxbeyin/issues/948).

**Forget one receipt.** Inspect first, then use the same filename hash to apply the deletion.

```sh
python3 beyin.py receipt-forget --hash HASH
python3 beyin.py receipt-forget --hash HASH --apply
```

The default preview is read-only. It reports the file, local index, possible generated
views, and whether the filename appears in this checkout's Git index, local refs or
remote-tracking refs. Remote-tracking refs reflect your last fetch. No network operation
or Git history rewrite occurs. On apply, Beyin checks the immutable receipt's identity,
removes its canonical local source and its SQLite rows and regenerates owned views. Manually
changed or aliased sources are preserved for inspection. `view_sync` reports whether
projection finished. If the process was interrupted, repeat the command with the same hash.
When the opt-in offline mutation queue is in use, the preview counts its records for this
receipt (`mutation_queue_records`) and apply removes them (`queue_records_scrubbed`); a
resend of the same mutation ID stays a no-op.

Keep the empty `receipts/HASH.forgotten` file when syncing between devices. A compatible
client removes a matching indexed row on sync, skips re-import and refuses to write the
same ID again. A device that did not run the apply command itself reports that removal
once, as a `receipt_forgotten_by_marker` sync warning naming the marker file. If nobody
forgot that receipt, delete the marker; while the source is present the next sync indexes
it again. If an old source is still present on another device, inspect it and run
the apply command there to remove that copy. Older clients need to be updated first.
Independently authored notes, past note revisions, manual edits to generated views,
conflict archives, exports, backups and previously committed Git objects may still contain
the text. This operation performs a logical deletion and makes no secure-erasure claim.

`recap` is an on-demand activity view over dated receipts. It infers nothing: the
result lists the most recent agent-authored outcome claims, their receipt source
paths, and the references submitted with each receipt. The default covers today
plus the previous six UTC calendar days and returns at most 20 entries; use
`--days 1..366` and `--limit 1..100` to adjust. Older receipts without `created_at`
are counted as omitted, never assigned an invented date. A receipt whose own file
was removed is counted in `missing_source_omitted`; references that no longer exist
or that point at `visibility: private` or untrusted notes are withheld and counted in
`refs_withheld`, the same boundary internal `context` applies. Like `context`, the
command synchronizes local sources first (refreshing the generated `daily/v3/`
views); it creates no receipt or note and calls no model. When another process
keeps the index locked, `recap`, `history` and `journey` fail after about 10 seconds with
a hint to run them again. `observation list`, `learn --list` and `audit` do not wait for
that lock once a sync has completed.

On a terminal, or with `python3 beyin.py recap --human`, the installed command
shows today's activity, pending work, and items needing attention in Turkish;
receipt summaries remain agent-authored claims. `recap --human --days 7` covers the
last seven local calendar days. The human view refreshes only the local index and
changes no vault file; with `--since`/`--until` it keeps the dated receipt list.
Stored control characters are shown as `?`. Captured sources waiting in Yakala are counted without their
titles, because Yakala keeps its cards private.
The daily summary flags clipped rule files and warns when its project rule scan is incomplete.

`recap --since DATE` and `--until DATE` replace the `--days` window with an explicit
range; `--days` cannot be combined with either. `DATE` is `YYYY-MM-DD` or a full ISO
8601 timestamp ending in `Z` or a UTC offset (`2026-09-24T18:30:00+03:00`); a time
without a zone is rejected rather than guessed. A bare date is a calendar day on this
machine's clock, the day that names `daily/v3/YYYY-MM-DD.md`: a receipt belongs to the
date its instant shows on the local clock, and that date is compared with the bound.
No midnight is computed, so a day with a clock change needs no special handling.
`--until 2026-09-24` runs through the end of that day, so `--since 2026-09-24 --until
2026-09-24` returns exactly that day. A timestamp is an exact, inclusive instant.
With only `--until` there is no lower bound and `from` is `null`; with only `--since`
the range ends with today. In this mode `from` and `through` remain dates (the local
day of each bound), `timezone` is `local` instead of `UTC`, and every entry carries
`day`, its local calendar day, while `created_at` stays in UTC. A value in another
form, `--since` after `--until`, and `--days` together with either flag are usage
errors: exit status 2, the message on stderr, nothing on stdout.

By default, `context` refreshes the local index before retrieval. `--no-sync`
instead opens an already initialized SQLite index in read-only mode and does not
write to either the vault or runtime. It can therefore miss newly added sources;
changed or deleted sources are still excluded by the normal source-hash checks.
The option fails when no bound index exists and cannot be combined with `--jev`.

Results are JSON; command failures return a nonzero exit code. Check both process
status and returned data. An abstained retrieval is a valid empty answer, not
evidence that a fact is false. `--audience internal` includes internal and public
records but excludes records marked `visibility: private`. Internal records may
still be sensitive; use synthetic inputs for public demonstrations.

Error objects of the CLI and of `beyin.py` itself (a `--json` command failure,
usage errors, `note-read` / `note-edit` errors) and the `history` source-sync
warning on stderr are written as UTF-8 with their real characters
(`Erişim engellendi`, not `\u015f` escapes), also through a piped Windows console.
Decode error output as UTF-8 (for example `subprocess.run(..., encoding="utf-8")`),
not with the Windows ANSI code page. Control, bidi and other invisible characters
stay escaped, and success JSON is unchanged (ASCII). `beyin.py yakala --json`
keeps its own rule: real characters only on a stream that is already UTF-8.
A settings file that is not valid JSON (`.beyin-runtime.json`,
`.beyin-preferences.json`, `.beyin-daily-layout.json`) is named in the error
message, also by the lifecycle bridge and the Hermes plugin.

This release establishes local source-backed retrieval and state semantics.
It does not establish broad natural-language intelligence, installed lifecycle
parity, remote synchronization, or automatic third-party memory integration.
See [the frozen test contract](SEMANTIC-TEST-CONTRACT.md) for the bounded gates.

### Oturum kontrol noktası

Kurulu vault'ta bu örneği `kontrol.json` olarak kaydet ve kaynak yolunu kendi notunla değiştir.

```json
{
  "card": {"label": "Müşteri görüşmesi", "body": "Toplantı notu doğrulandı."},
  "threads": [{"heading": "Aktif İşler", "next_step": "Toplantı notunu gözden geçir."}],
  "learn": [{"candidate": "Kararı kaynak notuna bağla.", "source": "knowledge/toplanti.md"}],
  "receipt": {"event_id": "toplanti-2026-11-21", "summary": "Toplantı notu doğrulandı.", "refs": ["knowledge/toplanti.md"]}
}
```

```sh
python3 beyin.py checkpoint --file kontrol.json --harness claude --session OTURUM_KIMLIGI --dry-run
python3 beyin.py checkpoint --file kontrol.json --harness claude --session OTURUM_KIMLIGI --json
```

`--file -` JSON'u standart girdiden okur. Her adım isteğe bağlıdır. İstekte,
`card` içinde ya da bir `threads` maddesinde tanınmayan bir alan adı varsa (ör.
`body` yerine `text`) komut hiçbir şey yazmadan hata verir.
Varsa gerçek oturum kimliğini kullan. Oturum kimliği komut satırında verilmezse
CLI, desteklenen istemcinin ortam değişkeninden türetir. Oturum kimliği olmadan
aynı kart metni tekrar kullanılabilir. Kart güncellemelerini aynı oturuma bağlamak
için sonraki çağrılarda aynı kimliği ver. Karta yazıldıktan sonra elle bir şey
eklenmişse güncelleme o kartı silmez: eski kart, eklenen satırla birlikte yeni kartın
altında ayrı bir kart olarak kalır. Yerine yenisi geldiği için bu eski kartın `**Açık:**` ve
`**Karar:**` satırları arşivlenirken `Threads.md` ve `Kararlar.md` dosyalarına taşınmaz. Yeni veya güncellenen Checkpoint
kartlarının başlığında ham kimlik değil, receipt oturum anahtarının ilk sekiz
karakteri kullanılır. `companion-compact`, oturumun açılışından ya da son gerçek
isteminden sonraki 45 dakika boyunca bu kartın tamamını canlı dosyada tutar; araç
çağrıları ve yanıtın bitmesi bu süreyi uzatmaz. Eski sürümde ham kimlik önekiyle yazılmış
bir kartın oturum anahtarı yalnız önekten geri bulunamaz.

Kart ve Threads her oturumun açılışında düz metin olarak görünür. Aynı istekteki receipt ya da
`learn` özel bir notu veya indeks dışında tuttuğun bir klasörü kaynak gösteriyorsa bu iki adım yazılmaz,
`needs_attention` döner. O nottaki bilgiyi metinden çıkar, sonra kartı o kaynağı içermeyen ayrı bir istekle gönder.

`threads` tam başlık eşleşmesiyle bir `next_step` ekler. Başlık açılışın gösterdiği
aktif bölümün dışındaysa (ör. `## Closed Threads` ya da `## Beklemede` altında) isteğin Threads adımlarının
hiçbiri yazılmaz ve kapalı konu yeniden açılmaz; `steps.threads` `needs_attention` döner.
Adım konunun sonuna eklenir; konu daha eski tarihli bir güncellemeyle bitiyorsa (en yeni
güncelleme üstteyse) ilk tarihli güncellemenin üstüne yazılır, böylece o eski kayıtla arşive gitmez.
Bir metni değiştirmek için
`{"old": "eski metin", "new": "yeni metin"}` kullan. `learn` içindeki `source`
verildiyse mevcut bir vault dosyasını göstermelidir. `chat_trace` seçeneği bir
kısa metin alır ve sohbet izi açıkken geçerlidir. Bunun için Claude veya Codex'in
24 karakterli Receipt oturum kimliği gerekir.

Önizleme, sıkıştırma gerekip gerekmediğini ve istenen adımları gösterir.
Vault, çalışma durumu ve SQLite dosyalarına yazmaz. Yazma çağrısında her adımın
durumu `steps` alanındadır. `partial` sonucu bazı adımların tamamlandığını,
`failed` sonucu hiçbir adımın tamamlanmadığını bildirir. Geçici bir hatadan
sonra aynı oturum kimliği ve aynı istekle tekrar çalıştır. Receipt için aynı
`event_id` değerini koru. Kart ve Threads içindeki görünmez Markdown işaretleri
tekrar denemede tamamlanan yazıların tanınmasını sağlar. Aynı oturumda eski metin geri
gelmiş ve yeni metin dosyadan çıkmışsa, `old` konunun `###` başlığını da içeriyorsa aynı
`old`/`new` isteği yeniden uygulanır (ör. durumu `bekliyor` ve `sürüyor` arasında gidip gelen
konu). Başlık yoksa metin artık başka bir konunun olabilir ve istek uygulanmaz. Daha önce
yazılıp konudan çıkmış bir `next_step` ya da eski metni koruyup yalnız satır ekleyen bir
`old`/`new` isteği de geri eklenmez. Yazılmayanı sonuçtaki `threads_not_written` adıyla verir;
hala gerekiyorsa farklı sözcüklerle (durum değişikliğinde konu başlığıyla) gönder.

Sıkıştırma adımı kart ve Threads yazımından sonra çalışır; yeni kart dosyayı
sınırın üstüne çıkarırsa aynı çağrı bunu görür. Bu çağrının kartı, üstüne yeni
bir kart yazılmadığı sürece tekrar denemede de arşive taşınmaz. Taşınacak eski
kayıt kalmazsa `steps.compact` değeri `needs_rewrite`, sonuç `partial` olur;
önizleme de aynı sonucu gösterir.

Checkpoint, `receipt` adımını `learn` adımından önce çalıştırır. Makbuz aynı oturumun
atıf yapılan kaynaklara bağlı önceki adaylarını sonuçlandırabilir, o çağrıda açılan adaylar açık kalır.

Checkpoint makbuzu, bağımsız `receipt` komutuyla aynı yerel not atfı sayacını kullanır.
Uygun notlara yapılan atıflar bir `event_id` için yalnız bir kez sayılır. Sayaç yazılamazsa
makbuz geçerli kalır; aynı makbuz tekrar gönderildiğinde eksik sayaç tamamlanabilir.

## Install lifecycle adapters

```text
python3 scripts/install_v3.py --vault /absolute/path/to/vault
```

This copies self-contained Python modules into `.claude/scripts`, enables project
Codex `[features] hooks = true`, preserves unrelated hook handlers and settings,
and adds a bounded managed instruction block to AGENTS.md. Claude Code by default
reads AGENTS.md only when no CLAUDE.md exists, so a missing CLAUDE.md is created as
a single `@AGENTS.md` import, a CLAUDE.md that already imports AGENTS.md gets no
second copy, and any other CLAUDE.md receives the same block.
A UTF-8 BOM directly before the import at the start of `CLAUDE.md` is accepted.
With `agents_block` enabled, `doctor` reports drift if a recorded BOM-prefixed
import is removed and no valid import remains. Update stops on that drift unless
`CLAUDE.md` already matches the update plan.
Recognized legacy adapters are retired to prevent duplicate writes. An exact
pre-install backup and installed hashes live in the external runtime directory.
Repeating installation is idempotent; edits to managed files require reconciliation.

In Codex, open `/hooks` and review/trust the installed definitions. The installer
never fabricates trust hashes or bypasses review. Antigravity also requires
trusting the vault folder before project hooks can run; review its folder trust
prompt in the client. Kiro IDE 1.x and CLI V3 load `.kiro/hooks/beyin-v3.json`;
review it in the Agent Hooks panel or CLI `/hooks` (see [KIRO.md](KIRO.md)).
Hermes loads plugins only from its own plugin folder: link the installed
`.claude/hermes-plugin` there once and enable it (see [HERMES.md](HERMES.md)).
Pi loads `.pi/extensions/` only after its project trust decision (see [PI.md](PI.md)).
Start a fresh Claude/Codex/Antigravity/Kiro/Hermes/OpenCode/OMP/Pi session. Files
existing on disk do not prove actual client delivery.

For Antigravity print mode, explicitly attach the vault workspace. Running from
its directory alone may leave the CLI on its default project and skip project
hooks:

```text
agy --add-dir /absolute/path/to/vault --model claude-sonnet-4-6 --mode plan --sandbox -p "Without tools, summarize the injected V3 context."
```

Use the vault's canonical absolute path and trust that folder in Antigravity
first. In a local synthetic verification, `--add-dir` caused real PreInvocation
and final-idle Stop events to reach the adapter; the same print run with only a
working directory did not. This does not imply every client version behaves
identically.

From the installed vault, use the copied CLI independently of this repository:

```text
python3 .claude/scripts/beyin_v3_cli.py --vault . sync
python3 .claude/scripts/beyin_v3_cli.py --vault . doctor
python3 .claude/scripts/beyin_v3_cli.py --vault . skill-sync
python3 .claude/scripts/beyin_v3_cli.py --vault . skill-import --source /chosen/skill-folder
```

Markdown files are source records. JSON frontmatter can specify `id`, `kind`,
`project`, `status`, `visibility` and `facts`; the note body is preserved on task
updates. Plain notes are indexed too. Receipts write a source note before local
state acknowledgement. `sync` handles edited and deleted sources. This supersedes
using low-level `ingest` as the routine source management path.

Shared skills live in `.agents/skills`; Claude and Kiro see project-local mirrors.
POSIX defaults to symlinks and Windows to tracked copies. Copy reconciliation
preserves simultaneous conflicting changes and reports them. `skill-import`
imports only the explicitly selected directory; no global skill scan occurs.
After a skill is removed from all three roots, `skill-sync` clears its recorded
state so the same name can be recreated, and `skill-import` can reuse the name
without an intervening sync. A mirror link that `skill-sync` wrote and whose skill
folder is gone is not a copy: `skill-sync` removes it. Removing only the canonical
or Claude copy of a managed skill still requires conflict review.
Uninstall preserves canonical skills and skill mirror state as user content.
Entries beside the skills that are not skill directories, such as a license file
or a shared helper folder, are never owned: `doctor` lists them under
`skill_unmanaged` as information. A skill that was mirrored before and then lost
its `SKILL.md` stays a conflict, because that is a removal signal. Skill
conflicts appear in `doctor` under `skill_conflicts` and in session context as a
warning, but they no longer stop queued event metadata from being processed;
only source synchronization failures do that. `sync` does not refresh the
copies; hooks in a vault session and `skill-sync` do. Until then `doctor` lists
a skill edited on one side under `skill_copies_behind`, as information.

`doctor` also reads `AGENTS.md`, `CLAUDE.md`, the companion `Kurallar.md` and
every Markdown file under `.agents/skills`, `.claude/skills` and `.kiro/skills` for `[[wikilink]]`
and `[text](path)` links that resolve to nothing inside the vault, and lists them
with file and line under `instruction_references`. Code blocks, inline code,
complete HTML and Obsidian comments, URLs and links that leave the vault are
skipped. Escaped opening backticks and unmatched inline backtick runs are
treated as text. The check makes no model call, writes nothing and does not
change the doctor status.
If discovering instruction files, building the visible note-path index, or
reading or decoding an instruction file fails, the report is
`status: unavailable` with only the exception type, rather than a successful
partial link count. Human output also says the check could not complete;
the file contents and raw error message are not printed.

After moving a vault, `doctor` also reports stale global Claude, Codex,
Antigravity, and OpenCode bridge paths under `global_bridge_paths` when the command is explicitly
bound to this vault's current state directory. It also reports a bridge whose command names a
Python that no longer exists (`python_missing`: an uninstalled version, a deleted `.venv`): no hook
of that client can start until `beyin.py kapi kur`, or `bridge --install` for a bridge with project
roots, runs with another Python. Bridges bound to another state,
missing settings and invalid settings are ignored. This is an informational path
check, not a complete global-hook health check. It does not execute hook commands
or modify global settings. Reinstall each affected bridge from the new vault with
its original `--project-root`, `--event` and `--context-chars` choices; see
[Global Bridge](GLOBAL-BRIDGE.md). `hook-reconcile` only repairs vault-local hooks.

Hooks enqueue only event metadata, never raw prompts or transcripts. They start
an opportunistic detached Python worker. Startup waits at most 1.5 seconds for
source synchronization before context; a slower sync keeps running and the turn
reads the previous index, labeled as such, never as fresh context. Before the
first index exists the hook reports pending only. A client that runs its hook
commands without write access to the runtime state — a sandboxed lifecycle hook
or a read-only state folder — can still read the vault and the previous index,
so the turn answers from that index with a one-line note that automatic sync
cannot run there. Without an index the failure notice stays. `note-read` also
answers such a client from an existing index. When the client may not even list the
state folder, `doctor` stops with that refusal instead of describing a healthy
state as missing (see [UPDATE.md](UPDATE.md)). Stop and edit hooks
return promptly. If a worker fails, metadata stays queued and the next event
retries. Explicit repeated `event_id` values deduplicate queue acknowledgement;
client events without an ID
receive new local IDs. This is not a blanket exactly-once transport guarantee. There is no
always-on daemon or guarantee of updates while every client is closed.
`doctor` shows pending counts and the latest worker result. A synthetic/manual
hook event is not proof of real client lifecycle delivery.

For deterministic offline tests, `BEYIN_V3_NO_SPAWN=1` suppresses background
workers; use the hook's `--drain-queue` option to drain explicitly. This testing
mode may return previously indexed context and should not be used for normal
interactive operation.

Set `BEYIN_V3_SKIP=1` in a delegated or headless agent process to keep the V3
memory hooks out of that run; the hook and bridge return `{}` without queuing an
event, injecting context or starting a worker (an Antigravity `Stop` answers
`{"decision":"stop"}` instead, its form of the same no-op). Only the exact value `1` skips; any other value,
including `0`, `false` or an empty value, leaves the hooks on. Child processes
inherit the variable, so set it on the delegated process only, not in a shell
profile or shared environment file where it would also silence the main session.
Codex 0.180.0 runs the hooks of its interactive screen in a shared background
process, which keeps the environment it was started with: use `codex exec` or
`codex --no-daemon` for a run that needs this variable.
`BEYIN_V3_INTERNAL` remains available as the internal recursion guard.

Windows command definitions use an encoded PowerShell invocation solely to
quote the Python executable and arguments safely, including spaces and Unicode.
The Python implementation does not require Bash or third-party modules; Windows
PowerShell is used as the native command launcher. Codex also receives an explicit
`commandWindows` override. Native Windows execution must be verified on Windows;
POSIX success does not prove it. Newline-containing command paths are rejected.

To exclude unneeded components during installation (repeatable):

```text
python3 scripts/install_v3.py --vault /absolute/path/to/vault --exclude-component skills/beyin-doktor --exclude-component launchers
```

To roll back adapter installation using the saved exact originals:

```text
python3 scripts/install_v3.py --vault /absolute/path/to/vault --uninstall
```

Uninstall reads the state folder from `.beyin-runtime.json` in the vault, and stops
with an error when it finds nothing to remove. It refuses files
whose managed part changed since installation rather than overwriting edits. Text
you added outside that part (below the block in `AGENTS.md`, permissions in
`.claude/settings.local.json`, tables in `.codex/config.toml`) stays, also after a
reinstall or update; a file the installer created is removed only when nothing
else is left in it. Source notes, receipt
notes, canonical skills and the memory database remain. Reverted Codex definitions
may require renewed `/hooks` trust review.

Client references: [Codex hooks](https://learn.chatgpt.com/docs/hooks) and
[Claude hooks](https://code.claude.com/docs/en/hooks).


## Read-only triage of open topics

Run `python3 beyin.py triage --stale-days 14` (add `--human` for readable output).
Inbox read failures are diagnostic: invalid `state/inbox-report.json` settings stop the
inbox scan instead of falling back to automatic folder discovery. An unavailable scan
has `inbox.status: unavailable`; missing or unreadable inbox folders, or a capture
whose metadata cannot be read, mark the count `partial`. Unreadable captures are not
guessed to be pending from file mtime; readable counts remain available. Human output
labels these counts incomplete and shows the error code.
Other triage sections still run, and the command retains its normal exit behavior.
Healthy inbox JSON is unchanged. Neither settings nor notes are repaired or rewritten.
If the required `beyin_v3_hygiene` module fails to import, triage exits with code `1`
and reports the import error on stderr.

The additive `threads` section reports stale and undated `###` topics in the
configured/discovered companion `Threads.md`, alongside the existing task report.
Topics under active sections (Active/Open/Aktif/Açık) or the top-level title are
considered open; closed/other sections, fenced code examples and
Obsidian `%% comments %%` are ignored.
An emoji, a number or bold marks around the section name do not matter: `## 🟢 Aktif Konular`
is an active section. `## Aktif olmayan konular` and a crossed out heading are closed ones.

The Companion summary also ignores fenced examples when counting active threads,
including legacy headingless `Status`/`Durum` entries. Existing counting behavior
outside fences is unchanged.

When there are no active `###` topics, the stale-thread report also accepts
top-level list topics (`-`, `*`, `+`, `1.` or `1)`) and open `[ ]` checkboxes.
Completed `[x]`/`[X]` and cancelled `[-]` items are excluded; indented details belong to the preceding
open topic, not separate topics. Dates do not carry across section boundaries or
from completed top-level items. Bullet topics use the same active-section rules
in both counters. The Companion summary preserves its existing precedence:
headings first, then legacy active `Status`/`Durum` records, then list topics.
In mixed legacy-status/list documents, the legacy count wins; use one topic format
consistently. Code fences and frontmatter are never list topics.

Task triage ignores fenced and indented code examples when reading body-level `status:` lines and
fallback headings. An example `status: done` cannot hide an open task, and an
example heading cannot replace its title. Frontmatter and unfenced legacy status
lines keep their existing behavior. Any line indented by four or more spaces or a
tab counts as an example, also under a list item or right after a paragraph line;
write a real legacy `status:` line with at most three leading spaces.
Completed, cancelled and retired tasks (`archived`, `superseded` and similar) are not counted as open.

Task and knowledge-note timestamps accept both `+0300` and `+03:00` as UTC offsets.
Tasks with no valid frontmatter date remain undated, including dates with invalid offsets such as `+0360` or `+03:60`.

For each topic, `last_date` is the newest valid `YYYY-MM-DD` mention in its heading
or body. This is a freshness hint, **not evidence that its status was verified**:
a quoted historical date or future plan is still a date mention. Future dates
have age zero. Written-out dates are not inferred, and topics without a valid ISO
date have `last_date: null` and `age_days: null`; file mtime is never substituted.
Check the actual source of the work before repeating an old status as current.

This report does not edit, archive, or refresh the notes and does not change
opening-context budgets. Private/untrusted or excluded sources and symlinks are
not scanned. An ambiguous identity, invalid directory marker, or unsafe/unreadable
source is reported as `status: unavailable` with a reason, not a successful empty
scan; a missing `Threads.md` reports `status: absent`.

If task discovery, directory traversal, or reading an eligible task fails, the
`tasks` section adds `status: partial`, `reason: task_scan_incomplete`, and an
`errors` list of exception class names. Counts and rows cover only the tasks that
could be read; they do not prove that no other open or stale task exists. Human
output and recommendations also mark the incomplete scan. Failed paths and raw
filesystem messages are not included. Intentionally excluded sources are not
errors, and successful task reports retain their previous fields. The report
remains read-only and the CLI keeps exit code 0 so other readable sections remain
available; check the section status before treating task totals as complete.
