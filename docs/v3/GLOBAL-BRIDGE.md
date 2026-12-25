# Vault dışındaki oturumlar için opsiyonel köprü

Normal V3 kurulumu yalnız vault içindeki hook ayarlarını yönetir. Başka proje
klasörlerindeki oturumları göremez. [Issue #41](https://github.com/avenoxai/avenoxbeyin/issues/41)
bu sınırı ve eksik proje kökenini bildirdi. Paketle gelen bu sarmalayıcı açıkça
seçilen proje klasörleri için bağlantı sağlar; varsayılan kurulum değişmez.

## Kurulum

Bu dosyayı içeren V3 paketini kurduktan sonra köprüyü doğrudan `beyin.py` üzerinden otomatik kurabilir veya konfigürasyonu inceleyebilirsiniz:

### 1. Otomatik Kurulum (`--install`)

```sh
# Antigravity için otomatik kurulum (hooks.json ve GEMINI.md işaretçisi):
py -3 beyin.py bridge --harness antigravity --project-root "C:\Projelerim" --install

# Claude Code için:
python3 beyin.py bridge --harness claude --project-root "/tam/yol/Projelerim" --install

# Codex için:
python3 beyin.py bridge --harness codex --project-root "/tam/yol/Projelerim" --install

# OpenCode için (global eklenti dosyası):
python3 beyin.py bridge --harness opencode --project-root "/tam/yol/Projelerim" --install

# OpenBot ajan çalışma alanı için (AGENTS.md işaretçisi ve skill):
python3 beyin.py bridge --harness openbot --project-root "/tam/yol/OpenBot/Agents/ajanim" --install
```

Windows'ta `python3` yerine `py -3` ve gerçek Windows yollarınızı kullanın.
Doğrudan `beyin_v3_bridge.py` çalıştırıldığında state yolu `.beyin-runtime.json`
dosyasından okunur. `beyin.py` ile aynı kurallar uygulanır. Bu sistemde mutlak
olmayan pin veya başka bir makinenin varsayılan state pini yerel varsayılana
çözümlenir. Özel bir state için açıkça `--state` verilebilir.
`--project-root` tekrarlanabilir ve alt klasörleri kapsar.
Ev klasörünüz, onun üst klasörleri, disk ya da bağlı birim kökü ve vault'u içeren
klasörler proje kökü olarak kabul edilmez: `--install` ve `--print-config` hata vererek durur.
Daha önce böyle bir kökle kurulmuş köprü çalışmaya devam eder; yeniden kurulumda
aynı kök reddedilir.

Köprü, komut satırındaki köklere ek olarak bu vault'un Kapı kaydındaki klasörlere de hizmet
eder (`beyin.py bagla` ile tek tek bağlanan proje klasörleri; [KAPI.md](KAPI.md); Pi hariç). Kök vermeden
kurulum `beyin.py kapi kur` ile yapılır: o komut satırında `--project-root` yoktur ve köprü yalnız
bağlı klasörlerde çalışır.
Bir olayda artık var olmayan kök hiçbir şeyi kapsamaz, diğer kökleri ve bağları susturmaz.
Antigravity konuşmasında her çalışma alanı bir köke ya da aynı bağa düşmelidir; biri dışarıdaysa
köprü sessiz kalır.

Otomatik kurulum (`--install`):
- İlgili harness'in global ayar dosyasını otomatik tespit eder ve köprü hook'larını güvenle ekler:
  - Claude Code: `~/.claude/settings.json` (özel `CLAUDE_CONFIG_DIR` varsa o dizin).
  - Codex: `$CODEX_HOME/hooks.json` (varsayılan `~/.codex/hooks.json`).
  - Antigravity: `~/.gemini/config/hooks.json`.
  - OpenCode: `~/.config/opencode/plugins/beyin-v3-bridge.js` (`XDG_CONFIG_HOME` varsa `$XDG_CONFIG_HOME/opencode/plugins`). OpenCode'un proje eklentisi yalnız vault içinde yüklendiği için köprü, dört yaşam döngüsü olayını `beyin_v3_bridge.py`'ye ileten yönetilen bir global eklenti yazar. Python yolu, köprü komutu ve proje kökleri eklentinin bir üst klasöründeki yönetilen `beyin-v3-bridge.json` dosyasındadır (`~/.config/opencode/beyin-v3-bridge.json`); eklenti bu dosyayı her olayda okur. Çalışan bir OpenCode 2.2.6 servisi, yerinde yeniden yazılan eklenti dosyasına rağmen önceden içe aktardığı modülü kullanmaya devam etti; kökler bu yüzden modülde tutulmaz. Kökleri daraltan yeniden kurulum ve `--uninstall` servisi yeniden başlatmadan bir sonraki olaydan itibaren geçerli olur. Vault ve proje kökleri dışında sessizdir; Companion verisi taşımaz. İki yoldan birinde kullanıcıya ait bir dosya varsa hiçbiri yazılmaz, kurulum hata vererek durur. `--uninstall` yalnız yönetilen iki dosyayı siler. Yolu `opencode debug paths` çıktısındaki `config` satırıyla karşılaştırın (1.19.5 ve 2.2.6'da var); OpenCode servisi başka bir `XDG_CONFIG_HOME` ile çalışıyorsa kurulumu aynı değerle yapın.
- **Otomatik `.bak` yedeği**: Var olan herhangi bir konfigürasyon dosyası değiştirilmeden önce yanına `.bak` uzantılı yedeği kaydedilir (örn. `hooks.json.bak`, `settings.json.bak`). Yedek yalnız sahibinin okuyabileceği izinle (0600) yazılır; dosya anahtar taşıyorsa diğer hesaplar kopyayı da okuyamaz. Eski yedekler silinmez, sonrakiler numaralanır (`settings.json.1.bak`, `settings.json.2.bak`).
- **Antigravity `GEMINI.md` işaretçisi**: `--harness antigravity --install` çalıştırıldığında, hook kaydına ek olarak kullanıcı ana dizinindeki `~/.gemini/config/GEMINI.md` dosyasına temel yönergeleri taşıyan idempotent bir blok (`<!-- beyin-v3-bridge:start --> ... <!-- beyin-v3-bridge:end -->`) eklenir veya güncellenir. Mevcut dosya varsa önce `GEMINI.md.bak` olarak yedeklenir. Antigravity bu dosyayı her çalışma alanında yükler; bu yüzden blokta vault konumu ve proje kökleri yazmaz. Blok modele yalnız vault yolunu bu genel metinden çıkarmamasını ve aramamasını söyler; yerel yönergeler (vault içinde açılan oturumda vault'un kendi hook'ları), kullanıcının açık komutları ve köprünün sonraki mesajları geçerli kalır. Mutlak Beyin CLI yolu köprünün kendi mesajlarındadır: seçilen proje köklerinde konuşma başındaki başlangıç notu ve düzenlemeden sonraki receipt hatırlatması. `--context-chars 0`, tam talimata yetmeyen küçük bir bütçe ya da kapalı `context_mode` ile başlangıç notu gelmez; receipt hatırlatması yine CLI yolunu verir, ondan önce yapılacak bir hafıza araması için yolu kullanıcı verir. Önceki sürümlerin bloğu vault konumunu ve proje köklerini içeriyordu. Güncelleme genel dosyalara dokunmaz; eski blok `--install` yeniden çalıştırılana kadar kalır ve `doctor` bunu söyler. Hook kaydı artık yoksa `bridge --harness antigravity --uninstall` sahipsiz bloğu kaldırır. Dosyada eşi olmayan bir köprü işareti ya da blok dışında eski bir `Vault konumu (veri):` satırı kaldıysa (eski kurulumun yarım kalmış bir kopyası), `--install`, `--uninstall` ve `doctor` dosyaya dokunmaz ve elle temizlenmesi gerektiğini söyler.

Bozuk JSON veya beklenmeyen hook listesi biçimi korunur; kurulum hata vererek durur.
Claude Code, Codex ve Antigravity hook JSON dosyalarında ve genel `GEMINI.md`
dosyasında kurulum ve kaldırma sembolik bağlantıyı koruyarak hedefi günceller.
Tek bağlantılı dosyalar, izinleri korunarak geçici dosya üzerinden değiştirilir. Windows'ta erişim
bilgileri farklıysa veya dosyada alternatif veri akışı varsa işlem durur.
Birden çok sabit bağlantısı (hardlink) olan dosyalar yerinde güncellenir.
Yerinde yazma kesilirse önceki içeriği geri yüklemek için `.bak` yedeği kullanılabilir.
Antigravity köprüsü de yalnız seçilen proje köklerinde çalışır; bu sınırı
`GEMINI.md` metni değil köprünün kendisi uygular. Yönerge Companion dosyalarını
otomatik okuma veya değiştirme talimatı vermez.

Global istemci ayarları vault güncellemesinin rollback kapsamına girmez.
Antigravity harness adı ve receipt biçimi 3.11.0'da zaten desteklenir; bu değişiklik
yeni bir harness veya hariç tutma bileşeni kaydetmez. 3.11.0'a dönüldüğünde mevcut
köprü komutları çalışabilir, ancak yeni `bridge --install` / `--uninstall` komutları
bulunmaz. Global köprüyü de kaldırmak istiyorsanız rollback öncesinde
`python3 beyin.py bridge --harness antigravity --uninstall` çalıştırın.
OpenCode köprüsü 3.12.0'dan sonra geldi; onu içermeyen bir sürüme dönmeden önce
`python3 beyin.py bridge --harness opencode --uninstall` çalıştırın. Rollback global
eklentiyi silmez: eklenti her OpenCode oturumunda vault'taki eski
`beyin_v3_bridge.py` dosyasını çağırmaya devam eder, eski sürüm `--harness opencode`
seçeneğini reddeder ve eklenti sessizce boş döner (bağlam ve kayıt yok, OpenCode
oturumu etkilenmez). Eski sürümde `bridge --harness opencode --uninstall` da
bulunmadığından, rollback sonrası kaldırmak için önce
`~/.config/opencode/beyin-v3-bridge.json`, sonra
`~/.config/opencode/plugins/beyin-v3-bridge.js` dosyasını elle silin
(`XDG_CONFIG_HOME` varsa `~/.config` yerine o dizin); `.bak` yedekleri OpenCode
tarafından yüklenmez. Beyin güncellemesi bu global dosyaları değiştirmez;
sürüm notu OpenCode köprüsünde değişiklik bildirirse `--install` komutunu yeniden
çalıştırın.

Pi hook JSON kullanmaz. Aynı kapsamlı bridge için vault-owned extension'ı
`pi -e /tam/yol/Beynim/.pi/extensions/beyin-v3.ts --beyin-project-root /tam/yol/Projelerim`
ile yükleyin. Birden çok kök, olay seçimi ve context bütçesi de Pi flag'leriyle
ayarlanabilir; [Pi belgesi](PI.md#explicit-bridge-from-another-project). Bu da
aynı startup/metadata sınırını kullanır; aşağıdaki dış-proje kapsamı Pi için de
geçerlidir. `--print-config --harness pi` kullanılmaz. Pi desteği olmayan bir
sürüme (3.12.0 ve öncesi) `rollback` veya `uninstall` yapmadan önce bu `-e` yolunu
kişisel Pi ayarından ve takma adlardan kaldırın; extension dosyası silinince Pi
`--beyin-project-root` bayrağını tanımaz ve açılmaz.

OpenBot için global bir hook ayar dosyası yoktur: `bridge --harness openbot` doğrudan
seçilen ajan çalışma klasörüne (`--project-root`) sınırlı `AGENTS.md` işaretçisi ile
`.agents/skills/beyin-v3/SKILL.md` ve `.claude/skills/beyin-v3/SKILL.md` becerilerini
yazar; ayrıntılar [OpenBot belgesinde](OPENBOT.md).

### 2. Manuel İnceleme ve Yazdırma (`--print-config`)

Dosyaları diske yazmadan yalnızca üretilecek JSON konfigürasyonunu görmek isterseniz `--print-config` kullanabilirsiniz:

```sh
python3 "/tam/yol/Beynim/beyin.py" bridge --harness claude \
  --project-root "/tam/yol/Projelerim" --print-config
```

Bu mod dosyaları değiştirmez. Üretilen `hooks` olay gruplarını ilgili global
dosyanın mevcut olay listelerine manuel olarak ekleyebilirsiniz.
OpenCode için çıktı JSON'dur ama hook grubu yerine yönetilen plugin dosyasının ve
ayar dosyasının yollarını ve üretilecek içeriklerini taşır (`plugin`, `content`,
`settings`, `settings_content`); dosyalar yine yazılmaz.
Önce mevcut ayarı yedekleyin. Dosyanın tamamını bu çıktıyla değiştirmeyin; diğer
ayarları ve hook'ları koruyun. Aynı köprüyü iki kez eklemeyin; bir proje için tek
hedef Beyin seçin. Komutlar mevcut Python ve kurulu scriptin mutlak yolunu taşır;
Windows'ta PowerShell encoded argümanları kullanılır. Başka bilgisayara taşırken
orada yeniden üretin. Codex sürümünüzün hook özelliğini etkinleştirin, `/hooks`
güven incelemesini tamamlayın ve istemcide yeni oturum açın. Araç güven hash'i veya
kullanıcı onayı üretmez.

JSON biçimi 21 Eylül 2026'da [Codex hooks](https://developers.openai.com/codex/hooks)
ve [Claude hooks](https://code.claude.com/docs/en/hooks) birincil belgeleriyle
karşılaştırıldı. Antigravity biçimi (adlandırılmış hook, `PreInvocation` ve `Stop` için
düz liste, `conversationId` ve `workspacePaths` alanları, komutun `hooks.json`
klasöründe çalışması) Antigravity CLI 1.2.16 ikilisine gömülü `hooks.json` belgesinden
alındı ve 10 Ekim 2026'da aynı sürümle Windows 11'de gerçek bir oturumda denendi;
1.2.3'e (macOS) gömülü belge de aynı biçimi tarif eder. `SessionStart` (düz liste), `PostToolUse`
(`matcher` ve `hooks` grubu), `toolCall.name`/`toolCall.args.Path` ve `continuationActive`
alanları 27 Kasım 2026'da Antigravity CLI 1.5.18 ikilisine gömülü belgeyle karşılaştırıldı ve
macOS'ta iki canlı `agy` oturumunda gözlendi. macOS ve Linux'ta canlı teslim
denenmedi. CLI simülasyonu gerçek Desktop hook teslimi kanıtı değildir;
kurulumdan sonra her istemcide aşağıdaki geri okumayı yapın.

## Vault'un yeri değiştiğinde

Vault'u başka klasöre ya da kullanıcı hesabına taşıdıysan önce
[taşıma ve state bağını yenileme adımlarını](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak)
tamamla. Vault kurulumu ve `--rebind-state`, genel istemci ayarlarındaki köprü
komutlarını yeniden yazmaz. Genel komutlar eski `beyin_v3_bridge.py` ve `--vault`
yolunu çağırmaya devam eder ([#618](https://github.com/avenoxai/avenoxbeyin/issues/618)).

- Otomatik köprü kurduğun her harness için **yeni vault klasöründe** önceki
  `bridge --install` komutunu yeniden çalıştır. Önceden seçtiğin bütün `--project-root`
  köklerini, özel `--event` listesini ve `--context-chars` bütçesini aynı komutta koru;
  yalnız tekrar verdiğin kökler kapsama alınır, olay ve bütçe verilmezse varsayılanları
  kullanılır. İstemcinin kullandığı hesap ve varsa özel `CLAUDE_CONFIG_DIR` /
  `CODEX_HOME` ile çalıştır. İlgili genel ayarda
  Beyin köprü handler'ları yenilenir, ilgisiz ayarlar korunur. Antigravity'nin
  `GEMINI.md` köprü işaretçisi yol taşımadığı için değişmez; önceki bir sürümün
  bloğu kaldıysa bu kurulum onu da yeniler. Reddedilen bir kök
  varsa (ev klasörü, disk kökü ya da artık vault'u içeren bir klasör) onun yerine
  kapsamak istediğiniz proje klasörlerini tek tek verin.
- Elle kurduysan aynı kapsam, olay ve bütçe seçenekleriyle yeni konumdan
  `--print-config` çıktısını üret ve genel ayarda yalnız eski Beyin köprü
  handler'larını değiştir. Dosyanın tamamını ezme.
- Claude, Codex ve Antigravity için kayıtlı komutların yeni vault yolundan üretilen
  `--print-config` çıktısıyla eşleştiğini kontrol et. Gerekli istemci hook güven
  incelemesini tamamla ve yeni oturum aç. `SessionStart` bağlamı açıksa izin verilen
  vault dışı bir projede köprünün verdiği `Beyin CLI` yolunun yeni vault'u
  gösterdiğini de doğrula.
  `doctor` içindeki `hook_paths: ok` yalnız vault içi hook'ları denetler; genel
  köprünün doğru yere baktığı anlamına gelmez.

Köprü komutu, kurulumu çalıştıran Python'un tam yolunu taşır. O Python kaldırılırsa (eski sürüm
silindi, etkin olan `.venv` klasörü gitti) o istemcinin köprü kancaları hiçbir klasörde
başlayamaz. `doctor` bunu `global_bridge_paths` altında `python_missing` olarak, `beyin.py durum` da
istemcinin adıyla söyler. `hook-reconcile` yalnız vault içi hook'ları onarır; köprüyü Kapı ile
kurduysan `beyin.py kapi kur`, proje köküyle kurduysan önceki seçimlerle `bridge --install`
komutunu kalıcı bir Python ile yeniden çalıştır.

Pi kullanıyorsan kişisel ayar veya takma addaki `-e` extension yolunu yeni vault'a
yönelt; proje kapsamı, olay ve bütçe seçimlerini koru. Pi için hook JSON üretilmez.

Genel ayarlar kullanıcıya aittir ve vault güncellemesinin rollback kapsamına girmez.

## Kapsam ve ayrı bütçe

- `SessionStart`, `Stop`, `PreCompact`, `SessionEnd` iletilir. `UserPromptSubmit`
  varsayılan kurulumda yoktur; yalnız Claude Code'da `--event UserPromptSubmit` ile
  istenirse kurulur ([ertelenmiş hatırlatma](#ertelenmiş-hatırlatma-isteğe-bağlı)).
- Claude ve Codex'te `Stop` seçiliyken kurulum ayrıca `PostToolUse` handler'ını
  yalnız dosya düzenleyen araçlara bağlar (`Edit|Write|apply_patch|MultiEdit|NotebookEdit`).
  Bu olay kuyruğa alınmaz, senkronizasyon başlatmaz ve bağlam eklemez; yalnız runtime
  klasöründe bu proje ve oturumun hash'iyle adlandırılmış küçük bir düzenleme işareti
  yazar. Yol, araç girdisi veya transcript saklanmaz. Kabuk komutuyla yapılan
  düzenlemeler bu olayı tetiklemez; `beyin.py` ile Claude Code Bash aracından ya da
  Antigravity `run_command` adımından yazılan not veya görev aynı işareti açar (Claude
  Code'un `CLAUDE_CODE_SESSION_ID`, Antigravity'nin `ANTIGRAVITY_CONVERSATION_ID`
  değeriyle). Bu işaretin adı komutun çalıştığı klasörden kurulur, köprünün Stop'u ise
  oturumun klasörüne (Claude Code'da hook'un `cwd` alanı, Antigravity'de ilk çalışma
  alanı) bakar. Komut vault içinde çalıştıysa yazım, köprünün `SessionStart`'ta bu oturuma
  verdiği anahtara sayılır; Stop ve makbuz kanıtı onu görür (#1738). Bunun için runtime
  klasöründeki `bridged-sessions/` altında yalnız istemci adı ve iki oturum hash'i tutulur
  (30 gün); aynı oturum vault içinde yeniden başlarsa kayıt silinir. Komut vault dışında
  başka bir klasörde, örneğin projenin bir alt klasöründe çalıştıysa köprünün Stop'u bu
  yazımı görmez.
- `--event SessionStart --event SessionEnd` ile olay kümesi daraltılabilir. `Stop`
  seçilmezse `PostToolUse` handler'ı da kurulmaz. Yeniden kurulum önceki köprü
  handler'larının hepsini kaldırıp seçilen kümeyi yazar.
- Antigravity'de `PreCompact` ve `SessionEnd` yoktur. Vault adaptörüyle aynı sınırlar kullanılır:
  konuşma başına bir kez çalışan `SessionStart` başlangıç talimatını verir. `invocationNum` her
  kullanıcı mesajında 0'dan başladığı için `PreInvocation` yalnız `SessionStart` gelmemiş bir
  konuşmada (o olayı göndermeyen istemci, güncellemeden önce açılmış konuşma) bir kez başlangıç
  sayılır (#903). Kullanıcı girdisi olmadan başlayan iç içe ajan konuşması (#885) vault
  adaptöründe olduğu gibi açılış ve checkpoint almaz; kullanıcı mesajı olmadan gelen uyanma turu
  (`initialNumSteps - 1` adımı `PLANNER_RESPONSE`) da başlangıç sayılmaz. Bu ayrım mesaj metnine
  bakmadan, `lastUserInput` alanının boş olup olmadığı, `initialNumSteps` ve `transcriptPath`
  içindeki adım türleriyle yapılır. 2 MB'ı aşan transcript'in ilk 64 KB'ı ile son 2 MB'ı satır
  sınırından okunur; arada okunmayan adım kalırsa `Stop` turu sayar. `PostToolUse` yalnız başarılı dosya yazımında (`write_file`, `edit_file`,
  `code_action`, IDE'deki `write_to_file`, `replace_file_content`, `multi_replace_file_content`;
  `matcher` grubu içinde) düzenleme penceresini açar ve `{}` döner. `Stop` yalnız
  `fullyIdle: true` iken ve tur normal bittiğinde sayılır. `error` boş değilse ya da
  `terminationReason` `NO_TOOL_CALL` veya `UNSPECIFIED` dışında bir değer taşıyorsa (kullanıcı
  iptali, hata, çağrı ya da token bütçesi sınırı gibi) `{"decision":"stop"}` döner; checkpoint
  kuyruğa alınmaz, hatırlatma yapılmaz ve düzenleme işareti sonraki normal `Stop`'a kalır. Bu iki
  alanı göndermeyen istemcide davranış değişmez. Normal bir `Stop`'ta receipt eksikse bir kez
  `{"decision":"continue"}` döner; `--context-fill on` açıksa en yeni `PLANNER_RESPONSE` eşiği
  aştığında da döner (bkz. `PREFERENCES.md`). Devam ettirilen `Stop` (`continuationActive: true` ya da
  `executionNum` 0'dan büyük; 1.5.18 devamdan sonraki `Stop`'u `continuationActive: false`, `executionNum: 1` ile gönderdi) aynı turda
  yeniden sormaz. `SessionStart` ve `PostToolUse`
  komutları `--native-event` taşımaz, olayı payload'daki `hookEventName`'den okur; bu yüzden
  3.17.0'a dönülürse o sürümün köprüsü bu iki kayda `{}` döner (yalnız 3.17.0 köprüsü sınandı). Hook komutu `hooks.json` klasöründe çalıştığı için proje, payload'daki ilk
  `workspacePaths` girdisidir; işlem çalışma dizinine düşülmez. Çalışma alanlarından biri vault
  veya kurulu başka bir vault ise köprü sessiz kalır, olaylar o vault'un yerel hook'larına kalır.
- `--context-chars 1500` başlangıç talimatı sınırıdır (0–4000). `0` enjeksiyonu
  kapatır. Tam talimat sığmazsa kesik komut yerine boş çıktı verilir.
- Başlangıçta receipt oturum kimliği, mutlak CLI yolu ve kaynaklı
  kayıt talimatı verilir: anlamlı işten sonra önce `note-create` ile sonuç veya kalıcı
  öğrenim vault notuna yazılır, sonra o not `receipt --ref` ile gösterilir. Mutlak CLI
  yolu bir kez yazılır; alt komutlar onunla başlar, böylece uzun yollar bütçeyi
  tüketmez. Companion, Last-Session, eski receipt veya kişisel not
  gövdesi harici projeye otomatik taşınmaz. Çalışma klasörü kasadaki bir projeye
  eşlenirse proje adı (kasadaki yazımıyla) ve `context "konu" --project PROJE` örneği de verilir; eşlenmeyen
  klasörde ne klasör adı ne de proje filtreli örnek gösterilir. Genel teknik soru için
  arama gerekmediği de yazılır. Issue'daki geçici sarmalayıcıdan bu noktada
  bilinçli olarak daha dar bir davranış seçildi.
  Antigravity dışında, `--project-root` ile seçilen Git deposuna ait alt klasörlerin proje ipucu depo kökünden çözülür.
- İstisna, isteğe bağlı `preferences --project-context on` ayarıdır: açıkken
  aynı projenin en yeni receipt özeti ve tarihi gelmiş görevleri kısa bir blok
  olarak eklenir, başka projelerden yalnız sayı gelir. Kapılar ve sınırlar
  [tercihler belgesinde](PREFERENCES.md#projeyi-tanıyan-oturum-başı).
  Görev durumunun ilk sözcüğü, vault açılışındaki gibi büyük/küçük harf ve
  Türkçe harf farklarından arındırılır: `Active` ve `waiting - tedarikçi` de
  kapsanır. İzinli durumlar `active`, `waiting`, `inbox` ile elle yazılan Türkçe
  `aktif`, `açık`, `bekliyor`, `beklemede` sözcükleridir; `blocked`, kapalı veya
  durumu eksik görevler bu listeye eklenmez.
- Yerel `auto_sync: false` / manual profil köprüyü susturur; `context_mode: off`
  başlangıç metnini susturur. Global seçenekler yerel tercih dosyasını değiştirmez.
  Mevcut kontrol aralığı korunur.
- Vault, alt klasörleri ve kendi `.beyin-runtime.json` dosyası olan başka
  vault'lar atlanır. Gerçek yollar çözülür; symlink ile kapsam dışına çıkılmaz.
  Ayrı vault kurulumu olmadan özel yerel hook bağladıysanız aynı projeye global
  köprüyü ayrıca bağlamayın.
- Cwd önceliği: payload, Claude için `CLAUDE_PROJECT_DIR`, işlem çalışma dizini
  (Antigravity için yalnız ilk `workspacePaths` girdisi).
  Geçersiz/izin dışı cwd ve eksik oturum kimliği kayıt oluşturmaz.
- OpenCode'da cwd oturum dizininden gelir (2.x `session.location.directory`, 1.x
  `session.directory`; oturum okunamazsa eklentinin yüklendiği klasör, 2.x
  `ctx.location.directory`, 1.x fabrika `directory`); sunucu süreç dizinine düşülmez.
  Klasör bilinmiyorsa eklenti olay göndermez, köprü de cwd'siz OpenCode olayını
  kaydetmez. Global
  eklenti her klasörde yüklenir ama köprü vault ve proje kökleri dışında `{}`
  döner; vault oturumları yerel eklentiyle bir kez kaydedilir.
- Kuyruk yalnız olay/harness/oturum hash'i, sınırlı proje etiketi, proje yolunun
  hash'i ve zamanı saklar. Tam cwd, prompt ve transcript saklanmaz. Aynı adlı
  klasörler hash ile ayrılır. Proje etiketi yerel metaveridir; sır içeren klasör
  adı kullanmayın. `no_memory: true` ve iç iş işareti kayıt oluşturmaz.
- Jev çağrısı, API anahtarı veya yeni daemon gerekmez. Global başlangıç otomatik
  update kontrolü de başlatmaz. Mevcut yerel worker senkronizasyonu kullanılır.

## Kaynaklı kayıt ve doğrulama

İş bitince ajan mevcut yetkisi kapsamında vault'ta sonuç kaynağı oluşturur;
hook'un verdiği `session` ile aşağıdaki biçimde receipt gönderir:

```json
{"event_id":"benzersiz-is-sonucu","summary":"Kaynakta belgelenen sonuç.",
 "refs":["notes/proje-sonucu.md"],"session":"HOOKUN_VERDIGI_OTURUM_HASHI"}
```

```sh
python3 "/tam/yol/Beynim/beyin.py" receipt --harness claude --file receipt.json --json
python3 "/tam/yol/Beynim/beyin.py" doctor --json
```

`refs` var olan vault-relative kaynaklara gider. Henüz kaynak yoksa önce
`note-create` ile not yazılır (stdin JSON: `{"source": "knowledge/concepts/AD.md", "text": "..."}`);
yeni kavram için `knowledge/index.md` satırı `note-read` / `note-edit` ile eklenir.
Harici repo dosyalarını veya konuşmaları sırf hook çalıştı diye kopyalamayın.

Stop hatırlatması vault içindeki oturumla aynı kuralı izler
([tercihler belgesi](PREFERENCES.md#stopta-receipt-hatırlatması)): düzenleme işareti
olan ve düzenlemelerden sonra aynı `session` değeriyle receipt yazılmamış oturumda
köprü Stop'u oturum başına bir kez engeller. Hatırlatma mutlak CLI yolunu bir kez
verir, önce `note-create`, sonra `receipt --ref` adımını ister; iş kalıcı bir şey
bırakmadıysa ajanın bunu tek cümleyle söylemesi yeterlidir. Receipt öğrenim beyan
eder ama `knowledge/` altında not yazılmamışsa aynı tek seferlik bilgi hatırlatması
gelir. Yalnız okuyan oturum, `stop_hook_active` taşıyan ikinci Stop, manual profil,
`no_memory: true` ve `BEYIN_V3_NO_RECEIPT_REMINDER=1` engellenmez. Başka projede
aynı ham oturum kimliği bu işareti göremez. Varsayılan kurulumda `UserPromptSubmit`
alınmadığı için `[kaydetme]` istem işareti köprüde okunmaz; Antigravity'de kullanıcının
mesajı `PreInvocation` ile geldiği için okunur. Checkpoint yalnız olayın
görüldüğünü gösterir; iş sonucu veya görev tamamlanması değildir.
`doctor --json` içindeki `receipt-gaps.json.checkpoints` alanında proje etiketi
ve `project_id` bulunur. Prompt olayları checkpoint yazmadığı için her turun eksiksiz
receipt kapsamı iddia edilmez. Ajan kayıt yazmadan kapanırsa worker özet uydurmaz.

### Ertelenmiş hatırlatma (isteğe bağlı)

Claude Code'da Stop'un engellenmesi yerine hatırlatmayı sonraki mesajda görmek için
köprüyü bu olayla kur. Ortam değişkeni gerekmez:

```sh
python3 beyin.py bridge --harness claude --project-root "/tam/yol/Projelerim" --install --event UserPromptSubmit
```

Tek başına verildiğinde varsayılan dört olaya eklenir; olay kümesi daraltılıyorsa `Stop`
da seçilmelidir. Kurulunca her mesajda kısa bir Python süreci çalışır. Bu olay kuyruğa
girmez, checkpoint yazmaz, senkronizasyon veya arama başlatmaz; yalnız aynı oturumun
bekleyen receipt ya da bağlam doluluğu hatırlatmasını bir kez ekler. Hatırlatma başka
oturuma taşınmaz: oturum yeni mesaj almadan kapanırsa gösterilmez. Bağlam sıkıştırılınca
bekleyen doluluk hatırlatması silinir. Olay kurulu değilse Stop eskisi gibi engeller. Olayı
kaldırmak için kurulumu `--event UserPromptSubmit` olmadan yinele.

Vault'un kendi Antigravity hook'u (`.agents/hooks.json`) da proje etiketini aynı kuralla,
ilk `workspacePaths` girdisinden alır. 3.9.0 ve öncesinde vault içindeki Antigravity
oturumları hook klasörünün adıyla (`.agents`) etiketleniyordu. Oturum kimliği değişmediği
için süren bir oturum bölünmez; etiketi ve `project_id` değeri ilk yeni olayda güncellenir,
yeni olay göndermeyen eski satırlar `.agents` olarak kalır. İlk çalışma alanı vault
dışındaki bir proje olan vault oturumu o projenin `project_id` değerini taşır (Claude ve
Codex'te payload `cwd` alanı için de böyledir); `--project-context on` iken bu oturumun
receipt özeti o projenin oturum başında görünebilir.

İzole testler üç harness, kapsam/çift tetiklenme korumaları, proje kökeni,
idempotence, eski checkpoint tablosu geçişi, receipt ile gap kapanması ve gerçek
kurulu ZIP'ten üretilen komutun harici cwd'de yürütülmesini kapsar. Kişisel global
ayarlar testlerde değiştirilmez. Gerçek istemcide yeni oturum açıp `doctor`
ile olay görüldüğünü ayrıca doğrulayın.

## Kapatma ve geri alma

Köprüyü kaldırmak için doğrudan `--uninstall` komutunu çalıştırabilirsiniz:

Kaldırmayı köprüyü kuran vault'tan çalıştırın. Başka bir vault köprüyü devralmak
istiyorsa kurulum komutuna açıkça `--replace` ekler. Sahibi belirsiz veya karışık
global yapılandırmalar korunur.

```sh
# Antigravity köprüsünü ve GEMINI.md işaretçisini temizleme:
py -3 beyin.py bridge --harness antigravity --uninstall

# Claude Code için:
python3 beyin.py bridge --harness claude --uninstall

# Codex için:
python3 beyin.py bridge --harness codex --uninstall

# OpenBot ajan çalışma alanı için:
python3 beyin.py bridge --harness openbot --project-root "/tam/yol/OpenBot/Agents/ajanim" --uninstall
```

Otomatik kaldırma (`--uninstall`):
- İlgili global ayar dosyasını (`hooks.json` veya `settings.json`) bularak yalnızca `beyin_v3_bridge` ile ilgili hook tanımlarını siler; diğer tüm kullanıcı ayarlarını ve özel hook'larını korur.
- Değişiklik öncesinde var olan dosyanın `.bak` yedeğini alır.
- Kurulumdan sonra başka değişiklik yapmadıysanız dosyayı `.bak` yedeğinden bayt bayt eski hâline getirir; yaptıysanız değişiklikleriniz kalır. Köprünün kendisinin oluşturduğu dosya boş kalırsa silinir.
- Antigravity için `~/.gemini/config/GEMINI.md` içerisindeki köprü bloğunu (`<!-- beyin-v3-bridge:start --> ... <!-- beyin-v3-bridge:end -->`) güvenle temizler; dosya başka metin içermiyorsa dosyayı da siler.
- OpenCode için önce `~/.config/opencode/beyin-v3-bridge.json`, sonra `~/.config/opencode/plugins/beyin-v3-bridge.js` dosyasını siler. Yönetilen işaretçiyi taşımayan dosyaya dokunmaz; kullanıcıya ait global eklentiler korunur. Çalışan servis eski modülü bellekte tutsa da ayar dosyası olmadan köprüyü çağırmaz.

Manuel kaldırma durumunda, global ayardan yalnız eklenen köprü handler'larını kaldırıp yeni oturum açın;
diğer handler'ları koruyun. Geçici susturma için manual profil kullanılabilir;
bu yerel otomatik işleri de durdurur.

Güncelleme sarmalayıcıyı diğer yönetilen runtime dosyalarıyla günceller; global
ayarlar kullanıcıya ait kalır. Bu yüzden düzenleme gözlemi (`PostToolUse`) daha önce
kurulmuş köprüye kendiliğinden eklenmez: güncellemeden sonra aynı `bridge --install`
komutunu yeniden çalıştırın. Komut satırı değişmediği için bu handler'ı içeren ayarla
eski bir sürüme dönülürse eski köprü `PostToolUse` olayına `{}` cevabı verir; eski
`--uninstall` da tüm olaylardaki köprü handler'larını kaldırır. Köprüyü içermeyen eski sürüme rollback veya
uninstall yapmadan **önce global handler'ları kaldırın** (`--uninstall`). 3.25.1'den sonraki bir
sürümle kurulan ya da yenilenen handler, vault betiği yoksa hiçbir şey çalıştırmadan 0 ile çıkar;
daha eski bir kurulumdan kalan handler olmayan scripti çalıştırır ve istemci hatası üretir. Yeniden etkinleştirirken güncel JSON'u
üretin ve gerekli güven incelemesini tamamlayın.

## Codex açılış maliyetini yerelde karşılaştırma

Köprünün kapsamını `--project-root` ile seçebilirsiniz. Alt dizinler de kapsama
girdiğinden devre dışı kalacak projeleri seçilen köklerin dışında tutun.
Genel teknik sorularda köprü hafıza araması istemez. Kasa içindeki yönetilen
`AGENTS.md` hafıza skill'ini görev gerektirince okumaya yönlendirir. Köprü
global Codex `AGENTS.md` dosyasını yazmaz. Kişisel yönergeler ayrıca yüklenebilir.
`--context-chars 0` köprünün açılış metnini kapatır.

Aşağıdaki POSIX denemesi için kaynak deposunun kökünden başlayın. İki koşul
aynı boş projeyi, sentetik kasayı, istemi ve Codex model ayarını kullanır.
Codex sağlayıcısına yalnız bu deneme ortamını verin. Ham JSONL dosyaları
komut, araç çıktısı ve yanıt içerebilir. Yerelde tutun.

```sh
(
repo=$PWD
deneme=$(mktemp -d)
mkdir -p "$deneme/project" "$deneme/vault" "$deneme/client"
export CODEX_HOME="$deneme/client"
codex login
python3 scripts/install_v3.py --vault "$deneme/vault" --state "$deneme/state"
cd "$deneme/project"
git init -q
istem='What is 7 + 5? Answer in one short sentence.'
codex exec --trust --ephemeral --json -s read-only "$istem" > "$deneme/baseline.jsonl"
printf '{}\n' > "$deneme/baseline-hook.json"

python3 "$deneme/vault/beyin.py" bridge --harness codex --project-root "$PWD" --install
# İstemci kanca onayı istiyorsa aynı CODEX_HOME ile Codex'te /hooks üzerinden inceleyin.
codex exec --ephemeral --json -s read-only "$istem" > "$deneme/enabled.jsonl"
python3 -c 'import json,os; print(json.dumps(dict(hook_event_name="SessionStart",session_id="sample",cwd=os.getcwd())))' |
  python3 "$deneme/vault/.claude/scripts/beyin_v3_bridge.py" --vault "$deneme/vault" --state "$deneme/state" --harness codex --project-root "$PWD" --event SessionStart > "$deneme/enabled-hook.json"

python3 "$repo/scripts/measure_codex_context.py" "$deneme/baseline.jsonl" "$deneme/enabled.jsonl" \
  --baseline-hook "$deneme/baseline-hook.json" --enabled-hook "$deneme/enabled-hook.json" --vault "$deneme/vault"
)
```

Her JSONL tek bir tamamlanmış tur içermeli. Rapor girdiyi, önbelleğe alınmış
girdiyi (girdinin bir bölümüdür) ve çıktıyı ayrı gösterir. Eksik sayaç
`null` olur. Tamamlanmayan koşulda karşılaştırma çıkış kodu 1 verir.
İsteğe bağlı `--vault` yönetilen talimat ve hafıza skill dosyalarının diskteki baytlarını gösterir. Bu boyutlar otomatik yükleme miktarını ölçmez. Kanca baytları ayrı bir SessionStart çağrısının UTF-8 metin boyudur.
Gerçek oturumda kancanın çalıştığını istemci kanca kaydında doğrulayın.
`memory_read_commands`, tamamlanan kabuk araçlarında hem bilinen bir okuma
komutu hem de talimat/companion dosyası adı geçenlerin sayısıdır. Bir
komutun dosyayı başarıyla okuduğunu kanıtlamaz. MCP çağrıları ayrıca sayılır.
Otomatik talimat yükleme kabuk çağrısı üretmeyebilir. Koşulları ters sırada
tekrarlamak önbellek ve yanıt değişkenliğini değerlendirmeye yardımcı olur.
