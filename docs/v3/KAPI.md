# Kapı: proje klasörünü Beyin'e bağla

Bilmen gereken tek cümle: **projen yerinde kalır, Beyin ona bağlanır.**

Proje klasörü taşınmaz, kopyalanmaz, vault'a girmez; kendi git deposunda kalır. Beyin proje
klasörüne hiçbir dosya yazmaz. Bağ, bu bilgisayardaki Beyin durum klasöründe tek bir satırdır
(`kapi.json`). Bağlı klasörde açılan oturum Beyin'i tanır, oturum özetleri Beyin'e yazılır, kod
depoda kalır.

## Bir kez: kurulum

Vault klasöründe:

```sh
python3 beyin.py kapi kur
```

Windows'ta `python3` yerine `py -3`. Komut, bu bilgisayarda bulduğu istemcilere (Claude Code,
Codex, Antigravity, OpenCode) iki şey ekler ve ne yaptığını tek tek yazar:

- Genel köprü kancaları ([GLOBAL-BRIDGE.md](GLOBAL-BRIDGE.md) ile aynı köprü), bu kez proje kökü
  olmadan: köprü hangi klasöre hizmet edeceğini Kapı kaydından okur. Kayıt boşken her yerde sessizdir.
- Küçük bir `beyin-bagla` skill'i: `~/.claude/skills`, `~/.agents/skills` (Codex),
  `~/.gemini/config/skills` (Antigravity), `~/.config/opencode/skills`. Her oturumun gördüğü kısa
  açıklamada yol yoktur; vault komutu yalnız skill kullanıldığında okunan gövdededir.

Yalnız bazı istemciler için: `--istemci claude --istemci codex`. Başka bir vault'un köprüsü kurulu
olan istemciye dokunulmaz. Kurulumdan sonra istemciyi yeniden başlat. Codex'te kanca özelliği açık
olmalı ve yeni kancaları `/hooks` ile onaylaman gerekir.

`kapi kur --json` çıktısında her istemcinin kanca ve skill sonucu bulunur. Seçtiğin istemcilerin
tümü hazırsa komut 0 döndürür. Yalnız bir kısmı hazırsa sonuç `partial`, hiçbiri hazır değilse
`unavailable` olur ve komut 1 döndürür.

Daha önce bu vault'tan `bridge --install` ile kendi proje köklerini kurduysan o kancalar olduğu
gibi kalır ve artık Kapı kaydındaki klasörlere de hizmet eder. Köprü başka bir betiği çalıştırıyorsa
(kaynak klasöründen ya da eski bir düzenle kurulmuş) `kur` onu bildirir ve o istemciye skill yazmaz;
önce `beyin.py bridge --harness ... --project-root ... --install` ile bu vault'tan yeniden kur.

**Bu sürümde Kapı yalnız şunlarda çalışır:** her istemci için tek ayar klasörü (ikinci bir
`CLAUDE_CONFIG_DIR` profili, ilk profildeki köprü zaten kurulu olsa da `kapi kur` tarafından reddedilir), Claude Code, Codex, Antigravity ve OpenCode'un genel
köprüsü. Pi ve Hermes Kapı bağlarına hizmet etmez; `durum` bunu söyler.

## Bağlama

Proje klasöründe ajana **"hafızamı burada kullan"** de. Ajan `beyin.py bagla` komutunu çalıştırır,
bilgisayarında bir onay penceresi açılır:

- bağlanacak klasör (içinde olduğun git deposunun kökü, yoksa bulunduğun klasör),
- Beyin'deki proje adı (klasör adı; aynı adlı ikinci klasör `ad 2` olur, `--ad` ile seçilebilir),
- bu klasördeki oturumların Beyin'den ne alacağı ve Beyin'e ne yazılacağı,
- proje özeti açıksa (`preferences --project-context on`) bağın neyi içerdiği: yalnız bu bağ altında
  bırakılan son oturum özeti. Görev ya da başka bir projenin özeti gitmez.

**Bağla** dersen bağ kaydedilir; **Vazgeç** ya da pencereyi kapatmak hiçbir şey değiştirmez.
Bağ, pencerede gördüğün paylaşımla sınırlıdır: proje özeti o an kapalıysa sonradan açmak bu
klasöre özet göndermez; özet için klasörü ayırıp yeniden bağla. Her bağ yeni bir proje kimliğidir:
gönderilen her şey o kimlikle eşleşir, bu yüzden ayırıp yeniden bağlanan klasör (aynı istemci
oturumu sürse bile) eski bağın özetini almaz. Bu klasörde zaten açık olan konuşmalar da bağdan
sonra Beyin'e kayıt bırakabilir; açılış notunu yeni oturum alır. Kendin de çalıştırabilirsin: proje klasöründe
`python3 /tam/yol/Beynim/beyin.py bagla`.

Pencere açılamazsa (Codex sandbox'ı, uzak bağlantı, tkinter yok) komut bağlamaz ve kendi
terminalinde çalıştıracağın komutu yazar. Terminalden "evet" yazarak bağlama yoktur.
Windows'ta bu komutu PowerShell'de çalıştır.

## Bağlı klasördeki oturum ne alır, ne yazar

| Yön | Ne |
|---|---|
| Beyin'den oturuma | Beyin komutu (vault'un bu bilgisayardaki yeriyle), kısa kayıt bırakma talimatı, tarihi gelmiş gözden geçirmelerin sayısı. Bağ proje özetini içeriyorsa yalnız bu bağ altında bırakılan son oturum özeti, tek parça; sığmazsa hiç |
| Mesajınla birlikte | Varsayılan: hiçbir şey. Bu klasör için açtıysan, mesajla açıkça eşleşen en çok üç proje notunun kısa bir bölümü ([aşağıda](#mesajla-gelen-proje-notları-isteğe-bağlı)) |
| Ajanın isteğiyle | Beyin komutunun kendisi: arama bütün Beyin'i kapsar, yalnız bu projeyi değil (`visibility: private` notlar aramada çıkmaz); yolunu bildiği notu `note-read` ile okuyabilir |
| Oturumdan Beyin'e | Oturum özetleri (receipt) ve ajanın kaydettiği notlar |
| Proje klasörüne | Hiçbir şey. Git deposu temiz kalır |

Projeye özel bir notu `context --project` ile bulabilmek için `note-create` isteğinde
`metadata.project` alanına bağdaki proje adını yaz. Açılış örneği bu adı gösterir.
Örneğin klasörün adı `app`, bağdaki adı `Mavi Çizgi` ise kayıt şöyle olabilir:

```json
{"source":"knowledge/concepts/renk.md","text":"Fener mor olacak.","metadata":{"project":"Mavi Çizgi"}}
```

Bağlantı, mevcut notların etiketini değiştirmez. Ortak notlara proje adı eklemek gerekmez.

Alt klasörde açılan oturum da aynı projedir. Bağlı deponun git worktree'leri de öyledir; Claude
Code'un `.claude/worktrees/` altında açtığı ya da `git worktree add ../kopya` ile projenin dışına
koyduğun ağaç aynı bağı kullanır, her oturum kendi makbuzunu yazar. 3.33.0'dan önce onayladığın bağ
worktree'leri kapsamaz, çünkü o pencerede yazmıyorlardı; kapsasın istersen projeyi ayırıp yeniden
bağla. Projenin içindeki ayrı bir git deposu (alt modül, içeri klonlanmış başka depo) ayrı sayılır
ve bir şey almaz. Bağlar iç içe olmaz: bağlı bir klasörün içi ya da içinde bağlı klasör olan bir
üst klasör ayrıca bağlanamaz.

## Mesajla gelen proje notları (isteğe bağlı)

Kasadaki bir projenin notları, bağlı klasörde yazdığın mesajla ilgiliyse kendiliğinden gelebilir
([#1516](https://github.com/avenoxai/avenoxbeyin/issues/1516)). Kapalı gelir ve her klasör için ayrı
açılır. Yalnız Claude Code'da çalışır. Bağlı klasörde:

```sh
python3 /tam/yol/Beynim/beyin.py kapi notlar ac
python3 /tam/yol/Beynim/beyin.py kapi notlar kapat
```

`ac`, bir onay penceresi açar. Pencere klasörü, notların geldiği kasa projesini, şu an kaç notun
gidebileceğini ve neyin gitmeyeceğini yazar. **Aç** demezsen hiçbir şey değişmez. `kapat` sormaz ve bir
sonraki mesajdan itibaren geçerlidir. `beyin.py durum` açık mı kapalı mı olduğunu söyler.

Proje, bağdaki adla seçilir. Kasadaki proje adı farklıysa komut bunu söyler ve durur; notlarının
başındaki `project:` satırında yazan adı ver: `kapi notlar ac --proje "Mağaza"`. Açıkken açılış notu da
yeni notlar için bu proje adını gösterir.

**Kime yarar:** Ajanın Beyin komutunu çalıştıramadığı, örneğin komuta izin vermediğin oturuma. Orada geçmiş
kararları sorduğunda not kendiliğinden gelir. Ajan komutu çalıştırabiliyorsa ilgili notu zaten kendisi arayıp
bulur; sentetik sınavda bu seçenek o durumda doğru cevabı belirgin artırmadı, cevabı 1 ile 4 saniye
geciktirdi. O zaman kapalı bırak.

**Ne gider:** Mesaj başına en çok üç not. Her birinin başlığı, kasadaki yolu ve en çok 450 karakterlik,
mesajla eşleşen bölümü. Aynı bölüm bir oturumda bir kez gider; not değişirse ya da bağlam sıkıştırılırsa
yeniden gidebilir. Tanınan şifre ve anahtarlar maskelenir. Not eklendiğinde Claude Code ekranında adı
yazar: `Beyin: "Mağaza" projesinden 1 not bu mesaja eklendi: kargo-kurali`.

Notların üstünde ajana yazılmış sabit bir satır durur: `If the project's code or settings can hold the
asked value, look it up there; do not search other notes for it.` Eski bir nottaki değer yerine projenin
ayar dosyasındaki güncel değerin söylenmesi içindir. Ajan bu yüzden bazen bir dosya fazla açar. Satır
yalnız bağlı klasörde, notla birlikte gelir; kasanın içindeki oturumlarda yoktur.

**Nereye gider:** Bu klasörde açtığın Claude Code oturumuna, oradan oturumun kullandığı modele.

**Ne gitmez:**

- Başka projenin notu, başka projenin bu projeyle yalnız paylaştığı not (`workspace_readers`), projesi
  yazılmamış not (`shared_unscoped` açık olsa da).
- `visibility: private` ve öteki özel işaretler, güvenilmeyen notlar, `remote_allowed: false`,
  `sensitivity: sensitive`, `.beyin-remote.json` ile yerelde tutulan dosya ve klasörler. Bu dosya
  okunamıyorsa hiçbir not gitmez.
- Aramadan çıkardığın klasörler, eskimiş ya da eşitlemeden sonra değişmiş notlar, günlükler, kayıtlar,
  görevler, üretilen ana sayfalar.
- Kimlik ve kural dosyaları: Companion klasörünün tamamı, her klasördeki `Kurallar.md`, `AGENTS.md`,
  `CLAUDE.md` ve benzerleri ([#1529](https://github.com/avenoxai/avenoxbeyin/issues/1529) ayrı bir konu).

**Ne zaman sessiz kalır:** Eşleşme zayıfsa. Üç koşul birden aranır: not, mesajla rastlantıyla
açıklanamayacak kadar çok ve seyrek sözcük paylaşmalı; mesajın sözcüklerinin en az sekizde biri notta
geçmeli; ortak sözcüklerden biri notun adında ya da bölüm başlığında durmalı. Uzun mesaj ve çok notlu
proje daha güçlü eşleşme ister. Arama sözcüklere bakar: aynı şeyi başka sözcüklerle anlatırsan not
gelmeyebilir. Onay mesajlarında, çok uzun yapıştırmalarda, `[kaydetme]` yazılan mesajda, ajan ve bildirim
turlarında, `context_mode` `turn` değilken ve eşitleme kapalıyken de bir şey gelmez.

**Hangi klasör:**

| Klasör | Not gelir mi |
|---|---|
| Bağlı klasör ve alt klasörleri; oraya giden sembolik bağ | Evet |
| Bağlı deponun git worktree'leri (`.claude/worktrees` altındakiler ve başka yerdekiler) | Evet, bağın penceresi worktree'leri yazdıysa (3.33.0'dan beri) |
| İçindeki ayrı git deposu ya da alt modül; deponun klonu ya da kopyası | Hayır |
| Klasörün içinden dışarı giden sembolik bağın hedefi | Hayır |
| Taşınmış ya da aynı yola yeniden konmuş klasör | Hayır; yeniden bağla ve yeniden aç |
| Kasada ya da başka klasörde açılıp `cd` ile buraya gelen oturum | Hayır, bağlam sıkıştırılsa da; oturumu burada aç ya da burada sürdür (`claude --resume`) |

**Bedeli:** Kapalıyken yeni bir süreç çalışmaz. İlk klasörde açınca Claude Code ayarına tek bir
`UserPromptSubmit` kancası eklenir; bu ayar genel olduğu için her klasördeki mesajda kısa bir Python süreci
çalışır, bağlı olmayan klasörde hemen çıkar. Son klasörü kapatınca kanca kaldırılır.
[Ertelenmiş hatırlatmayı](GLOBAL-BRIDGE.md#ertelenmiş-hatırlatma-isteğe-bağlı) kurduysan ikisi aynı
kancayı kullanır; biri ötekini açmaz. Arama iki saniyeyi aşarsa mesaj notsuz gider ve `doctor` bunu sayar.
Mesajın saklanmaz, eşitleme başlatılmaz. Hız için bu projenin sözcük dizini durum klasöründeki
`kapi-notes` altında tutulur; `kapat` ve `ayir` onu siler.

## Birden çok Git deposuyla çalışma

Örneğin kodun iki ayrı depoda, Beyin ise ayrı bir klasörde olsun. Aşağıdaki komutları
Beyin klasöründe çalıştır. Tırnak içindeki yolları kendi depolarının yollarıyla değiştir.
Windows'ta `python3` yerine `py -3` kullan.

```sh
python3 beyin.py preferences --project-context on
python3 beyin.py bagla "../kod/mağaza" --ad "Mağaza"
python3 beyin.py bagla "../kod/ödeme" --ad "Ödeme"
python3 beyin.py durum --hepsi
python3 beyin.py kapi baglam "../kod/ödeme"
```

Önceden Kapı kuruluysa güncellemeden sonra `kapi kur` komutunu aynı istemcilerle
yeniden çalıştır. Böylece ajanın kullandığı komut açıklaması güncellenir. Mevcut bağlar
ve Beyin’deki kayıtlar korunur.

Her yeni proje için pencerede kendi bağını onayla. Projeyi klasör yolu seçer. Depoda veya
alt klasöründeyken ajana “bu projenin son özetini göster” diyebilirsin. Ajan o klasörde
`kapi baglam` çalıştırır. Bağın onayladığı son oturum özetini okur. Henüz özet
yazılmadıysa veya paylaşım kapalıysa bunu bildirir. Kaynak kodunu taramaz.
Başka projenin bağını etkilemeden çıkmak için `python3 beyin.py ayir "../kod/ödeme"` çalıştır.
Bağlı deponun git worktree'si yeni bir bağ istemez (3.33.0'dan önceki bağlar için yukarıya bak).
Beyin bunu Git'in iki yönlü kaydından okur: klasörün `.git` dosyası depoyu, deponun `.git/worktrees`
kaydı da klasörü göstermelidir. Aynı adlı klasör, aynı uzak adres, ayrı klon ya da kopyalanmış klasör
yetmez. Worktree'de çalıştırılan
`ayir` projenin bağını kaldırır. Projenin adı veya yeri değişirse eski yolu `ayir` ile kaldırıp
yeni yolu `bagla` ile onayla.

### Proje ve Beyin zaten iç içeyse

`git -C "projenin/yolu" rev-parse --show-toplevel` depo kökünü gösterir.
Beyin’in kurulu olduğu klasör ile bu yolu karşılaştır. Biri diğerinin içindeyse
`bagla` bağlantıyı reddeder. Beyin’in kendi Git deposu olabilir.

- **Depo Beyin’in içindeyse** Beyin eşitlemesi iç deponun `.git` klasörünü veya
  worktree dosyasını gördüğünde o ağacı atlar. Önceden indekslenmiş Markdown
  kayıtlarını temizlemek için Beyin klasöründe `python3 beyin.py sync` çalıştır.
  Kaynak dosyalar yerlerinde kalır.
- **Beyin proje deposunun içindeyse** proje kökünü veya onun alt klasörünü bağlama.
  Normalde kullandığın bağımsız bir çalışma kopyası varsa onu seç. Yoksa dosyalarını,
  kaydedilmemiş değişikliklerini ve Git geçmişini kendi taşıma/yedekleme yönteminle
  koruyarak iki klasörü ayır. Bağlantı komutları klasör taşımaz. Bir worktree
  taşınacaksa Git’in worktree taşıma yöntemini kullan.
- Ayrı konumlar hazır olduğunda depoda `git status` ile önceki değişikliklerinin
  durduğunu doğrula. Beyin’in yeri değiştiyse yeni yerden `kapi kur` çalıştır.
  Projeyi kendi yolunda `bagla`, ardından `durum` ve `kapi baglam` ile kontrol et.

## Görmek ve geri almak

- `beyin.py durum`: bulunduğun klasörün durumu, kaç bağ olduğu ve köprü kurulu istemciler.
  Bütün bağlı klasörlerin yollarıyla listesi yalnız `beyin.py durum --hepsi` ile (sana göre;
  skill bunu ajana önermez).
- `beyin.py ayir`: bulunduğun klasörün Kapı bağını kaldırır: Beyin'in kendiliğinden gönderdiği
  durur. Ajanın daha önce öğrendiği Beyin komutu elle kullanılabilir kalır. Beyin'e yazılmış
  kayıtlar yerinde kalır. Silinmiş bir klasörün bağı için kaydedilen yolu aynen ver:
  `beyin.py ayir "/eski/yol"`. Klasör ayrıca `bridge --install` ile verilmiş bir proje kökünün
  altındaysa `ayir` ve `durum` istemciyi ve kaldırma komutunu (`bridge --harness <istemci>
  --uninstall`) söyler; yalnız bu ortamın genel ayarlarına bakılır, Pi'nin kendi kökleri ve başka bir
  ayar klasörü denetlenmez.
- `beyin.py kapi kaldir`: `kapi kur`un yazdığı kancaları ve skill dosyalarını ve bütün bağları
  kaldırır; istemci seçeneği yoktur. Elle değiştirdiğin skill dosyası ve kendi proje kökleriyle
  kurulmuş köprü kalır. `kur` özel bir `CLAUDE_CONFIG_DIR`, `CODEX_HOME` ya da `XDG_CONFIG_HOME`
  ile yapıldıysa `kaldir` o istemciye dokunmaz ve aynı ortamla yeniden çalıştırmanı söyler.
  Ayar dosyası okunamıyorsa veya ilk kurulumdaki profil kullanılmıyorsa sonuç `partial` olur ve
  komut 1 döndürür. Klasör bağları o anda kaldırılır. Kalan dosyalar için sorunu giderip komutu
  yinele. Yalnız elle düzenlediğin dosyalar veya kendi proje kökleriyle kurulan köprüler kaldığında
  sonuç `uninstalled` olur ve komut 0 döndürür.

## Kurallar (öğrenmen gerekmez, `durum` söyler)

- Ev klasörün, onun üst klasörleri, disk ya da bağlı birim kökü, vault'u içeren klasör ve vault'un
  içi bağlanamaz. Vault'u ya da durum klasörünü içeren bir git deposunun hiçbir alt klasörü de
  bağlanamaz; ev klasörünü kapsayan bir git deposu (dotfiles) vault'u içeriyorsa ev altındaki
  hiçbir klasör bağlanamaz. Vault'u içermeyen böyle bir depo bağı genişletmez; bulunduğun klasör
  bağlanır.
- Ağ sürücüsü ya da exFAT gibi klasöre kalıcı kimlik vermeyen bir diskteki klasör bağlanamaz.
- Bağ klasörün kendisine aittir: klasör taşınırsa ya da aynı yola başka bir klasör konursa (geri
  yükleme, yeniden klonlama) bağ çalışmaz ve üst klasörün bağı da oraya geçmez. Yeniden bağla.
- macOS'ta birim UUID'si okunabiliyorsa yeni bağ, yeniden başlatmada aygıt numarası değişse
  bile aynı klasörü tanır. Eski bağ yeniden başlatmadan sonra geçersiz görünüyorsa klasörün
  içinde bir kez daha `bagla` çalıştırıp doğru klasörü onayla.
- Vault'u taşıdıysan `kapi kur`u yeni yerden yeniden çalıştır; kancalar ve skill yenilenir. Eski
  vault hala kuruluysa (kopyalanmış vault) kopyadan `kur`, `kaldir`, `bagla` ve `ayir` reddedilir:
  kopya kendi durum klasörüyle kurulmalı.

## Dürüst sınırlar

- **Kapsam bir güvenlik duvarı değil, kaza korumasıdır.** Kabuğu olan bir ajan vault dosyalarını
  doğrudan okuyabilir ya da `kapi.json`u düzenleyebilir. Kapı, Beyin'in kendi kapılarından neyin
  çıktığını yönetir.
- **Onay penceresi yerel bir açık onaydır**, tıklayanın insan olduğunun kanıtı değildir: masaüstünü
  kontrol etme izni verilmiş yazılım o pencereyi de kullanabilir. Linux'ta yalnız `/usr/bin`
  altındaki zenity ya da kdialog kullanılır.
- Pencere yalnız `bagla` içindir. Sahibin eski komutu `bridge --install --project-root` ve istemci
  ayarlarını doğrudan düzenlemek pencere sormaz; kabuğu olan bir ajan bunlarla bir klasörü
  penceresiz paylaşıma açabilir. Bu komut mevcut kurulumlarla uyum için korunur.
- Mesajla gelen notlardaki kapı, notun kendiliğinden gitmesini önler. Ajan Beyin komutuyla başka notları
  yine arayabilir; bu, bağın kendisinde de böyledir.
- Açık bir konuşma, `ayir` ya da `kapi notlar kapat` öncesinde aldığı proje notlarını bağlamında tutar.
- Açık bir konuşma, `ayir`dan önce aldığı açılış notunu tutar (OpenCode onu her turda yeniden
  ekler); `ayir` yeni oturumlarda ve sonraki olaylarda geçerlidir.
- Aynı klasör boşaltılıp başka bir iş için kullanılırsa Kapı bunu fark edemez. Oturum notunun ilk
  satırı her zaman proje adını söyler; yanlışsa `ayir`.
- Kapı istemcinin metni modele ulaştırdığını göremez. Yeni oturumda ajan "Beyin bridge active"
  notunu görüyorsa çalışıyor demektir.
- Pi ([PI.md](PI.md)) ve Hermes ([HERMES.md](HERMES.md)) Kapı bağlarına hizmet etmez; Pi'nin kendi
  `--beyin-project-root` kökleri ayrı bir paylaşımdır.
- Windows ve Linux'ta canlı istemci oturumunda denenmedi.

## Eski sürüme dönmek

Kancalar istemci ayarında kalır; Kapı'dan önceki köprü proje kökü olmayan bu komutu sessizce
geçer, oturumlar etkilenmez. Skill'deki komutlar eski sürümde hata verir. Temiz dönmek için önce
`beyin.py kapi kaldir`.

Mesajla gelen notları açtıysan 3.33.0 ve öncesine dönünce not gelmez: eski köprü bu kancaya boş yanıt
verir, ama her mesajda kısa bir süreç çalışmaya devam eder. Önce `beyin.py kapi notlar kapat` çalıştır; dönüş sonrası
kancayı eski sürümün `kapi kur` ya da `bridge --install` komutu da kaldırır. Eski sürüm bağları
değiştirirse seçim silinir, yani yeniden güncelleyince kapalı gelir. Değiştirmezse yeniden güncelleyince
notlar açık gelir; istemiyorsan dönmeden önce kapat.

Vault'u kaldırmadan (`install_v3.py --uninstall`, ya da temiz bir kurulumda `uninstalled` diyen
`rollback`) önce de `beyin.py kapi kaldir` çalıştır: kaldırmadan sonra bu komut kalmaz, skill'ler
silinmiş CLI'yı gösterir. Bu sürümle kurulan kanca vault betiği yoksa sessizce geçer; daha eski
bir `kapi kur`dan kalan kanca o durumda her oturumda istemci hatası verir. Sıra için
[UPDATE.md](UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et).
