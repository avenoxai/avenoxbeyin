# Result: parts kanca, yoldas, sohbet and ruya on the 3.35.0 base

Base: `maint/train-20261225i` (817a9260). Branch: `claude/avenoxbeyin-merge-test-wgg7i0`.
Each part is one `--no-ff` merge. Only yoldas had conflicts (both sides added code in the same place; both kept).
No fix was dropped: the base had no equal one, except the 3.33.0 hash line in `upgrade.py`, which was identical.

## kanca
**In:** all four fixes. Review problem solved: `doctor --human` again names `beyin.py sync` below the list of shared ids.
Found in the final review and fixed: an id that only private notes share no longer appears in `doctor`.
**Left out:**
- **Owner decision:** one shared id still stops all vault context (PR #325). Serving the healthy notes with a warning is yours to decide.
- Correction cues such as "hayır, öyle değil" are still missed when Codex IDE context is on.
- `scoped_session` (writelog) and `_vault_relative` (hygiene) still compare the vault path as text.
- `doctor` repeats the last sync: a note made private after it can be named until the next sync.

**Release note:**
- Antigravity'de uzun aradan sonra yazdığınız ilk mesajdaki `[kaydetme]` artık geçerli.
- Codex'te açık sekmeler aramaya karışmıyor; notlar yalnız yazdığınız soruya göre geliyor.
- Kopyalanan bir not yüzünden hafıza durduğunda `sync` ve `doctor` hangi dosyaları düzeltmeniz gerektiğini söylüyor.
- Kasa yolu farklı harflerle yazıldığında da editörde yaptığınız değişiklikler sayılıyor.

## yoldas
**In:** all five fixes, both review problems, and these from the final review:
- An unchanged retry never adds a line twice and never changes another topic. An edit is applied again only when its `old` text holds the `###` heading. Anything else is named in `threads_not_written`.
- A card kept because a person edited it no longer feeds `Threads.md` or `Kararlar.md`, takes the cards below it, or holds the file over its limit while the session runs.

**Left out:**
- An `**Açık:**` or `**Karar:**` line that a person types into such a card is kept and archived, but not carried (in QUICKSTART). Only a hash of the agent's text is stored, so the lines cannot be told apart.
- An editor that trims spaces counts as a person's edit.
- An undated step below a dated update still leaves with that update (documented rule).
- Many future dates in one topic now lead to a rewrite request instead of being archived.

**Release note:**
- Oturum kartına elle yazdığınız satır, ajan kartı güncellediğinde artık silinmiyor.
- Yaklaşan son tarihler "eski kayıt" diye arşive taşınmıyor.
- Aynı oturumda eski haline dönen konu durumu yeniden yazılıyor; yazılmayan bir şey olursa adıyla söyleniyor.
- Başlıklı uzun devir kartları açılışta bütün görünüyor.

## sohbet
**In:** all six fixes. From the final review: `feedback` with a full path below `/private` no longer gets a false reason.
**Left out:** notes with `key` or `token` as a separate word stay out of the counters. A `codex exec` session continued in the terminal stays "automatic" (in RUNTIME). Printed backfill commands hold the placeholder `AYNI_KLASOR`.
**Release note:**
- VS Code'da açık dosya ve seçili metin artık sizin sözünüz sayılmıyor.
- Codex terminalinde sohbet izi hatırlatması yeniden geliyor; betiklerin istemleri sizin düzeltmeniz sanılmıyor.
- Adında "keyword" ya da "keyif" geçen, ya da Türkçe harfleri Mac'te farklı saklanan notlara geri bildirim verilebiliyor.

## ruya
**In:** all six fixes. The paid weekly report now survives an agent that keeps writing. The final review found that a really changed batch was refused only at the first look (serious with Jev on); it is now refused every time.
Also fixed: indented steps and inner asterisks in `recap`, and a `journey` line that claimed closed topics were archived when they were not.
**Left out:**
- The report can still be lost when a transcript of tens of MB is written to without a pause (in OTOMASYON).
- Two waiting reports still cannot both be closed; close the oldest first.
- A step that starts with a bold field (`- **Vana:** ölç`) and plural labels ("Sonraki adımlar:") are still not shown by `recap`.
- A task reopened by hand keeps its old completion day until that line is deleted (in MARKDOWN).

**Release note:**
- Haftalık Rüya hazırlanırken projede yazmaya devam edebilirsiniz; ücretli rapor boşa gitmiyor.
- Elle yaptığınız haftalık incelemeyi aynı projedeki sohbetten kapatabilirsiniz.
- `recap` etiketin altına liste olarak yazdığınız adımları gösteriyor.
- `journey`, `task-update` ile kapattığınız görevleri sayıyor; arşivdeki kapanmış konuları saymadığını söylüyor.

## Tests
- Full offline suite once on 3.13, Linux: 535 modules, 2 failed. One test in each of `v3_extras_kapak_codex_sandbox_test` and
  `v3_uninstall_user_text_test` fails, and both fail the same way on the untouched base. They are not fixed here.
- Related modules of every part on 3.11 and 3.13: green. `evaluate_v3.py`: passed.
- Path spelling (letter case, NFC/NFD): run on a simulated disk; the new test fails without the fix.
- **Not checked:** real macOS and Windows, Python 3.12 and 3.14, the full suite on 3.11, real clients, a paid model run. The fixes made
  after the final review were tested, but had no second independent review. The review notes in the handover were cut off.
