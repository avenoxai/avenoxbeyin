# Sonuç: ilk kullanım paketleri (kurucu, mesajlar, notlar, belgeler)

Taban `origin/maint/train-20261225i` (817a9260). Dört parça sırayla `--no-ff` ile birleşti; her parça ayrıca incelendi.

## kurucu
- **İçinde:** listedeki maddelerin hepsi. İncelemede bulunup düzeltilenler: aynı klasörün başka yazımı `beyin` komutunda başka kasa sayılıyordu; ilk taramadan önce alınan kopya kaydı devralabiliyordu; yeniden bağlamadan sonra Kapı, köprü ve Yakala'nın eski yolda kaldığı söylenmiyordu; kaydı kaybolan kasada kaldırma "Beyin yok" diyordu.
- **Çakışma:** tabanın BOM ve çift `[features]` onarımı `beyin_v3_managed.py` içine taşındı. Rollback önce tabanın AGENTS.md kuralını, sonra bu parçanın kuralını dener; güncelleme bloktan fazlasını değiştirdiyse durur.
- **Dışarıda:** Beyin'in kendi kanca grubunun içine eklenen kullanıcı kancasında `rollback` hala durur (veri kaybı yok, `--uninstall` çalışır).

## mesajlar
- **İçinde:** listedeki maddelerin hepsi. Açık inceleme sorunları tek tek kanıtlandı ve düzeltildi: `remote_allowed` cümlesi, bozuk indekste yanlış ilk adım, Ctrl-C, sandbox çelişkisi, zayıflayan test, kaldırmada kayıt klasörü.
- İki "birleştirme sırası" sorunu sırayla çözüldü; gerçek modüllerle denenir (`tests/v3_ilk_kullanim_birlikte_test.py`).
- **Dışarıda:** yerleşik klasör süzgecini açan ayar (Taha'nın kararı). `beyin.py launcher` hala düz JSON yazar.

## notlar
- **İçinde:** listedeki maddelerin hepsi. İncelemede bulunup düzeltilenler: okunamayan satırın yanındaki `özel: true` notun adını ajana gösteriyordu; `durum: 🔒` sessizce açılıyordu; sohbet izi özel notu açık metin yazabiliyordu.
- **Çakışma:** tabanın `_header_says_private` araması `header_hides` içine alındı, gizlilik önbelleği tabandaki gibi kaldı.
- **Dışarıda:** `publish: false` ya da metin içindeki serbest sözler uyarı vermez. Tarihi okunamayan bir görev varken sync her seferinde tam tarama yapar.

## belgeler
- **İçinde:** listedeki maddelerin hepsi; sayfalar birleşik ürüne göre yazıldı. Açık inceleme sorunları kapandı. Değişen sayfalar 368.635 bayttan 362.863 bayta indi (taşınan V2 metni hariç).
- `v3_hygiene_test` içindeki `--inbox-folder=` satırı artık yorumsuz okunur; zsh satır sonundaki yorumu kabul etmez.
- **Dikkat:** `update --rebind-state` 3.35.0 yayımlanınca işe yarar, MULTI-MACHINE bunu söyler.

## Birleşimi kırma denemesi
Bağımsız bir ajan veri kaybı ya da birleşmeden doğan yeni sızıntı bulmadı; altı sorun buldu, hepsi düzeltildi: durma iletisi `--restore-changed` demiyordu; yarıda kalan yeniden bağlama `beyin` komutunu ve Kapı'yı eski yolda bırakıyordu; yarım işlemden sonra ad değişince önerilen komut çalışmıyordu; gizlenmek isteyen ama açık not listede kesiliyordu; kopya kasada `sync` kayıtları devralıyordu; özel notun kopyasının adı ajana görünüyordu. Ayrıca `[[not]]` gibi yazımlarla özel not gösteren oturum kartı artık yazılmaz.

## Testler
- **Python 3.13, bütün çevrimdışı takım, son kod:** 539 modül, 9.057 test (218'i atlandı), 1 modül başarısız: `v3_extras_kapak_codex_sandbox_test`. Aynı test değişmemiş tabanda da aynı hatayla kalıyor; bu iş o dosyalara dokunmuyor.
- Takım iki kez koştu. İlk koşuda 16 modül kaldı; çoğunun nedeni son düzeltmelerimdi, onarıp yeniden koştum.
- **Python 3.11:** son düzeltmelerden önce ilgili 277 modül (4.723 test), sonrasında etkilenen 59 modül (1.175 test); hepsi geçti. 3.11'de bütün takım koşmadı.
- `v3_` ile başlamayan dört eski modül iki sürümde de geçti.
- `v3_uninstall_user_text_test` tabanda da kalıyordu (testteki sahte sqlite eksikti), düzeltildi.

## Sürüm notu cümleleri
- Not klasörünün adını değiştirirsen Beyin artık mesajlarını engellemez. Eski ve yeni yolu söyler; eski adı geri ver ya da `python3 beyin.py update --rebind-state` çalıştır.
- Kaldırma, yapılmamış işi "kaldırıldı" diye göstermez; Kapı'yı da kaldırır ve geride ne kaldığını yazar.
- AGENTS.md'deki Beyin bölümünü ya da bir skill'i değiştirdiysen `update --restore-changed` kurulu metni geri koyar, senin halini saklar.
- `rollback`, ayar dosyalarına ve AGENTS.md'ye sonradan eklediklerini korur.
- Eski Python, olmayan klasör ve iç içe kasa anlaşılır Türkçe ileti verir.
- Kopyalanan bir not bütün hafızayı durdurmaz; Beyin iki dosyayı da adıyla söyler.
- `id: 202300005` gibi sayı kimlikler ve `up: [[Not]]`, `tags: #proje` gibi Obsidian özellikleri okunur.
- `özel: true` ve `özel` etiketi notu gizler; `visibilty` gibi yazım hatalarında uyarı çıkar.
- Özel bir notu kaynak gösteren oturum kartı ve sohbet izi açık metin olarak yazılmaz.
- Görevlerde `20.12.2026` gibi tarihler okunur.
- Arama boş dönerse adı yüzünden hiç aranmayan klasörler söylenir.
- `sync` ve `doctor` önce okunamayan notları ve işe yarayan sıradaki adımı yazar.
- `beyin.py --help` kısa ve Türkçe; tam liste `--help --tum`. `beyin.py kaldir` kaldırma adımlarını yazar.
- README, Windows kurulumu ve yeni "Günlük komutlar" sayfası kısa Türkçeyle yenilendi.
- Codex kullanıyorsan bu güncellemeden sonra `/hooks` ekranında Beyin kancalarını bir kez yeniden onayla.

## Denenmeyenler
- Gerçek Windows, macOS, istemci ve Codex sandbox'ı. Windows komut metni ve NFD adları yalnız Linux'ta denendi, `.ps1` yalnız okundu.
- `yakala kur`, `web ac`, `kapi bagla`, launchd ve gerçek sürüm indirmesi. developers.openai.com açılamadı; Codex ayarı openai/codex deposundaki şemadan doğrulandı.
