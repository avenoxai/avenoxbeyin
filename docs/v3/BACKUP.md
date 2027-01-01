# Kasanı yedekle

Notların, görevlerin, kuralların ve receipt'lerin aslı kasa klasöründedir. En az bir kopyayı ayrı bir diskte ya da
**özel** bir Git deposunda tut ve birkaç eski kopyayı sakla. Eşitleme yedek değildir: yanlış silmeyi de eşitler.
Yedek özel notlarını da içerir; `visibility: private` dosyanın buluta veya Git'e gitmesini engellemez.

## Şifreli Git yedeği

Bir kişi deponun kopyasını alsa bile kurtarma anahtarı olmadan notlarını ve adlarını okuyamasın istiyorsan bu yolu seç.
Özellik başlangıçta kapalıdır. Markdown ve yerel arama indeksi açık kalır. Bilgisayarına erişebilen uygulamalar,
ajanın okuduğu metin, başka eşitlemeler ve eski Git geçmişi bu korumanın dışındadır. Deponun boyutu, değişim zamanı
ve hangi şifreli parçaların değiştiği görülebilir. Depoya yazabilen biri yedeği silebilir. Ayrı bir kopya daha tut.

### İlk kurulum

1. [age ve age-keygen](https://github.com/FiloSottile/age#installation) ile Git'i kur. macOS'ta Homebrew kullanıyorsan
   `brew install age git` yeterli. Kurtarma bilgisayarında da aynı veya daha yeni age sürümünü kullan.
2. GitHub'da **boş, özel** bir depo oluştur. README, lisans ve .gitignore ekleme. HTTPS için GitHub CLI'da
   oturum aç (`gh auth login`). SSH için önceden doğruladığın GitHub bağlantın ve açık SSH ajanı gerekir.
   Adrese parola veya jeton yazma. Depo görünürlüğünü kendin denetle, komut bunu değiştirmez.
   İnternetsiz kullanım için ayrı diskte `git init --bare /tam/yol/yedek.git` ile temiz, kancasız bir depo oluşturup
   adres yerine mutlak yolunu da verebilirsin.
3. Eski açık Git gönderimlerini her cihazda durdur. Aşağıdaki komutlar eski depoyu değiştirmez.
   [Git geçmişi ve diğer klonlardaki kopyalar](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository) kalabilir.
   Kasa zaten Git içindeyse kurulum durur. Bu Git geçmişini ayrıca yönetiyorsan `kur` komutuna `--ayri-git` ekleyebilirsin.
4. Komutları kendi kasanda çalıştır. Örneklerdeki adresi ve yolları değiştir. Windows PowerShell'de
   `python3` yerine `py -3` ve `"$HOME/beyin.agekey"` gibi bir yol kullan.

```sh
python3 beyin.py yedek kapsam
python3 beyin.py yedek kapsam --liste
python3 beyin.py yedek kur --depo https://github.com/KULLANICI/DEPO.git --anahtar "$HOME/beyin.agekey"
```

`--liste` özel dosya adlarını da gösterir. Çıktıyı yalnız kendi ekranında incele. Artı işaretli dosyalar dahil,
eksi işaretli dosya ve klasörler hariçtir. `kur` anahtarı oluşturur ve bir deneme verisini şifreleyip açar.
Henüz Git'e veri göndermez. Var olan tek bir yerel age anahtarı için `--mevcut` ekle.

**Anahtarı kasa, Git ve yerel durum klasörünün dışında sakla.** Anahtarın ayrı bir güvenli kopyasını al.
İçeriğini ajana, sohbete veya komut satırına yazma. Tüm kopyaları kaybolursa şifreli yedek açılamaz.
Gönderimler için yalnız açık anahtar kullanılır. Özel anahtar dosyasını çevrimdışına alabilirsin.

### Gönder ve geri açmayı dene

```sh
python3 beyin.py yedek al
python3 beyin.py yedek durum
python3 beyin.py yedek ac --anahtar "$HOME/beyin.agekey" --hedef "$HOME/Beyin-Deneme"
```

`al` ilk seferde tam yedek gönderir. Sonra kaynakları okur ve yalnız değişen veya eklenen dosyaları yeniden şifreler.
Küçük dosyalar grup halinde saklanır. Silinen dosya yeni listede görünmez, eski şifreli grupta ve Git geçmişinde
kalabilir. `al --tam` yerel önbelleği kullanmadan yeniden şifreler. Eski commit'leri silmez.

**Sürüm kimliği** (`revision`) ve **doğrulama kodunu** (`proof`) saklamak istediğin her yedek için depodan ayrı kaydet.
`durum` son gönderimle o sürümün doğrulanmış kurtarma denemesini ayrı gösterir. `ac` aynı cihazda yerel doğrulama
kodunu kendisi kullanır. Dosyaları yeni bir klasörde kontrol et. Kasa ve hedef klasör birbirinden ayrı olmalı.

Yeni cihazda önce boş bir klasöre [Beyin'i kur](../../SETUP-V3.md). O klasörde aşağıdaki komutu çalıştır.
Hedef olarak Git dışında, henüz oluşmamış bir klasör seç. Komut içinde örnek sürüm ve kod yerine kendi değerlerini yaz.

```sh
python3 beyin.py yedek ac --depo https://github.com/KULLANICI/DEPO.git --anahtar "$HOME/beyin.agekey" --hedef "$HOME/Kurtarilan" --surum COMMIT_KIMLIGI --kanit DOGRULAMA_KODU
```

`--surum` yoksa en yeni yedek açılır. Doğrulama kodu şifreli dosya haritasının SHA-256 özetidir. Şifreleme tek başına
göndericiyi doğrulamaz. Eski kodu bulamıyorsan yalnız kaynağından emin olduğun kopyada `--kanit` yerine
`--kaynak-guvenilir` kullanabilirsin. Bu seçim bağımsız kaynak kontrolünü atlar.

Geri gelen dosyaları incele. Kişisel dışlama ve gizlilik ayarlarını [kurulum sırasında](PREFERENCES.md) yeniden ayarla,
sonra o klasörde Beyin'i kurup `python3 beyin.py sync --full` ve `python3 beyin.py doctor` çalıştır.
Yeni makineden yazmaya başlamak için yeni boş bir depo seç. Tek bir cihaz yazar, uzaktaki değişiklikler birleştirilmez.
Anahtar değişiminde eski dosyayı koru, yeni boş depo ve yeni anahtar yolu ile `yedek kur --yenile` çalıştırıp yeniden
`yedek al` de. Bu işlem eski anahtarla açılan kopyaları değiştirmez.

Gönderim ve yerel kayıt tamamlandıktan sonra eski önbellek dosyaları temizlenemezse sonuçta
`status: saved` ve `warning: cache_cleanup_failed` birlikte görünür. Sürüm kimliğini ve doğrulama
kodunu sakla. Sonraki başarılı yedeklemede eski dosyaların temizlenmesi yeniden denenir.

### Otomatik yedek ve sınırlar

`python3 beyin.py yedek otomatik --dakika 60` ayrı bir süreçte hemen başlar. Her denemeden sonra 60 dakika bekler.
Ctrl+C ile durur. Oturum açılışına eklenmez. Bilgisayar yeniden başladığında sürmesi için işletim sisteminin görev
zamanlayıcısına `python3 /tam/yol/beyin.py yedek al` ekleyebilirsin. Aynı anda ikinci yedek çalışmaz. Kaynak değişirse
gönderim ertelenir. Büyük kasalarda bu işi bilgisayarı az kullandığın saate ayarla. Tur sırasında yedek kodu çalışmaz,
arka plan işi ise disk ve işlemci kullanır.

- Markdown, düz metin, CSV, PDF, DOCX, XLSX, PPTX, yaygın resim, ses ve video dosyaları, özel notlar, makbuzlar ve
  makbuz gizlilik işaretleri dahildir. Tüm klasörün birebir kopyası değildir. Önizlemeyi kontrol et.
- Gizli dosyalar, yerel ayarlar, anahtar ve kimlik bilgileri için yaygın dosya adları, çalıştırma talimatları,
  kod klasörleri, bağlantılar, alt Git depoları ve yerel durum dışarıda kalır. Dosya içeriğine göre sır taraması yapılmaz.
  Yerel durumdaki yedek ayarı ve önbellek adları ve özetleri içerir. Bu klasörü de özel tut.
- Üst sınırlar 100.000 dosya, dosya başına 48 MiB, harita için 48 MiB ve tek bir şifreli sürüm için 2 GiB.
  Git geçmişi zamanla büyür. Büyük medya arşivleri için ayrı bir yedek kullan.
- GitHub'a yalnız `beyin-yedek` dalı gönderilir. Yedeğe başka dal veya etiket ekleme. Sorun olursa son sağlam
  sürümün doğrulama kodunu koru, `yedek durum` ile kaydı incele. Kaynak notlar otomatik silinmez.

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
   bu yol şifreli yedekten ayrıdır.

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
sağlık durumunu değiştirmez. Şifreli yedeği ayrıca `python3 beyin.py yedek durum` ile kontrol et.
