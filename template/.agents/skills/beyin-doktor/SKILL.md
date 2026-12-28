---
name: beyin-doktor
description: Beyin çalışıyor mu bakar, arızayı bulur. "beyin doktor", "beyin çalışmıyor", "hafıza bozuk", "hook çalışmıyor", "sağlık kontrolü".
---

# Beyin doktoru

Bu dosyayı düzenleme, yerel ekleri `.agents/skills-local/beyin-doktor.md` dosyasına yaz. Varsa eki oku ve uygula, güvenlik ve onay kuralları dışında ek önceliklidir.

Kasa kökünde `python3 beyin.py doctor` çalıştır (Windows'ta `py -3`). Sürüme, bekleyen ve başarısız işlere, son eşitlemeye, kaynak ve skill çakışmalarına bak. Kullanıcıya üç şey söyle: çalışan kısım, bozuk ya da doğrulanmamış kısım, varsa tek sonraki adım. Ham JSON, hata logu veya özel not gösterme. İstenen onarımın güvenli adımları için yeniden onay isteme; veritabanını veya kullanıcı dosyalarını silerek göstergeyi yeşile çevirme.

## İstemci bağlantısı

Çıkış 0 ve boş olay geçmişi istemcinin bağlı olduğunu kanıtlamaz. Bunu doğrulamak gerekirse kullanıcıya özel veri içermeyen bir deneme notu öner: yeni oturumda o bilgi yalnız hook bağlamından söylenebiliyorsa bağlantı çalışıyordur. Notu kendiliğinden yazma. Güven hash'i yazma, bypass ile alınan sonucu kanıt sayma. İstemciye göre bak:

- Codex: doğru proje ve `/hooks` güveni. Claude: kasada yeni oturum. Antigravity headless: `--add-dir VAULT`.
- Kasa klasöründe açılmış olmalı ve dosyası durmalı: Kiro `.kiro/hooks/beyin-v3.json`, OpenCode `.opencode/plugins/beyin-v3.js`, OMP `.omp/hooks/pre/beyin-v3.ts`, Pi `.pi/extensions/beyin-v3.ts` (ayrıca proje güveni ve yeni oturum; dış projede yalnız açık `--beyin-project-root` köprüsü, [Pi rehberi](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/PI.md)).
- OpenBot: deneme notuyla `context --harness openbot`; yerel köprüde ajan klasöründeki `AGENTS.md` bloğu ve iki yönetilen beceri ([OpenBot rehberi](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/OPENBOT.md)).

`hook_paths.missing` silinmiş hook kayıtlarını gösterir, hafıza o olaylarda çalışmaz. Dosyayı ve olayı söyle, `python3 beyin.py hook-reconcile` öner; bilerek kaldırdıysa kasa kökündeki `.beyin-parts.json` dosyasına `{"parts": {"hooks/claude": "off"}}` yaz (Codex için `hooks/codex`; dosya varsa yalnız `parts` bölümüne ekle).

## Onarım

- Kaynak değişikliği indekslenmemişse `python3 beyin.py sync`.
- Yönetilen skill'e ek yazılmışsa doctor'ın gösterdiği satırları ek dosyasına taşı.
- Skill kopyaları farklıysa önce `Yönetilen dosya değişmiş` satırı kalmadığından emin ol, sonra `python3 beyin.py skill-sync` çalıştır: tek kopyadaki değişikliği temiz kopyaların üstüne de yazabilir. Sonuçta `overwritten` varsa o kopyaları ve yedeklerinin yerini söyle. İki taraf da değişmişse koru, hangisinin kalacağını sor.
- Yarım kalmış güncellemede beyin-guncelle kullan.
- `companion_hygiene.over_limit` içinde Last-Session.md veya Threads.md varsa önce `python3 beyin.py companion-compact --dry-run` planını göster, uygunsa çalıştır: eski bölümleri `Arşiv/` altına aynen taşır.
- `state_storage.compact_suggested: true` ise iki boyutu söyle, `python3 beyin.py state-compact --dry-run` planını göster, uygunsa çalıştır: süresi geçmiş olay kayıtlarını ve geçici dosyaları siler, notlara dokunmaz. `memory.sqlite3` dosyasını elle silme.

## Bilgi amaçlı alanlar

Bunlar arıza değildir. Söyle ve öner, dosyaları kendiliğinden değiştirme:

- `companion_rules_opening` `clipped`: Kurallar.md (`chars`) açılış payını (`share`) aşıyor, aradaki kurallar her oturumda atlanıyor. İki sayıyı söyle, kısaltmayı ve ayrıntıyı `Kurallar-Detay.md` notuna taşımayı öner. `pinned_omitted` sığmayan `<!-- beyin:pin -->` maddeleridir, işareti azaltmayı öner. `project_rules` kırpılan (`clipped`) ve değişen (`stale`) proje kurallarıdır.
- `companion_opening` `warn`: Core.md/Soul.md açılışa neredeyse hiç girmiyor. Çözüm kimliği değil, önce pay alan Kurallar.md, son kart ve Threads.md'den büyük olanı kısaltmaktır. `no_sources`: ölçülecek companion dosyası bulunamadı.
- `instruction_references`: talimat dosyalarındaki kırık bağlantılar. Dosya ve satırı söyle, taşınan hedefi düzeltmeyi öner, not uydurma.
- `scheduled_check`: `error` ya da eski `age_hours` zamanlayıcının çalışmadığını gösterir, `never_run` normaldir. Kullanıcı isterse [zamanlayıcı örneklerini](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/PREFERENCES.md#zamanlanmış-sağlık-denetimi-ve-bildirim) göster, kendiliğinden görev kurma.
- `validity.ignored_rejections`: reddedilmiş görünen iddia hala bağlamda. Kullanıcı gerçekten reddettiyse `kind: inference` ya da `preference` ekle, reddetmediyse `validity` alanını kaldır, kaynağı silme. `rejected_dependents` ve `ambiguous_rejected_links`: reddedilmiş iddiaya bağlanan notlar; bağlantı reddin gerekçesi olabilir, notu söyle, düzeltmeyi ya da `supersedes` bağını öner.
- `review.due`: yeniden bakma günü gelen notlar. Ertelemeyi, göreve çevirmeyi ya da emekliye ayırmayı öner. `review.invalid` için doğru tarihi sor.
- `_private_count` alanları özel notların yalnız sayısıdır. Sayıyı söyle, hangi not olduğunu arama.
- `workspace_homepages`: çalışma alanı sayfasından esas nota işlenemeyen değerler, `sync` düzeltmez. Sayfayı, bilgiyi ve iki değeri söyle, `choose_value` için hangisinin doğru olduğunu sor. `private: true` satırın adını ve değerini arama.
- `inbox`: `attention` olan klasörde kaç notun ne kadar beklediğini söyle, işlemeyi öner; taşıma, sınıflandırma veya silme. Klasör adını `--inbox-folder` için kullanıcı versin; rapor yalnız `--inbox-report on` ile gelir.
- `updates`: ağ hatası güncel olunduğunu kanıtlamaz. Yalnız sürüm sorusunda `beyin.py update --check --metadata-only` kullan, güncelleme isteğinde beyin-guncelle.
