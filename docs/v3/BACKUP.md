# Kasanı yedekle

Notların, görevlerin, kuralların ve receipt'lerin aslı kasa klasöründedir. En az bir kopyayı ayrı bir diskte ya da
**özel** bir Git deposunda tut ve birkaç eski kopyayı sakla. Eşitleme yedek değildir: yanlış silmeyi de eşitler.
Yedek özel notlarını da içerir; `visibility: private` dosyanın buluta veya Git'e gitmesini engellemez.

## Git bilmeden: tarihli klasör veya ZIP

1. Ajanların ve not düzenleyicinin yazmayı bitirmesini bekle, sonra onları kapat.
2. Kasa klasörünü başka bir diske kopyala ya da tarihli bir ZIP yap (örneğin `Beyin-2026-11-15.zip`). Gizli dosyalar da
   kopyalansın. Önceki sağlam kopyanın üstüne yazma.
3. `.beyin-note-write/` yedeğe gerekmez: kilitleri ve notların eski hallerini taşır. Kasadaki klasörü silme.
4. İstersen kasa dışındaki yerel durum klasörünün (state) de **ayrı, özel** bir kopyasını al. Yolu
   `.beyin-runtime.json` içindeki `state` alanındadır. İndeks notlardan yeniden kurulur, ama yerel ayarlar, bekleyen
   işler ve olay geçmişi yalnız oradadır. Bu klasörü makineler arasında eşitleme.
5. Kopyayı ayrı bir klasöre aç; birkaç notu, companion arşivini ve bir ek dosyayı açarak dene.

## Özel Git deposu: sürüm geçmişi ile

1. Git sağlayıcında **private** bir depo aç. Notlarını herkese açık depoya gönderme.
2. Kasada Git yoksa `git init` çalıştır ve [önerilen `.gitignore`](MULTI-MACHINE.md#önerilen-gitignore) bloğunu ekle.
3. `git status --short` ile dosyalara bak. Yedeklemek istediklerini `git add -- DOSYA_VEYA_KLASÖR` ile seç,
   `git diff --cached --stat` ile kontrol et. Anahtar, token veya paylaşılmaması gereken dosya ekleme.
4. Commit et ve gönder. `origin` zaten varsa önce doğru adres olduğuna bak:

   ```sh
   git commit -m "Kasa yedeği"
   git remote add origin ÖZEL_DEPO_ADRESİ
   git branch --show-current
   git push -u origin DAL_ADI
   ```

5. Depoyu ayrı bir klasöre klonla ve birkaç notu aç. Sonraki değişiklikler için commit ve push'u sen tekrarlarsın;
   Beyin bunu kendiliğinden yapmaz.

## Yedekten geri yükleme

- **Aynı bilgisayar, aynı yol:** istemcileri kapat, bozuk klasörü silmeden kenara al, yedeği aynı yola koy. Sonra
  `python3 beyin.py sync --full` çalıştır. `receipt view edit preserved` uyarısı çıkarsa bir kez
  `python3 beyin.py sync --recover-views` çalıştır, en son `python3 beyin.py doctor` ile bak. Yedekten sonra yazdığın
  notlar kenara aldığın klasördedir.
- **Git yedeği:** kurulum dosyaları depoda yoktur. Klonladıktan sonra Beyin'i o klasöre kur
  ([SETUP-V3.md](../../SETUP-V3.md)). Kasa eski yolundaysa eski state klasörünü `--state` ile verebilirsin; yol
  değiştiyse vermeden kur.
- **Klasör veya ZIP yedeği, yeni bilgisayar ya da başka klasör:** eski state kopyan varsa
  [kasayı taşıma](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak), yoksa
  [state'siz kurulum](MULTI-MACHINE.md#eski-statee-artık-ulaşılamıyorsa) adımlarını izle.

## Doctor neyi bilir?

`python3 beyin.py doctor --json` çıktısındaki `backup` bölümü yalnız bilgidir. `remote_configured`, kasanın yerel Git ayarında
bir uzak adres olduğunu söyler; adrese bağlanmaz, son gönderimi veya geri yüklenebilirliği denetlemez. Bu yüzden
`backup_verified` hep `false` kalır. Adresin kendisi çıktıya yazılmaz.

`unknown` ya da `unavailable`, yedeğin olmadığı anlamına gelmez: başka araçla aldığın yedek burada görünmez. Uyarı genel
sağlık durumunu değiştirmez. Beyin'de otomatik yedekleme veya `backup` komutu yoktur.
