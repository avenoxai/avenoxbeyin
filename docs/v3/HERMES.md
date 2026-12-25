# Hermes Agent

Beyin, [Hermes Agent](https://github.com/NousResearch/hermes-agent) mesajlarına kasandan ilgili notları ekler. Kurulum iki parçadır:

1. **Eklenti:** Telegram, Slack gibi mesajlaşma kanalları için yeterlidir.
2. **Yerel CLI/TUI uyarlaması:** Terminalde açtığın Hermes'in de otomatik bağlam alması için gerekir.

Kurucu gerekli dosyaları kasaya yazar. Hermes klasörüne dokunmaz; aşağıdaki adımları sen çalıştırırsın.

## Eklentiyi bağla

Her makinede, Hermes'i çalıştırdığın profil için bir kez yap. `HERMES_HOME` o profilin klasörüdür: varsayılanı macOS/Linux'ta `~/.hermes`, Windows'ta `%LOCALAPPDATA%\hermes`. Adlı profilde klasör `profiles/PROFIL` altındadır, komutlar `hermes -p PROFIL ...` biçiminde çalışır.

```sh
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
VAULT="/tam/yol/Kasam"
mkdir -p "$HERMES_HOME/plugins"
ln -s "$VAULT/.claude/hermes-plugin" "$HERMES_HOME/plugins/beyin-v3"
hermes plugins enable beyin-v3
hermes plugins list
```

Son komutun listesinde `beyin-v3` "enabled" görünmeli.

```powershell
$hermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA 'hermes' }
$vault = 'C:\tam\yol\Kasam'
New-Item -ItemType Directory -Force -Path (Join-Path $hermesHome 'plugins') | Out-Null
New-Item -ItemType Junction -Path (Join-Path $hermesHome 'plugins\beyin-v3') -Target (Join-Path $vault '.claude\hermes-plugin')
hermes plugins enable beyin-v3
hermes plugins list
```

Sonra bu profili kullanan Hermes'i (gateway, `hermes serve`, Desktop arka ucu veya CLI) yeniden başlat. Hermes sürecinde `BEYIN_VAULT` tanımlıysa eklenti kendi yazılı kasası yerine o kasayı kullanır.

Beyin'i kaldıracaksan önce aşağıdaki uyarlamayı `remove` ile geri al, `hermes plugins disable beyin-v3` çalıştır ve `plugins/beyin-v3` bağını sil.

<a id="enable-automatic-context-in-the-local-cli-and-tui"></a>
## Yerel CLI ve TUI'de otomatik bağlamı aç

Uyarlama Hermes'in kaynak kopyasına (Git checkout) uygulanır ve yalnız şu iki sürümü destekler:

| Hermes sürümü | Commit | Bağımlılıklar (Hermes kök klasöründe) |
| --- | --- | --- |
| `v0.23.5` | `a428f5344f77` | Node 26+, önce `source ./activate` (PowerShell: `. ./activate.ps1`), sonra `pnpm install --frozen-lockfile` |
| `0.22.2+1692.g22063fc` | `22063fc099ec` | O sürümün istediği Node, `npm ci` |

Kasa klasöründe çalıştır (Windows'ta `python3` yerine `py -3`):

```sh
python3 .claude/scripts/beyin_v3_hermes_compat.py check --checkout "/tam/yol/hermes-agent"
python3 .claude/scripts/beyin_v3_hermes_compat.py apply --checkout "/tam/yol/hermes-agent"
```

- `check` hiçbir şeyi değiştirmez; `stock` (uygulanmamış) veya `applied` (uygulanmış) der.
- `apply` kaynağı yamalar ve Hermes'in TUI'sini derler. Etkilenen dosyalarda kendi değişikliğin varsa veya derleme bağımlılıkları eksikse kaynağa dokunmadan durur.
- Derleme hata verirse kaynak yamalı kalır. Bağımlılıkları kurup `apply` komutunu yinele veya `remove` ile geri al.
- Araç "bundled TUI" derse `HERMES_TUI_DIR` değişkenini checkout'un `ui-tui` klasörüne ayarla; hem kurulumda hem Hermes'i açarken kalsın.

Sonra gateway'i ve istemcileri bu checkout'tan yeniden başlat. Artık kasada veya alt klasöründe açtığın `hermes` ve TUI, her mesajda bağlam alır.

Geri almak için, Hermes sürümünü değiştirmeden ve `node_modules` klasörünü silmeden **önce** aşağıdakini çalıştır ve Hermes'i yeniden başlat (`remove` da Node ve derleme bağımlılıklarını ister):

```sh
python3 .claude/scripts/beyin_v3_hermes_compat.py remove --checkout "/tam/yol/hermes-agent"
```

Desteklenmeyen sürümde, uzak gateway'de veya kaynak kopyası olmayan kurulumda uyarlama uygulanamaz. Kanallar yine çalışır, yerel CLI/TUI bağlam almaz. Hermes eklentiyi uyarlamasız yüklediğinde `beyin.py doctor --human` bunu `hermes:` satırında söyler.

Otomatik bağlam yoksa ajan, kasada açılan oturumda Hermes'in okuduğu `AGENTS.md` yönergesiyle hafızaya yine ulaşabilir. Kendin aramak için:

```sh
python3 beyin.py context "konu" --harness hermes
```

## Hangi mesaj bağlam alır?

| Mesajın geldiği yer | Beyin bağlamı |
| --- | --- |
| Kasada veya altında açılmış CLI/TUI (uyarlamalı) | Var |
| Kasa dışında açılmış CLI/TUI, kasada başlamış bir sohbeti sürdürse bile | Yok |
| Uyarlamasız CLI/TUI; klasörünü bildirmeyen Desktop ve ACP | Yok |
| Hermes'in yerleşik sohbet kanalları (Telegram, Discord, Slack, WhatsApp, e-posta ve diğerleri), `a2a`, `cron`, `webhook` | Var |
| `api_server`, `msgraph_webhook`, listede olmayan eklenti kanalları (örneğin `irc`) | Yok; aşağıdaki ayarla açılır |

İki şeyi bil:

- **Kanallarda kişi veya grup ayrımı yapılmaz.** Kanal bağlam alıyorsa oradaki grup sohbetleri de alır. `private` notlar yine dışarıda kalır.
- **Eklenen bağlam sohbet geçmişinde kalabilir.** Hermes eski mesajları bağlamıyla birlikte modele yeniden gönderebilir. Kasa içeriği bir işe gitmesin istiyorsan o sohbeti sürdürme, `/new` ile yenisini aç.

İlk mesaj oturum açılışı bağlamını (`SessionStart`), sonrakiler yalnız o mesajla ilgili notları (`UserPromptSubmit`) getirir. `beyin.py preferences` içindeki bağlam ayarları Hermes'te de geçerlidir.

## Kanal ayarı

Kanallar gözetimli (kişisel sohbet) veya gözetimsiz (bot, zamanlanmış iş) sayılır. İkisi de bağlam alır; fark makbuz hatırlatması ve oturum kapanışı (`SessionEnd`) kaydıdır, bunlar yalnız gözetimli kanalda vardır.

Varsayılan gözetimsizler: `a2a`, `cron`, `telegram`, `discord`, `slack`, `whatsapp`, `signal`, `matrix`, `email`, `sms`, `webhook`.

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py preferences --hermes-attended-platform slack` | Slack kişisel asistanın sayılır |
| `python3 beyin.py preferences --hermes-unattended-platform api_server` | Kanal bot olarak bağlam alır |
| `python3 beyin.py preferences --hermes-reset-platforms` | Varsayılana döner |

`api_server` kanalını herhangi bir yerel araç çağırabilir; yalnız kimin kullandığını biliyorsan aç. Ayar bu makinenin runtime klasöründe, `hermes-platforms.json` dosyasındadır. `cli`, `tui`, `desktop` gibi yerel adlar bu ayarla kanal yapılamaz.

## Makbuz

Hermes içindeki ajan makbuzu `beyin.py receipt --harness hermes` ile yazar. Gözetimli kanalda her 15 kullanıcı mesajında bir satırlık `[Hafıza]` hatırlatması gelir; makbuzu kendisi yazmaz, işi durdurmaz. Yerel CLI/TUI'de hatırlatma ve `SessionEnd` kaydı yoktur.

`doctor` içindeki "kapanış sinyali eksik" bu yüzden yerel ve gözetimsiz oturumlarda beklenen bir bilgidir. Eksik makbuz sayılmaz. Gözetimli kanalda da sekmeyi kapatmak veya bağlantının kopması Hermes'in kapanışı hemen bildirdiği anlamına gelmez.

## Güncellemeden sonra yerel oturumlar ve kanallar

Beyin güncellemesi diskteki eklentiyi yeniler, çalışan Hermes'i yeniden başlatmaz. Eklentinin etkin olduğu her profilde işler bitince gateway'i (`hermes gateway restart`) veya elle açtığın `hermes serve` / Desktop arka ucunu yeniden başlat.

Kayıtlı gateway eski eklentiyle açılmışsa `doctor` uyarır. Birden çok Hermes süreci aynı kasayı kullanıyorsa yalnız son açılan görünür; uyarı çıkmaması hepsinin güncel olduğunu kanıtlamaz.

Hermes'i yükselttiysen yeni checkout için `check` çalıştır; uyarlama yalnız yukarıdaki iki sürüme uygulanır.

## Sorun olursa

- **Hiç bağlam gelmiyor:** `hermes plugins list` çıktısına, sonra `python3 beyin.py doctor --human` çıktısına bak. `hermes:` satırı sorunu söyler; satır yoksa ve Hermes "Henüz oturum gözlenmeyen istemciler" arasındaysa Beyin henüz Hermes'ten olay almamıştır, eklenti bağını ve etkin profili denetle. Kasa bağlı değilse veya `.beyin-runtime.json` bozuksa eklenti devre dışı kalır, Hermes çalışmaya devam eder; düzeltip Hermes'i yeniden başlat.
- **Ara sıra gelmiyor:** Beyin her mesajda en çok 6 saniye (Windows'ta 20) beklenir, sonra Hermes bağlamsız sürer. Süreyi Hermes sürecinin ortamında `BEYIN_HERMES_HOOK_TIMEOUT` ile 1-25 saniye arasında değiştir (ondalık için nokta: `7.5`) ve yeniden başlat. Geçersiz değerde varsayılan kullanılır.
- **Kayıtlar:** Zaman aşımı ve başlatma hataları Hermes günlüğünde `beyin_v3_hermes` adıyla, diğerleri `doctor` çıktısında görünür. Mesaj metni kayda yazılmaz.

## Katkı verenler için

- Eklenti yalnız `pre_llm_call` (bağlam) ve `on_session_finalize` (`SessionEnd`) kancalarını kullanır. Hermes'te `on_session_end` her turda çalışır, sohbet kapanışı değildir; bağlanmaz. Araç ve sıkıştırma olayları da bağlanmaz; bu yüzden `edit_at = 0` "düzenleme yapılmadı" demek değildir.
- Yerel turda karar yalnız uyarlamanın verdiği `ctx.is_viewer_submission()` ve `ctx.submission_cwd()` ile alınır. Oturumun eski klasörü veya kanal etiketi kanıt sayılmaz; klasör bilinmiyorsa bağlam verilmez. Hermes 1.0'daki `ctx.turn_client()` de kanıt değildir: 1.0.0 ve 1.1.1'de denendi, yerel ve uzaktan bağlanan Desktop aynı değeri (`desktop`) gösterir, CLI ve TUI değer göndermez ([#1178](https://github.com/avenoxai/avenoxbeyin/issues/1178)).
- `hermes-turns.json` oturum kimliğinin SHA-256 özetini, sayacı, platformu ve son zamanı tutar; ham kimlik ve mesaj yoktur. En çok 200 oturum ve 7 gün saklanır. Yazım `hermes-turns.lock` altındadır; kilit dosyası silinmez. Bozuk dosyanın üstüne yazılmaz, sayım süreç belleğinde sürer.

### Yerel oturum denemesi

3.20.0 sürümü için Linux'ta, deneme kasası ve yerel model uç noktasıyla gerçek Hermes CLI/TUI denendi. Desteklenen iki sürümün her birinde 15 model isteği ve aynı oturuma bağlı 8 istemci çifti incelendi: kasada ve altında açılan terminal bağlam aldı, dışarıdan bağlanan terminalin yeni mesajı almadı, imzalı yerel webhook aldı.

Uzak mesajlaşma servisleri, Desktop ile uzak gateway ve macOS/Windows'ta canlı Hermes oturumu bu denemede yoktu.
