# Pi

Pi (`@earendil-works/pi-coding-agent`), [OMP](OMP.md)'den ayrı bir istemcidir. Pi 1.3 veya sonrası
gerekir.

1. Pi'yi vault klasöründe aç.
2. Kurucunun yazdığı `.pi/extensions/beyin-v3.ts` dosyasını incele ve proje güvenini onayla. Pi bu
   onay olmadan extension'ı ve `.agents/skills/` altındaki skill'leri yüklemez.
3. Yeni oturum aç. Beyin güncellemesinden sonra yeni oturum veya `/reload` gerekir.

Güven kararı `~/.pi/agent/trust.json` dosyasında durur; önceden güvendiğin vault için yeniden
sorulmaz. Print, JSON ve RPC modları soru soramaz: kayıtlı karar yoksa `--approve` ver, yoksa Pi
proje dosyalarını atlar.

## Çalıştığını kontrol et

Vault'a özel veri içermeyen bir deneme notu yaz, `python3 beyin.py sync` çalıştır (Windows'ta
`py -3 beyin.py sync`) ve yeni Pi oturumunda bilgiyi dosya okumadan sor. Yanıt gelmezse
`python3 beyin.py doctor --human` ve `python3 beyin.py context "<konu>" --harness pi` çıktısına bak.

Extension bir oturumda bağlam vermesin ve oturum olayı kaydetmesin istersen `pi --beyin-no-memory` ile aç.
Ajanın kendisinin çalıştırdığı `beyin.py` komutları yine kayıt yazar.

<a id="explicit-bridge-from-another-project"></a>
## Başka bir projeden kullanma

Extension kendiliğinden yalnız çalışma klasörü vault'un kendisi olan oturumda çalışır; vault'un alt
klasöründe veya başka projede sessizdir. Başka proje için vault'taki dosyayı kapsamıyla birlikte ver:

```sh
cd /tam/yol/Projelerim/proje
pi -e /tam/yol/Beynim/.pi/extensions/beyin-v3.ts --beyin-project-root /tam/yol/Projelerim
```

| Bayrak | Anlamı |
| --- | --- |
| `--beyin-project-root` | İzin verilen tek mutlak klasör; alt klasörleri de kapsar |
| `--beyin-project-roots '["/yol/is", "/yol/diger"]'` | Birden çok klasör; tek kökle birlikte kullanılabilir |
| `--beyin-bridge-context-chars N` | Başlangıç metni sınırı, 0-4000, varsayılan 1500; `0` metni kapatır |
| `--beyin-bridge-events SessionStart,SessionEnd` | Olayları daraltır; varsayılan `SessionStart,Stop,PreCompact,SessionEnd` |

Geçersiz kök, sınır veya olay adı kapsamı genişletmez, köprüyü kapatır. Seçilen kökün dışına çıkan
sembolik bağlantılar, vault'un alt klasörleri ve başka vault'lar reddedilir.

Köprü yalnız kısa başlangıç talimatını (CLI yolu ve receipt oturumu) verir ve oturum olaylarını
kaydeder. Her istemde arama yapmaz, companion dosyalarını taşımaz, dış projedeki düzenlemeleri izlemez;
receipt'i yalnız ajan `beyin.py` ile not ya da görev yazdıysa bir kez hatırlatır. Ajan `context --project PROJE` ve `receipt` komutlarını kendisi çalıştırır.
`preferences --project-context on` aynı projenin kısa bloğunu ekler. Ayrıntı:
[genel köprü](GLOBAL-BRIDGE.md).

Extension'ı global klasöre kopyalama; kurucu kopyayı güncellemez. Yolunu kişisel Pi ayarına
ekleyebilirsin, kök bayrağı yine gerekir. Bir Pi sürecinde birden çok Beyin extension'ı yüklenirse
bayraklar ve dış proje köprüsü ilk yüklenene aittir; diğerleri yalnız kendi vault'unda çalışır.
`bridge` komutu `--harness pi` ile kullanılmaz.

## Extension ne yapar

| Pi olayı | Beyin olayı |
| --- | --- |
| `session_start` | `SessionStart`; bağlam ilk kullanıcı istemine kadar bekletilir |
| `messageType: "user"` olan `before_agent_start` | `UserPromptSubmit`; bağlam bu istemle verilir |
| Başarılı `edit` ve `write` için `tool_result` | `PostToolUse`; not uyarısı varsa araç sonucuna eklenir |
| `agent_before_settle` | `Stop`; eksik receipt veya öğrenim için bir kez hatırlatır ve turu sürdürür |
| `session_before_compact` | `PreCompact` |
| `session_compact` | `SessionStart`; açılış bağlamı sonraki istemle yeniden verilir |
| `session_shutdown` | `SessionEnd`; `/reload` ve oturum değişiminde de gelir |

- Yarıda kesilen veya hatayla biten turda hatırlatma yapılmaz. Hatırlatma işareti düzenleme başına
  bir kezdir, sonsuz döngü kurmaz. [Oturum hedefi](RUNTIME.md) (`preferences --session-goal on`) açıksa sıkıştırmadan sonra hedef
  yeniden verilir.
- Her olay ortak Python komutunu en çok 6 saniye (Windows'ta 20) bekler. Komut başlamaz, süre dolar
  veya çıktı bozuk olursa bağlam eklenmez; Pi turu bozulmaz.
- Vault ve Python yolu kurulumda dosyaya yazılır; `BEYIN_PYTHON` Python'u değiştirir. State klasörü
  `.beyin-runtime.json` dosyasından okunur; dosya geçersizse extension hiçbir olaya bağlanmaz.
- Pi kabuğu `PI_SESSION_ID` verir. Buradan yapılan `note-create`, `task-create` ve `task-update`
  yazımları da hatırlatma penceresini açar; `--session` verilmeyen `receipt --harness pi` aynı
  oturumu kullanır. Pi başka bir istemcinin kabuğunda çalışıyorsa yazım iki oturumun da penceresini
  açar, yani diğeri bir kez fazladan sorabilir.
- Gizli ve güvenilmeyen notlar diğer istemcilerdeki gibi elenir. Beyin kuyruğu istem veya sohbet metni
  tutmaz; ama verilen bağlam Pi'nin kendi oturum kaydına girer, Beyin onu denetlemez.
- Mevcut [tercihler](PREFERENCES.md), `BEYIN_V3_SKIP` ve `BEYIN_V3_INTERNAL` Pi için de geçerlidir.

## Kaldırma ve eski sürüme dönme

Extension yalnız bütün isteğe bağlı bağlantılarla birlikte dışlanır:
`preferences --exclude-component adapters`, ardından kurulum veya güncelleme. Ayrı bir `adapters/pi`
adı yoktur, çünkü aynı vault'u kullanan 3.12.0 ve öncesi bilinmeyen adda güncellemeyi durdurur.
`.pi/settings.json` dosyana dokunulmaz.

3.12.0 veya öncesine dönmeden ya da `uninstall` yapmadan önce extension yolunu kişisel Pi ayarından
ve `pi -e` takma adlarından kaldır; dosya silinince Pi `--beyin-project-root` bayrağını tanımaz ve
açılmaz. Pi receipt'leri kaynakta `harness: manual` ve `client: pi` yazar; eski sürüm bunları manuel
receipt olarak okur, yeni sürüm yeniden Pi'ye bağlar.

## Doğrulama sınırı

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'v3_pi*test.py'
```

Extension'ı çalıştıran testler Bun ister, yoksa atlanır; CI Bun kurmaz. Bun yalnız test içindir.
`PI_TEST_PACKAGE=/tam/yol/node_modules/@earendil-works/pi-coding-agent` verilirse kurulu Pi paketinin
gerçek yükleyicisi de model çağırmadan denenir (1.3.0 ve 1.11.0 ile geçti).

Gerçek oturumlar Pi 1.3.0 ile denendi: Linux'ta gerçek modelle RPC, macOS'ta yerel test sunucusuyla TUI ve `-p`. Pi 1.11.0 Linux'ta sahte
modelle denendi ([canlı denemeler](LIVE-CLIENTS.md)). Windows'ta hiç denenmedi; Linux'ta TUI denenmedi.

Pi belgeleri: [extensions](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md),
[configuration](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/configuration.md),
[skills](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/skills.md).
