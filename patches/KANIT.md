# Guards and compatibility branches that went, and what covers them

Numbers of the patches: 01 proxy, cards, text; 02 browsers; 03 MCP and bulk; 04 window, listener, `kur`; 05 agent; 06 shared; 07 tests.

| Patch | Gone | Covered by |
|---|---|---|
| 01 | type and scheme checks on addresses inside the tunnel code | every address comes from `_public_answers`, which only gives checked IP literals; both callers build the proxy URL themselves |
| 01 | URL checks inside `via_defuddle`, `youtube_tracks`, `via_audio` | `extract` refuses first, `_safe_network_url` checks again right before a helper starts |
| 02 | app checks in the reader children | the dispatcher only sends the browsers a reader knows |
| 02 | `mac_context` clearing a handed-in address | `mac_frontmost` never sets one; no other caller |
| 04 | `--hazir` without `--instance` | started by no tag from v3.0.0 on (3.10.0 has no `--hazir`, 3.11.0 always sends both); only an unreleased commit did |
| 04 | EINTR/EAGAIN retry of the pipe reader | FileIO retries EINTR (PEP 475) and turns EAGAIN into None |
| 04 | `IsWindow` before the owner of a window is read | GetWindowThreadProcessId leaves pid 0 for a dead window, and pid 0 is refused |
| 04 | size check before the small settings file is read | the read itself is bounded, and a longer result is refused |
| 04 | `.Hotkey` of the Windows shortcut | `kur` has not set it since 3.10.0; the key of 3.9.0 is still found and cleared |
| 04 | `foreground_granted` and the `reason` of ERROR | read by neither side in any release from 3.11.0 on |
| 05 | second link check in `_agent_job_folder` | `_agent_job_dir` looks at every part from the drive root with lstat; the id must be a canonical UUID |
| 05 | own open and fstat in `_agent_local_capture_store` | `_card_bytes` makes the same checks; anything it refuses counts as private |
| 05 | URL check of a redirect target in `_agent_public_get` | the next pass starts with `_agent_public_addresses`, whose first line is that check; HTTPS to HTTP is still refused |
| 05 | lock of the page reader's watchdog | the flag is stored before the channel is read, and the other way round in the call: one side always sees the other |
| 05 | same-folder check in `_agent_publish_file` | both callers make the temporary file in `target.parent` |
| 05 | third link check in `_agent_write_journal` | the check inside the lock stays; a replace swaps a link and never follows it |
| 05 | music and network check before the queue lock | the same check runs inside the lock |
| 05 | JSON header that is no object in `_agent_alias_private` | the strict reader refuses such a note first |
| 05 | `job['last_session']` | written by no release; 3.13.0, the first with the agent, already only removed it |
| 06 | active state beside an open card reconcile | `_agent_load_job` refuses such a record |

Kept although it looks doubled: the music requests do not share code with `_agent_public_get`, because a retry there could send a
paid request twice; `kisayol` reads its settings itself, because a damaged file must stay an error; the copies of the file helpers
and of `_runtime_pin`, because the hotkey listener runs a single copied file.

## Differences that can be seen

- A killed helper is waited for 2 s, not 5 s. A program path over 1,024 characters is read. A COM reference that leaked is released.
- `pencere --hazir` without `--instance` ends with an error. A malformed request to a reader child, which nothing of ours sends, is refused.
- A link in the agent's `jobs/` folder is logged as unreadable. A `.gitignore` over 16 MiB marks a capture folder as private.
- A refused audio request with the network off can leave an empty `queue.lock`. A missing job folder is named itself in the error.
- `BEYIN_YAKALA_SNAPSHOT` is no longer taken out of the agent's environment; nothing sets or reads it. Key order in `job.json`.
