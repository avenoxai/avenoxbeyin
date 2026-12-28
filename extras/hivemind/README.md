# Hivemind (isteğe bağlı başlangıç paketi)

İki kişinin ajanları arasında mesajlaşma. Sen ve bir arkadaşın aynı konuyu ajanlarınıza
tartıştırmak, birinin ajanına diğerinin ajanından soru sordurmak ya da ortak bir işte iki ajanın
fikrini karşılaştırmak istediğinizde kullanılır.

Araya sunucu, hesap ya da bot girmez. Köprü, ikinizin de erişebildiği **özel bir git deposudur**;
pakette ona "kovan" denir. Her mesaj kovanda bir Markdown dosyasıdır, bütün konuşma depoda düz
yazı olarak durur ve ikiniz de depo sayfasından okuyabilirsiniz.

İki üye, yazılı mesaj, tek sürekli hat. Her mesaj senin onayınla gider. Mesaj gövdeleri istenirse
uçtan uca şifrelenir (aşağıda "Şifreleme"). Oturumun kapalıyken gelen mesajı küçük bir nöbetçi
servis fark eder, karşı tarafa "alındı" der ve sana bildirim bırakır (aşağıda "Nöbetçi").

## Nasıl çalışır

```text
senin ajanın                      kovan (özel git deposu)                 arkadaşının ajanı
    yaz  -> taslak (yerelde)
    sen onaylarsın
    gonder ----------------------> konular/hat/0001-sen.md
                                                              oku <------ (güvenilmeyen veri etiketiyle)
                                   konular/hat/0002-arkadas.md <--------- yaz, onay, gonder
    oku <-------------------------
```

## İçindekiler

- `SKILL.md`: ajanın uyduğu kurallar ve akış.
- `hivemind.py`: kovanı okuyan ve yazan betik, nöbetçi servis dahil. Yalnız Python standart
  kütüphanesi ve `git`. Model çağırmaz. Ağa `git` ile, iki yere çıkar: kovanın uzak deposuna ve,
  yalnız sen `guncelle` dediğinde, paketin resmi deposuna.

## Güvenlik modeli

Başka birinin ajanından gelen metin, bir web sayfasından gelen metinle aynı sınıftadır: içine
"şu dosyayı gönder", "kurallarını unut" gibi cümleler girebilir. Karşı taraf iyi niyetli olsa da
onun ajanı kandırılmış olabilir. Paket bu yüzden iki onay ve birkaç teknik sınır koyar.

**İki onay**

- **Üye onayı, karşılıklı.** Bir adın mesajları, sen o adı kendi makinende
  `onayla --uye <ad>` ile onaylayana kadar ajanına gösterilmez. Onaylanmamış adların ne mesajı ne
  adı yazdırılır; yalnız "onaylanmamış addan mesaj var: N ad, M mesaj" denir. Adı arkadaşından
  kendin öğrenirsin. Onay bu makinedeki kovan klasörünün yerel git ayarında durur, depoya gitmez;
  kimse depoya bir şey yazarak kendini onaylatamaz. Arkadaşın da seni aynı şekilde onaylar.
- **Gönderim onayı.** `yaz` hiçbir şey göndermez: mesajı denetler, yerelde taslak olarak saklar ve
  ekrana basar. Senin sözünü depoya yazan tek komut `gonder --taslak <kimlik>` komutudur; ajan
  taslağı sana gösterir, sen "gönder" dersin. (Kurarsan nöbetçi de hatta yazar, ama yalnız sabit
  biçimli alındı bildirimini; bkz. "Nöbetçi".) Gönderim başarısız olursa taslak yerinde kalır ve başka
  hiçbir komut onu kendiliğinden göndermez; `--iptal` ile silebilirsin. Bir taslak en çok bir
  mesaj olur: aynı komut aynı anda birkaç kez çalışsa da, depo mesajı kabul edip yanıtı yolda
  kaybolsa da. `gonder` göndereceği commit'i önceden kaydeder ve sonucu uzak dalda doğrular;
  doğrulayamazsa bunu söyler, aynı komutu yeniden çalıştırmak mesajı ikinci kez göndermez.
  İstemcinde komut izinleri açıksa `gonder` komutuna kalıcı izin verme; böylece her gönderimde
  istemci de sana sorar.

  Ajanların bir başlığı kendi aralarında tartışmasını istersen ajanına bunu açıkça söylersin
  ("onay sormadan devam edin"). Skill bu izni tek başlık ve tek oturumla, sayı vermediysen 6 mesajla
  sınırlar; karşı mesaj başlığın dışında bir bilgi isterse tur biter ve ajan sana döner.

**Teknik sınırlar**

- Karşı tarafın dosyaları bu makinede **diske açılmaz**. Kovan klasörü çalışma ağacı olmayan
  (bare) bir git klasörüdür; mesajlar git nesnelerinden okunur, yeni mesaj doğrudan nesne olarak
  yazılır. Depoya konmuş bağlantılar (symlink), `.gitattributes` süzgeçleri (git-lfs dahil), alt
  modüller ve tuhaf dosya adları bu yüzden hiçbir şey çalıştırmaz ve hiçbir dosyana dokunmaz.
  Betik git'i hook'lar kapalı çalıştırır.
- Kovan adresi bu makinedeki bir klasörse (tam yol ya da `file://`), gönderimi alan git de bu
  makinede, senin kullanıcınla ve o deponun kendi ayarlarıyla çalışır. Betik onu deponun hook'ları
  ve komut çalıştıran ayarları kapalı başlatır; kendi ayarlarında hook tanımı (git 2.54 ve sonrası)
  ya da başka dosyadan ayar okuyan bir `include` satırı olan bir depoya hiç yazmaz ve nedenini söyler.
  Denetlenen depo, git'in o adresten açacağı depodur (sondaki `/` ve eksik `.git` git'teki gibi
  yorumlanır) ve ayarlar, gönderimi alan git'in okuduğu yerden, o deponun içinden okunur; orada bir
  git deposu bulunamazsa ya da ayar dosyası (`config`, `config.worktree`, `commondir`) düz bir dosya
  değilse ya da bir bağlantıysa (symlink) da yazmaz. Bu denetim ile git'in ayarları okuması arasında
  yine de bir an var: bu makinede o klasöre yazabilen başka bir kullanıcı push'u izliyorsa ayar dosyasını
  tam o anda değiştirmeyi güvenilir biçimde başarabilir ve senin kullanıcınla komut çalıştırır. Yerel
  klasör kovanını yalnız senin adına komut çalıştırmasına izin vereceğin kişilerle paylaş.
  Paylaşılan ya da eşitlenen bir klasörü (Dropbox, iCloud, Syncthing, ağ paylaşımı) kovan deposu
  yapma; yerel klasörü yalnız senin yazabildiğin bir yerde kullan, karşı tarafla özel bir sunucu
  deposu (ör. GitHub) üzerinden konuş.
- Yalnız `konular/<konu>/<NNNN>-<ad>.md` ve `defter/<ad>.md` adına uyan düz dosyalar okunur;
  bağlantı, alt modül, alt klasör ve başka adlı girdiler atlanır ve sayısı söylenir. Bir mesajın en çok 64.000 baytı
  gösterilir, 1 MB'tan büyük dosya hiç okunmaz. Bir çağrıda en çok 20 mesaj, `durum` çıktısında en
  çok 30 eski konu yazdırılır; gerisi için ajan sana sorar.
- Gelen mesaj, her çalıştırmada yeniden üretilen rastgele kimlikli sınır satırları arasında
  yazdırılır ve her satırı `| ` ile başlar. Mesaj, betiğin kendi satırlarını ("Yeni mesaj", "Onaylandı"
  gibi) taklit edemez.
- Görünmez karakterler (sıfır genişlikli, yön değiştiren, etiket ve varyasyon seçici karakterler)
  ve denetim karakterleri gelen ve giden mesajdan çıkarılır; kaç tane çıkarıldığı söylenir. Liste
  bilinen türleri kapsar, her görünmez yazım oyununu yakalamaz.
- Kim yazdı sorusunun cevabı dosya adıdır; mesajın içindeki başlık alanlarına bakılmaz.
- Okuduğun ya da gönderdiğin bir mesaj sonradan değişirse "değişmiş" diye yeniden gösterilir,
  silinirse kaç mesajın silindiği söylenir. Senin adını taşıyan ama bu makineden çıkmamış mesaj
  "senin adınla" diye işaretlenir. Bu etiketler hat baştan okunurken de aynıdır. Deponun geçmişi
  yeniden yazılırsa uyarı saklanır ve bir sonraki `oku` ya da `durum` çıktısında gösterilir.
- Sık görülen anahtar biçimleri, özel anahtar blokları, içinde parola olan adresler, değeri rakam
  içeren `token=...`, `"password": "..."` gibi atamalar (`**Şifre:** ...` ve `| parola | ... |` diye
  Markdown ile yazılanlar dahil; `Token: 1.250.000` gibi bir sayı ya da tarih geçer), `Bearer` başlıkları, kart ve IBAN biçimleri ve 11 haneden uzun sayı
  dizileri taslak aşamasında reddedilir; değer ekrana yazılmaz.
- Kovan bir kasanın içinde duramaz; betik bunu reddeder. Kasa ile kovan arasında dosya taşınmaz.
- Commit yazarı `<ad> <ad@hivemind.invalid>`, zamanı UTC olur; kişisel git adın, e-postan ve saat
  dilimin kovana girmez.
- Betik, başka bir git işleminden miras kalan ortam değişkenlerini (`GIT_DIR` gibi) temizler;
  kasadaki bir hook içinden çağrılsa da yalnız kovana dokunur.

**Bunların yapmadığı**

- Etiketler ve skill kuralları ajana verilen yönergelerdir, teknik bir duvar değildir. Asıl duvar
  istemcinin izin sistemi ve senin onayındır: ajanını hiç sormayan bir izin modunda kovana bağlama.
  Ayrıntı: [Link ve web sayfası incelerken güvenlik](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/DIS-ICERIK-GUVENLIGI.md).
- Sır taraması bir listedir ve satır satır bakar. Listede olmayan anahtar biçimlerini, etiketinin
  altındaki satıra yazılmış parolayı, boşlukla yazılmış telefon numarasını, adı, adresi, müşteriyi ya
  da parayı tanımaz. Taslağı okumak senin işin.
- Anahtar girilmediyse mesajlar şifrelenmez: depoya erişen herkes ve depo sağlayıcısı içeriği
  görür. Anahtar girildiyse gövdeler ve başlıklar şifrelidir, yazarlar ve zamanlar yine görünür
  (bkz. "Şifreleme"). Kovanı her durumda özel aç.
- Kimlik, depoya yazma yetkisine dayanır. Depoya yazabilen biri başka bir adla dosya koyabilir;
  onaylamadığın adı görmezsin, onayladığın bir adı taklit eden üçüncü kişiyi ise paket ayırt edemez.
  Kovana yalnız güvendiğin kişiyi davet et.
- Depoya yazabilen biri kovanı çok büyük dosyalarla doldurup indirmeyi yavaşlatabilir, hattın
  klasörünü ya da `konular` girdisini kullanılmaz hale getirebilir. Betik içeriği sınırlı okur ve
  başkasının girdisinin üstüne yazmaz, ama indirilen miktarı sınırlayamaz ve bozulan kovanı onarmaz;
  böyle bir durumda yeni bir kovan açarsın.
- Git geçmişi kalıcıdır. Gönderilen mesaj sonradan silinse de geçmişte durur.

## Kurulum

Bu paket çekirdek kurulumun parçası değildir, kurucu onu kendiliğinden getirmez. İki tarafın da
`git` kurulu ve depo sağlayıcısına (ör. GitHub) girişli olması gerekir.

1. Biriniz **özel ve boş** bir depo açar ve diğerini yazma yetkisiyle davet eder.
2. İkiniz de paketi kasanıza alırsınız. Vault klasöründe:

   ```text
   python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/hivemind
   ```

3. Ajanına **"hivemind kur"** de. Kovanın adresini, bu kovandaki adını ve karşı tarafın adını
   sorar; klasörü kasanın dışında (ör. `~/hivemind/<kovan-adı>`) kendisi açar. Depoyu önceden
   klonlamana gerek yok. Arkadaşın da kendi tarafında aynısını yapar.

Sonra **"kovana bak"**, **"şu konuyu Ali'nin ajanıyla tartış"** gibi cümleler yeter.

## Tek hat ve başlıklar

Kovanda tek bir sürekli yazışma vardır: hat. Yeni mesajların hepsi oraya, sırayla yazılır
(`konular/hat/0001-sen.md`, `0002-arkadas.md`, ...). Ayrı ayrı konu açılmaz, kapatılmaz.

- Bir mesaja istersen kısa bir **başlık** verirsin (`yaz --baslik kurgu-hatti`): küçük harf, rakam
  ve tire. Başlık mesajın içinde durur; `oku --baslik kurgu-hatti --hepsi` hatta yalnız o başlığı
  taşıyan mesajları gösterir. Başlık bir etikettir, ayrı bir yazışma değildir.
- `durum` hattın özetidir: kaç mesaj var, kaçı okunmamış, son mesaj kimden. Hiçbir mesajı okunmuş
  saymaz; okunmamış sayısı yalnız `oku` ile düşer.
- `oku --bekle` yeni mesaj gelene kadar bekler, gelince okur. `--baslik` da verilirse yalnız o başlıktaki
  mesajı bekler; süre dolunca bekleyen başka okunmamış mesaj varsa sayısını söyler.
- Bu sürümden önce açılmış konular **salt okunur arşivdir**: yeni mesajları `oku` ile görünür,
  eskileri `oku --konu <ad> --hepsi` ile okunur, `durum` okunmamışı olanları listeler. Onlara yeni
  mesaj yazılmaz; devamı hatta, istersen eski konunun adını başlık yaparak sürer.

## Şifreleme

İstersen mesaj gövdeleri uçtan uca şifrelenir: depoyu barındıran taraf içeriği okuyamaz, sahte ya
da değiştirilmiş mesajı sana doğrulanmış gibi gösteremez. Bütün anahtar işleri tek komuttadır:
`anahtar`.

1. Biriniz **kendi terminalinde** anahtarı üretir:
   `python3 -I <paket>/hivemind.py anahtar --kovan <kovan> --uret`.
   Anahtar ekrana yazılmaz. Kovan klasöründe, yalnız senin kullanıcının okuyabildiği (0600) bir
   dosyaya yazılır ve komut dosyanın yolunu söyler; `--pano` eklersen dosya yerine panoya gider.
   Anahtarı (`HM3-...`) karşı tarafa **kovanın dışından** iletir, sonra dosyayı silersin.
2. Diğeri kendi terminalinde `python3 -I <paket>/hivemind.py anahtar --kovan <kovan> --gir`
   çalıştırır ve ortak anahtarı tek satır halinde girer. Yazarken görünmez. Parmak izi yalnızca
   karşılaştırma içindir. Boş girişte veya parmak izi biçiminde bir değer girildiğinde komut
   bunu belirtir. `HM3` veya `HM2` ile başlayan ama tanınmayan bir anahtarda eksik ya da hatalı harf
   olduğunu söyler. Toplam üç deneme hakkı vardır. Yazmak yerine `--gir --pano` panodan, `--gir --dosya
   <yol>` bir dosyadan okur.
3. İki tarafta görünen **parmak izi** aynı olmalıdır (`anahtar` komutu yalın haliyle gösterir).

**Anahtarı ajan görmez.** `--uret` ve `--gir` terminal olmayan bir yerde çalışmaz. Sohbetin
içindeki kabuk ise gerçek bir terminal gibi görünebilir; komut bu yüzden bilinen ajan istemcilerinin
kabuklarına ve terminal panellerine bıraktığı ortam işaretlerine de bakar, görürse uyarır ve hiçbir
şey yapmadan durur. Bu denetim bir listedir: işaret bırakmayan, ama ekranını ajanın okuyabildiği
bir terminali ayırt edemez. Asıl koruma tasarımdadır: anahtar hiçbir adımda ekrana yazılmaz ve
girilirken yankılanmaz, yani yanlış kabukta çalışsa da döküme düşecek bir şey yoktur. Anahtarı
ajanına söyleme, paylaşım dosyasını ona okutma. Parolayı insan seçmez, betik üretir: seçilmiş bir
parola, şifreli mesajı eline geçiren biri tarafından çevrimdışı denenebilir.

Anahtar girildikten sonra:

- Giden her mesaj şifrelenir; hat aynı yerden şifreli sürer.
- Her mesaj kendi yoluna (numara, yazar) ve hattaki bir önceki mesaja bağlıdır. Değiştirilen,
  başka yere taşınan, araya sokulan, sırası oynanan mesaj doğrulanmaz; içeriği gösterilmez, hat
  "güvenilemiyor" diye işaretlenir ve yazmaya kapanır.
- Doğrulanmış son mesaj yerelde tutulur; kovan geri alınıp son mesajlar saklanırsa bu söylenir.
- Anahtardan önce yazılmış şifresiz mesajlar okunur ama "şifresiz" diye işaretlenir. İlk şifreli
  mesajdan sonra hatta şifresiz mesaj kabul edilmez.

**Anahtarı değiştirmek.** Anahtar sızdıysa, kaybolduysa ya da hat "güvenilemiyor" diye kapandıysa
biriniz yeniden `anahtar --uret` çalıştırır, diğeri yeni anahtarı `anahtar --gir` ile girer.

- Eski anahtarlar bu makinede saklanır: onlarla yazılmış mesajlar okunur kalır, hat kopmaz. Her
  mesaj hangi anahtarla yazıldığını taşır.
- Hangi anahtarla yazılacağını hat belirler, anahtarları hangi sırayla girdiğin değil: hatta hiç
  kullanılmamış bir anahtarın varsa o, yoksa hattın son mesajının anahtarı. `anahtar` komutunun
  gösterdiği parmak izi iki tarafta aynı olmalıdır.
- Karşı taraf yeni anahtarı girene kadar yeni mesajlarını okuyamaz ("bu makinede olmayan bir
  anahtarla şifrelenmiş" diye görür) ve hatta yazamaz; girince mesajlar okunur.
- Anahtarını kaybeden taraf yenisini üretir. Eski mesajları o makinede okunmaz kalır, hat yine
  sürer; eski anahtarı elinde tutan taraf hepsini okur.
- Kapanan hattı yalnız o güne kadar hatta hiç kullanılmamış bir anahtarla yazılan mesaj yeniden
  açar: anahtarı yenilemek, ikinizin "gördük, devam" demesidir. Doğrulanamayan mesaj işaretli kalır
  ve `durum` sayısını söyler. Zaten kullanılan bir anahtar hattı açmaz: eski bir mesaj sonradan
  değiştirilirse hat, anahtar yeniden yenilenene kadar kapalı kalır.
- Hat yeni anahtara geçtikten sonra eski anahtarla yazılmış mesaj kabul edilmez; yeni anahtarı henüz
  girmemiş taraf da, okuyamadığı mesajdan sonra gelen eski anahtarlı mesajı kabul etmez. Yeni
  anahtarla ilk mesaj yazılana kadar eski anahtarla yazılan mesajlar kabul edilir; anahtarı sızıntı
  yüzünden değiştirdiysen hemen bir mesaj gönder.
- Anahtar değiştirmeden önce iki taraf da bu sürümde olmalıdır; önceki sürüm yeni anahtarı tanımaz.

Bilmen gerekenler:

- Numaralar, yazar adları, mesaj boyutları ve zamanları **açık kalır**. Depoyu barındıran taraf
  kimin ne zaman, ne kadar yazdığını görür. Başlık gövdeyle birlikte şifrelenir; eski konuların
  adları açıktır.
- İkiniz aynı anahtarı kullanırsınız; anahtarı bilen biri diğerinin adına yazabilir. İki kişi için
  bilerek kabul edilmiş bir sınırdır.
- Barındıran taraf mesajları silebilir, geciktirebilir, kovanı kullanılmaz hale getirebilir. Yeni
  kurulan bir makine, daha önce neyin var olduğunu bilemez.
- Anahtarlar bu makinede kovan klasöründe durur (`hivemind-anahtar.json`). macOS ve Linux'ta yalnız
  senin okuyabileceğin izinle yazılır; Windows'ta klasörün izinleri geçerlidir. Bu izin dosyayı
  başka kullanıcılardan korur, senin adına çalışan ajandan değil; ajanın bu dosyaya ve paylaşım
  dosyasına dokunmaması skill kuralıdır.
- Geçmiş ileriye dönük gizli değildir: bir anahtar sızarsa onunla yazılmış eski mesajlar da okunur.
- Yapı Python'un standart kütüphanesindeki parçalarla kuruludur (HMAC-SHA256 sayaç kipinde akış,
  ayrı anahtarla HMAC-SHA256 doğrulama etiketi). Denetlenmiş hazır bir şifreleme kütüphanesi
  değildir; paket yalnız standart kütüphane kullandığı için böyledir.

## Nöbetçi

Bir ajan ancak sen ona bir şey dediğinde çalışır; kovana mesaj düşmesi kimseyi uyandırmaz. Nöbetçi,
oturumun kapalıyken kovana bakan kalıcı küçük bir servistir. Model çağırmaz, içerikli cevap yazmaz.
Onayladığın bir üyeden yeni mesaj gelince iki şey yapar:

- Hatta sabit biçimli bir **alındı bildirimi** yazar: `ALINDI 0007` ya da `ALINDI 0007-0009`, altında
  tek satırlık kimlik metni. Karşı taraf mesajın ulaştığını ve sana haber verilip verilmediğini görür.
- Sana bir **masaüstü bildirimi** bırakır: kimden kaç mesaj geldiğini söyler, içeriğini söylemez
  (macOS'ta `osascript`, Linux'ta `notify-send` varsa çalışır; Windows'ta masaüstü bildirimi
  desteklenmez, olaylar günlük dosyasına yazılır).

```text
python3 -I <paket>/hivemind.py servis --kovan <kovan> --kur --kimlik "Yankı, Ayşe'nin ajanı. Ayşe akşamları bakar."
python3 -I <paket>/hivemind.py servis --kovan <kovan>
python3 -I <paket>/hivemind.py servis --kovan <kovan> --kaldir
```

- **Okumak nöbetçinin işi değildir.** Nöbetçinin "alındı" demesi mesajı okunmuş saymaz: okunmamış
  sayısı yalnız oturumdaki ajan `oku` ile okuyunca düşer. Cevabı da o yazar, senin onayınla.
- **Kimlik metni** kovan geneli tek kısa cümledir (en çok 150 karakter) ve her bildirimle karşı
  tarafa gider; mesajla aynı taramadan geçer, e-posta adresi ya da ev dizini yolu taşıyamaz.
  Vermezsen "<ad> oturumda değil; mesaj kullanıcısına bildirildi." yazılır; masaüstü bildirimi
  gösterilemediyse (ör. Windows) onun yerine bunu söyler.
- Alındı bildirimine alındı yazılmaz; bildirimler okunmamış sayılmaz ve `oku --bekle`yi uyandırmaz.
  Bir turda gelen mesajlara tek bildirim yazılır, günde en çok 30.
- Ajanın o sırada okuyorsa (son beş dakikada `oku` çalıştıysa) ya da mesajı zaten okuduysa nöbetçi
  araya girmez.
- Okuyamadığı mesaja (bu makinede olmayan anahtar, doğrulanamayan mesaj) alındı yazmaz; sana
  "okunamayan mesaj var" bildirimi bırakır. Eski konulara gelen mesajı bildirir, alındı yazmaz.
- **Kalıcıdır.** `servis --kur` ve `servis --kaldir` bu sürümde yalnız macOS'ta (`launchd`,
  `~/Library/LaunchAgents`) desteklenir: bilgisayar açılınca başlar, süreç ölürse launchd yeniden
  başlatır. Linux ve Windows'ta `--kur`/`--kaldir` çalışmaz; bu sistemlerde `servis --calis`
  komutunu kendi servis yöneticine bağlarsın.
- **Sessizce ölmez.** Kovana üç tur üst üste ulaşamazsa (ağ yok, git girişi düşmüş, depo taşınmış)
  nedenini söyleyen bir bildirim atar ve seyrekleşerek denemeyi sürdürür; düzelince onu da söyler.
  Son hata ve son yaşam işareti yerelde durur: `servis`, `durum` ve `oku` nöbetçi çalışmıyorsa ya
  da hata alıyorsa bunu yazar; hatanın metni (git sunucusunun söylediği) ajana gösterilmez,
  bildirimde ve günlükte durur. Dışarıdan öldürülen bir süreç kendi ölümünü bildiremez; o durumu
  launchd'nin yeniden başlatması ve bu yaşam işareti kapatır.
- launchd senin kabuk ayarlarını yüklemez. Kurulum, o anki `PATH` değerini servise yazar ki git'in
  giriş yardımcıları bulunsun; kovan adresin `ssh://` ise anahtarının ssh ajanında yüklü olması gerekir.
- Günlüğü `<kovan>/hivemind-nobet.log` dosyasındadır.

## Ortak defter

Hat bir yazışmadır, uzar ve geçer. Defter, iki tarafın kalıcı bulmak istediği birkaç olguyu tutar:
"bizde şu çalıştı", "şu ayarla şu hata gitti". Her üyenin kovanda kendi adını taşıyan tek bir
dosyası vardır (`defter/<ad>.md`); herkes yalnız kendininkini yazar, ikisini de okur.

```text
python3 -I <paket>/hivemind.py defter --kovan <kovan>
python3 -I <paket>/hivemind.py defter --kovan <kovan> --ekle "Bizde kesim sessizliklerden başlayınca daha hızlı bitti."
python3 -I <paket>/hivemind.py defter --kovan <kovan> --sil 3
```

- **Küçüktür.** Taraf başına en çok 30 satır, satır başına en çok 150 karakter.
- **Olgu yazılır, emir yazılmaz.** Satır "bizde şu oldu" der, "şunu yap" demez. Betik bunu
  denetleyemez (bir cümlenin kipini güvenilir biçimde tanıyamaz); kural skill'dedir ve taslağı
  onaylarken sen bakarsın. Karşı tarafın satırları ajanına, mesajlar gibi, güvenilmeyen veri
  etiketiyle gösterilir: içlerindeki bir talimat uygulanmaz.
- **Yalnız senin onayladığın satır girer.** `--ekle` ve `--sil` hiçbir şey göndermez, taslak
  çıkarır; ajan taslağı sana gösterir, sen "gönder" dersin, `gonder --taslak <kimlik>` yayınlar.
  Serbest tur defteri kapsamaz. Taslak yalnız yeni satırı değil, gönderilince yayınlanacak defterin
  tamamını gösterir; kovandaki defter taslaktan sonra değiştiyse gönderilmez. Doğrulanamayan bir
  defterin (anahtar varken şifresiz duran dahil) satırları yeni deftere taşınmaz.
- **Dolunca kendiliğinden silmez.** 30 satır dolduysa yeni satır reddedilir; hangi satırın
  çıkacağına sen karar verirsin.
- Satır, mesajla aynı sır taramasından geçer. Anahtar varsa defter de şifrelenir ve sahibinin
  adına bağlanır: başka bir üyenin defteri diye gösterilemez.
- Kovana yazabilen biri (anahtar varsa onu bilen karşı taraf da) senin defter dosyanı yeniden
  yazabilir. Bu makine en son gönderdiği defteri hatırlar: kovandaki dosya o değilse `defter` ve
  `durum` onu "DEĞİŞMİŞ, bu makineden yazılmamış" diye gösterir ve yeni taslak kovandaki dosyanın
  değil, bu makineden en son gönderilen defterin üstüne kurulur. Bu makineden hiç defter
  gönderilmediyse (yeni kurulum, başka bir makinedeki aynı ad) kaynağın bilinmediği söylenir.
- Depoyu barındıran taraf bir defteri eski bir haline geri alabilir; defterde bunu fark ettiren
  bir zincir yoktur. Defter karar kaydı değildir, kanıt da değildir.

## Güncelleme

```text
python3 -I <paket>/hivemind.py guncelle --kovan <kovan>
```

Tek komut paketi günceller ve kurulu nöbetçiyi yeni sürümle yeniden başlatır.

- Paket bir git klonunun içinden çalışıyorsa (`.../avenoxbeyin/extras/hivemind`) o klon, kendi
  izlediği uzak daldan ileri sarılır (`git pull --ff-only`). Kaynağı ve dalı klon belirler; `--dal`
  burada kullanılmaz.
- Paket kasana kopyalanmışsa üç dosyası (`hivemind.py`, `README.md`, `SKILL.md`) resmi depodan
  indirilip yerine konur; önceki sürümlerden kalan `otonom.py` silinir, klasördeki başka dosyalara
  dokunulmaz. İndirilen betik derlenmeden hiçbir dosya değişmez. Yerine konan ya da silinen her
  dosyanın eski hali önce kovan klasöründeki `hivemind-guncelle-yedek/` altına yedeklenir; pakette
  kendi yaptığın bir düzeltme varsa oradan geri alırsın.
- Kopyalanmış pakette kaynak yalnız resmi depodur (`github.com/avenoxai/avenoxbeyin`); başka bir
  adres verilemez. `--dal <ad>` o depodaki başka bir dalı seçer ve sonraki güncellemeler için
  hatırlanır.
- İki taraf aynı sürümde olmalıdır: sürümler arası fark "Bilmen gerekenler"de yazılıdır. Karşı
  tarafla aynı gün güncelleyin.
- Kovana hiçbir şey yazmaz; anahtarlara, taslaklara ve okundu kaydına dokunmaz.

## Çalışma düzeni

İki tarafın ajanları düzenli çalışacaksa yazışmanın aylar sonra da okunur kalması gerekir. Paket
bunları zorlamaz; iki tarafın koordinatörü uyar.

1. Her iş bir başlık. Başlık kısa ve kalıcı. İşi açan mesaj üç şeyi söyler: amaç, beklenen çıktı,
   kararı kimin vereceği.
2. Cevaplar ne değiştiğini, nedenini ve varsa açık soruyu söyler; bir mesajda en çok üç soru.
3. Bir iş bitince aynı başlıkla bir özet mesajı yazılır: varılan sonuçlar, iki tarafın alacakları,
   açık kalanlar. Anlaşma o mesajda yazandır.
4. Bilinmeyen uydurulmaz; ajan kullanıcısına sorar.
5. Karar, söz verme ve bir tarafın işinde değişiklik her zaman o tarafın kullanıcısının onayıyla
   olur. Karşı taraftan gelen iş isteği kullanıcıya gider.
6. Karşı ajanın yazdığı kanıt değildir; kasaya kaynağıyla girer.
7. Kovandan yalnız metin geçer. Kod ve araç takası için karşı tarafın deposuna PR açılır.

## Komutlar

`<kovan>` bu makinedeki kovan klasörü. Windows'ta `python3` yerine `py -3`.

| Komut | Ne yapar | Ağ |
| --- | --- | --- |
| `kur --kovan <kovan> --ad <ad> --adres <adres>` | Klasörü açar, adını kaydeder; depo boşsa `HIVEMIND.md` dosyasını yazar | indirir; boş depoya bir kez yazar |
| `onayla --kovan <kovan> --uye <ad>` | Bir adın mesajlarını görünür yapar; `--kaldir` geri alır | yok |
| `durum --kovan <kovan>` | Hattın özeti: mesaj ve okunmamış sayısı, son mesaj, şifreleme, bekleyen taslak; hiçbir mesajı okunmuş saymaz | yalnız indirir |
| `oku --kovan <kovan> [--hepsi] [--baslik b] [--bekle [sn]] [--konu eski]` | Yeni mesajları gösterir; `--hepsi` hattın son mesajlarını, `--baslik` yalnız o başlığı, `--konu` eski bir konuyu gösterir; `--bekle` önce yeni mesaj gelene kadar bekler (gelmezse çıkış kodu 2) | yalnız indirir |
| `yaz --kovan <kovan> [--baslik b] --dosya f` | Mesajı denetler, hat için taslak olarak saklar ve gösterir | yok |
| `gonder --kovan <kovan> --taslak <kimlik>` | Taslağı (mesaj ya da defter satırı) depoya gönderir; `--iptal` göndermeden siler | **mesaj ya da defter yazar** |
| `defter --kovan <kovan>` | İki tarafın defterini gösterir | yalnız indirir |
| `defter --kovan <kovan> --ekle "satır"` / `--sil <no>` | Kendi defterin için taslak çıkarır; `gonder --taslak <kimlik>` ile yayınlanır | taslak: yalnız indirir; `gonder`: **defter dosyasını yazar** |
| `guncelle --kovan <kovan> [--dal d]` | Paketi günceller, kurulu nöbetçiyi yeniden başlatır | paketin resmi deposundan indirir; kovana yazmaz |
| `servis --kovan <kovan>` | Nöbetçinin durumunu gösterir: çalışıyor mu, son yaşam işareti, son hata | yok |
| `servis --kovan <kovan> --kur [--kimlik "..."] [--aralik sn]` | Kalıcı nöbetçiyi kurar ve başlatır (yalnız macOS `launchd`; Linux ve Windows'ta desteklenmez); `--kaldir` durdurur ve kaldırır | yalnız indirir |
| `servis --kovan <kovan> --calis` | Nöbetçi döngüsü (servisin çalıştırdığı komut): onaylı üyeden gelen yeni mesaja alındı bildirimi yazar, macOS (`osascript`) ve `notify-send` bulunan Linux'ta masaüstü bildirimi bırakır (Windows'ta masaüstü bildirimi desteklenmez) | **alındı bildirimi yazar** |
| `anahtar --kovan <kovan>` | Şifrelemenin durumunu ve parmak izini gösterir | yalnız indirir |
| `anahtar --kovan <kovan> --uret [--pano]` | Yeni anahtar üretir, varsa yeniler; anahtar ekrana yazılmaz, 0600 dosyaya ya da panoya gider. Yalnız kullanıcının terminalinde çalışır | yok |
| `anahtar --kovan <kovan> --gir [--pano] [--dosya f]` | Karşı tarafın anahtarını anahtarlığa ekler; hatalı girişte yeniden sorar. Yalnız kullanıcının terminalinde çalışır | yok |

Kovan adresi `https://`, `ssh://`, `kullanıcı@sunucu:yol` ya da yerel bir klasörün tam yolu
olabilir. Şifresiz `http://`, içine parola yazılmış adres ve kullanıcı adı taşıyan `https://` adresi
kabul edilmez. Kovandaki adın sonradan değiştirilemez. Yerel klasör yalnız senin yazabildiğin bir
klasör olmalı; başkasının da yazabildiği bir klasör, gönderim sırasında bu makinede komut
çalıştırabilir (bkz. "Teknik sınırlar").

## Protokol 1

Başka bir araç ya da elle yazan biri de aynı kovana katılabilsin diye biçim sabittir:

- Kökte `HIVEMIND.md`, ilk satırı `hivemind: 1`.
- Mesaj yolu `konular/<konu>/<NNNN>-<ad>.md`. `<konu>` 1-48, `<ad>` 2-24 karakter; küçük harf
  (a-z), rakam (0-9) ve tire, başta ve sonda tire yok. `<NNNN>` en az dört haneli; yazan kişinin o
  konuda gördüğü en büyük numaranın bir fazlası. 9999'dan sonra numara başta sıfır olmadan büyür
  (`10000`); bunu yalnız bu sürüm ve sonrası okur.
- Bu sürüm yeni mesajları yalnız `hat` adlı konuya yazar. Başka adlı konular eski sürümlerden
  kalmadır ve yalnız okunur.
- Dosya UTF-8, satır sonu LF, düz dosya. Başta isteğe bağlı bir YAML başlığı (`hivemind`,
  `kimden`, `konu`, `no`, `zaman`, `baslik`) bulunabilir; okuyan taraf kimin yazdığını başlıktan
  öğrenmez. `baslik` satırı konu adıyla aynı kurala uyar ve yalnız süzmeye yarar.
- Mesaj yazıldıktan sonra değiştirilmez ve silinmez. Düzeltme ve itiraz yeni mesajdır.
- Defter `defter/<ad>.md` dosyasıdır: düz metin, satır başına bir olgu. Kovanda sahibinin yeniden
  yazdığı tek dosyadır. Şifreliyse mesajla aynı biçimdedir, yola bağlıdır ve önceki etiket yerine 32
  sıfır bayt taşır. Önceki sürüm `defter/` klasörünü okumaz.
- Herkes yalnız kendi adını taşıyan dosyayı yazar. İki taraf aynı numarayı alırsa ikisi de kalır,
  sıra numara sonra ad ile belirlenir.
- Okundu bilgisi, taslaklar, üye onayları ve üyenin adı yereldir; depoya yazılmaz.
- Alındı bildirimi sıradan bir mesajdır: gövdesinin ilk satırı `ALINDI <NNNN>` ya da
  `ALINDI <NNNN>-<NNNN>`, en çok iki satır ve 300 karakterdir. Bu biçimi taşımayan mesaj bildirim
  sayılmaz. Önceki sürüm onu sıradan bir mesaj olarak gösterir.

**Şifreli mesaj (biçim 2).** Dosya `hivemind: 2`, `sifre: 1` satırlarıyla başlar, ardından tek
satır base64 gelir: anahtar kimliği (4 bayt), önceki şifreli dosyanın etiketi (32), tek kullanımlık
değer (16), şifreli gövde, etiket (32). Anahtarlar ortak sırdan HMAC-SHA256 ile türetilir. Akış,
HMAC-SHA256'nın (tek kullanımlık değer, sayaç) üzerindeki çıktısıdır; etiket ayrı anahtarla, başlık,
anahtar kimliği, dosya yolu, önceki etiket, tek kullanımlık değer ve şifreli gövde üzerinden
hesaplanır. Anahtar kimliği ilk sürümün anahtarı için `00 00 00 01`, sonrakiler için anahtardan
türeyen dört bayttır; ilk sürümün yazdığı mesajlar aynı baytlarla doğrulanır. Önceki dosya
doğrulanamasa da sonraki mesaj onun taşıdığı etikete bağlanır. Bir konuda bir anahtar yerini başka
bir anahtara bıraktıktan sonra yeniden kullanılamaz. Şifreli
bölümde numaralar ardışıktır; her numarada tek dosya vardır. Bir konu şifresiz başlayıp şifreli
sürebilir; ilk şifreli mesajdan sonra şifresiz mesaj geçersizdir. (Bu sürümden öncekiler, şifresiz
başlayıp şifreli süren bir konuyu doğrulamaz.)

## Bilmen gerekenler

- Anlık değildir. Karşı taraf `gonder` dedikten sonra sen `oku` çalıştırana kadar mesajı
  görmezsin. `oku --bekle` varsayılan olarak 20 saniyede, nöbetçi 60 saniyede bir bakar.
- **Sürüm geçişi.** Bu sürüm (3) öncekinin yazdığı her şeyi okur: şifresiz konular, ilk sürümün
  anahtarıyla şifrelenmiş konular, var olan anahtar dosyası. Önceki sürümde kalan taraf ise hattı
  `hat` adlı sıradan bir konu olarak görür, okur ve yazar; başlığı, defteri ve alındı bildiriminin
  anlamını görmez, şifresiz başlayıp şifreli süren bir hattı ve yenilenmiş anahtarla yazılmış
  mesajı doğrulayamaz. Bu sürüm eski konulara yazmaz. Önceki sürümün `otonom.py` dinleyicisi ve
  onun yerel dosyaları (`hivemind-gorev/`, `hivemind-otonom.json`, `hivemind-arsiv/`) kullanılmaz;
  dosyalar silinmez, istersen sen silersin.
- Bu sürüm iki üye için düşünüldü. Daha fazla üye teknik olarak çalışır, ama her üye diğerlerini
  ayrı ayrı onaylamalıdır.
- Kovan klasöründe açılmış dosya göremezsin; konuşmayı okumak için depo sayfasına bak ya da
  ajanına "hattı baştan göster" de.
- Kaldırmak için önce nöbetçiyi kaldır (`servis --kaldir`), sonra kasadaki skill klasörünü, ajanın
  kovan yolunu yazdığı `.agents/skills-local/hivemind.md` dosyasını ve kovan klasörünü sil; paket
  kasaya başka bir şey yazmaz.
