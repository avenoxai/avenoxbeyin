# Sonuç: belgeler, 2. bölüm (`docs/v3` N-Z ve `docs/*.md`)

## Ne değişti
- 33 dosya, 734.794 bayttan 339.815 bayta indi (%54 az). Kod, test ve `template/` değişmedi.
- Büyükler (bayt): YAKALA 143.377 > 44.509, PREFERENCES 115.073 > 47.359, RUNTIME 94.779 > 44.943, PARTS 41.167 > 25.946, QUICKSTART 37.216 > 19.317, UPDATE 34.944 > 21.907.
- Silinen 9 geçmiş belgesi (59.177 bayt): `docs/` içinde FINDINGS-A, FINDINGS-B, FINDINGS-UPGRADE-DEADEND, GATE-REVIEW-SECURITY, SPEC-V2; `docs/v3/` içinde PRODUCTIZATION-PLAN, SERAI-PATTERNS, public-architecture, parity-and-migration.
- Düzelen önemli yanlışlar: `rollback` tam kaldırma değildir; onarımdan ya da state taşımadan sonra `rollback` riski; yerel ZIP'in özeti denetlenmez; elle verilen oturum kimliği receipt'e olduğu gibi yazılabilir; `.presence/` vault'a yazılır; aynı sürümde `update` bekleyen kararları uygulamaz; Yakala kısayol tuşları ve `--kisayol-yok`; Web Clipper kartları Hatırla'da çıkmaz.
- Her sonucu ayrı bir ajan bozmaya çalıştı; doğrulanan bulgular işlendi. Dosya başına bir commit var; YAKALA, UPDATE, QUICKSTART ve PREFERENCES önce kaybolmasın diye gönderildi, denetim düzeltmeleri ikinci commit'tir.

## Testler
- Tam koşu (531 modül, belgeler yazılırken): 529 geçti, 2 kaldı. İkisi değişmemiş taban kopyasında da kalıyor (hata 1 ve 2).
- Son halde belgelerle ilgili 30 modül: hepsi geçti. Tam koşu son halde tekrarlanmadı.
- Bağlantı denetimi: bu işten gelen kırık yok; kalan 5 sonuç örnek yol ya da eski sürüm notu.

## Bulunan hatalar (düzeltilmedi)
1. `tests/v3_uninstall_user_text_test.py:366`: sahte `sqlite3` içinde `DatabaseError` yok, `beyin_v3_update.py:361` onu kullanıyor.
2. `tests/v3_extras_kapak_codex_sandbox_test.py` (`test_a_signal_while_the_run_winds_down...`): `uret.py` erken bitiyor; nedeni araştırılmadı, root ile koşuldu.
3. **Veri:** hiç güncellenmemiş vault'ta kurucu silinen dosyaları onarınca `rollback` onları yeniden siler, `beyin.py` çalışmaz.
4. **Veri:** state taşındıktan sonra `rollback`, `.beyin-runtime.json` yolunu eski klasöre döndürür; `sync` orada sessizce boş veritabanı kurar.
5. `install_v3.py --uninstall`, özel state verilmezse `uninstalled, restored: 0` ve çıkış 0 der, hiçbir şey kaldırmaz (`:1438`, `:1449`).
6. İlk kurulumu geri alan `rollback`, `~/.local/bin/beyin` komutunu bırakır; `--uninstall` kaldırır (`:1517`).
7. Değiştirilip hariç tutulan skill geri alınınca kurulum `Unmanaged file conflict` ile durur.
8. Doctor bekleyen parça kararı için "güncelle" der, ama aynı sürümde `update` `noop` döner (`beyin_v3_update.py:987`, `:1016`).
9. Doctor silinen istemci kanca kaydını bildirmez; JSON `status` bozuk `.beyin-exclusions.json` dosyasını saymaz; ilk `sync` öncesi `companion_opening` ValueError verir.
10. `agents_block` hariçken açılış yine "Use AGENTS.md" der (`beyin_v3_companion.py:2643`, `:3149`).
11. `revision` alanı olmayan görev 1 olarak indekslenir, `task-update` 1 ile hep RevisionConflict verir (`beyin_v3_sync.py:2273`). `sync` edilmemiş görevde yalnız `KeyError` çıkar.
12. `checkpoint` `{}` ya da bilinmeyen alanla `succeeded` döner.
13. `note-usage.sqlite3` (CLI receipt'i kurarsa), `learning-state.jsonl` ve kilidi, `session-goal.enabled`, `receipt-notice.enabled` 0600 yerine 0644 (klasör 0700).
14. `receipt_evidence_snapshot` yalnız yeni receipt'te, 30 günü geçen oturum hedefleri yalnız yeni hedefte temizlenir.
15. İndeks kilitliyken `state-compact` yaklaşık 10 sn sonra `database is locked` verir, `busy` demez.
16. Ana sayfanın salt okunur hücresi, kaynak da değiştiyse güncel değerle onarılamaz (`reconcile`, `beyin_v3_homepages.py`).
17. `scan_knowledge_digest` okunamayan dosyaları sessizce atlar; `evaluate_v3_search.py --modes foo` traceback verir (`:181`).
18. Yakala: Linux'ta önerilen `kisayol 'cmd+"'` geçersiz; `yakala --help` içinde üç komut `==SUPPRESS==`; `kaldir` AudD anahtarını ve kopya kaydını söylemeden bırakır; Hatırla'nın önerdiği `context --no-sync` yeni vault'ta çalışmaz (`beyin_v3_hatirla.py:58`).
19. V2: SETUP.md MODE A PHASE 2 içindeki `ln -s`, `.agents/skills/skills` kırık bağını üretir; "günde bir derleme" sınırı işlemiyor; `_run_claude` yazma yolunu sınırlamıyor (yalnız okundu).
20. SETUP-WINDOWS.md:25 ve skill.beyin-doktor.windows.md:352, V3 yolu varken "Windows yükseltmesi yok" der.

## Dışarıda bırakılan
- A-M dosyaları (öbür oturum), alt klasörler, kanıt JSON'ları (tarihli ölçüm) ve THIRD-PARTY-JEV.txt (lisans).
- Birleştirirken bak: README, `local-runtime-architecture`, BASELINE ve `issue-validation` dosyalarına bağlanır; öbür oturum silerse bağlar kırılır.

## Denenmeyen
- Windows, macOS, gerçek istemci ve modeller, ücretli servisler, tarayıcı, Yakala ve Hatırla pencereleri; yalnız kod ve testle karşılaştırıldı.
- GitHub'dan canlı güncelleme (ağ 403), 3.32.0 öncesine dönüş, `scheduled-check` 1/3/4 kodları, PREFERENCES içindeki gerçek vault ölçümleri (eski metinden).
- İzin penceresinde kalan üç birleşik komut bırakıldı. Kapsamlarının çoğunu denetçiler ayrı komutlarla denedi; Mac kısayol tuş listesi kodda yeniden okunmadı.
- Test kabında `/hk.py` adlı boş bir artık dosya kaldı; depoda değil.
