# V2 migration and outcome continuity

V3 preserves existing Markdown, daily notes, knowledge articles and Companion
files as sources. Migration does not rewrite their bytes, replay their dates or
extract new claims from old transcripts. Existing V2 state remains in place; an
external copy and hash manifest accompany the one-time cutover watermark.

The installer/updater must hold `migration_guard(vault, state)` while it retires
recognized V2 handlers and installs V3. `finalize_migration(vault, state, plan)`
checks every existing source hash and the complete V2 state inventory before
recording success. The version stamp belongs after this successful check.
Repeated migration keeps the original watermark. Installation rollback preserves
user sources and the original V2 state; the updater owns system-file rollback.

The guard takes nonblocking locks on existing V2 `.claude/scripts/.state/*.lock`
files and rejects known `inflight`, `running` or `pending` writer states. If a
worker is active (`legacy writer lock is active`), let it finish and rerun.

One such state is treated as proven dead. Every V2 release that writes
`status: inflight` to `flush-<key>.json` takes `flush-<key>.lock` first and holds
it until its terminal status, so on this machine a sentinel whose own lock the
guard holds was left by a writer that died, for example a logout or shutdown in
the middle of a summary. That lock says nothing about a flush still running on
another machine that syncs the vault, and may say nothing across lock interfaces
(a flush under WSL next to a Windows Python), so the sentinel's own start time
(`ts`) must also be at least 60 minutes old; a stock flush is done about ten
minutes after it. Such a sentinel does not block: the file is preserved as it is
and its path is listed as `orphaned_legacy_state` in the installer result and, at
the first cutover, in `v2-migration.json`. The summary it was writing most likely
never reached `daily/`. The same holds on every later `update` for a flush kept
with `--keep-customized-legacy`; the `update` result lists, and its message
counts, the sentinels that the cutover receipt does not already name.

The V2 prompt counter locks differently: `prompt_count.<key>.lock` is a directory
it creates, holds for some milliseconds and removes. A hook killed in between
leaves the directory behind; no V2 hook ever steals it, and V2's own
session-start sweep removes it only once it is empty and eight days old. The
guard reads that same rule: such a directory does not block, is left where it
is, and is listed as `stale_legacy_locks` in the same places as
`orphaned_legacy_state`.

Everything else still blocks:

- A flush sentinel whose lock is free but whose `ts` is missing or less than 60
  minutes old: rerun once it is older, or reconcile it.
- A `prompt_count.<key>.lock` directory less than eight days old: a live prompt
  counter is gone on the next run, so rerun. If it is still there and no V2
  session is running, it is a leftover: remove that empty directory yourself
  and rerun.
- A `*.lock` entry that is neither a regular file nor such a directory (another
  directory, a non-empty one, a symlink, a FIFO), or a lock, a writer record or
  the state directory itself that this user may not read: the error names the
  path. Fix its permissions, or move a foreign entry out of
  `.claude/scripts/.state`, and rerun.
- A flush sentinel without a `flush-<key>.lock` of the same name, a `pending` or
  `running` state, or a record of another writer (`compile-state.json`,
  `antigravity-<key>.json`): a free lock proves nothing about these, and the
  migration never deletes one or declares it safe from its age alone. Reconcile it.

To reconcile, make sure no V2 writer is running on any machine that uses the
vault, set that record's status to a terminal value such as `fail`, and rerun;
the session it belonged to may have no summary in `daily/`. Source or
legacy-state changes during cutover reject success.
These are local cooperating-worker protections, not a distributed filesystem lock.

The installer also replaces hash-recognized stock legacy runners with reversible
inert shims, so a cached old hook cannot start the retired writer afterward.
V1 and V2 were installed by cloning `main`, so every version `main` ever shipped
of a runner or of the V2 `.claude/skills/beyin-doktor/SKILL.md` counts as stock,
not only the last one.
Custom-modified runner files require explicit reconciliation. Finalization refuses
a legacy runner without the retirement marker.

## Reviewing and accepting a customized legacy runner

`--plan` reports what an install would write, retire and preserve, and changes
nothing in the vault or the state directory:

```text
python3 scripts/install_v3.py --vault "/absolute/path/to/vault" --plan
```

The plan also lists, as `diger_hooklar`, other tools' handlers that the hook files
already register on an event where Beyin adds its own (Claude Code, Codex and
Antigravity files), with a plain-language note in `diger_hooklar_notu`. Each row
names the file, the event and the basename of the program the handler starts, or
of the script an interpreter (or a shell's `-c` snippet) is told to run; it is read
only from those positions, so an argument that looks like a script is never shown,
and neither are arguments or environment. The install keeps those handlers, so
if one is another memory engine both run on every listed event: context is added
twice and Stop gates twice. `doctor` shows the same list as `katman.diger_hooklar`
after installation, as information only.

A runner you edited yourself stops the install with
`Customized legacy runner requires review <path>`. Read the file, keep a copy of
anything you still need, then retire that one file by name:

```text
python3 scripts/install_v3.py --vault "/absolute/path/to/vault" \
  --accept-customized-legacy .claude/scripts/flush.py
```

The flag is repeatable, takes vault-relative paths, and only accepts the known
legacy runner paths (`.claude/scripts/flush.py`, `.claude/scripts/compile.py` and
the `.claude/hooks/` V2 handlers). Accepting one path does not accept any other;
there is no blanket override. The pre-install bytes go into the install manifest
as the file's `original`, so `--uninstall` and `rollback` put your version back.

## Keeping a customized legacy runner

A runner you rewrote for your own pipeline may still be wanted next to V3, for
example a summarizer that writes `daily/YYYY-MM-DD.md` while V3 writes
`daily/v3/`. Keep that one file by name instead of retiring it:

```text
python3 scripts/install_v3.py --vault "/absolute/path/to/vault" \
  --keep-customized-legacy .claude/scripts/flush.py \
  --keep-customized-legacy .claude/hooks/session-end.sh
```

A kept runner is unmanaged: the installer does not read, hash, plan or replace
it, it takes no manifest entry, and `--uninstall` and `rollback` leave it alone.
Hook entries in `.claude/settings.json`, `.claude/settings.local.json` and
`.codex/hooks.json` that call a kept hook file by that exact path stay in place
and are yours to edit or remove; entries for the other V2 handlers, including a
file of the same name under `.codex/hooks/` or `.agents/hooks/`, are still
retired. A kept path must exist and must not already be retired. The same path
cannot be both kept and accepted in one run, and keeping one path does not keep
any other.

Only Beyin's own handlers are retired from those files: a V2 runner of this
vault (the `$CLAUDE_PROJECT_DIR` form, a path relative to the vault or an
absolute path into it), a V2 Codex runner whose absolute path no longer exists
(a vault moved from another place), and the V3 hook
`.claude/scripts/beyin_v3_hook.py` wherever it lives. A handler that only shares
a file name, such as your own `~/.claude/hooks/session-start.sh` or a script
whose name merely contains `beyin_v3_hook.py`, stays wired. So does a V3 hook
whose `--state` starts with `$`, `~` or `%`: install always writes an absolute
path, so that entry belongs to another environment's shell. A Beyin handler that
named another location is listed as `retired_foreign_hooks` in the installer
result. Uninstall puts back the handlers install retired as the install record
shows them, so a disk mounted or a link removed in between changes nothing.

The choice is recorded as `kept_legacy` in the install manifest, so a later
`update`, which takes no flags, or a reinstall without the flag does not ask for
the same review again and finalization does not demand a retirement marker for
that file. To stop keeping a runner, reinstall with
`--accept-customized-legacy` for that path: it is retired like any other
accepted runner and leaves `kept_legacy`.
`doctor` lists the kept paths as `kept_legacy_runners`. What a kept runner
writes is yours to reconcile: V3 does not read it, index it or stop it, and a
kept summarizer that writes the same file as a V3 projection is your conflict.

Retiring a runner only replaces that one file. Helper modules it imported stay on
disk, now uncalled: `_portalock.py` here, and in older vaults files such as
`autopush.py`. They are left alone because they are not hash-recognized project
files and may be yours. Nothing invokes them after cutover; delete them yourself
once you have confirmed no external schedule still calls them.

External cron jobs, LaunchAgents, scheduled tasks and already-running clients
are not silently stopped. Review custom schedules before cutover; schedules
calling other copies of old code are outside the project-local guard. Unknown
schedules cannot be ruled out by reading project hook files.

## What replaces the compiler path

V3 has no background model dependency. The active authorized agent writes short,
source-linked semantic receipts and deliberate knowledge notes. The deterministic
worker projects new structured receipt summaries into:

- `daily/v3/YYYY-MM-DD.md`: new V3 recorded outcomes, named by this machine's
  local day (the day the session-start project block calls today). Receipt
  stamps inside stay UTC. Up to 3.5.1 the name was the UTC day; the first sync
  after updating removes an old UTC-named view that was never edited, and an
  edited one is kept and reported as a conflict until you move or delete it.
- `knowledge/v3/outcomes.md`: an index linking the 50 newest outcomes to their receipts.

Both views link a receipt as `[[receipts/<hash>.md|<event_id>]]`, so the reading
view shows the event id instead of the hash file name; `[`, `]`, `|`, `#` and `^`
in an id become spaces and the alias stops at 80 characters. Views written
before this change are regenerated on the next sync unless they were edited.
A receipt whose summary is withheld because it cites a private, untrusted,
unreadable or index-excluded source, or one that was renamed, moved or deleted
(a path reached only through a symlink counts as moved), keeps the bare `[[receipts/<hash>.md]]`
link: the agent-chosen event id usually names the same work, and `recap`
shows no event id either.

Once a receipt cites a private or untrusted note, moving the note and reusing
its path does not release the original claim, its link labels or its external
links. A new receipt for the replacement note is evaluated independently.
Only the same trusted note with an explicit id, unchanged contents and metadata
apart from visibility and revision, and an explicit `visibility: public` can
make the old claim visible again. A path-derived id cannot establish identity.

Keep `receipts/<hash>.md.private-<position>.json` files with their receipts on
all devices. These markers contain a receipt hash, ref position and a fingerprint
or a permanent hold. They contain no note text, summary or path. A damaged
marker withholds the affected claim and produces a sync warning. Run
`python3 beyin.py sync --full` after restoring a backup or completing a file
transfer. Index-only reads never create markers in the vault.

On upgrade, the previous index and retained note versions can identify private
references, including explicit ids moved or deleted by an older version. The
first read consults available markers before sync. If history exceeds its
bounded check, run `sync --full` to complete migration. An older engine did
not link each receipt to a note revision. If it wrote two receipts for the
same path, first for a private note and later for a different public note,
both older summaries may be withheld. Reconfirm the public work in a new
receipt with a new event id. The original receipts stay unchanged.

The local index records receipt hashes and, for explicitly public notes with
stable ids, fingerprints of the submitted sources. If another private note
temporarily takes the path, restoring the original public note restores its
own claim. A receipt submitted under an excluded directory has no such proof
and remains withheld without reading the excluded file. The same applies to
Markdown excluded by the scanner, such as a hidden directory or `config.md`.
An external-work receipt's compatibility link to itself remains valid.

The session opening and the project bridge also check today's directory
exclusions, existence and Markdown hashes, even before the next sync. They
check up to 128 references and read up to 1 MiB of note bytes in total. An
unconfirmed claim is skipped. If a public edit stopped a claim from appearing,
sync the edited note and try again.

An upgrade cannot recover evidence already removed from both the source
index and history. A rollback to 3.25.2 or an older device ignores the markers
and can expose those summaries again. Upgrade all readers before reusing such
paths. Run `sync --full` again after returning from an older version.

Obsidian's graph labels every node by its file name; `aliases` and `title` do
not change core graph labels, so receipt nodes still show the hash. That file
name is the receipt's identity (replay, recovery, multi-device matching and
older engines rely on it), so receipts are never renamed, and Beyin never edits
`.obsidian/` settings. To hide receipts in Obsidian, add `-path:"receipts/"` to
the graph's Search files filter, or add `receipts/` (optionally `daily/v3/`
and `knowledge/v3/`) under Settings > Files and links > Excluded files, which
Obsidian hides from Graph view, Search and unlinked mentions. Details:
[PREFERENCES.md](PREFERENCES.md#obsidian-grafiği-ve-receipt-dosyaları).

These are explicitly generated indexes of agent-authored claims, not automatic
knowledge distillation or external verification. Existing human daily and
knowledge texts remain untouched. Pre-cutover receipt files are not recaptured.
A manually edited generated view is preserved and produces a visible conflict.
The latest receipt remains available to the next session as historical context.

A preserved V2 `gecmis-import` skill may describe the old automatic compiler.
That legacy promise no longer applies after cutover: imported transcripts and
daily source notes remain indexed, and the active `beyin` skill performs deliberate
semantic distillation. Custom skill text remains user-owned; consult the managed
V3 migration notice when older instructions conflict.

The old model compiler's autonomous distillation is therefore replaced by an
explicit active-agent workflow, not secretly reproduced by a heuristic. Users who
want to keep an external V2 compiler must opt in deliberately and isolate its
write targets/schedule; V3 does not start it or promise compatibility with
simultaneous writers.

## Agent commands

Use the installed root launcher (`python beyin.py`, or `py -3 beyin.py` on Windows)
when provided by the product installer. The equivalent shared CLI is:

```text
python .claude/scripts/beyin_v3_cli.py --vault . receipt --harness claude --file receipt.json
python .claude/scripts/beyin_v3_cli.py --vault . note-create --file knowledge-note.json
python .claude/scripts/beyin_v3_cli.py --vault . doctor
```

Receipt input includes `event_id`, `summary`, `refs`, and optionally `session` from
the injected `Receipt session=...` identity. Set the current client with `--harness`
or the JSON `harness` field. The option takes precedence. Omitting both uses `codex`,
except that a request without `session` from a shell whose only client ID is
`CLAUDE_CODE_SESSION_ID` uses `claude`.
Reusing an event ID retries the same outcome; it must not change the summary or
references. A receipt source is written and checked before success.

A new semantic knowledge note can be created from UTF-8 JSON:

```json
{
  "source": "knowledge/example-lesson.md",
  "text": "A source-backed lesson with appropriate evidence and limitations.",
  "metadata": {"project": "demo", "visibility": "internal"}
}
```

`note-create` only creates new Markdown files under `notes/`, `knowledge/`, a project
folder inside a project parent that already exists in the vault (`<project parent>/<project>/...`,
for example `🏰 300-Projects/<project>/Kurallar.md`, `🚀 Projeler/<project>/Kurallar.md` or
`projects/<project>/Kurallar.md`), or a
folder registered in `.beyin-workspaces.json` (`rules_file`, `note_roots`) or
`.beyin-projects.json`, and refuses an existing destination. A project or workspace
path must use the spelling already on disk (letter case and Unicode form); a missing
project parent is not created. Under `notes/` and `knowledge/`, on a disk that ignores
letter case (the macOS and Windows default), another letter case of an existing folder is
that folder: the note is written there, and `source` in the answer is the spelling on disk,
as with `note-edit`. `knowledge/v3/`, the generated knowledge view, is now refused
like `tasks/`, `receipts/` and `daily/v3/` (3.18.0 created a note there); those paths need
their dedicated command. It does not invent facts or overwrite existing prose.
`note-create`, `task-create` and a creating `note-edit` also refuse, before writing
anything, a name that would not move between Windows, macOS and Linux: Windows
device names (`CON`, `PRN`, `AUX`, `NUL`, `COM0`-`COM9`, `LPT0`-`LPT9`, also with an
extension), `<>:"|?*` or control characters, a backslash, a folder or file name
ending in a dot or space, a name over 255 UTF-8 bytes, a source over 512 UTF-8
bytes, and another Unicode form (NFC/NFD) of a folder or file that already exists.
Existing files keep their names; `note-read` and `note-edit` still open them, on macOS
and Linux also in a folder whose name ends in a dot (`Örnek A.Ş./plan.md`).
Use normal deliberate source editing for subsequent revisions. Private source
metadata continues to control retrieval; `visibility: private` is excluded from
internal/public context. Migration is not permission to expose Companion data.

After Stop/SessionEnd, `doctor` reports potential receipt gaps when a checkpoint
has no matching session receipt. This is a signal: a turn may be trivial or the
user may have deliberately omitted memory. No transcript is promoted and no
summary is generated to fill the gap. Matching uses the start of the latest turn
that edited a file (a PostToolUse event from the installed edit matchers); a later
question or "thanks" turn without edits does not reopen the session, but a receipt
from an earlier turn cannot cover a later turn that edited again. Without an
observed edit the latest UserPromptSubmit or SessionStart boundary applies.
A Claude Code Stop without an editor edit in that turn also counts a shell edit
(#212): a vault Markdown file that a Bash or PowerShell command of the turn names
and that was last modified while that command ran (between its call and result
records). The Stop reads only the bounded tail of that session's own transcript
and stats the named files; it keeps a timestamp, never command text, and queues
the edit as `PostToolUse` metadata marked `observed: shell`. A path in a
variable, a script that computes its paths, a background write, a rename or a
deletion is still not observed, and Codex shell commands are not read. Neither
are commands of a Task subagent (its transcript is a separate file) or commands
before an interrupt, compaction or slash-command record in the same turn.
An Antigravity Stop applies the same rule to the turn's `run_command` steps
(#949): it reads only step metadata and the command line and working directory
(`Cwd`) of each call, never the tool output, and a relative name resolves from
that `Cwd` first, as from a Claude record's `cwd`.
A `note-create`, `note-edit`, `task-create` or `task-update` run through the
Claude Code Bash tool or an Antigravity `run_command` step names its session
through `CLAUDE_CODE_SESSION_ID` or `ANTIGRAVITY_CONVERSATION_ID` (#938): it
opens the reminder window itself and leaves a small flag that the next Stop of
that session queues as `PostToolUse` metadata marked `observed: cli`, stamped
with the write's time, so such a turn is also an edited turn for coverage.
Missing prompt events are reported as a terminal-only limitation. Explicit
`no_memory` hook metadata suppresses the checkpoint signal. Respect a user's
no-memory request regardless of that signal.
A turn no person typed (a `<task-notification>`, a message from another agent
session, or the prompt Codex Desktop sends to a fork to draft a suggested next
user message) keeps its lifecycle event, marked `synthetic`, but opens no
checkpoint and moves no turn boundary, so it cannot reopen a session that a
receipt already closed (#373). Edits made during such a turn count toward the
latest turn a person started.

The per-turn context names receipt gaps only for sessions that finished in the
last 7 days, with their count as measured by the latest sync. Checkpoints from
edit-observing harnesses that saw no file edits come second in the warning
(`N more without observed edits`), do not trigger it on their own (#1749) and are tagged in `receipt-gaps.json`,
matching `doctor`'s `no_observed_edit` counter (#462). Antigravity counts as
edit-observing since its file writes reach `PostToolUse` (3.18.0); its checkpoints
recorded before that release saw no edits by construction, so they can appear
among those without observed edits. The all-time count stays
in `doctor` as `potential_missing_receipts`.

`doctor` also reports `receipt_coverage`: the share of finished sessions with a
matching receipt, for all time and for the last 7 and 30 days, measured when
`doctor` runs. Only sessions with an observed user prompt count, either a
UserPromptSubmit or a SessionStart that carries the first prompt (Hermes,
OpenCode, Antigravity); the queue keeps only that fact, never the prompt text.
Its `missing`
count can therefore be smaller than `potential_missing_receipts`, which counts
every finished checkpoint. Checkpoints recorded before this field existed have
no prompt marker, so the ratio starts with sessions after the upgrade and stays
`null` until one is observed. A receipt whose `created_at` cannot be read never
covers a session. By default the global bridge installs no UserPromptSubmit, so sessions
outside the vault never count. `without_prompt` reports how many finished
sessions were left out for lacking a prompt marker, wherever they ran: sessions
outside the vault, and vault sessions recorded before the marker existed or
closed before a prompt was observed. `without_prompt_with_receipt` counts how
many of them wrote a receipt anyway.

`doctor` also reports `receipt_refs`: how many paths the receipts name, how many of
them have no file any more, and in how many receipts. A receipt never changes, so a
renamed, moved or deleted note leaves its old path behind; this is information and
never raises the status. Paths are not listed: once the note is gone, nothing says
whether it was private.

## Validation boundary

Synthetic tests cover byte preservation, idempotent watermarking, inflight
rejection, lock-proven orphaned sentinels (one test drives the stock V2 flush
itself on POSIX), stale and fresh prompt-counter lock directories, unreadable
lock and state entries, concurrent source-edit detection, private Companion
filtering, new-only outcome projections, manual-view conflicts, note-create
refusal to overwrite, and receipt-gap closure. Actual V2 workers, external
schedules and client trust still require environment-specific validation. A
green migration unit test is not evidence that every external worker has stopped.
