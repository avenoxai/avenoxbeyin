# Gerçek istemci denemeleri

Hangi istemcinin Beyin'le gerçekten denendiğini gösteren tarihli kayıt. Her deneme o günkü Beyin dosyalarını kapsar, sonraki sürümler için kanıt değildir. Çevrimdışı ve CI testleri ayrıdır: [platform testleri](PLATFORM-TESTS.md).

## 25 Aralık 2026: güncel istemci sürümleri

Linux'ta geçici ev klasörü, yapay kasa ve sahte bir yerel model adresiyle, hesaba giriş yapılmadan denendi. "Yüklendi", istemcinin çıktısında veya günlüğünde bir Beyin dosyası için uyarı ya da hata olmadığı anlamına gelir.

| İstemci | Yüklendi | Görülen olaylar | Bağlam model isteğinde |
| --- | --- | --- | --- |
| Claude Code 2.1.358 | Evet | Altısı da | Var |
| Codex CLI 0.180.0 | Evet, hook incelemesinden sonra | Altısı da; etkileşimli ekranda `SessionEnd` arka plan sürecinden geç gelebilir | Var |
| OpenCode 1.19.6 ve 2.6.7 | Evet | Altısı da | Var |
| Pi 1.11.0 | Evet, güven verildikten sonra | Beşi; sıkıştırma yalnız taklit olayla | Var |
| OMP 19.8.14 | Evet | Beşi; sıkıştırma denenmedi | Var |
| Kiro CLI 3.14.0 | Evet, dört hook da etkin | Hiçbiri: mesaj göndermek giriş ister | Bakılmadı |
| Antigravity CLI | Denenemedi (indirme engellendi) | 1.6.4'e kadar resmi değişiklik listesi okundu; kurulan biçimi bozan bir değişiklik yok | Bakılmadı |

Biçimler [Claude Code hook belgesi](https://code.claude.com/docs/en/hooks) (25 Aralık 2026'da okundu), `openai/codex` kaynağı (`rust-v0.180.0`) ve OpenCode, Pi, OMP ve Kiro paketlerindeki belgelerle karşılaştırıldı. IDE ve masaüstü uygulamaları, Windows, macOS ve gerçek modeller bu denemede yoktu.

## 16 Eylül 2026: gerçek modellerle

macOS'ta geçici ve yapay bir kasayla denendi.

### Otomatik bağlam ve skill

Bilgi sorusunda modelden dosya veya araç kullanmadan, yalnız hook'un getirdiği bağlamdan yanıt istendi; Claude'da araçlar ayrıca kapalıydı. Skill denemesinde yanıt yalnız `SKILL.md` içindeydi. Sonuçlar beklenen değerle karşılaştırıldı.

| İstemci | Model | Nottaki bilgi | Ortak skill | Not değişince yeni oturum |
| --- | --- | --- | --- | --- |
| Codex CLI 0.153.3 | `gpt-5.6-sol` | Doğru | Doğru | Yeni değer geldi |
| Claude Code 2.1.271 | `sonnet` | Doğru | Doğru | Yeni değer geldi |
| Antigravity CLI (sürüm kaydedilmedi) | `claude-sonnet-4-6` | Doğru | İlk denemede fazladan metin, ikincide doğru | Denenmedi |

Kasadaki `private` işaretli deneme metni hiçbir yanıtta görünmedi. Bu yalnız Beyin'in eklediği bağlamı kapsar; dosya okuma izni olan bir ajan özel dosyayı başka araçla yine açabilir. [Kanıt](evidence/live-clients.json)

### Görev, not ve makbuz yazma

Claude Code (`sonnet`), Codex CLI (`gpt-5.6-sol`) ve Antigravity (`claude-sonnet-4-6`) `beyin` skill'iyle bir görev, bir karar notu ve bir makbuz yazdı; istenen alanlar doğruydu. Antigravity bunu etkileşimli oturumda, komut izinleri tek tek verilerek yaptı; makbuzu ikinci oturumda tamamladı. Antigravity'nin metni istenmeyen çıkarımlar da içeriyordu; denetim yalnız istenen alanları kapsar.

Ekransız (`-p`) Antigravity ise yazmaları reddettiği halde `SUCCESS` döndürdü. Çıkış koduna güvenme; `denied_actions` alanına ve dosyalara bak. [Kanıt](evidence/product-live-clients.json)

### Codex Desktop

**Otomatik hook bağlamı gelmedi.** Klasöre güven ve hook incelemesi yapıldıktan, görev yeniden yüklendikten sonra da sonuç aynıydı (Desktop motoru 0.154.0-alpha.6.2). Skill ile açıkça çağrılan `context`, görev ve makbuz komutları çalıştı. Desktop'ta otomatik bağlam doğrulanmış sayılmaz. [Kanıt](evidence/desktop-workflow.json)

## Denemeyi yinelemek

Önce kasa klasörüne istemcide güven; Codex'te hook'ları `/hooks` ile incele. Soruda beklenen yanıtı yazma ve istemcinin son yanıt alanını karşılaştır.

```sh
claude -p "SORU" --model sonnet --setting-sources project,local --strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools '' --output-format json
codex exec --skip-git-repo-check -C "KASA" -m gpt-5.6-sol -c model_reasoning_effort='"low"' --sandbox read-only --json "SORU"
agy --add-dir "KASA" --mode plan --model claude-sonnet-4-6 --sandbox --output-format json --print-timeout 90s -p "SORU"
```

- Betikten çalıştırırken stdin'i kapat (macOS/Linux'ta `< /dev/null`). Codex için ayrı bir deneme `CODEX_HOME` klasörü kullan.
- Claude'da skill denemesi için `--tools ''` yerine `--tools Read,Skill` ver.
- Claude'u kasa klasöründe çalıştır. `--bare` hook'ları atlar.
- Codex'te `--ignore-user-config` ile proje hook'ları yüklenmedi.
- Antigravity ekransız çalışırken `--add-dir` gerekir; yalnız klasöre geçmek hook'ları yüklemedi.

## Burada doğrulanmayanlar

- Windows'ta canlı oturum, Linux'ta gerçek modelle oturum.
- İstemcinin çökmesi.
- Genel model doğruluğu. Bunlar dar, tek bilgilik denemelerdir.
- DSH ve Kiro'da çalışan bir oturum. Diğer istemcilerin denemeleri kendi sayfalarındadır: [Hermes](HERMES.md#yerel-oturum-denemesi), [Pi](PI.md), [OMP](OMP.md), [genel köprüde Antigravity](GLOBAL-BRIDGE.md).
