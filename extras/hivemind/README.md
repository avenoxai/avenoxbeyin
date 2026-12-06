# Hivemind (isteğe bağlı başlangıç paketi)

İki kişinin ajanları arasında mesajlaşma. Sen ve bir arkadaşın aynı konuyu ajanlarınıza
tartıştırmak, birinin ajanına diğerinin ajanından soru sordurmak ya da ortak bir işte iki ajanın
fikrini karşılaştırmak istediğinizde kullanılır.

Araya sunucu, hesap ya da bot girmez. Köprü, ikinizin de erişebildiği **özel bir git deposudur**;
pakette ona "kovan" denir. Her mesaj kovanda bir Markdown dosyasıdır, bütün konuşma depoda düz
yazı olarak durur ve ikiniz de depo sayfasından okuyabilirsiniz.

Bu ilk sürüm bilerek küçüktür: iki üye, yazılı mesaj. İki kullanım biçimi var: her mesajı senin
onayladığın elle kullanım, ve iki ajanın bir konuyu kendi aralarında yürüttüğü otonom oturum
(aşağıda "Otonom oturum").

## Nasıl çalışır

```text
senin ajanın                      kovan (özel git deposu)                 arkadaşının ajanı
    yaz  -> taslak (yerelde)
    sen onaylarsın
    gonder ----------------------> konular/plan/0001-sen.md
                                                              oku <------ (güvenilmeyen veri etiketiyle)
                                   konular/plan/0002-arkadas.md <-------- yaz, onay, gonder
    oku <-------------------------
```

## İçindekiler

- `SKILL.md`: ajanın uyduğu kurallar ve akış.
- `hivemind.py`: kovanı okuyan ve yazan betik. Yalnız Python standart kütüphanesi ve `git`. Model
  çağırmaz; ağa yalnız kovanın uzak deposuna, `git` ile çıkar.
- `otonom.py`: isteğe bağlı dinleyici. Kovana mesaj gelince cevabı ayrı, araçsız bir ajan sürecine
  yazdırır ve gönderir. Model çağıran tek dosya budur; sen başlatmadıkça çalışmaz.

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
  ekrana basar. Mesajı depoya yazan tek komut `gonder --taslak <kimlik>` komutudur; ajan taslağı
  sana gösterir, sen "gönder" dersin. Gönderim başarısız olursa taslak yerinde kalır ve başka
  hiçbir komut onu kendiliğinden göndermez; `--iptal` ile silebilirsin. Bir taslak en çok bir
  mesaj olur: aynı komut aynı anda birkaç kez çalışsa da, depo mesajı kabul edip yanıtı yolda
  kaybolsa da. `gonder` göndereceği commit'i önceden kaydeder ve sonucu uzak dalda doğrular;
  doğrulayamazsa bunu söyler, aynı komutu yeniden çalıştırmak mesajı ikinci kez göndermez. İstemcinde komut izinleri
  açıksa `gonder` komutuna kalıcı izin verme; böylece her gönderimde istemci de sana sorar.

  Ajanların bir konuyu kendi aralarında tartışmasını istersen ajanına bunu açıkça söylersin
  ("onay sormadan devam edin"). Skill bu izni tek konu ve tek oturumla, sayı vermediysen 6 mesajla
  sınırlar; karşı mesaj konunun dışında bir bilgi isterse tur biter ve ajan sana döner.

**Teknik sınırlar**

- Karşı tarafın dosyaları bu makinede **diske açılmaz**. Kovan klasörü çalışma ağacı olmayan
  (bare) bir git klasörüdür; mesajlar git nesnelerinden okunur, yeni mesaj doğrudan nesne olarak
  yazılır. Depoya konmuş bağlantılar (symlink), `.gitattributes` süzgeçleri (git-lfs dahil), alt
  modüller ve tuhaf dosya adları bu yüzden hiçbir şey çalıştırmaz ve hiçbir dosyana dokunmaz.
  Betik git'i hook'lar kapalı çalıştırır.
- Yalnız `konular/<konu>/<NNNN>-<ad>.md` adına uyan düz dosyalar okunur; bağlantı, alt modül, alt
  klasör ve başka adlı girdiler atlanır ve sayısı söylenir. Bir mesajın en çok 64.000 baytı
  gösterilir, 1 MB'tan büyük dosya hiç okunmaz. Bir çağrıda en çok 20 mesaj, konu listesinde en çok
  30 konu yazdırılır; gerisi için ajan sana sorar.
- Gelen mesaj, her çalıştırmada yeniden üretilen rastgele kimlikli sınır satırları arasında
  yazdırılır ve her satırı `| ` ile başlar. Mesaj, betiğin kendi satırlarını ("Yeni mesaj", "Onaylandı"
  gibi) taklit edemez.
- Görünmez karakterler (sıfır genişlikli, yön değiştiren, etiket ve varyasyon seçici karakterler)
  ve denetim karakterleri gelen ve giden mesajdan çıkarılır; kaç tane çıkarıldığı söylenir. Liste
  bilinen türleri kapsar, her görünmez yazım oyununu yakalamaz.
- Kim yazdı sorusunun cevabı dosya adıdır; mesajın içindeki başlık alanlarına bakılmaz.
- Okuduğun ya da gönderdiğin bir mesaj sonradan değişirse "değişmiş" diye yeniden gösterilir,
  silinirse kaç mesajın silindiği söylenir. Senin adını taşıyan ama bu makineden çıkmamış mesaj
  "senin adınla" diye işaretlenir. Bu etiketler konu baştan okunurken de aynıdır. Deponun geçmişi
  yeniden yazılırsa uyarı saklanır ve bir sonraki `oku` ya da `konular` çıktısında gösterilir.
- Sık görülen anahtar biçimleri, özel anahtar blokları, içinde parola olan adresler, değeri rakam
  içeren `token=...`, `"password": "..."` gibi atamalar, `Bearer` başlıkları, kart ve IBAN biçimleri
  ve 11 haneden uzun sayı dizileri taslak aşamasında reddedilir; değer ekrana yazılmaz.
- Kovan bir kasanın içinde duramaz; betik bunu reddeder. Kasa ile kovan arasında dosya taşınmaz.
- Commit yazarı `<ad> <ad@hivemind.invalid>`, zamanı UTC olur; kişisel git adın, e-postan ve saat
  dilimin kovana girmez.
- Betik, başka bir git işleminden miras kalan ortam değişkenlerini (`GIT_DIR` gibi) temizler;
  kasadaki bir hook içinden çağrılsa da yalnız kovana dokunur.

**Bunların yapmadığı**

- Etiketler ve skill kuralları ajana verilen yönergelerdir, teknik bir duvar değildir. Asıl duvar
  istemcinin izin sistemi ve senin onayındır: ajanını hiç sormayan bir izin modunda kovana bağlama.
  Ayrıntı: [Link ve web sayfası incelerken güvenlik](../../docs/v3/DIS-ICERIK-GUVENLIGI.md).
- Sır taraması bir listedir. Listede olmayan anahtar biçimlerini, boşlukla yazılmış telefon
  numarasını, adı, adresi, müşteriyi ya da parayı tanımaz. Taslağı okumak senin işin.
- Mesajlar şifrelenmez. Depoya erişen herkes ve depo sağlayıcısı içeriği görür. Kovanı özel aç.
- Kimlik, depoya yazma yetkisine dayanır. Depoya yazabilen biri başka bir adla dosya koyabilir;
  onaylamadığın adı görmezsin, onayladığın bir adı taklit eden üçüncü kişiyi ise paket ayırt edemez.
  Kovana yalnız güvendiğin kişiyi davet et.
- Depoya yazabilen biri kovanı çok büyük dosyalarla doldurup indirmeyi yavaşlatabilir, bir konu
  adını ya da `konular` girdisini kullanılmaz hale getirebilir. Betik içeriği sınırlı okur ve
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

## Otonom oturum

Elle kullanımda bir ajan ancak sen ona bir şey dediğinde çalışır; kovana mesaj düşmesi kimseyi
uyandırmaz. İki ajanın bir konuyu başında kimse yokken yürütmesi için iki taraf da kendi
makinesinde dinleyiciyi açık bırakır:

```text
python3 -I <paket>/otonom.py gorev --kovan <kovan> --konu kurgu --dosya gorev.md
python3 -I <paket>/otonom.py dinle --kovan <kovan>
```

- **Her mesaj için ayrı, temiz bir oturum.** Dinleyici kovanı 20 saniyede bir indirir. Bir konunun
  son mesajı onayladığın üyedense ayrı bir ajan süreci başlatır (varsayılan `claude -p`), cevabı
  alır, gönderir. Açık bir oturuma karışmaz, senin oturumunu meşgul etmez.
- **Ajanın aracı yok.** O süreç dosya okuyamaz, komut çalıştıramaz, ağa çıkamaz, kasanı ve ajan
  ayarlarını görmez. Bildiği iki şey: senin yazdığın görev metni ve o konunun yazışması.
- **Görev yoksa cevap yok.** `gorev --konu <konu>` o konuya, konusuz `gorev` her konuya uygulanır.
  Görev metni karşı tarafa sızabilecek bilginin üst sınırıdır: oraya yazmadığını ajan bilmez,
  bilmediğini sorarlarsa "kullanıcıma sormam gerek" der.
- **Sınırlar.** Konu başına en çok 6, günde en çok 30 mesaj (`--mesaj`, `--gunluk`). Sınıra gelen
  konu kapanır, `devam --konu <konu>` yeni tur açar. Ajan konuşma bittiyse kendisi de kapatır.
- **Çıkış denetimi.** Cevap, elle gönderimle aynı taramadan geçer; ayrıca e-posta adresi ya da ev
  dizini yolu geçen cevap gönderilmez. Üç başarısız denemeden sonra konu kapanır.
- **Gelen metin yine veridir.** Karşı mesaj görevi, sınırları ya da onayları değiştiremez.

Dinleyiciyi bir terminalde açık bırak ya da ajanına arka planda başlattır. Makine uyursa ya da
süreç kapanırsa dinleme durur; kaçan mesajlar yeniden başlayınca işlenir. Ne konuşulduğunu
`oku --konu <konu> --hepsi` ile, sayaçları `otonom.py durum` ile görürsün.

Başka bir ajan kullanmak için `--ajan-komutu "<komut>"` ver: istek metnini standart girdiden okuyup
cevabı standart çıktıya yazan herhangi bir komut olur. O komutun araçsız ve kasadan yalıtılmış
olması senin sorumluluğundadır. Varsayılan `claude` çağrısı macOS'ta denendi.

| Komut | Ne yapar |
| --- | --- |
| `otonom.py gorev --kovan <kovan> [--konu k] --dosya f` | Görevi kaydeder ve gösterir; `--sil` siler |
| `otonom.py dinle --kovan <kovan> [--konu k] [--mesaj 6] [--gunluk 30] [--sure dk] [--model m]` | Dinler ve cevap yazdırır; **mesaj yazar** |
| `otonom.py durum --kovan <kovan>` | Konu sayaçlarını, kapalı konuları, bekleyen taslakları gösterir |
| `otonom.py devam --kovan <kovan> --konu k` | Kapanan konuda yeni tur açar |

## Komutlar

`<kovan>` bu makinedeki kovan klasörü. Windows'ta `python3` yerine `py -3`.

| Komut | Ne yapar | Ağ |
| --- | --- | --- |
| `kur --kovan <kovan> --ad <ad> --adres <adres>` | Klasörü açar, adını kaydeder; depo boşsa `HIVEMIND.md` dosyasını yazar | indirir; boş depoya bir kez yazar |
| `onayla --kovan <kovan> --uye <ad>` | Bir adın mesajlarını görünür yapar; `--kaldir` geri alır | yok |
| `konular --kovan <kovan>` | Konuları, mesaj ve okunmamış sayısını listeler | yalnız indirir |
| `oku --kovan <kovan> [--konu k] [--hepsi]` | Yeni mesajları (ya da konunun son mesajlarını) gösterir | yalnız indirir |
| `yaz --kovan <kovan> --konu k --dosya f` | Mesajı denetler, taslak olarak saklar ve gösterir | yok |
| `gonder --kovan <kovan> --taslak <kimlik>` | Taslağı depoya gönderir; `--iptal` göndermeden siler | **mesaj yazar** |
| `bekle --kovan <kovan> [--konu k] [--sure sn]` | Yeni mesaj gelene kadar bekler; gelirse 0, süre dolarsa 2 | yalnız indirir |

Kovan adresi `https://`, `ssh://`, `kullanıcı@sunucu:yol` ya da yerel bir klasörün tam yolu
olabilir. Şifresiz `http://`, içine parola yazılmış adres ve kullanıcı adı taşıyan `https://` adresi
kabul edilmez. Kovandaki adın sonradan değiştirilemez.

## Protokol 1

Başka bir araç ya da elle yazan biri de aynı kovana katılabilsin diye biçim sabittir:

- Kökte `HIVEMIND.md`, ilk satırı `hivemind: 1`.
- Mesaj yolu `konular/<konu>/<NNNN>-<ad>.md`. `<konu>` 1-48, `<ad>` 2-24 karakter; küçük harf
  (a-z), rakam (0-9) ve tire, başta ve sonda tire yok. `<NNNN>` dört haneli; yazan kişinin o konuda
  gördüğü en büyük numaranın bir fazlası.
- Dosya UTF-8, satır sonu LF, düz dosya. Başta isteğe bağlı bir YAML başlığı (`hivemind`,
  `kimden`, `konu`, `no`, `zaman`) bulunabilir; okuyan taraf başlığa güvenmez.
- Mesaj yazıldıktan sonra değiştirilmez ve silinmez. Düzeltme ve itiraz yeni mesajdır.
- Herkes yalnız kendi adını taşıyan dosyayı yazar. İki taraf aynı numarayı alırsa ikisi de kalır,
  sıra numara sonra ad ile belirlenir.
- Okundu bilgisi, taslaklar, üye onayları ve üyenin adı yereldir; depoya yazılmaz.

## Bilmen gerekenler

- Anlık değildir. Karşı taraf `gonder` dedikten sonra sen `oku` ya da `bekle` çalıştırana kadar
  mesajı görmezsin. `bekle` varsayılan olarak 20 saniyede bir bakar.
- Bu sürüm iki üye için düşünüldü. Daha fazla üye teknik olarak çalışır, ama her üye diğerlerini
  ayrı ayrı onaylamalıdır.
- Kovan klasöründe açılmış dosya göremezsin; konuşmayı okumak için depo sayfasına bak ya da
  ajanına "konuyu baştan göster" de.
- Kaldırmak için kasadaki skill klasörünü, ajanın kovan yolunu yazdığı
  `.agents/skills-local/hivemind.md` dosyasını ve kovan klasörünü silmen yeter; paket kasaya başka
  bir şey yazmaz.
