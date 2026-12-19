# avenoxbeyin 3.29.0 release verification

- HEAD: 3295cb8e51b6b12808c59cc721451183b35da4ae (detached). Baseline v3.28.2 = 7cf9cd54.
- Suite as non-root user `beyin` (a `cp -a` copy chowned to that user, env -i with HOME=/home/beyin, BEYIN_TEST_PENCERE unset), `--jobs 4`:
  - Python 3.11.15: 477 modules, 7678 tests, 0 failures (1402 s)
  - Python 3.14.6: 477 modules, 7678 tests, 0 failures (2268 s)
  - No reruns were needed.
- evaluate_v3 (3.11): passed. Development 10/10, holdout 6/6, 0 privacy canary leaks.
- Build: beyin-v3-3.29.0.zip, 86 files, 1322538 bytes, sha256 f432ebd3223947fd5bec13f10275512bc8a8a338352716f944bddb3e166c5e29.
- 3.28.2 baseline ZIP sha256 cf69d449… matches its published .sha256. verify_v3_release: passed, all 10 checks.
- Update scenario in /tmp/sc (HOME=/tmp/sc/home, BEYIN_V3_NO_SPAWN=1): install 3.28.2, then hook/doctor, update, hook/doctor, rollback, hook/doctor, and update again. Every step exited 0.
  - Note: `update` returned `trust_review_required: false` and applied without a confirmation step, so no confirmation flag was passed. The brief expected `trust_review_required` first.
  - `.beyin-preferences.json` before the update and after the rollback: byte-identical. A fresh install creates no preferences file, so one was created first with `preferences --profile economical --update-notifications off`.
- beyin.md changed between v3.28.2 and 3295cb8e (1 line becomes 2, auto_context passage wording). The website copy needs syncing:

```
-fazla 8 aday notun basligi ile ilk 600 karakteri saglayiciya gider. `private` notlar
+fazla 8 aday notun basligi ile sorguya gore notun herhangi bir bolumunden secilen en fazla
+600 karakterlik pasaj gorunumu saglayiciya gider. `private` notlar
```
