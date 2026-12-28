# Kapı: proje klasörünü Beyin'e bağla

Bilmen gereken tek cümle: **projen yerinde kalır, Beyin ona bağlanır.**

Proje klasörü taşınmaz, kopyalanmaz ve Beyin oraya hiçbir dosya yazmaz. Bağ, bu bilgisayardaki Beyin durum klasöründe duran `kapi.json` dosyasındaki bir kayıttır.

## Bir kez: kurulum

Kasa klasöründe çalıştır (Windows'ta `python3` yerine `py -3`):

```sh
python3 beyin.py kapi kur
```

Bu bilgisayarda bulduğu Claude Code, Codex, Antigravity ve OpenCode'a iki şey ekler:

- [Genel köprünün](GLOBAL-BRIDGE.md) kancaları. Yalnız bağladığın klasörlerde çalışır, başka yerde sessizdir.
- `beyin-bagla` adlı küçük bir skill: `~/.claude/skills`, `~/.agents/skills` (Codex), `~/.gemini/config/skills` (Antigravity), `~/.config/opencode/skills`.

Sonra istemciyi yeniden başlat. Codex'te kanca özelliği açık olmalı ve kancaları `/hooks` ile onaylamalısın. Yalnız bazı istemciler için `--istemci claude --istemci codex` ekle.

Komut her istemcinin sonucunu yazar. Hepsi hazırsa çıkış kodu 0, biri bile hazır değilse 1 olur:

| Sonuç | Ne yapmalı |
| --- | --- |
| `kancalar zaten bu kasanın` | Bir şey yapma. `bridge --install` ile verdiğin kökler de durur |
| `başka bir kasanın köprüsü var, dokunulmadı` | Bir istemciye tek kasa hizmet eder. Bu kasaya geçirmek için o kasada `kapi kaldir` (o kasanın bütün bağlarını da siler; köprüyü kökle kurduysan [`bridge --uninstall`](GLOBAL-BRIDGE.md#kaldır)) çalıştır, sonra yinele |
| `bu kasanın eski bir köprü komutu var` | Bu kasadan `bridge --harness ... --project-root ... --install` çalıştır, sonra yinele |
| `ayar dosyası okunamadı, dokunulmadı` | İstemcinin ayar dosyasını düzelt, yinele |
| `ikinci profil desteklenmiyor` | Kapı istemci başına tek ayar klasörüyle çalışır (ör. tek `CLAUDE_CONFIG_DIR`) |
| `aynı yerde başka bir skill var, dokunulmadı` | O skill senin ya da elle değiştirilmiş. Kaldırırsan `kur` yenisini yazar |

Güncellemeden sonra `kapi kur` komutunu yineleyebilirsin; kancalar ve skill yenilenir, bağların kalır. Kendi köklerinle kurduğun köprüyü yenilemek için `bridge --install` komutunu aynı seçeneklerle yinele.

## Bağlama

Proje klasöründe ajana **"hafızamı burada kullan"** de. Bir onay penceresi açılır ve bağlanacak klasörü, Beyin'deki proje adını, oturumların ne alacağını ve ne yazacağını gösterir. **Bağla** dersen kaydedilir; **Vazgeç** ya da pencereyi kapatmak hiçbir şey değiştirmez. Sonra o klasörde yeni bir oturum aç.

Kendin de yapabilirsin:

| Komut | Ne yapar |
| --- | --- |
| `python3 /tam/yol/Beynim/beyin.py bagla` | Bulunduğun klasörü bağlar |
| `python3 /tam/yol/Beynim/beyin.py bagla "/kod/mağaza" --ad "Mağaza"` | Yolunu verdiğin klasörü bu adla bağlar |

- Bir Git deposunun içindeysen deponun kökü bağlanır. Alt klasörleri de aynı projedir.
- Proje adı klasör adıdır; aynı adlı ikinci klasör `ad 2` olur.
- Pencere açılamazsa (ajan sandbox'ı, uzak bağlantı, tkinter yok) bağ kurulmaz; komut, kendi terminalinde çalıştıracağın satırı yazar. Terminalden "evet" yazarak bağlama yoktur. Windows'ta o satırı PowerShell'de çalıştır.

### Son oturum özeti

Yeni oturumun projedeki son makbuz özetiyle açılmasını istiyorsan **bağlamadan önce** şunu çalıştır:

```sh
python3 beyin.py preferences --project-context on
```

Bağ, pencerede gördüğün paylaşımla sınırlıdır. Ayarı sonradan açtıysan klasörü `ayir` ile ayırıp yeniden bağla. Yeni bağ eski bağın özetini almaz. Yalnız bu bağ altında yazılan son özet gelir (en çok 700 karakterlik blok, sığmazsa hiç); görevler ve başka projelerin özetleri gelmez.

Bu ayar bütün bilgisayar için geçerlidir: `bridge --install` ile verdiğin köklerdeki oturumlar da kendi projelerinin son özetini ve tarihi gelmiş görevlerini almaya başlar. Kapatmak için aynı komutu `off` ile çalıştır.

Özeti elle görmek için proje klasöründe `kapi baglam` çalıştır ya da ajana "bu projenin son özetini göster" de.

## Bağlı klasördeki oturum ne alır, ne yazar

| Yön | Ne |
| --- | --- |
| Beyin'den oturuma | Beyin komutu (kasanın bu bilgisayardaki yeriyle), proje adı, kısa kayıt talimatı, tarihi gelmiş gözden geçirmelerin sayısı ve en eskisinin tarihi. Kasada aynı adlı projenin `Kurallar.md` dosyası varsa yolu (`private` ise yazılmaz). Bağ içeriyorsa son oturum özeti |
| Ajan isterse | **Bütün Beyin'de arama**, yalnız bu projede değil (`visibility: private` notlar aramada çıkmaz). Yolunu bildiği notu, `private` olsa da, `note-read` ile okuyabilir |
| Oturumdan Beyin'e | Oturum özetleri (makbuz) ve ajanın kaydettiği notlar |
| Proje klasörüne | Hiçbir şey |

Bağlandığında açık olan konuşmalar da Beyin'e kayıt bırakabilir; açılış notunu yalnız yeni oturum alır.

Projeye özel bir not, `context --project` ile bulunabilmesi için bağdaki proje adını taşımalıdır. Ajan bu örneği açılış notunda görür:

```json
{"source":"knowledge/concepts/renk.md","text":"Fener mor olacak.","metadata":{"project":"Mavi Çizgi"}}
```

Bağlamak eski notlarının etiketini değiştirmez.

## Birden çok Git deposuyla çalışma

Kasa klasöründe çalıştır, yolları kendininkilerle değiştir. Her depoyu ayrı bağla; her biri kendi penceresini açar:

```sh
python3 beyin.py bagla "../kod/mağaza" --ad "Mağaza"
python3 beyin.py bagla "../kod/ödeme" --ad "Ödeme"
python3 beyin.py durum --hepsi
python3 beyin.py kapi baglam "../kod/ödeme"
```

- **Worktree:** bağlı deponun `git worktree` ile açılan ağaçları, projenin dışında dursa da aynı bağı kullanır. Elle kopyalanmış klasör veya ayrı klon kullanmaz. 3.33.0'dan önceki bağ worktree'leri kapsamaz; kapsaması için ayırıp yeniden bağla. Worktree ayrı bir proje yapılamaz: orada `bagla` bir şey değiştirmez, `ayir` ise projenin bağını kaldırır.
- **İçerideki ayrı depo** (alt modül, içeri klonlanmış depo) bir şey almaz.
- **Bağlar iç içe olmaz:** bağlı klasörün içi ya da onu içeren üst klasör ayrıca bağlanamaz.

### Proje ve Beyin iç içeyse

İç içe duran proje ve kasa bağlanamaz.

- **Depo kasanın içindeyse** kasanın kendi kancaları orada zaten çalışır. Beyin, kendi `.git` kaydı olan iç klasörü notlarına katmaz. Önceden katılmış notları indeksten çıkarmak için `python3 beyin.py sync` çalıştır; dosyalar yerinde kalır.
- **Kasa deponun içindeyse** deponun hiçbir alt klasörü bağlanamaz. İkisini ayrı yerlere al (kaydedilmemiş değişikliklerini ve Git geçmişini önce yedekle; Beyin klasör taşımaz). Kasayı taşıdıysan [taşıma adımlarını](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak) izle. Sonra yeni yerden `kapi kur`, projede `bagla` çalıştır.

## Görmek ve geri almak

Tablodaki komutları proje klasöründe tam yolla yaz: `python3 /tam/yol/Beynim/beyin.py durum`.

| Komut | Ne yapar |
| --- | --- |
| `beyin.py durum` | Bulunduğun klasör bağlı mı, köprü hangi istemcilerde kurulu. Köprünün kullandığı Python silindiyse söyler; `kapi kur` onarır |
| `beyin.py durum --hepsi` | Bütün bağlı klasörler, yollarıyla |
| `beyin.py ayir` | Bu klasörün bağını kaldırır. Klasör silindiyse kayıtlı yolu ver: `beyin.py ayir "/eski/yol"` |
| `beyin.py kapi kaldir` | Kapı'nın kancalarını, skill dosyalarını ve **bütün** bağları kaldırır |

- `ayir` Beyin'e yazılmış kayıtları silmez. Açık konuşma aldığı açılış notunu tutar. Klasör ayrıca `bridge --install` ile verilmiş bir kökün altındaysa Beyin orada çalışmayı sürdürür; `ayir` ve `durum` bunu ve kaldırma komutunu söyler.
- `kapi kaldir` elle değiştirdiğin skill dosyasını ve kendi kökleriyle kurulmuş köprüyü bırakır.
- `kapi kaldir` kısmen biterse (çıkış kodu 1) bağlar yine kaldırılmıştır. Kalanlar için ayar dosyasını düzelt ya da kurulumdaki `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `XDG_CONFIG_HOME` değerleriyle yinele.
- Beyin'i kaldırınca Kapı da istemcilerden kalkar. Elle değiştirdiğin ya da başka bir ayar klasöründe duran dosyalar kalır, sonuç onları adıyla yazar. 3.37.0'dan önceki sürüm bunu yapmaz: orada kaldırmadan **önce** `kapi kaldir` çalıştır. Ayrıntı: [UPDATE.md](UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et).

## Bağlanamayan ve geçersizleşen klasörler

- Ev klasörün ve onun üst klasörleri, disk ya da bağlı birim kökü, kasanın içi ve kasayı ya da durum klasörünü içeren klasörler bağlanamaz.
- Ağ sürücüsündeki veya exFAT gibi kalıcı klasör kimliği vermeyen diskteki klasör bağlanamaz.
- Klasör taşınır, yeniden klonlanır veya yedekten dönerse bağ çalışmaz. Yeniden bağla. macOS veya Linux'ta yeniden başlatmadan ya da diski yeniden taktıktan sonra eski bir bağ geçersiz görünürse de aynısını yap.
- Kasayı taşıdıysan önce [taşıma adımlarını](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak) tamamla, sonra yeni yerden `kapi kur` çalıştır; bağların kalır. Kopyalanmış kasa asıl kasanın bağlarını değiştiremez, kendi durum klasörüyle kurulmalıdır.

## Dürüst sınırlar

- **Kapsam bir güvenlik duvarı değil, kaza korumasıdır.** Kabuğu olan bir ajan kasa dosyalarını doğrudan okuyabilir, `kapi.json` dosyasını düzenleyebilir ya da pencere sormayan `bridge --install` komutunu çalıştırabilir.
- **Pencere, tıklayanın sen olduğunu kanıtlamaz.** Masaüstünü kontrol etme izni verdiğin yazılım da tıklayabilir.
- Bağlı klasörü boşaltıp başka bir iş için kullanırsan Beyin fark etmez. Açılış notunun ilk satırı proje adını söyler; yanlışsa `ayir`.
- Beyin, notun modele ulaştığını göremez. Yeni oturumda ajan `Beyin bridge active` notunu görüyorsa çalışıyordur.
- [Pi](PI.md) ve [Hermes](HERMES.md) Kapı bağlarını kullanmaz. Pi'nin kendi `--beyin-project-root` ayarı vardır.
- Windows ve Linux'ta canlı istemci oturumunda denenmedi.
