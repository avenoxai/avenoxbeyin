# 3.37.0: review of the pull requests #2156 to #2277

Base: `maint/train-20261225-3360` at `044e39f4`. All 62 are from bakiabaci. **Last number reviewed: #2277.** #2279 and later are untouched.
**59 taken** (47 as they are, 12 with a correction), **3 closed, 0 for the owner.** The heads were unchanged on GitHub before the push.
Each new test failed on the base and passes after the merge.

## Decisions
| Family | Take | Take with a correction | Close |
| --- | --- | --- | --- |
| BOM is readable | 2157 2165 2169 2173 2175 2179 2181 2183 2187 2189 2191 2197 2201 2207 2219 2221 | 2185 (patch), 2209 (commit) | |
| `~` in a path | 2156 2177 2193 2227 2237 2267 2269 | 2217 (patch), 2225 (commit) | 2249 2251 2253 |
| UTF-8 output | 2195 2199 2213 2215 2223 2255 2257 2259 2261 | | |
| `~` and UTF-8 together | 2229 2239 2271 | | |
| Retry of a replace on Windows | | 2211 2231 2245 2247 (tests), 2233 2235 (tests and patch) | |
| Turkish letters, NFC/NFD | 2159 2241 2263 2273 2275 2277 | | |
| Windows PATH | 2161 2163 | | |
| Single ones | 2167 2171 2203 2243 | 2205 (test), 2265 (patch) | |

Closed: only the installer and the doctor call these three functions, always with a full path, so `~` never gets there.
The real gap was the installer: `--vault "~/kasa"` stopped with "existing vault required". Fixed there, tested for OMP and Pi.

## Our commits (all outside template/.claude)
- `install_v3.py`: a quoted `~` in `--vault` and `--state` opens the home folder.
- `install_v3.py`: accepts the installed `.beyin-version` with a BOM. With #2209 alone the update still stopped, with a worse message.
- `web_kopru.py`: an unknown `~name` is again answered as JSON, not with a traceback.
- Tests of 2205, 2211, 2231, 2233, 2235, 2245, 2247 failed on Linux (2205 only on 3.11): they changed `os.name` for all of Python.
- Two install tests got 300 s instead of 60 s.

## Patches, in this order (each also applies alone; all four were applied together)
1. `patches/2217.patch`: OpenBot uninstall without `--vault` gives its clear message again, not a Python type error. Recommended.
2. `patches/2265.patch`: `merge=union -merge` no longer counts as a present rule. Small.
3. `patches/2233.patch`: scheduled and parallel use the shared `_safe_replace` of `beyin_v3_sync` instead of copies. Exclusions keeps its copy: the installer loads that file alone.
4. `patches/2185.patch`: shared `read_json` in `beyin_v3_notes` for "no link, BOM allowed, JSON"; also makes the parallel notice read the same device id as the queue.

## Same code in several places
- BOM: about 20 one-word changes. The helper is patch 4; the other places can move to it when they are touched.
- UTF-8 output: the same block is in more than 20 files, partly in stand-alone extras. `utf8_result` in the bridge is the best version. No patch.

## Two independent reviews (data safety, Windows), once per batch
- No data loss found: ledger, queue, sync copies, rollback byte for byte, recovery of a stopped update.
- PATH: 480,000 simulated runs; no other entry and no type changed. Uninstall now removes every spelling of Beyin's own folder.

## Known, left as it is
- `beyin.py --version` calls a BOM stamp unknown (an existing test wants that); `--uninstall` still refuses one.
- #2243: a hand-written selftest file with `"controls": null` or a text group now gives an error instead of being skipped.
- #2263: if one session holds both spellings of a name, feedback works by note id only.
- #2161: a quoted PATH entry with `;` inside is split in two, as `path_command` already did.
- A vault once installed in a folder literally called `~` needs its full path now.

## Tests and what was not checked
- On 3.11 and 3.13, all green: 57 test modules for the first batch, 60 for the second; `v3_update_test` ran in four parts.
- The first 57 ran before the second batch was merged; the ones the second batch touches ran again after it.
- `extras/ruya/test_setup.py` fails when a `research/__pycache__` folder exists. The base does too; clean checkout: green.
- Not run: real Windows and macOS, Python 3.14, the full suite, real two-device sync, real OpenBot/Hermes/Antigravity.
- Not pushed anywhere else, no comment written. The answers are in `replies/` (62 pull requests, 62 issues).
