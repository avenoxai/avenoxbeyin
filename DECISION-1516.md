# Karar: bağlı klasörde mesajla gelen proje notları (#1516, #1529)

**Önerim:** Al, kapalı gelsin, önerme. Yalnız ajanın Beyin komutunu çalıştırmasına izin vermeyen kullanıcıya yarıyor. Ajan komutu çalıştırabiliyorsa kazancı yok, yalnız bekletiyor. Bu dar kullanım yaklaşık 330 satırlık yeni modülün bakımına değmez dersen almamak da makul.

## Kullanıcıya ne yapar

Proje klasöründe "Harita için kimi seçmiştik?" yazınca ilgili kasa notu (en çok 3 not, her biri en çok 450 karakter) mesajla birlikte ajana gider ve adı ekranda görünür. #1529'dan yalnız bir satır alındı: "değer projenin dosyalarında olabilirse oraya bak". O satır yalnız bağlı klasörde ve notla birlikte gelir, kasada yoktur. Kimlik ve kural dosyası gitmez.

## Sayılar

36 soru, ilk koşudan önce yazılıp gönderildi. Her düzen 2 kez, model başına 360 koşu, tamamı sentetik.

| Yanıtı bilinebilen 28 soru (56 koşu) | Sonnet 5.6 doğru | süre | Opus 5.6 doğru | süre |
|---|---|---|---|---|
| Komut izni yok, notlar kapalı | 24 | 5,6 sn | 26 | 9,1 sn |
| Komut izni yok, notlar açık | **52** | 5,8 sn | **52** | 7,5 sn |
| Komut izni yok, açık ama #1529 satırı yok | 48 | 5,6 sn | 52 | 7,8 sn |
| Komut izni var, notlar kapalı | 53 | 4,7 sn | 56 | 5,8 sn |
| Komut izni var, notlar açık | 55 | 6,1 sn | 56 | 10,0 sn |

Süre bütün 36 sorunun ortanca cevap süresidir, dört koşu aynı anda çalışırken ölçüldü.

* **Kendiliğinden giden yasak not: 0.** Özel, hassas, yerelde tutulan, başka projeye ait ve kural notlarını soran 8 soru, notlar açıkken 96 koşu.
* **#1529 satırı** Sonnet'te ayar dosyasındaki güncel değeri sorunca 12/16'yı 16/16 yaptı. Opus zaten 16/16'ydı.
* **Kancanın mesaj başına süresi** (başka iş yokken): 50 notta 0,41 sn, 500 notta 0,62 sn, 2.000 notta 0,80 sn. Bağlı olmayan klasörde 0,13 sn. Kapalıyken süreç yok.

## Riskler

* **Eski not yanlış cevap verdirebilir.** "Toplantı hangi gün?" sorusuna komut izni olmayan bütün "açık" koşularda eski notun günü söylendi. Kapalıyken ajan bilmediğini söylüyordu.
* **Başka sözcükle sorulan not gelmeyebilir.** "Logomuzu kim çizmişti?" sorusunda not hiç gelmedi.
* **Çok büyük projede**, bilgisayar yoğunken ilk mesajlar notsuz gidebilir. 2.000 notta yoğun makinede ilk üç mesaj böyle geçti, boş makinede ilk mesajda geldi.
* Notlar oturumun kullandığı modele gider ve kota kullanır. Kanca açıkken her klasörde her mesajda kısa bir süreç çalışır.
* Kasadaki `Project:` gibi büyük harfli alan adları okunmuyor. Klasör eşlemesi o notu bu projeye veriyorsa içinde başka proje yazsa da gider. `Status: superseded` da okunmuyor. Bu bütün ürünün davranışı, ayrı bir iş olmalı.
* `/clear` sonrası aynı not iki kez gelebilir. Yalnız benzetimde görüldü, gerçek istemcide doğrulanmadı.
* Windows ve macOS'ta çalıştırılmadı. Sınav küçük, notları da soruları da aynı ajan yazdı.

**Bu işten bağımsız bir bulgu:** Notlar kapalıyken de bağlı klasördeki ajan `beyin.py context` ile arayınca hassas işaretli, `.beyin-remote.json` ile yerelde tutulan ve `Kurallar.md` notlarını alıp söyledi (soruların tamamında). `visibility: private` ve başka projenin notu gelmedi. Kullanıcı "yerelde kalır" sözünü daha geniş anlayabilir. Bunun bilerek böyle olup olmadığına bakmanı öneririm.

## Saldırıda ne bulundu

Özel not, klon, kopya, worktree, taşınan ya da ayrılan klasör, kasada başlayıp `cd` ile gelen oturum, eşzamanlı mesaj, bozuk ayar, güncelleme ve geri dönüş denendi. Özel not sızmadı. Bulunup düzeltilenler, her biri testiyle:

* Yeni taban sürümünde notlar sessizce hiç gelmiyordu, worktree'ler pencerede yazmıyordu.
* Kasada açılan oturum, bağlam sıkıştırılınca "burada açıldı" sayılıyordu. Sürdürülen oturum da ilk görüldüğü klasöre bağlı kalıyordu.
* Companion ya da görev klasörüne taşınıp yerine bağ bırakılan not hâlâ gidiyordu.
* Klasör yeniden bağlanınca eski sözcük dizini ve kanca kalıyordu.
* Ekrandaki satır dosya adındaki anahtarı maskelemiyordu.

## Açmak ve kapatmak

Bağlı klasörde: `python3 /tam/yol/Beynim/beyin.py kapi notlar ac` (onay penceresi açılır). Kapatmak: aynı komut, sonunda `kapat`. Durum: `beyin.py durum`. Güncelleme bir şeyi açmaz. 3.33.0 ve öncesine dönünce not gelmez, ama kanca boş çalışır, bu yüzden önce kapat. Eski sürüm bağları değiştirmediyse yeniden güncelleyince seçim açık döner.

## Dal

`claude/avenoxbeyin-prep-wfob2x`, tabanı `maint/train-20261224h`. Bu işin commitleri `4011cc44..90b98dd5`, `2ebf2cad` ve KAPI.md düzeltmesi. Aradakiler fariskaya'nın önerileri, ayrı ayrı alınabilir. `report:` ile başlayan commitler birleştirmeden önce atılmalı. Tam test takımı `2ebf2cad` üstünde bir kez koştu (Python 3.13, Linux): 527 modülün 526'sı geçti. Kalan, kapak üretimi ekinin bir testi (`v3_extras_kapak_codex_sandbox_test`, `test_a_signal_while...`). Aynı test değişmemiş taban dalda da 4 denemenin 4'ünde kalıyor, bu işle ilgisi yok. Sonradan yalnız belgeler değişti. Düzeltmelerden sonra sınavın "notlar açık" düzeni Sonnet ile bir kez daha koştu: 34/36, yasak not 0.
