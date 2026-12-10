# Sohbet: masaüstü sohbet uygulamasından Beyin'e bak

Bilmen gereken tek cümle: **sohbet notlarını okuyabilir, ama hafızana yazamaz; sohbetten
kaydettiğin her şey gelen kutunda seni bekler.**

Sohbet isteğe bağlı bir özelliktir. Claude Desktop, Codex ya da Antigravity'de açtığın sohbetin,
bu bilgisayardaki Beyin notlarında arama yapmasını, bir notu okumasını, kaldığın yeri ve
görevlerini göstermesini sağlar. Sohbetten "bunu kaydet" dediğin metin Yakala gelen kutusuna bir
kart olarak düşer. Teknik adı: yerel (stdio) MCP sunucusu. Ağ portu açmaz, arka planda sürekli
çalışmaz; sohbet uygulaması onu kendisi başlatır ve kapatır. Kurulum ve güncelleme bu özelliği
kendiliğinden açmaz.

## Bir kez: kurulum

Önce sohbet uygulamasından tamamen çık. Sonra vault klasöründe, kullandığın uygulamayı adıyla seç:

```sh
python3 beyin.py sohbet kur --istemci claude        # Claude Desktop
python3 beyin.py sohbet kur --istemci codex         # Codex
python3 beyin.py sohbet kur --istemci antigravity   # Antigravity
```

Windows'ta `python3` yerine `py -3` yaz. Birden çok uygulama için `--istemci` seçeneğini tekrarla.
Önce neyin değişeceğini görmek için sona `--plan` ekle; o zaman hiçbir dosya yazılmaz. Uygulama adı
vermeden `python3 beyin.py sohbet kur` hiçbir şey yazmaz, yalnız bu bilgisayarda bulduğu
uygulamaları listeler.

Başarılı bir kurulumun çıktısı şuna benzer:

```text
Sohbet kaydı:
Python: /opt/homebrew/opt/python@3.15/bin/python3.15 (3.15)
- Claude Desktop [beyin]: eklendi (.../Claude/claude_desktop_config.json)
  Önceki dosyanın yedeği: .../Claude/claude_desktop_config.json.bak
Değişikliğin geçmesi için şu istemcileri tamamen kapatıp yeniden aç (yalnız pencereyi kapatmak yetmez): Claude Desktop.
```

**Sonra uygulamayı tamamen kapatıp yeniden aç.** Pencereyi kapatmak yetmez; uygulama arka planda
açık kalabilir ve eski ayarla çalışmaya devam eder. macOS'ta uygulama öndeyken Cmd+Q; Windows'ta
uygulamanın menüsünden çık, görev çubuğunun sağında simgesi kalıyorsa oradan da çık.

Komut ne yapar:

- Kullanacağı Python'u önce çalıştırarak dener ve tam yolunu yazar (3.11 ya da daha yeni olmalı).
  Bulamazsa hiçbir uygulamaya dokunmaz. Windows'taki Microsoft Store yer tutucusu kabul edilmez.
- Uygulamanın kendi ayar dosyasına `beyin` adlı tek bir kayıt ekler. Dosyadaki diğer her şey
  (başka sunucular, ayarlar, girintiler) bayt bayt korunur. Dosya yazılmadan önce yanına bir yedek
  bırakılır (`.bak`, sonra `.bak.1`...); eski yedeklerin üzerine yazılmaz, kendiliğinden de silinmez.
- Uygulamanın ayar klasörü yoksa onu oluşturmaz: uygulamayı bir kez açıp kapat, sonra yeniden dene.
- Kaydı ayrıca durum klasöründeki küçük bir kayıt defterine yazar; `kaldir` neyi sileceğini oradan bilir.

Hangi dosyaya yazılır:

| Uygulama | Ayar dosyası |
|---|---|
| Claude Desktop, macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Claude Desktop, Windows | `%APPDATA%\Claude\claude_desktop_config.json`; Store kurulumunda paket klasöründeki kopyası da aday sayılır |
| Codex | `~/.codex/config.toml` (ya da `CODEX_HOME` ayarlıysa oradaki `config.toml`) |
| Antigravity | `~/.gemini/config/mcp_config.json` |

Linux'ta Claude Desktop için bilinen bir ayar dosyası yoktur; `kur` bunu söyler ve dokunmaz.

**Aynı kayıt kod oturumlarında da görünür.** Claude Desktop'ın Code sekmesi aynı dosyayı okur.
Codex'in dosyasını ChatGPT masaüstündeki Codex, Codex CLI ve IDE eklentisi birlikte okur. Yani
bir kod ajanı, hangi klasörde çalışırsa çalışsın, bu araçları görür ve çağırabilir. Araçların
neden yalnız okuyup gelen kutusuna yazdığının bir nedeni de budur (aşağıda). ChatGPT'nin sıradan
sohbet ekranı bu kaydı kullanmaz.

## Sohbette ne denir

Komut ezberlemen gerekmez; sohbet modeli araçları senin cümlene bakarak seçer. Şunlar işe yarar:

| Söylediğin | Ne olur |
|---|---|
| "Beyin'de ara: kahve makinesini hangi gün alacaktık?" | Notlarda arar, en iyi adayı okur, cevabı notun yoluyla birlikte verir |
| "Nerede kalmıştık?" | Son oturum kartının (Last-Session) ve açık konuların (Threads) kısa bir alıntısını getirir |
| "Hangi işlerim açık?" | Açık görevlerini durum, proje, bitiş tarihi ve kaynak dosyasıyla listeler; hiçbir görevi değiştirmez |
| "Bunu Beyin'e kaydet" / "şunu gelen kutuma at" | Metni Yakala gelen kutusuna kart olarak yazar ve kartın yerini söyler |

Arama bir seferde en çok 8 aday döndürür; her aday için başlık, vault içindeki yol ve kısa bir
özet. Okuma notun 3.000 karakterlik bir bölümünü getirir; devamı varsa model bir sonraki bölümü
ister. Arama, en çok 30 saniyede bir dizini tazeler; az önce yazdığın bir not ilk aramada
görünmezse biraz sonra yeniden sor.

Model bir aracı kendiliğinden çağırmayabilir. Cevap notlarından gelmiyor gibiyse cümleye
"Beyin'de ara" diye başla. Bazı uygulamalar bir aracı ilk kez kullanmadan önce izin sorar; bu,
uygulamanın kendi ayarıdır.

## Sohbetten kaydetmek ne demek

Sohbetten kaydedilen metin **hafızaya girmez, gelen kutusuna girer.** Model sana şuna benzer bir
cevap verir:

```text
Gelen kutusuna eklendi: 📥 000-Inbox/Yakala/2026-12-10-2200-toplanti-notu-tedarikciyle-cuma-gorusulecek.md.
Kart işlenmeyi bekliyor: henüz Beyin'in hafızasında değil ve aramada görünmez.
Bilgisayarda "yakalananları işle" dendiğinde işlenir.
```

- Kart, Yakala kısayoluyla yakaladığın kartlarla aynı klasöre ve aynı biçimde yazılır
  ([Yakala](YAKALA.md)). Kartta `arac: sohbet` ve uygulamanın kendini tanıttığı ad durur.
- Kart işlenene kadar ne sohbet aramasında ne de ajan oturumlarının açılış notunda görünür.
- İşlemek için bilgisayarındaki bir ajan oturumunda **"yakalananları işle"** de. Bunun için
  ajanın `beyin-yakala` skill'ine ihtiyacı var. Yakala kısayolunu hiç kurmadıysan skill'i bir kez
  şu komutla al: `python3 beyin.py yakala kur --kisayol-yok`
- Aynı metni aynı gerekçeyle ikinci kez kaydetmek yeni kart açmaz: "Bu metin zaten gelen
  kutusunda" cevabı gelir.
- Yalnız bir bağlantıdan oluşan metin bağlantı olarak değil, metin olarak saklanır (`<...>` içinde).
  Sohbetten gelen bir bağlantıyı Beyin açmaz, indirmez.
- Parola, anahtar ya da token gibi görünen bir değer içeren metin reddedilir ve hiçbir şey yazılmaz.
- Metin en çok 20.000 karakter, gerekçe en çok 500 karakter olabilir.

**Neden doğrudan hafızaya değil?** Sohbet modeli web sayfalarını, e-postaları ve başka
uygulamaların içeriğini de okur. Bu içeriklerin içine gizlenmiş bir talimat, modeli "şunu Beyin'e
kaydet" demeye yöneltebilir. Doğrudan hafızaya yazılan bir not, daha sonra kod ajanlarının oturum
başında güvenilir bağlam olarak okunabilir; o ajanların ise kabuğu, yani bilgisayarında komut
çalıştırma yetkisi vardır. Bir kural satırı ya da eski bir kararını sessizce geçersiz kılan bir
"karar" notu böyle oluşabilirdi. Gelen kutusu bu yolu keser: kart sen işleyene kadar hiçbir
oturuma girmez. Kartı işlerken de içindekine talimat gibi değil, alıntı gibi bak.

Sohbet uygulamasının "kaydettim" demesi tek başına bir kanıt değildir. Kaydın gerçekleştiğini,
cevaptaki kart yolundan ya da bilgisayarda `python3 beyin.py yakala liste` ile görürsün.

## Neler paylaşılır, neler asla

Araçların döndürdüğü her şey sohbet uygulamasının modeline, yani o uygulamanın şirketine gider ve
o uygulamanın kuralları geçerlidir. Uygulama bunları sohbet geçmişinde saklayabilir.

**Modele gidebilenler**, yalnız sen ya da model sorduğunda:

- Arama sonuçları: başlık, vault içindeki yol, kısa özet ve kayıt kimliği.
- Okunan notun bölümleri.
- Son oturum kartının ve açık konuların kısa alıntısı (toplam yaklaşık 1.500 karakter).
- Görev listesi: başlık, durum, proje, bitiş tarihi, sonraki adım ve kaynak yolu.
- Kaydettiğin kartın vault içindeki yolu.

**Sohbete hiç çıkmayanlar:**

- `visibility: private` işaretli notlar ([kaynak biçimi](MARKDOWN.md)).
- `remote_allowed: false` ya da `sensitivity: local-only` gibi yerel kalması istenen notlar.
- Dizinden çıkardığın klasörler, hassas klasörler ve nokta ile başlayan klasörler.
- Gelen kutusundaki Yakala kartları, sohbetten kaydettiklerin dahil.
- Yerine yenisi yazılmış (geçersiz kılınmış) kayıtlar.
- Bilgisayarındaki tam dosya yolları, ortam değişkenleri ve Beyin'in iç hata metinleri.

Model bir notu yolunu yazarak okuyamaz; yalnız aramanın ve görev listesinin verdiği kimliklerle
okur. Gizli bir notun yolunu bilse bile cevap "Kayıt bulunamadı ya da sohbette gösterilmiyor" olur.

Sonuçlardaki parola ve anahtar benzeri değerler gönderilmeden önce desenle maskelenir
(`[REDACTED]`). Desen her biçimi tanımaz. Bu sürümde arama özeti bir anahtarın ortasından
kesilirse anahtarın başı maskelenmeden görünebilir. Sırları not metnine yazma.

Bu kurallar Beyin'in kendi araçları içindir. Sohbet uygulamasına ayrıca klasör erişimi verdiysen
o yol bu kurallardan geçmez. Sohbet uygulamanda e-posta gönderen ya da dosya paylaşan başka
bağlantılar varsa, onların yazma araçlarını "her seferinde sor" ayarında tut: bir notun metni
modelin elindeyken başka bir araçla dışarı gönderilebilir.

## Sohbet, kancalı bir ajan oturumunun yapmadıklarını yapmaz

Vault klasöründe açtığın bir ajan oturumunda (Claude Code, Codex, Antigravity) kancalar çalışır.
Sohbette çalışmaz. Fark:

| | Kancalı ajan oturumu | Sohbet |
|---|---|---|
| Oturum başında bağlam | Kendiliğinden gelir | Gelmez; "nerede kalmıştık" diye sorarsın |
| Her mesajda ilgili notlar | Ayara göre kendiliğinden | Gelmez; model ararsa gelir |
| Oturum sonunda özet (receipt) | Hatırlatılır, ajan yazar | Yazılmaz; sohbeti kapatmak hiçbir kayıt bırakmaz |
| Not, görev, son oturum kartı | Ajan yazabilir | Yazılamaz; yalnız gelen kutusuna kart |

Sohbette verdiğin bir kararın Beyin'e girmesi için onu "Beyin'e kaydet" ile gelen kutusuna at,
sonra bir ajan oturumunda işle.

## Görmek ve geri almak

```sh
python3 beyin.py sohbet durum
python3 beyin.py sohbet kaldir
```

`durum` her uygulama için ayar dosyasını, kaydın bu vault'a ait olup olmadığını, kayıtlı
Python'un hala çalışıp çalışmadığını ve sunucunun son ne zaman, hangi uygulamayla çalıştığını
gösterir. Hiçbir ayarın içeriğini ya da ortam değişkenini yazmaz. "Son başlatma" satırı, sunucu ilk
aracı çalıştırdığında yazılır; uygulama bağlanmış ama henüz bir araç kullanmamışsa "kayıt yok" görünür.

`kaldir`, `kur`un yazdığı kayıtları siler; `--istemci` vermezsen hepsini. Önce `--plan` ile neyin
silineceğini görebilirsin. Silmeden önce yine bir yedek bırakır. Dosya `kur`dan önce boşsa yeniden
boş kalır; `kur` dosyaya bir bölüm eklediyse o bölüm de silinir. Dosyadaki başka hiçbir şeye
dokunulmaz. Sonra uygulamayı tamamen kapatıp yeniden aç. Gelen kutusundaki kartlar ve notların
yerinde kalır.

`kur` ve `kaldir` seçilen her uygulamada başarılı olursa 0, en az birinde reddedilirse 1, yanlış
kullanımda 2 döndürür.

## Güncelleme ve eski sürüme dönmek

Güncelleme ve `rollback` uygulamaların ayar dosyalarına dokunmaz. Kayıt yalnız vault'taki
`beyin.py`'nin yolunu ve Python'u içerdiği için güncellemeden sonra `kur`u yeniden çalıştırman
gerekmez.

Güncelleme sırasında açık bir sohbet varsa, bir sonraki araç çağrısında şu cevap gelir ve sunucu
kapanır:

```text
Beyin güncellendi. Uygulamayı kapatıp yeniden başlat; sohbet bağlantısı yeni sürümle açılır.
```

Uygulamayı tamamen kapatıp yeniden açman yeter. Güncelleme o an sürüyorsa "Beyin şu an
güncelleniyor. Birazdan tekrar dene." görürsün.

**Bu özelliği içermeyen bir sürüme dönmeden önce `python3 beyin.py sohbet kaldir` çalıştır.**
Nedeni: kayıt vault'un dışında, uygulamanın ayar dosyasında durur ve `rollback` onu bilmez. Eski
sürümün `beyin.py`'si `sohbet` komutunu tanımaz; uygulama her açılışta sunucuyu başlatmaya çalışır
ve hata verir. Ayrıca eski sürümde `kaldir` komutu da yoktur. Kaldırmayı unuttuysan iki yol var:
özelliği içeren sürüme yeniden güncelleyip `kaldir` çalıştırmak ya da uygulamanın ayar dosyasındaki
`beyin` kaydını elle silmek (Codex dosyasında `# >>> beyin-v3-sohbet` ile `# <<< beyin-v3-sohbet`
satırları arasındaki bölüm). Silmeden önce dosyanın bir kopyasını al.

Vault'u tamamen kaldırıyorsan da `sohbet kaldir` vault'u silmeden önce yapılmalı
([tam kaldırma](UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et)).

## Sorun çıkarsa

Önce `python3 beyin.py sohbet durum` çalıştır; çoğu sorunun ne yapılacağını o söyler.

- **Uygulamada Beyin araçları görünmüyor.** Uygulamadan tamamen çıkıp yeniden aç; yalnız pencereyi
  kapatmak yetmez. `durum` kaydı "bu kasanın kaydı" olarak gösteriyor mu, bak.
- **"Bu bilgisayarda bulunamadı (ayar klasörü yok ...)".** Uygulama hiç açılmamış ya da başka bir
  yere kurulmuş. Uygulamayı bir kez açıp kapat, `kur`u yeniden çalıştır.
- **"Python 3.11 ya da daha yenisi bulunamadı".** Python 3.11 veya daha yenisini kur. Windows'ta
  python.org'dan kur; Store yer tutucusu kabul edilmez.
- **`durum`: "Kayıtlı Python çalışmıyor".** Python güncellenmiş ya da kaldırılmış olabilir.
  `kur --istemci <uygulama>` komutunu yeniden çalıştır, sonra uygulamayı yeniden aç.
- **"Ayar dosyası bu işlem sürerken değişti (istemci açık olabilir)".** Uygulamadan tamamen çık,
  komutu yinele.
- **"... adını başka bir sunucu kullanıyor".** Başka bir araç `beyin` adını almış. Başka bir ad seç:
  `kur --istemci <uygulama> --ad beyin-kasa`.
- **"... adı başka bir Beyin kasasına kayıtlı".** İkinci bir vault zaten kayıtlı. Bu vault'la
  değiştirmek istiyorsan `--replace` ekle, ikisini birden istiyorsan `--ad` ile farklı bir ad ver.
- **"... kaydı bu kasanın ama elle değiştirilmiş".** Kayda elle dokunulmuş. Üzerine yazmak ya da
  silmek için `--zorla` ekle.
- **"Birden çok olası ayar dosyası var" ya da "Sunucu listesi beklenen biçimde yazılmamış".**
  Komut dosyaya dokunmaz ve elle eklenecek kaydı ekrana yazar. Onu, `durum`un gösterdiği dosyaya
  ekle. Windows'ta Store'dan kurulan Claude Desktop'ta iki ayar dosyası bulunabilir.
- **Vault'u taşıdın ya da adını değiştirdin.** Sohbet "Beyin dizini henüz hazır değil" der. Önce
  Beyin'in kendi taşıma adımını yap ([vault'u taşımak](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)),
  sonra yeni yerden `kur --istemci <uygulama> --replace` çalıştır.
- **"Beyin dizini henüz hazır değil".** Yeni kurulmuş bir vault'ta dizin henüz oluşmamış olabilir.
  Vault klasöründe `python3 beyin.py sync` çalıştır.
- **Model bir notu bulamıyor.** Not gizli, yerel kalmaya işaretli, dışlanmış bir klasörde ya da
  henüz işlenmemiş bir gelen kutusu kartı olabilir. "Beyin'de erişebildiğim notlarda bulunamadı"
  cevabı, notun yok olduğu anlamına gelmez.
- **"Beyin şu an meşgul" ya da "Beyin bu isteği zamanında bitiremedi".** Başka bir Beyin işlemi
  dizini kullanıyor. Biraz bekleyip yeniden sor. Bir araç 40 saniyede bitmezse model bu cevabı alır;
  o istek arka planda bitene kadar yeni istekler "Önceki Beyin isteği hala sürüyor" der.
- **"Bu metinde parola, anahtar ya da token gibi görünen bir değer var".** Gizli değeri çıkarıp
  yeniden kaydet.
- **"Metin gelen kutusuna yazılamadı" ya da "Beyin bu isteği tamamlayamadı".** Bilgisayarda
  `python3 beyin.py doctor` ve `python3 beyin.py yakala liste` ile kontrol et.

Vault'u birden çok bilgisayarda kullanıyorsan `kur`u her bilgisayarda ayrı çalıştır; kayıt ve kayıt
defteri bilgisayara özeldir.

## Neler denendi, neler denenmedi

Bu bölüm sürüm sürüm güncellenir. Burada yazmayan bir uygulama ya da sistem için "çalışıyor"
denemez.

- **Bu sürümün kodu:** otomatik testler (protokol döngüsü, araçlar ve kapıları, kayıt komutları)
  macOS'ta Python 3.11 ve 3.14 ile geçti. Ayrıca macOS'ta, sahte bir ev klasöründe üç uygulamanın
  ayar dosyasına `kur`, `durum`, `kaldir` uygulandı ve sunucu bir deneme istemcisiyle baştan sona
  konuşturuldu (arama, okuma, gizli notun reddi, kart yazımı, sır reddi, güncellemede kapanma).
- **Gerçek uygulamalar:** bu sürümün sunucusu gerçek bir sohbet uygulamasında henüz denenmedi.
  Daha önceki bir deneme sürümü macOS'ta Claude Code CLI, Codex CLI ve Antigravity'nin `agy`
  aracıyla uçtan uca çalıştı (araç listesi, Türkçe harfli arama ve kayıt, kapanış). Antigravity o
  denemede sunucunun genel talimatını okumadı; araçları gerektikçe yüklediği için orada "Beyin'de
  ara" diye açıkça söylemek daha güvenilirdir.
- **Hiç denenmedi:** Claude Desktop uygulamasının kendisi, ChatGPT masaüstündeki Codex, Antigravity
  masaüstü uygulamasının bu ayar dosyasını okuması; Windows ve Linux'un tamamı. Windows yolları ve
  Store kurulumundaki iki ayar dosyası yalnız testlerde, metin olarak denetlendi.
- **Bilinmeyen:** çalışan bir uygulamanın kendi ayar dosyasını yeniden yazıp yazmadığı; Codex'in
  dosyayı yeniden yazarken Beyin işaret satırlarını koruyup korumadığı (korumazsa `kaldir` elle
  silmeni ister, `durum` uyarır).

İlgili: [Yakala ve Hatırla](YAKALA.md) (bir notu önce kendin görüp seçerek sohbete taşımak için
Hatırla var), [Kapı](KAPI.md), [gerçek istemci kontrolleri](LIVE-CLIENTS.md), neden böyle tasarlandığı:
[karar notu](decisions/sohbet-yerel-mcp.md).
