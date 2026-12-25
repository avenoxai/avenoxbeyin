# SONUC: 3.36.0 için #2031 #2044 #2049 #2050 #2051 #2052 #2054 #2055

Dal: `claude/release-3-36-0-review-3qehqn`, taban `fda80860` (maint/taban-20261225c). Sekizi de alındı, kapatılan ya da sahibine kalan yok.
Her sorun tabanda yeniden üretildi. Katkıcı commit'leri olduğu gibi, düzeltmeler ayrı commit ve test, `replies/` altında sekiz cevap.
PR'ların hiçbiri bir issue'ya bağlı değil ("İlgili kayıt: yok" ya da kapalı komşu kayıt), bu yüzden `replies/issue-*.md` yok.

| PR | Karar | Bizim eklediğimiz |
| --- | --- | --- |
| #2031 yavaş diskte test | al | yok |
| #2044 verilmemiş bölüm | al | yok (ayar varsayılan olarak kapalı) |
| #2049 "depodaki", "telefonda" | düzeltmeyle al | "içindeki", "sıradaki" gibi yer gösteren sözcükler köke inmiyor; "telefonun" da "telefon"; o ile biten kökler listesi |
| #2050 açılışta geciken görev | düzeltmeyle al | en çok geciken bir görev, sonra bugünküler, sonra öteki gecikenler; kırpılmış açılışta da aynı |
| #2051 okunamayan son tarih | al | yok |
| #2052 makbuzdan sonraki düzenleme | düzeltmeyle al | oturum kartı, `knowledge/` ve Claude hafızası yeni iş sayılmıyor; cevaplanan yalın "yok" yeniden sorulmuyor |
| #2054 Yakala kartları | düzeltmeyle al | adres `canonical` ile, `?` sonrası olmadan kıyaslanıyor (www, youtu.be, igsh) |
| #2055 satır içi ders | düzeltmeyle al | "yok. Testler geçti", "yok, rutin iş" ders değil; "Ders:" ve "Lesson:" kendi satırını istiyor |

Değişen katkıcı testleri: #2050 beklenen sıra, #2055 bir örnek (`**Ders:**` yerine `**Öğrenilen:**`).

## Sayılar
#2049, uydurma 307 notluk kasa, 3.513 farklı Türkçe istem, otomatik bağlam:

| İstem | Taban | PR | Düzeltmeyle |
| --- | --- | --- | --- |
| "-daki" sorusu (915): doğru not | 9 | 846 | 846 |
| "-daki" sorusu: yalnız yanlış not / sessiz | 30 / 876 | 0 / 69 | 0 / 69 |
| Öteki çekimler (732): doğru / yalnız yanlış / sessiz | 674 / 6 / 52 | 692 / 4 / 36 | 692 / 4 / 36 |
| Depodaki sabit sorular (60): doğru | 56 | 56 | 56 |
| Cevabı kasada olmayan (1.806): yanlış not | 10 | 22 | 10 |

Doğru notunu kaybeden istem yok. Ölçüm son kodla yinelendi, sonuç aynı.
#2050, on sabah, iki unutulmuş görevli kullanıcı: bugünkü görevlerden biri tabanda 0, PR'da 8, düzeltmeyle 1 gün eksik (o gün iki görev var).
En eski görev tabanda 8 gün hiç görünmüyordu, şimdi her gün görünüyor.
#2052, on gün: makbuzdan sonra kart ya da ders notu yazan tur PR'da 10'ar gereksiz hatırlatma alıyordu, şimdi 0. Başka not değişirse 1 hatırlatma.
#2044 (bağımsız deneme, 4.566 kanca turu): sessizce kaybolan bölüm tabanda 84, PR ile 0. Ayar kapalıyken çıktı aynı.

## Testler
- Bütün V3 takımı (531 modül), son kod, Linux: Python 3.11 ve 3.14, ikisinde de aynı 2 test düşüyor. İkisi tabanda da aynı düşüyor:
  `v3_extras_kapak_codex_sandbox_test` (winds_down) ve `v3_uninstall_user_text_test` (under_the_lock). Dokunulmadı, bu görevin dışında.
- `scripts/evaluate_v3.py` geçti. Bağımsız üç alt ajan sonuçları kırmayı denedi; buldukları yukarıda düzeltildi ya da aşağıda yazıyor.

## Bilerek bırakılanlar
- #2044: ikinci bölüm tek başına gelirken yalnız eşleşen parçası geliyor (1.140 oturumun en çok 9'u). Kapalı bir ayar için dört dosyaya daha dokunmak gerekiyordu; cevapta yazıldı.
- #2050: iki yerlik açılışta bugün iki görev varsa biri görünmez.
- #2052: ilk makbuzda damıtılmamış ders, ardından geç düzenleme varsa ders sorusu bir tur sonra gelir ve o turun kendi düzenlemesi anılmaz.
  `context` kipinde (ve köprüde) hatırlatmaya cevap verdikten sonra aynı turda yapılan düzenleme de anılmaz.
- #2052: dosya zamanını yukarı yuvarlayan disk (FAT) ya da iki companion klasörü nadiren fazladan bir hatırlatma verebilir.
- #2051: "her ayın 5'i", "2027 Q1" gibi değerler de okunamıyor diye yazılır. Doğru bir uyarı, tarih zaten okunmuyor.
- #2054: aynı videonun kısa bağlantısı ya da `/p/` ile `/reel/` yazılışı iki ayrı kart sayılır. Yakalamanın ikinci kart açması #1951'de.
- #2055: "Öğrenilen: yeni bir şey yok." ders sayılır; kendi satırında da eskiden beri öyle.

## Bakılmayanlar
Windows ve macOS'ta çalıştırılmadı. Python 3.12 ve 3.13'te bütün takım değil, yalnız ilgili testler (3.13) koştu. Gerçek kasa denenmedi, PR'lardaki gerçek kasa sayıları katkıcının beyanı.
#2056 ve #2058 aynı kodlara dokunuyor (kök kuralları, açılıştaki görevler); bu dalla birlikte denenmedi.
Not: commit'ler bu ortamın SSH anahtarıyla imzalı; GitHub'da "Unverified" görünebilir.
