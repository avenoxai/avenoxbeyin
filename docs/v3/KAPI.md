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

Daha önce `bridge --install` ile kendi proje köklerini kurduysan o kancalar olduğu gibi kalır ve
artık Kapı kaydındaki klasörlere de hizmet eder.

## Bağlama

Proje klasöründe ajana **"hafızamı burada kullan"** de. Ajan `beyin.py bagla` komutunu çalıştırır,
bilgisayarında bir onay penceresi açılır:

- bağlanacak klasör (içinde olduğun git deposunun kökü, yoksa bulunduğun klasör),
- Beyin'deki proje adı (klasör adı; aynı adlı ikinci klasör `ad 2` olur, `--ad` ile seçilebilir),
- bu klasördeki oturumların Beyin'den ne alacağı ve Beyin'e ne yazılacağı,
- proje özeti açıksa (`preferences --project-context on`) ilk oturuma en çok gidecek metnin kendisi.

**Bağla** dersen bağ kaydedilir; **Vazgeç** ya da pencereyi kapatmak hiçbir şey değiştirmez.
Bağ, pencerede gördüğün paylaşımla sınırlıdır: proje özeti o an kapalıysa sonradan açmak bu
klasöre özet göndermez; özet için klasörü ayırıp yeniden bağla, pencere yeni metni gösterir. Her
bağ yeni bir proje kimliğidir: aynı yola sonradan konan başka bir proje eskisinin geçmişini almaz.
Bağ yeni oturumlarda etkin olur. Kendin de çalıştırabilirsin: proje klasöründe
`python3 /tam/yol/Beynim/beyin.py bagla`.

Pencere açılamazsa (Codex sandbox'ı, uzak bağlantı, tkinter yok) komut bağlamaz ve kendi
terminalinde çalıştıracağın komutu yazar. Terminalden "evet" yazarak bağlama yoktur.

## Bağlı klasördeki oturum ne alır, ne yazar

| Yön | Ne |
|---|---|
| Beyin'den oturuma | Beyin komutu (vault'un bu bilgisayardaki yeriyle), kısa kayıt bırakma talimatı, tarihi gelmiş gözden geçirmelerin sayısı. Proje özeti açıksa bu projenin son oturum özeti ve tarihi gelen görevleri; başka projelerin görev sayısı gelmez |
| Ajanın isteğiyle | Beyin komutunun kendisi: arama bütün Beyin'i kapsar, yalnız bu projeyi değil (`visibility: private` notlar aramada çıkmaz); yolunu bildiği notu `note-read` ile okuyabilir |
| Oturumdan Beyin'e | Oturum özetleri (receipt) ve ajanın kaydettiği notlar |
| Proje klasörüne | Hiçbir şey. Git deposu temiz kalır |

Alt klasörde açılan oturum da aynı projedir. Projenin içindeki ayrı bir git deposu (alt modül,
içeri klonlanmış başka depo) ayrı sayılır ve bir şey almaz. Bağlar iç içe olmaz: bağlı bir
klasörün içi ya da içinde bağlı klasör olan bir üst klasör ayrıca bağlanamaz.

## Görmek ve geri almak

- `beyin.py durum`: bağlı klasörler, bulunduğun klasörün durumu, köprü kurulu istemciler.
- `beyin.py ayir`: bulunduğun klasörün bağını kaldırır. Beyin'e yazılmış kayıtlar yerinde kalır.
  Silinmiş bir klasörün bağı için yolunu ver: `beyin.py ayir "/eski/yol"`. Klasör ayrıca
  `bridge --install` ile verilmiş bir proje kökünün altındaysa Beyin orada çalışmaya devam eder;
  `ayir` ve `durum` bunu söyler, o kök `bridge --uninstall` ile kalkar.
- `beyin.py kapi kaldir`: `kapi kur`un yazdığı kancaları ve skill dosyalarını ve bütün bağları
  kaldırır; istemci seçeneği yoktur. Elle değiştirdiğin skill dosyası ve kendi proje kökleriyle
  kurulmuş köprü kalır. `kur` özel bir `CLAUDE_CONFIG_DIR`, `CODEX_HOME` ya da `XDG_CONFIG_HOME`
  ile yapıldıysa `kaldir` o istemciye dokunmaz ve aynı ortamla yeniden çalıştırmanı söyler.

## Kurallar (öğrenmen gerekmez, `durum` söyler)

- Ev klasörün, onun üst klasörleri, disk ya da bağlı birim kökü, vault'u içeren klasör ve vault'un
  içi bağlanamaz. Vault'u ya da durum klasörünü içeren bir git deposunun hiçbir alt klasörü de
  bağlanamaz. Ev klasörünü kapsayan bir git deposu (dotfiles) bağı genişletmez; o durumda
  bulunduğun klasör bağlanır.
- Ağ sürücüsü ya da exFAT gibi klasöre kalıcı kimlik vermeyen bir diskteki klasör bağlanamaz.
- Bağ klasörün kendisine aittir: klasör taşınırsa ya da aynı yola başka bir klasör konursa (geri
  yükleme, yeniden klonlama) bağ çalışmaz ve üst klasörün bağı da oraya geçmez. Yeniden bağla.
- Vault'u taşıdıysan `kapi kur`u yeni yerden yeniden çalıştır; kancalar ve skill yenilenir. Eski
  vault hala kuruluysa (kopyalanmış vault) `kur` reddeder: kopya kendi durum klasörüyle kurulmalı.

## Dürüst sınırlar

- **Kapsam bir güvenlik duvarı değil, kaza korumasıdır.** Kabuğu olan bir ajan vault dosyalarını
  doğrudan okuyabilir ya da `kapi.json`u düzenleyebilir. Kapı, Beyin'in kendi kapılarından neyin
  çıktığını yönetir.
- **Onay penceresi yerel bir açık onaydır**, tıklayanın insan olduğunun kanıtı değildir: masaüstünü
  kontrol etme izni verilmiş yazılım o pencereyi de kullanabilir. Linux'ta yalnız `/usr/bin`
  altındaki zenity ya da kdialog kullanılır.
- Pencere yalnız `bagla` içindir. Sahibin eski komutları (`bridge --install --project-root`) ve
  istemci ayarlarını doğrudan düzenlemek pencere sormaz; kabuğu olan bir ajan bunları da
  çalıştırabilir.
- Açık bir konuşma, `ayir`dan önce aldığı açılış notunu tutar (OpenCode onu her turda yeniden
  ekler); `ayir` yeni oturumlarda ve sonraki olaylarda geçerlidir.
- Aynı klasör boşaltılıp başka bir iş için kullanılırsa Kapı bunu fark edemez. Oturum notunun ilk
  satırı her zaman proje adını söyler; yanlışsa `ayir`.
- Kapı istemcinin metni modele ulaştırdığını göremez. Yeni oturumda ajan "Beyin bridge active"
  notunu görüyorsa çalışıyor demektir.
- Pi yalnız kendi `--beyin-project-root` kökleri içindeki bağlı klasörleri tanır ([PI.md](PI.md));
  Hermes Kapı kaydını okumaz ([HERMES.md](HERMES.md)).
- Windows ve Linux'ta canlı istemci oturumunda denenmedi.

## Eski sürüme dönmek

Kancalar istemci ayarında kalır; Kapı'dan önceki köprü proje kökü olmayan bu komutu sessizce
geçer, oturumlar etkilenmez. Skill'deki komutlar eski sürümde hata verir. Temiz dönmek için önce
`beyin.py kapi kaldir`.
