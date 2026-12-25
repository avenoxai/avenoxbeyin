# Sonuç: dört dalın 3.35.0 tabanına alınması

Taban: `origin/maint/train-20261225i` (817a9260). Dal: `claude/avenoxbeyin-merge-review-7khjhl`.
Her bölüm `git merge --no-ff` ile, sırayla alındı. PR açılmadı, GitHub'a yorum yazılmadı.

## Bölümler

**yakala-web (içeride, 6 hata).** İki inceleme sorununu dalın son iki commit'i büyük ölçüde çözmüştü; kalan dört kusur kanıtlanıp düzeltildi:
bülten/yorum kutusu olan ASP.NET sayfası reddediliyordu, kod isteyen giriş sayfası kaynak oluyordu, kullanıcının kendi `uyari` metni siliniyordu,
"sayfa eksik" notu kartta kalıyordu. Çakışma: tabanın tablo satırları ve SVG başlığı ile dalın form/başlık kuralı birlikte duruyor.

**yakala-dosya (içeride, 5 hata).** `ekle` kaybı çözüldü: aynı sayfanın farklı yazılan adresi kartta "Aynı sayfanın diğer adresleri" altında durur.
Ek olarak: eski Outlook 365/Yahoo/Yandex/iCloud kartının adresi istenmez, olmayan klasör reddedilir, `file://` adresi dosyayı kopyalar, `--metin` yanındaki metin kaybolmaz.
Bizim Gmail kuralımız alınmadı: tabandaki daha iyi (aynı mail gelen kutusundan da aramadan da tek kart). Dalın kuralı diğer mail adresleri ve Telegram Web için geçerli.

**web (içeride, 6 hata).** web-kopru gerilemesi çözüldü: şablon adlarıyla yazılmış blokta Türkçe etiketle başlayan satır metin kalır. Rastgele 40.000 şablon blokunda tabandan fark 0.
Okunamayan blok artık `skipped_files` içinde görünür. Envanter cümlesi düzeltildi: yalnız klasör adına bakılır. İç içe `untrusted: true` da skill'i gizler.

**uretim (içeride, 6 hata).** WebP ve kopyalanmış kapak artık ezilmiyor, bitmiş ücretli görsel yeniden üretilmiyor. `kare --is=~/x` kasada `~` klasörü açmıyor; UTF-8 olmayan dosya adı çökertmiyor.

**Birleşimi bozma denemesi** (bağımsız ajan): ağır bulgu yok. Düzeltilenler: kısa mail kırpıntısından sonra seçilen metin okunmuyordu (gerileme);
Yandex gibi eski karma kartlarda uyarı yoktu; PDF bağlantısının kısa metninde işe yaramaz "tekrar dene" öğüdü vardı; `txtTCNo`, `uyeNo`, `txtSifre` soran giriş sayfası kaynak oluyordu; kapanmayan `[BEYIN-NOTU]` bildirilmiyordu.

## Sürüm notu cümleleri

- Web Clipper ile aldığın kısa metin (200 karakter ve altı) artık kullanılıyor; sayfa o an açılmazsa `yakala isle --tekrar` yeniden dener.
- Eski tip (.aspx) sayfalar artık boş gelmiyor, makalenin başlık bölümü kaybolmuyor. Çoğu giriş ve doğrulama sayfası kaynak diye kaydedilmiyor.
- Kısa X gönderileri, Türkçe harfli adresler ve eski Türkçe sayfalardaki €, tırnak ve tireler düzgün geliyor.
- PDF bağlantısı yakaladığında Yakala artık dosyayı indirip dosya olarak yakalamanı söylüyor.
- Outlook 365, Yahoo, iCloud ve Yandex mailleri artık özel kart oluyor; konu satırı paylaşılabilir bağlama girmiyor.
- Windows'ta Git ile gelen `pdftotext` kullanıldığında Türkçe PDF'lerde ş, ğ, İ harfleri kaybolmuyor.
- `yakala ekle` birden çok bağlantı alıyor; klasörü ya da bulunmayan dosyayı "yakalandı" demek yerine söylüyor.
- 20'den fazla dosya seçersen kaç tanesinin dışarıda kaldığını görüyorsun.
- Web'deki yapay zekânın kalın ya da Türkçe harfli alan adlarıyla yazdığı notlar okunuyor; okunamayan not sessizce kaybolmuyor.
- Telefondan not gönderme tarifleri satır sonu ve tırnak içeren metinle çalışıyor; not, kasandaki mevcut gelen kutusuna gidiyor.
- Panelde elle yazılmış görevin durumu neden değişmiyor, açıkça yazıyor. Taşınan notun özeti artık "özel kaynak" diye gösterilmiyor.
- Envanter daha çok skill'i gösteriyor ve kaç dosyanın gösterilmediğini yazıyor.
- Kapak klasörüne kendi koyduğun görselin üstüne yazılmıyor. mp3/aac kayıtları sonuna kadar dinleniyor. Kullanım paneli Workflow ajanlarını da sayıyor.

## Dışarıda kalan ve bilinen sınırlar

- Düzeltilmedi: kapanmayan `<select>` sonrasındaki metin düşer (tabanda kalıyordu; bozuk ve nadir HTML).
- Başlığında parola kutusu olan ASP.NET sayfası hâlâ hata verir; adı hiçbir şey söylemeyen alanlı giriş sayfası (`txtKod`) kaynak olabilir.
- Tabanla aynı, dokunulmadı: Telegram Web kartı `internal`; listede olmayan webmail (`tr.mail.yahoo.com`) `internal`; 200 karakterden uzun mail kırpıntısından sonra seçilen metin okunmaz; `.amr` süresi tahmin edilir.
- `ekle` içindeki geçersiz ek bağlantı bütün komutu reddeder. Boşluklu, uzantısız ve olmayan yol metin sayılır.
- Eski sürümün `kopya` işaretlediği elle konmuş kapaklar bir kez daha üretilir; iş sürerken klasöre konan dosya ezilebilir.
- İki gelen kutusu varsa ingest `000-Inbox` klasörünü açar (belgede yazıyor). `yakala kur --klasor` ile seçilen klasörü okumaz.

## Testler

- Tam takım, bir kez, Python 3.13 (`run_v3_tests.py --jobs 5`): 536 modül, 8963 test; 535 modül geçti, 1 modül kaldı.
- Kalan: `v3_uninstall_user_text_test` içindeki `test_uninstall_plans_under_the_lock_a_concurrent_install_needs`. Temiz tabanda da 3.11 ve 3.13 ile aynı hatayı veriyor.
  Nedeni testin kendisi: sahte `sqlite3` nesnesinde `DatabaseError` yok, yeni `locked()` onu kullanıyor. Çözüm: `SimpleNamespace(**{**vars(sqlite3), 'connect': connect_nowait})`. Tabanın işi olduğu için dokunmadım, sürümden önce düzeltilmeli.
- Python 3.11: Yakala, web-kopru ve `kapak_codex_sandbox` modülleri son hâlde (77 modül, 1659 test) geçti; diğer web, ingest ve uretim modülleri bölüm alınınca 3.11 ve 3.13'te geçti.
- `scripts/evaluate_v3.py` (3.13) hatasız bitti. Her düzeltmenin testi, düzeltme olmadan başarısız oldu.
- `kapak_codex_sandbox` içindeki bir test `PYTHONUNBUFFERED=1` varken tabanda da kalır; testler bu değişken olmadan koştu.

## Bakılmayanlar

- Gerçek Windows, macOS, Finder, Gönder menüsü, Xpdf, iOS Kestirmeler ve Termux; Python 3.12 ve 3.14. iPhone tarifi sürümden önce telefonda denenmeli.
- Gerçek Defuddle, yt-dlp, Whisper, görsel servisleri ve canlı siteler; panel tarayıcıda açılmadı.
- `uretim` incelemesinde bir komut izin istediği için bırakıldı: alt ajan birleşik ağaçta test koşmadı. Aynı modüller ana oturumda birleşik ağaçta koştu.
