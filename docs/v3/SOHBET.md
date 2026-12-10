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
Önce neyin değişeceğini görmek için sona `--plan` ekle; o zaman hiçbir dosya, klasör ya da kayıt
yazılmaz. Uygulama adı vermeden `python3 beyin.py sohbet kur` hiçbir şey yazmaz, yalnız bu
bilgisayarda bulduğu uygulamaları listeler.

Başarılı bir kurulumun çıktısı şuna benzer:

```text
Sohbet kaydı:
Python: /opt/homebrew/bin/python3.15 (3.15)
- Claude Desktop [beyin]: eklendi [yakala açık] (.../Claude/claude_desktop_config.json)
  Önceki dosyanın yedeği: .../Claude/claude_desktop_config.json.bak
- Codex [beyin]: eklendi [salt okunur, yakala kapalı] (.../.codex/config.toml)
  Önceki dosyanın yedeği: .../.codex/config.toml.bak
Değişikliğin geçmesi için şu istemcileri tamamen kapatıp yeniden aç (yalnız pencereyi kapatmak yetmez): Claude Desktop, Codex.
Claude Desktop kaydı uygulamanın Code sekmesindeki kod oturumlarında da görünür.
Codex kaydı ChatGPT masaüstü uygulaması, Codex CLI ve IDE eklentisinde de görünür; yakala orada varsayılan olarak kapalıdır (açmak için --yakala).
Geri almak için: beyin.py sohbet kaldir
```

**Sonra uygulamayı tamamen kapatıp yeniden aç.** Pencereyi kapatmak yetmez; uygulama arka planda
açık kalabilir ve eski ayarla çalışmaya devam eder. macOS'ta uygulama öndeyken Cmd+Q; Windows'ta
uygulamanın menüsünden çık, görev çubuğunun sağında simgesi kalıyorsa oradan da çık.

### Yakala açık ya da salt okunur

Kayıt iki biçimde yapılabilir ve çıktı hangisinin yazıldığını köşeli parantezde söyler:

- **Yakala açık:** dört okuma aracı ve gelen kutusuna kaydetme. Claude Desktop ve Antigravity
  için varsayılan.
- **Salt okunur, yakala kapalı:** yalnız dört okuma aracı; kaydetme aracı uygulamaya hiç
  gösterilmez, sunucunun talimatları da ondan söz etmez. Codex için varsayılan, çünkü Codex'in
  ayar dosyasını kod ajanları da okur.

Değiştirmek için `kur`u aynı uygulamayla, seçenekle yeniden çalıştır:

```sh
python3 beyin.py sohbet kur --istemci codex --yakala          # Codex'te kaydetmeyi aç
python3 beyin.py sohbet kur --istemci claude --salt-okunur    # Claude Desktop'ı salt okunur yap
```

Seçeneksiz yeniden çalıştırılan `kur`, bu sürümün kayıt defterine yazılmış seçimi korur. Codex'te
kaydetme yalnız o çalıştırmada `--yakala` verildiyse ya da bu sürümün kayıt defteri bu seçimi
tutuyorsa açılır; böyle bir kayıt yoksa Codex salt okunur kaydedilir.

### Komut ne yapar

- Python'u önce çalıştırarak dener (3.11 ya da daha yeni olmalı). Çalışan Python'u, mümkünse
  senin yazacağın adla (`python3.15` gibi PATH'teki ad) kaydeder. Bulamazsa hiçbir uygulamaya
  dokunmaz. Windows'taki Microsoft Store yer tutucusu kabul edilmez.
- Uygulamanın kendi ayar dosyasına `beyin` adlı tek bir kayıt ekler. Dosyadaki diğer her şey
  (başka sunucular, ayarlar, girintiler) bayt bayt korunur. Dosya değişmeden önce yanına bir yedek
  bırakılır (`.bak`, sonra `.bak.1`...); eski yedeklerin üzerine yazılmaz, aynısı zaten varsa yenisi
  açılmaz, yedekler kendiliğinden silinmez.
- Ayar dosyası yoksa ama uygulamanın ayar klasörü varsa dosyayı oluşturur; oluşturma yarıda
  kalırsa yarım dosyayı kendisi siler. Ayar klasörü yoksa onu oluşturmaz: uygulamayı bir kez açıp
  kapat, sonra yeniden dene.
- Başka bir adı daha olan (sabit bağlantılı) bir ayar dosyasına dokunmaz; elle eklenecek kaydı
  ekrana yazar.
- Aynı ayar dosyasını aynı anda iki Beyin komutu değiştirmesin diye, kullanıcıya özel bir
  klasörde küçük kilit dosyaları tutar (macOS'ta `~/Library/Application Support/beyin-v3/sohbet-kilit/`).
  Bu klasör `kaldir`dan sonra da kalır.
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
yalnız okuyup en fazla gelen kutusuna yazmasının ve Codex'in salt okunur kaydedilmesinin nedeni
budur. ChatGPT'nin sıradan sohbet ekranı bu kaydı kullanmaz.

## Sohbette ne denir

Komut ezberlemen gerekmez; sohbet modeli araçları senin cümlene bakarak seçer. Şunlar işe yarar:

| Söylediğin | Ne olur |
|---|---|
| "Beyin'de ara: kahve makinesini hangi gün alacaktık?" | Notlarda arar, en iyi adayı okur, cevabı notun yoluyla birlikte verir |
| "Nerede kalmıştık?" | Son oturum kartının (Last-Session) en yeni kaydını ve açık konuları (Threads) kısaca getirir |
| "Hangi işlerim açık?" | Açık görevlerini durum, proje, bitiş tarihi ve kaynak dosyasıyla listeler; hiçbir görevi değiştirmez |
| "Bunu Beyin'e kaydet" / "şunu gelen kutuma at" | Metni Yakala gelen kutusuna kart olarak yazar ve kartın yerini söyler (yalnız yakala açık kayıtta) |

Arama bir seferde en çok 8 aday döndürür; model daha fazlasını isterse sayı 8'e indirilir. Her
aday için başlık, vault içindeki yol, kısa bir özet ve bir tutamak gelir. Tutamak, modelin bir
sonraki adımda o notu okuması için verilen kısa bir anahtardır; notun iç kimliğini taşımaz ve
yalnız o an sohbette gösterilebilen bir notu açar. Okuma notun 3.000 karakterlik bir bölümünü
getirir; devamı varsa model bir sonraki bölümü ister. Modelden, kaynağı bağlantı olarak değil düz
metin olarak (`knowledge/kahve-makinesi-karari.md` gibi) yazması istenir. Arama, en çok 30 saniyede
bir dizini tazeler; az önce yazdığın bir not ilk aramada görünmezse biraz sonra yeniden sor.

Model bir aracı kendiliğinden çağırmayabilir ya da kaynağı yazmayı atlayabilir. Cevap notlarından
gelmiyor gibiyse cümleye "Beyin'de ara" diye başla, kaynağı görmek istiyorsan sor. Bazı uygulamalar
bir aracı ilk kez kullanmadan önce izin sorar; bu, uygulamanın kendi ayarıdır.

## Sohbetten kaydetmek ne demek

Sohbetten kaydedilen metin **hafızaya girmez, gelen kutusuna girer.** Model sana şuna benzer bir
cevap verir:

```text
Gelen kutusuna eklendi. Konum (aynen kopyala): 📥 000-Inbox/Yakala/2026-12-10-2306-sohbetten-yakalanan-metin.md.
Kart gelen kutusunda işlenmeyi bekliyor: henüz Beyin hafızasında değil ve aramada görünmez.
Konumu kullanıcıya aynen, karakter değiştirmeden ver. Bilgisayarda "yakalananları işle" dendiğinde işlenir.
```

- Kart, Yakala kısayoluyla yakaladığın kartlarla aynı klasöre yazılır ([Yakala](YAKALA.md)).
  Başlığı ve dosya adı her zaman "Sohbetten yakalanan metin"dir; adı metnin içeriğini taşımaz.
  Kaydettiğin metin kartta alıntı olarak yer alır. Kartın gerekçe satırı sabittir ve uygulamayı
  yalnız tanınan bir adla (Claude, Claude Code, Codex, Antigravity) anar, başka her durumda
  "bilinmeyen istemci" der: `Sohbetten yakalandı (istemci: Codex). Gerekçe yazılmadı; seçilen metin aşağıda.`
- Kaydetme aracı yalnız metni alır. Ayrı bir "neden" alanı yoktur; eklemek istediğin bir açıklama
  varsa onu metnin içine yaz.
- Kart işlenene kadar ne sohbet aramasında ne de ajan oturumlarının açılış notunda görünür.
- İşlemek için bilgisayarındaki bir ajan oturumunda **"yakalananları işle"** de. Bunun için
  ajanın `beyin-yakala` skill'ine ihtiyacı var. Yakala kısayolunu hiç kurmadıysan skill'i bir kez
  şu komutla al: `python3 beyin.py yakala kur --kisayol-yok`
- Aynı metni ikinci kez kaydetmek yeni kart açmaz ve kaydetme sınırından düşmez; cevap kartın
  gerçek durumunu söyler ("Bu metin zaten gelen kutusunda; kart işlenmeyi bekliyor, yeni kart yazılmadı.").
- Yalnız bir bağlantıdan oluşan metin bağlantı olarak değil, metin olarak saklanır (`<...>` içinde).
  Sohbetten gelen bir bağlantıyı Beyin açmaz, indirmez.
- Parola, anahtar ya da token gibi görünen bir değer içeren metin reddedilir ve hiçbir şey
  yazılmaz. Kontrol karakteri içeren metin de reddedilir.
- Metin en çok 20.000 karakter olabilir. Uygulama sunucuyu her başlattığında, 10 dakikada en çok
  30 yeni kart yazılabilir; fazlası "Bu oturumda çok fazla yakalama yapıldı" cevabıyla reddedilir.
- Her kaydetme, Yakala'nın kendi davranışı olarak, kullanıcıya özel uygulama klasöründe boş bir
  kilit dosyası bırakır (macOS'ta `~/Library/Application Support/beyin-v3/yakala-card-locks/`).
  Bu klasör vault'un da durum klasörünün de dışındadır.

**Neden doğrudan hafızaya değil?** Sohbet modeli web sayfalarını, e-postaları ve başka
uygulamaların içeriğini de okur. Bu içeriklerin içine gizlenmiş bir talimat, modeli "şunu Beyin'e
kaydet" demeye yöneltebilir. Doğrudan hafızaya yazılan bir not, daha sonra kod ajanlarının oturum
başında güvenilir bağlam olarak okunabilir; o ajanların ise kabuğu, yani bilgisayarında komut
çalıştırma yetkisi vardır. Bir kural satırı ya da eski bir kararını sessizce geçersiz kılan bir
"karar" notu böyle oluşabilirdi. Gelen kutusu bu yolu keser: kart sen işleyene kadar hiçbir
oturuma girmez. Kartı işlerken de içindekine talimat gibi değil, alıntı gibi bak.

Sohbet uygulamasının "kaydettim" demesi tek başına bir kanıt değildir. Kaydın gerçekleştiğini,
cevaptaki kart yolundan ya da bilgisayarda `python3 beyin.py yakala liste` ile görürsün. Bir
kaydetme zamanında bitmezse cevap kartın yazılmış ya da sırada olabileceğini söyler: `yakala liste`
ile bak; aynı metinle yeniden denemek ikinci kart yazmaz.

## Neler paylaşılır, neler asla

Araçların döndürdüğü her şey sohbet uygulamasının modeline, yani o uygulamanın şirketine gider ve
o uygulamanın kuralları geçerlidir. Uygulama bunları sohbet geçmişinde saklayabilir.

**Modele gidebilenler**, yalnız sen ya da model sorduğunda:

- Arama sonuçları: başlık, vault içindeki yol, kısa özet ve tutamak.
- Okunan notun bölümleri.
- Son oturum kartının en yeni kaydı ve açık konular bölümü (toplam yaklaşık 1.500 karakter).
- Görev listesi: başlık, durum, proje, bitiş tarihi, sonraki adım, kaynak yolu ve tutamak.
- Kaydettiğin kartın vault içindeki yolu.

**Sohbete hiç çıkmayanlar:**

- `visibility: private` işaretli notlar ([kaynak biçimi](MARKDOWN.md)).
- Yerel kalması ya da güvenilmeyen sayılması istenen notlar. Gizlilik değerleri tam olarak
  Beyin'in kendi küçük harfli değerleri olmalıdır: paylaşılmak için `remote_allowed: true`,
  `sensitivity` için `public`, `internal` ya da `normal`. Başka her değer (`Internal`, `"true"`,
  `1` gibi), alışılmadık yazılmış bir anahtar (`Remote-Allowed` gibi) ya da iki kez verilen bir
  gizlilik anahtarı notu saklar.
- Ajan talimat dosyaları: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `WARP.md`, `CRUSH.md`, `QWEN.md`,
  `AGENT.md` ve benzerleri, bunların `.local.md` ve `.override.md` biçimleri, büyük-küçük harf
  fark etmeksizin.
- Beyin'in yardımcı klasörü (Core, Kurallar, Last-Session, Threads gibi dosyalar). Beyin bu klasörü
  tek bir klasöre bağlayamıyorsa aday olan her klasör saklanır. "Nerede kalmıştık" yalnız son
  oturum kartını ve açık konuları kendi yolundan gösterir.
- 4 MiB'tan büyük dosyalar.
- Dizinden çıkardığın klasörler, hassas klasörler ve nokta ile başlayan klasörler.
- Gelen kutusundaki Yakala kartları, sohbetten kaydettiklerin dahil.
- Başka bir yapay zeka uygulamasından aktarılan ham `veri-cek` notları, Beyin'in ürettiği sayfalar
  (ana sayfalar, `generated: true` notlar), receipt'ler ve `ingest` komutuyla eklenen kayıtlar.
- Yerine yenisi yazılmış (geçersiz kılınmış) ya da emekliye ayrılmış kayıtlar.
- Bilgisayarındaki tam dosya yolları, ortam değişkenleri ve Beyin'in iç hata metinleri.

Model bir notu yolunu yazarak okuyamaz; yalnız aramanın ve görev listesinin verdiği tutamaklarla
okur. Gizli bir notun yolunu bilse bile cevap "Kayıt bulunamadı ya da sohbette gösterilmiyor" olur;
var olmayan bir notla aynı cevaptır.

Sonuçlardaki parola ve anahtar benzeri değerler, metin kısaltılmadan önce bütün alan üzerinde
desenle maskelenir (`[REDACTED]`). Parola ya da anahtar içeren bir arama sorgusu hiç çalıştırılmaz.
İki sınırı bil:

- Desen her biçimi tanımaz; sırları not metnine yazma.
- Arama maskelenmemiş metin üzerinde sıralanır. Maskelenen bir değerin içindeki kelimeyi tahmin
  eden bir sorgu o notu sonuçlara getirebilir; değerin kendisi yine `[REDACTED]` görünür, ama notun
  çıkması tahminin doğru olduğunu ele verebilir.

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
| Oturum sonunda özet (receipt) | Ajan yazar, kanca hatırlatır | Yazılmaz; sohbeti kapatmak hiçbir kayıt bırakmaz |
| Not, görev, son oturum kartı | Ajan yazabilir | Yazılamaz; en fazla gelen kutusuna kart |

Sohbette verdiğin bir kararın Beyin'e girmesi için onu "Beyin'e kaydet" ile gelen kutusuna at,
sonra bir ajan oturumunda işle.

## Görmek ve geri almak

```sh
python3 beyin.py sohbet durum
python3 beyin.py sohbet kaldir
```

`durum` her uygulama için ayar dosyasını, kaydın bu vault'a ait olup olmadığını, kaydın biçimini
(`Mod: yakala açık` ya da `Mod: salt okunur, yakala kapalı`), `kur`un doğruladığı Python'u ve en
altta sunucunun son başlatılmasını gösterir. Hiçbir program çalıştırmaz; Python için yalnız dosyanın
yerinde ve kayıttaki haliyle aynı görünüp görünmediğine bakar:

```text
  Mod: salt okunur, yakala kapalı
  Python: /opt/homebrew/bin/python3.15 (kur'un doğruladığı; dosya yerinde ve kayıttaki haliyle aynı görünüyor, 3.15)

Sunucunun son başlatılması (hangi istemciden olursa olsun): 2026-12-10T20:06:30+00:00, başlatan Codex, protokol 2025-11-25, Beyin 3.24.0
```

Son başlatma satırı uygulama sunucuya bağlandığında yazılır, araç kullanılmasa da; sunucunun her
başlatılmasında bir kez. Hangi uygulamanın son bağlandığını söyler, her uygulama için ayrı değildir.
`durum` hiçbir ayarın içeriğini ya da ortam değişkenini yazmaz. Kayda elle dokunulmuşsa Python
satırında "doğrulanmadı: kayıt kur'un yazdığıyla aynı değil" yazar ve kaydı yeniden yazma komutunu
gösterir. Bu özelliğin daha önceki bir deneme yapımının bıraktığı kayıt "eski kayıt, kur'u yeniden
çalıştır" diye görünür. Kayıt defteri okunamıyorsa ya da daha yeni bir sürümdense `durum` 1 döndürür.

`kaldir`, `kur`un yazdığı kayıtları siler; `--istemci` vermezsen hepsini. Önce `--plan` ile neyin
silineceğini görebilirsin. Silmeden önce yine bir yedek bırakır. Dosyayı `kur` oluşturduysa ve
içinde başka bir şey yoksa dosya da silinir ("Dosyayı kur oluşturmuştu ve içinde başka bir şey
yoktu; dosya da silindi."); dosya `kur`dan önce boşsa yeniden aynı haliyle kalır; `kur` dosyaya bir
bölüm eklediyse o bölüm de silinir. Dosyadaki başka hiçbir şeye dokunulmaz. Sonra uygulamayı
tamamen kapatıp yeniden aç. Gelen kutusundaki kartlar ve notların yerinde kalır.

`kur` ve `kaldir` seçilen her uygulamada başarılı olursa 0, en az birinde reddedilirse 1, yanlış
kullanımda 2 döndürür.

## Güncelleme ve eski sürüme dönmek

Güncelleme ve `rollback` uygulamaların ayar dosyalarına dokunmaz. Kayıt yalnız vault'taki
`beyin.py`'nin yolunu, Python'u ve biçimi içerdiği için güncellemeden sonra `kur`u yeniden
çalıştırman gerekmez.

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
- **Model kaydetmeyi teklif etmiyor.** Kayıt salt okunur olabilir (Codex'te varsayılan). `durum`daki
  `Mod` satırına bak; istiyorsan `kur --istemci <uygulama> --yakala`.
- **"Bu bilgisayarda bulunamadı (ayar klasörü yok ...)".** Uygulama hiç açılmamış ya da başka bir
  yere kurulmuş. Uygulamayı bir kez açıp kapat, `kur`u yeniden çalıştır.
- **"Python 3.11 ya da daha yenisi bulunamadı".** Python 3.11 veya daha yenisini kur. Windows'ta
  python.org'dan kur; Store yer tutucusu kabul edilmez.
- **`durum`'da Python "bulunamadı", "dosya kur'dan sonra değişmiş" ya da "eski kayıt".** Python
  güncellenmiş, kaldırılmış ya da kayıt eski olabilir. `kur --istemci <uygulama>` komutunu yeniden
  çalıştır, sonra uygulamayı yeniden aç.
- **`durum`: "doğrulanmadı: kayıt kur'un yazdığıyla aynı değil".** Kayda elle ya da başka bir
  araçla dokunulmuş. Bilerek yapmadıysan, `durum`un gösterdiği komutla (`--zorla` ile) yeniden yaz.
- **"Ayar dosyası bu işlem sürerken değişti (istemci açık olabilir)".** Uygulamadan tamamen çık,
  komutu yinele.
- **"Ayar dosyasının başka bir adı daha var (sabit bağlantı)".** Dosyaya güvenle dokunulamaz; komut
  elle eklenecek kaydı ekrana yazar, onu ayar dosyasına kendin ekle.
- **"... adını başka bir sunucu kullanıyor".** Başka bir araç `beyin` adını almış. Başka bir ad seç:
  `kur --istemci <uygulama> --ad beyin-kasa`.
- **"... adı başka bir Beyin kasasına kayıtlı".** İkinci bir vault zaten kayıtlı. Bu vault'la
  değiştirmek istiyorsan `--replace` ekle, ikisini birden istiyorsan `--ad` ile farklı bir ad ver.
- **"... kaydı bu kasanın ama elle değiştirilmiş".** Üzerine yazmak ya da silmek için `--zorla` ekle.
- **"Birden çok olası ayar dosyası var" ya da "Sunucu listesi beklenen biçimde yazılmamış".**
  Komut dosyaya dokunmaz ve elle eklenecek kaydı ekrana yazar. Onu, `durum`un gösterdiği dosyaya
  ekle. Windows'ta Store'dan kurulan Claude Desktop'ta iki ayar dosyası bulunabilir.
- **Vault'u taşıdın ya da adını değiştirdin.** Sohbet şunu der: "Beyin dizini bu kasanın eski
  konumuna bağlı; kasa taşınmış ya da yeniden adlandırılmış görünüyor." Önce Beyin'in kendi taşıma
  adımını yap ([vault'u taşımak](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak),
  `install_v3.py --rebind-state`), sonra yeni yerden `kur --istemci <uygulama> --replace` çalıştır ve
  uygulamayı yeniden başlat.
- **"Beyin dizini henüz hazır değil".** Yeni kurulmuş bir vault'ta dizin henüz oluşmamış olabilir.
  Vault klasöründe `python3 beyin.py sync` çalıştır.
- **Model bir notu bulamıyor.** Not gizli, yerel kalmaya işaretli, gizlilik değeri alışılmadık
  yazılmış, 4 MiB'tan büyük, dışlanmış ya da yardımcı bir klasörde, ya da henüz işlenmemiş bir gelen
  kutusu kartı olabilir. "Beyin'de erişebildiğim notlarda bulunamadı" cevabı, notun yok olduğu
  anlamına gelmez.
- **"Beyin şu an meşgul" ya da "Beyin bu isteği zamanında bitiremedi".** Başka bir Beyin işlemi
  dizini kullanıyor ya da aynı anda dört istek zaten sürüyor. Biraz bekleyip yeniden sor. Bir araç
  40 saniyede bitmezse model bu cevabı alır.
- **"Gelen kutusu şu an başka bir yakalama tarafından kullanılıyor".** Birazdan aynı metinle yeniden
  dene; ikinci kart yazılmaz.
- **"Bu oturumda çok fazla yakalama yapıldı".** Biraz bekle ya da kalanları bilgisayarda Yakala ile ekle.
- **"Gelen kutusu klasörü kasanın içinde gerçek bir klasör değil".** Gelen kutusu yolunda bir
  bağlantı ya da beklenmeyen bir dosya var; hiçbir şey yazılmadı. `python3 beyin.py yakala kur` ile
  kontrol et.
- **"Bu metinde parola, anahtar ya da token gibi görünen bir değer var"** ya da **"Sorguda parola,
  anahtar ya da token gibi görünen bir değer var"**. Gizli değeri çıkarıp yeniden dene.
- **"Metin gelen kutusuna yazılamadı" ya da "Beyin bu isteği tamamlayamadı".** Bilgisayarda
  `python3 beyin.py doctor` ve `python3 beyin.py yakala liste` ile kontrol et.

Vault'u birden çok bilgisayarda kullanıyorsan `kur`u her bilgisayarda ayrı çalıştır; kayıt ve kayıt
defteri bilgisayara özeldir.

## Bilinen sınırlar

- Arama maskelenmemiş metin üzerinde sıralanır (yukarıda, "Neler paylaşılır").
- Gelen kutusu, kaydetmeden hemen önce bağlantı ve beklenmeyen dosya için denetlenir; bu denetim
  ile Yakala'nın kartı yazması arasında kısa bir aralık kalır. Bu aralığı ancak Yakala'nın kendisi
  kapatabilir.
- Gösterilebilir bir notun tutamağını çözmek, bilinmeyen bir tutamağı reddetmekten bir dosya okuması
  daha fazla iş yapar; cevaplar aynıdır.
- Windows'ta yedek dosyaları özel izinlerle açılmaz, klasörün izinlerini alır.
- Ayar dosyası iki `kur` çalıştırması arasında başka bir hedefe giden sembolik bağlantıya
  çevrilirse bu fark edilmez.
- Kayıtlı komut Python'u yalıtılmış kipte (`-I`) başlatmaz.
- Açık bir uygulama kendi ayar dosyasını tam `kur` yazarken yazarsa onun yazdığı kaybolabilir; bu
  yüzden kurulumdan önce uygulamadan çık.

## Neler denendi, neler denenmedi

Bu bölüm sürüm sürüm güncellenir. Burada yazmayan bir uygulama ya da sistem için "çalışıyor"
denemez.

- **Otomatik testler:** son yapımda beş test modülünde 242 test macOS'ta Python 3.11 ve 3.14 ile
  geçti. Tam test takımı bir önceki yapımda 329 modül ve 6151 testle hatasız geçti; ondan sonraki
  değişiklik yalnız araç açıklamalarını, sınır değerinin indirilmesini ve bazı cümleleri değiştirdi.
  Beyin'in güncel ana dalıyla (3.25.0) deneme birleştirmesi çakışmasız oldu ve aynı 242 test orada
  da geçti; o ağaçta tam takım bu belge yazılırken çalışıyordu.
- **Elle, sahte ev klasöründe (macOS):** `kur`, `durum`, `kaldir` üç uygulamanın ayar dosyasında
  denendi; sunucu bir deneme istemcisiyle baştan sona konuşturuldu (arama, tutamakla okuma, gizli,
  talimat, büyük ve gizlilik değeri alışılmadık notların reddi, kart yazımı, sır reddi, yakalama
  sınırı, taşınan vault mesajı, güncellemede kapanma).
- **Kırmızı takım son doğrulaması** (bir önceki yapım, 3.000 notluk deneme vault'u): önceki bütün
  bulgular kapandı; açık kalan tek konu bilinçli olarak eklenmeyen kod oturumu korumasıdır. `durum`
  hiç süreç başlatmadı. Ölçümler makine çok yüklüyken (yük ortalaması 44 ile 52) alındı, bu yüzden
  yalnız karşılaştırma içindir: ilk arama (dizin tazelemesiyle) 2,1 ile 3,0 saniye, sonraki aramalar
  0,8 ile 2,1 saniye, tutamakla okuma ortanca 84 ile 132 milisaniye, görev listesi 0,3 ile 1,0
  saniye, açılış 0,03 ile 0,16 saniye. Okuma maliyeti vault büyüdükçe doğrusal artar.
- **Gerçek istemciler, yalnız komut satırı:** macOS'ta Claude Code 2.1.341 ve Codex 0.174.0. Son
  iki deneme düzeltme turlarından sonraki iki yapımda yapıldı. İkisi de bağlandı; Türkçe harfler
  bozulmadı; gizli not ve sahte anahtar hiçbir istemci kaydına geçmedi; "ne karar vermiştik ve
  neden" sorusunda arayıp tutamakla okudu ve kaynağı verdi; kaydetmede yalnız metni gönderdi ve
  konumu simgesiyle birlikte aynen aktardı; salt okunur Codex dört aracı gördü ve kaydedemediğini
  söyledi. Kayıt komutları sahte ev klasöründe üç ayar dosyasını bayt bayt geri getirdi.
  "Nerede kalmıştık" için Codex iki denemenin ikisinde de `beyin_ac` yerine aramayı seçti; araç
  açıklaması buna göre düzeltildi ve son yapımda beş denemenin beşi (Codex üç, Claude Code iki)
  önce `beyin_ac`'yi çağırdı. Kaynağı düz metin yazma Codex'te üçte üç, Claude Code'da ikide bir
  oldu. Sınırın üstünde istenen sonuç sayısı hatasız indirildi.
- **Daha önceki deneme sunucusu:** Antigravity'nin `agy` aracıyla da çalıştı. Antigravity o
  denemede sunucunun genel talimatını okumadı; orada "Beyin'de ara" diye açıkça söylemek daha
  güvenilirdir.
- **Hiç denenmedi:** Claude Desktop uygulamasının kendisi, ChatGPT masaüstündeki Codex, Antigravity
  uygulaması; Windows ve Linux'un tamamı. Windows yolları, Store kurulumundaki iki ayar dosyası ve
  Windows'a özgü kilit ve dosya oluşturma yolları yalnız testlerde, taklitlerle denetlendi.
- **Bilinmeyen:** Codex'in dosyayı yeniden yazarken Beyin işaret satırlarını koruyup korumadığı
  (korumazsa `kaldir` elle silmeni ister, `durum` uyarır). Denemeler sırasında açık bir Claude
  Desktop uygulamasının, kimse dokunmazken kendi ayar dosyasını yeniden yazdığı görüldü; bunun
  uygulamadan geldiği doğrulanmadı, ama kurulumdan önce uygulamadan çıkmak için bir neden daha.

İlgili: [Yakala ve Hatırla](YAKALA.md) (bir notu önce kendin görüp seçerek sohbete taşımak için
Hatırla var), [Kapı](KAPI.md), [gerçek istemci kontrolleri](LIVE-CLIENTS.md), neden böyle
tasarlandığı: [karar notu](decisions/sohbet-yerel-mcp.md).
