# Sonuç: 3.36.0 için beş dalın birleşimi

Taban `maint/taban-20261225d` (c9896e4f, 3.34.0 yayın ağacı) + `maint/train-20261225i` (7c57e877). Beş dal sırayla `--no-ff` ile alındı:
merge-review-7khjhl, maint-merge-2gymyc, merge-test-wgg7i0, merge-test-vsvivz, merge-test-ltoerw. Dalların SONUC, REVIEW ve replies dosyaları alınmadı.

## İki tarafta da olan işler: hangisi kaldı
- Bozuk ayar dosyası (`install_v3.py`): tek okuyucu kaldı; train'in iletisi, yayın ağacının silinmiş dosya kaydı. `compact`: yayın ağacının kod bloğu okuması + train'in açık kutu kuralı.
- **Kopyalanmış kimlik (PR #325, wgg7i0'ın size bıraktığı karar):** vsvivz'nin yolu kaldı. Kopyalar indeks dışında kalır ve uyarı verir, kasanın geri kalanı çalışır. wgg7i0'ın "hafıza durur, dosyaları say" hâli çıktı.
- Oturum kartı: yayın ağacının kart okuması + wgg7i0'ın elle yazılan satırı koruması. `config.toml` onarımları yayın ağacından, `beyin_v3_managed.py` içinde.
- Hassas alt klasörler: doctor yalnız üst düzeydekini adıyla söyler, alttakileri sayar (vsvivz). ltoerw'ün alt yolu yazan hâli ve testi alınmadı: doctor çıktısını ajanlar da okur.
- Rüya: `upgrade.py` 3.34.0 özetini tanımıyordu, eklendi (1847e00d). 2gymyc raporundaki özet eski taban içindi, kullanılmadı.

## Birleşimi kırma denemeleri (iki bağımsız ajan; düzeltmelere aynı üçüncü ajan altı tur baktı)
Birleşimden doğan metin kaybı bulunmadı. Birleşimden doğan ya da birleşimle açılan ve düzeltilenler:
- web-kopru, Windows-1254 ile kaydedilmiş `özel: true` notu dışa aktarıyordu (taban reddediyordu). Kart, geçmiş, triage, audit ve doctor da böyle ve UTF-16 notlarda gizliliği artık okuyor.
- Girintili `---` başlığı bitiriyor, altındaki `visibility: private` kayboluyordu: not indekse, skill panele çıkıyordu. Artık altında yine başlık satırları varsa not alınmaz, ileti satırı ve çözümü söyler.
- Kaldırma, işe yaramayacağı ayar dosyasında `--restore-changed` öneriyordu.
- Last-Session.md içinde zaten duran parola yüzünden temiz kart suçlanıyordu; ileti artık dosyayı gösteriyor.

## Testler
- Tam çevrimdışı takım, son kod (feaf7c3e), Linux: **Python 3.13: 543 modül, 9.309 test, 222 atlandı, 0 hata. Python 3.11: 543 modül, 9.309 test, 222 atlandı, 0 hata.** `scripts/evaluate_v3.py` (3.13) hatasız bitti.
- Birleştirmelerden sonra: 7khjhl için ilgili 98 modül iki sürümde geçti. Diğer dördünde değişen test dosyaları iki sürümde koştu: 186 koşunun 184'ü geçti; kalan ikisi `v3_web_test` idi (panel sızıntısı ve uzayan revizyon iletisi) ve düzeltildi. Değişen kaynakların bütün modülleri yalnız son tam takımda koştu.
- Her düzeltmenin testi, düzeltme olmadan kaldı.

## Left for the maintainer
- `patches/homepage-leftovers.patch`: ltoerw'ün bıraktığı farktan 5 madde; uygulanmadı (yazarı izin penceresi yüzünden bırakmıştı). Birleşik ağaçta kendi testleri geçti (özel satır gerekçesinin testi yok). `cell_of` maddesi çıkarıldı: kendi testi yamayla da kalıyor.
- Eski, tabanda da olan sorunlar, dokunulmadı:
  - **Yarıda kalan kaldırma**, arada ayar dosyası ya da CLAUDE.md düzenlenirse bitirilemiyor (`beyin_v3_update.py`, `_apply`); çıkış yalnız düzenlemeyi elle geri almak. Önerim: kaldırma sürerken değişen dosyayı yeniden hesaplamak. Yayından önce bakmaya değer.
  - Ana sayfa hücresini düzenlemek kaynak notun başlığındaki YAML yorumlarını siler (`beyin_v3_homepages.py`, başlık baştan yazılıyor).
  - İlk kurulum erken kesilirse `recover` ve `doctor` ham `FileNotFoundError` verir; kurucuyu yeniden çalıştırmak düzeltir. `rollback`, güncellemeden sonra silinmiş `.claude/settings.json` için durur (tabanda bakılmadı).
  - doctor, hassas klasör içindeki ayrı Git deposunun ve `node_modules` klasörünün yolunu yazar; özel notun `sync-conflict` kopyasının adı `context` ve `recap` içinde geçer; `sync` reddettiği özel notu doctor adıyla söyler (`v3_doctor_unreadable_notes_test` istiyor).
  - İşaretsiz UTF-16, UTF-32, mac-turkish ve cp857 notlarda gizlilik okunmaz. cp1254 başlıkta anahtara yapışık tek bozuk harf (`şvisibility`) ve metin bloğundaki girintili `---` altına yanlış yazılmış işaret (`visibility:private`) notu açar; ikincisini taban reddediyordu.
- Taban ağacında, eski train'in `.github` ve kabuk testi değişikliklerinden altısı yok (62a2563f, 197b1029, d5b81cc2, a116089c, d58d1ad8, fe29cb87). `.github` bana kapalıydı; bilerek mi çıktı, siz bakın.

## Sürüm notu cümleleri
- Kopyalanan bir not bütün hafızayı durdurmaz; Beyin hangi dosyaları düzeltmeniz gerektiğini adıyla söyler. Obsidian'da not taşımak ya da yeniden adlandırmak da durdurmaz.
- Not klasörünün adını değiştirirseniz Beyin mesajlarınızı engellemez; eski adı geri verin ya da `python3 beyin.py update --rebind-state` çalıştırın.
- `özel: true` ve `özel` etiketi notu gizler, `visibilty` gibi yazım hatası uyarı verir. Özel notu kaynak gösteren oturum kartı ve sohbet izi açık metin yazılmaz.
- `id: 202300005`, `up: [[Not]]`, `tags: #proje` ve `20.12.2026` gibi tarihler okunur. `durum: aktif`, `bekliyor`, `açık` görevleri günü gelince açılışta görünür.
- Oturum kartına elle yazdığınız satır silinmez, yaklaşan son tarihler arşive taşınmaz. Yazılamayan bir şey olursa adıyla söylenir.
- Kaldırma, yapılmamış işi "kaldırıldı" diye göstermez, Kapı'yı da kaldırır. `rollback` ayar dosyalarına ve AGENTS.md'ye eklediklerinizi korur; `update --restore-changed` kurulu metni geri koyar, sizinkini saklar.
- `beyin.py --help` kısa ve Türkçe. README, Windows kurulumu ve "Günlük komutlar" sayfası yenilendi. Eski Python, olmayan klasör ve iç içe kasa anlaşılır ileti verir.
- `sync` ve `doctor` önce okunamayan notu ve sıradaki adımı yazar; hafızaya alınmayan hassas klasörleri ve aranmayan klasörleri söyler. Silinmiş Claude Code ya da Codex bağlantısını `hook-reconcile` geri ekler.
- Şifre, `(misafir)` gibi bir ek ya da ikinci iki noktadan sonra da tanınır; `ad / parola` satırında yalnız parola maskelenir. `Toplam token: 12.500.000` gibi sayılar reddedilmez.
- Kesin sınırlar, içinde başka komut geçen zorla göndermeyi; silme kapısı `TRUNCATE tablo` komutunu durdurur. Kanıt denetçisi, ajan çalışırken yazdıklarınızı da denetler.
- Codex ve VS Code'da açık dosya ve sekmeler sizin sözünüz sayılmaz. Antigravity'de uzun aradan sonraki `[kaydetme]` geçerlidir.
- Haftalık Rüya hazırlanırken yazmaya devam edebilirsiniz. `recap` etiket altındaki listeyi gösterir, `journey` `task-update` ile kapanan görevleri sayar. `context --jev` uzun notun soruyu yanıtlayan bölümünü getirir.
- Yakala: kısa Web Clipper metni kullanılır, eski .aspx sayfalar boş gelmez, Outlook 365, Yahoo, iCloud ve Yandex mailleri özel kart olur, `ekle` birden çok bağlantı alır, PDF bağlantısında ne yapacağınızı söyler.
- Web'deki yapay zekânın kalın ya da Türkçe harfli alanlarla yazdığı notlar okunur, okunamayan not bildirilir. Telefondan gönderilen not mevcut gelen kutusuna gider.
- Panel, bir görevin durumunun neden değişmediğini yazar; envanter daha çok skill gösterir. Kapak klasörüne koyduğunuz görselin üstüne yazılmaz.
- Köprü, klasör adı farklı harfle yazılsa da çalışır; Python'u silinmişse `doctor` onarım komutunu söyler. `devices --sync-once` 10 dakikaya kadar bekler.
- Silinen görevin kimliği yeniden kullanılabilir, `Örnek A.Ş.` gibi klasörler düzenlenebilir (macOS, Linux). Listeler Türk alfabesine göre sıralanır, Windows'ta Türkçe harfler bozulmaz.
- Codex kullanıyorsanız güncellemeden sonra `/hooks` ekranında Beyin kancalarını bir kez yeniden onaylayın.

## Bakılmayanlar
- Gerçek Windows, macOS, telefon, istemciler, canlı siteler, ücretli modeller; Python 3.12 ve 3.14; yayın paketi; `v3_` dışındaki testler.
- Saldırı ajanları canlı paneli, Yakala'yı ve genel köprüyü çalıştırmadı (yalnız testleri koştu); `kapak-uretimi` yalnız okundu.
