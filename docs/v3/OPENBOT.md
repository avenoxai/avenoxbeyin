# OpenBot desteği: çalışma alanı köprüsü ve CLI kullanımı

[OpenBot](https://github.com/nightly-labs/openbot) her ajanı kendi çalışma klasöründe (`~/OpenBot/Agents/<ajan>`) çalıştırır ve altında seçilen sağlayıcıyı (`claude`, `opencode`, `codex`, `hermes`, `grok`, `pi` vb.) kullanır. Ayrı yerel çalışma alanları kasanın dışında kaldığı için OpenBot desteği iki katmandan oluşur:

1. **Çekirdek CLI ve makbuz uyumu (`--harness openbot`):** `beyin.py context --harness openbot` ve `beyin.py receipt --harness openbot`.
2. **Ajan çalışma alanı köprüsü (`bridge --harness openbot`):** Seçilen OpenBot ajan klasörüne sınırlı `AGENTS.md` işaretçisi ve OpenBot'un çift klasör kuralına uygun yönetilen skill (`.agents/skills/beyin-v3/SKILL.md` ve `.claude/skills/beyin-v3/SKILL.md`) ekler.

## Kurulum

Kendi kasanda (vault kökünde) OpenBot ajanının çalışma klasörünü köprüle:

```sh
# macOS / Linux
python3 beyin.py bridge --harness openbot --project-root "/tam/yol/OpenBot/Agents/ajanim" --install

# Windows
py -3 beyin.py bridge --harness openbot --project-root "C:\Users\ad\OpenBot\Agents\ajanim" --install
```

Diske yazmadan önce planı ve salt okunur OpenBot incelemesini görmek için `--print-config` kullan:

```sh
python3 beyin.py bridge --harness openbot --project-root "/tam/yol/OpenBot/Agents/ajanim" --print-config
```

Kurucu yalnızca açıkça verilen `--project-root` dizinine yazar:
- Mevcut `AGENTS.md` içeriğini koruyarak `.bak` yedeği alır ve yalnızca `<!-- beyin-v3-openbot:start --> ... <!-- beyin-v3-openbot:end -->` bloğunu ekler/günceller.
- `.agents/skills/beyin-v3/SKILL.md` ve `.claude/skills/beyin-v3/SKILL.md` dosyalarını kurar (OpenBot sağlayıcı değişiminde skill'lerin kaybolmaması için her iki dizini birlikte tarar).
- Kullanıcıya ait işaretsiz dosyaları ve sembolik bağlantıları/junction hedeflerini kesinlikle ezmez.

## Sağlayıcıya göre tamamlayıcı ayarlar

Kurulu `openbot.db` dosyası varsa `--install` ve `--print-config` bunu **salt okunur** (`?mode=ro`) inceleyip yalnızca ajan yapılandırma bayraklarını denetler (sohbet içeriği, mesajlar veya sırlar okunmaz):

- **Alt sağlayıcı köprüsü:** Ajanın kullandığı motor `claude`, `opencode` veya `codex` ise aynı ajan klasörü için [global köprüyü](GLOBAL-BRIDGE.md) de kurabilirsin (`--harness <sağlayıcı> --project-root "<ajan-klasörü>" --install`).
- **Claude `Workspace only` sınırı (`allowManagedHooksOnly`):** OpenBot içinde `Claude` sağlayıcısı `Workspace only` modunda başlatıldığında yönetilen ayarlarla kullanıcı/proje Claude hook'ları devre dışı kalır (bkz. OpenBot [#3736](https://github.com/nightly-labs/openbot/issues/3736), [#8390](https://github.com/nightly-labs/openbot/issues/8390)). Bu mod ayrıca proje/yerel Claude ayarlarını yüklemez ([`claude-workspace-sandbox.ts`](https://github.com/nightly-labs/openbot/blob/13f186a40ba2/src/backend/claude-workspace-sandbox.ts), [`claude-client.ts`](https://github.com/nightly-labs/openbot/blob/13f186a40ba2/src/backend/claude-client.ts) içindeki `claudeSettingSources`). Beyin'in Claude köprüsü (`bridge --harness claude`) hook'ları kullanıcı ayarına (`~/.claude/settings.json`) yazar; OpenBot bu dosyayı yalnız sağlayıcı ayarlarındaki **`Use my Claude Code setup`** seçeneği açıkken yükler. Bu yüzden hook teslimi için iki koşul gerekir: ajanda `Full access` **ve** `Use my Claude Code setup` açık. Bu seçenek ajan kaydında değil sağlayıcı ayarında tutulduğundan `openbot.db` denetimi onu göremez. Koşullar sağlanmazsa ajan yine `AGENTS.md` ve `beyin-v3` skill'i üzerinden `beyin.py` CLI kullanır.
- **Yerleşik OpenBot hafızası:** Çift/çelişkili hafıza birikmesini önlemek için Beyin kullanan ajanlarda OpenBot ayarlarından ajanın kendi yerleşik hafızasını (`memory`) kapatman önerilir.
- **Ek klasörler:** Kasa kökünü ajanın `Additional folders` listesine ekleyerek (veya `Full access` vererek) notların doğrudan okunmasına izin ver.

## Açık CLI ve makbuz rollback uyumu

```sh
python3 "<vault>/beyin.py" --vault "<vault>" context "<soru>" --harness openbot --json
python3 "<vault>/beyin.py" --vault "<vault>" receipt --harness openbot --event-id "<tekil>" --summary "<özet>" --ref "<not-yolu>" --json
```

OpenBot makbuzları kaynak dosyaya `harness: manual` + `client: openbot` biçiminde yazılır. Yeni sürüm bunu `openbot` olarak indeksler; 3.12.0–3.18.0 gibi önceki sürümlere rollback yapıldığında eski `sync` yabancı alanı yok sayıp makbuzu `manual` olarak okumayı sürdürür.

## Kaldırma

```sh
python3 beyin.py bridge --harness openbot --project-root "/tam/yol/OpenBot/Agents/ajanim" --uninstall
```

Yalnızca `<!-- beyin-v3-openbot:start -->` bloğu ve `beyin-v3-openbot-skill` işaretli skill dosyaları kaldırılır; ajanın kendi talimatları (`.bak` yedeğiyle) ve diğer skill'leri korunur.

## Doğrulama sınırı

Çevrimdışı test paketi CLI (`context`/`receipt`), makbuz rollback uyumu, köprü kurulumu/kaldırma, kullanıcı dosyası/sembolik bağlantı koruması, salt okunur `openbot.db` incelemesi ve ZIP paket kurulumu/geri alma adımlarını sentetik dizinlerle doğrular. Canlı OpenBot masaüstü veya barındırılan sunucu uygulaması CI içinde çalıştırılmaz. [Gerçek istemci kontrolleri](LIVE-CLIENTS.md).
