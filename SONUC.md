# SONUC: k17 (one HTTP server) and k18 (agent exam)

Base: maint/train-20261225-3390 at cdbe06c6. For 3.39.0.

## What is in

- **k17, taken.** `beyin_v3_http.py` is the one bounded server for the web panel and the ingest server. Added by me:
  `v3_web_home_test.js` follows the new relative addresses (the proposal had missed it).
- **k18, taken after repair.** `bench/agent_tasks.py`: 60 tasks, three arms, parallel, resumable, with intervals.

## Left for the maintainer: `patches/k17-http-smaller.patch`

A permission window opened on `template/.claude/scripts/beyin_v3_http.py`, so everything I changed there is a patch.
**Please apply it; without it the branch has two regressions against the base:**
1. A tab from an earlier start of the panel shows raw 404 JSON instead of the login page.
2. The panel takes 32 connections: 40 slow requests of another local program make it answer 503. With the patch both
   servers share one cap (up to 256). 300 slow requests still give 503; the base answered, with 300 threads.

It also shortens the module, and one connection that fails while closing cannot end the server loop.

## k17 numbers (Linux)

| | base | branch | branch + patch |
| --- | --- | --- | --- |
| product lines against the base | | -141 | -168 |
| threads for 40 idle connections, panel | 40 | 0 | 0 |
| another local server receives the session cookie (Chromium) | yes | not run | no |
| import time web / ingest | 59.3 / 45.8 ms | not run | 59.3 / 45.8 ms |

- 131 raw-socket probes, base against patch. Same status everywhere except: `Content-Length` twice, `+2`, or together
  with `Transfer-Encoding` is now 400 (was accepted by one or both servers); 9999 digits is 413 (the panel dropped the
  connection, ingest said 400); a client that closes in the middle of its headers gets no answer.
- Ingest answers now carry `no-store` and `nosniff`; the 1 MB limit reads "1024 KB"; too large headers get JSON.
- Behaviour to know: `http://127.0.0.1:7373/` shows the login page even when a session is open; `web ac` opens it again.
- Attacked as a web page (rebinding, cross-site, other local port), as a local program and from a non-loopback address
  (100 connections: 8 held, no thread, a capture still landed). `select()`, as Windows uses it, passed the same test.

## k18 result

Real run with the `claude` command, `sonnet`, 540 calls, no error, about 15 dollars. Percent right, 95% interval:

| | no brain | hooks | search sentence |
| --- | --- | --- | --- |
| 40 answer only in the note | 0 | 97.5 (92.5-100) | 100 |
| 10 answer in the project | 100 | 100 | 100 |
| 10 note outdated | 100 | 100 | 96.7 (90-100) |

- The 0 against 97.5 follows from the choice of the tasks. The useful findings: the brain did no harm in 20 controls, and
  **the hooks are not better than one sentence** (-1.1 points, -5.0 to +1.7); they save steps (5.9 against 7.6).
- The hook brought the right note in 72.5% of the 40. In 10 of the other 11 tasks the agent found the note itself, because
  the vault lies in the project folder. An agent that cannot see the vault would have failed there.
- Repaired: notes were one-line answer keys in backticks, now they read like notes of people; two orders were guessable;
  the fake agent no longer produces scores. A pilot of 180 calls came first; after it I only made the outdated controls harder.
- Run it again: the two commands at the top of `bench/agent_tasks.md`.

Why the hook found nothing (reason only, not changed):
- `kutu`, `poster`: one shared word with the note; an automatic prompt needs two (`STRICT_MIN_SHARED`).
- `fisi`: `fişin`, `fişi`, `fişte` get three stems (fisin, fisi, fist), so no word is shared.
- `bisiklet`: `durak` and `duraklı` get two stems, the other words are synonyms (mahalle, dağıtım / tur, teslimat).

## Tests

Full suite on 3.13, 653 modules: branch and branch + patch each have the same 2 failures, and both also fail on the base:
`v3_outside_secret_refusal_test` (the new command `hafta` is not declared) and `v3_extras_kapak_codex_sandbox_test`.
Panel, ingest and usage panel tests with the patch: 222 green on each of 3.11, 3.12, 3.13, 3.14.

## Not checked

Windows, macOS, a real phone, Codex as the agent, other models, a large vault, the client running the hooks itself.
