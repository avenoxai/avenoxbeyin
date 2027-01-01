# Genel köprü: kasa dışındaki proje klasörleri

Normal kurulum yalnız kasa içinde açılan oturumlarda çalışır. Köprü, seçtiğin proje klasörlerinde açılan oturumlara Beyin'in komutunu ve kısa bir kayıt talimatını verir. İsteğe bağlıdır; güncelleme onu kendiliğinden kurmaz.

**Projeleri tek tek bağlamak istiyorsan [Kapı](KAPI.md) daha kolaydır.** Bu sayfa şu durumlar içindir: bir üst klasörün altındaki bütün projeleri birden kapsamak, olayları veya bütçeyi seçmek, OpenBot ya da Pi kullanmak.

## Kur

Komutları kasa klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz.

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py bridge --harness claude --project-root "/tam/yol/Projelerim" --print-config` | Yalnız gösterir, yazmaz |
| `python3 beyin.py bridge --harness claude --project-root "/tam/yol/Projelerim" --install` | Kurar |

`--project-root` alt klasörleri de kapsar ve tekrarlanabilir. Sonra istemcide yeni bir oturum aç. Codex'te kanca özelliği açık olmalı ve yeni kancaları `/hooks` ile onaylamalısın.

| `--harness` | Yazılan dosya |
| --- | --- |
| `claude` | `~/.claude/settings.json` (`CLAUDE_CONFIG_DIR` varsa oradaki) |
| `codex` | `~/.codex/hooks.json` (`CODEX_HOME` varsa oradaki) |
| `antigravity` | `~/.gemini/config/hooks.json` ve `~/.gemini/config/GEMINI.md` içinde işaretli bir blok |
| `opencode` | `~/.config/opencode/beyin-v3-bridge.json` ve `~/.config/opencode/plugins/beyin-v3-bridge.js` (`XDG_CONFIG_HOME` varsa `~/.config` yerine o) |
| `openbot` | Genel ayar değil, verdiğin ajan klasöründeki dosyalar: [OPENBOT.md](OPENBOT.md) |

Pi bu komutu kullanmaz; kasanın uzantısını proje köküyle yükler: [PI.md](PI.md#explicit-bridge-from-another-project).

Bilmen gerekenler:

- **Yeniden kurulum öncekinin yerine geçer.** Bütün kökleri, `--event` ve `--context-chars` seçimlerini aynı komutta ver; vermediğin kök kapsamdan çıkar, vermediğin seçenek varsayılana döner.
- **Geniş kökler reddedilir** (`Project root is too broad`): ev klasörün, onun üst klasörleri, disk ya da bağlı birim kökü ve kasayı içeren klasörler.
- **Diğer ayarların korunur.** Değişen dosyanın önce yanına yalnız senin okuyabildiğin bir yedeği alınır: `settings.json.bak`, sonrakiler `settings.json.1.bak`. Bozuk JSON'da veya OpenCode yolunda sana ait bir dosya varsa hiçbir şey yazılmaz. Sembolik bağlantılar korunur; OpenCode dosyalarından biri sembolik bağlantıysa kurulum durur.
- **Her istemcide tek kasa.** Köprü başka kasaya aitse kurulum durur. Devralmak için `--replace` ekle.
- `--print-config` çıktısını elle ekleyeceksen yalnız içindeki olay gruplarını mevcut ayarına kat, dosyanın tamamını değiştirme. Komutlar bu bilgisayarın mutlak yollarını taşır.
- Çalışan OpenCode'u yeniden başlatman gerekmez: köklerdeki değişiklik ve kaldırma sonraki olayda geçerli olur.

### Antigravity'nin `GEMINI.md` bloğu

Antigravity bu dosyayı her çalışma alanında yükler. Bu yüzden blok kasanın yerini ve proje köklerini yazmaz, yalnız köprüyü tanıtır; Beyin komutu köprünün kendi mesajlarıyla gelir. `doctor` çıktısında `antigravity_pointer` varsa:

- `legacy_paths`: eski bir sürümün yol taşıyan bloğu kalmış. Kurulumu yinele. Köprüyü artık kullanmıyorsan `--uninstall` sahipsiz bloğu siler.
- `manual_cleanup`: dosyada yarım kalmış bir blok var. Beyin dosyaya dokunmaz; `<!-- beyin-v3-bridge:start -->` ve `<!-- beyin-v3-bridge:end -->` işaretlerini ve aralarındaki Beyin metnini elle temizle.

## Oturum ne alır

Oturum açılınca gelen not `Beyin bridge active` ile başlar. İçinde Beyin komutu, oturumun kayıt kimliği, sonucu nota ve makbuza yazma talimatı, varsa gözden geçirme tarihi gelmiş notların sayısı bulunur. Klasör kasadaki bir projeyle eşleşirse projenin adı (kasadaki yazımıyla) ve o projede arama örneği de gelir. Projenin kasada `Kurallar.md` dosyası varsa ajan onu okumaya yönlendirilir: yalnız yolu yazılır, `private` ise o da yazılmaz.

SQLite kilidi yüzünden proje kuralları doğrulanamazsa oturum kural yolu olmadan açılır. Köprü yalnızca son kilidin zamanını ve hata kodunu (`SQLITE_BUSY` veya `SQLITE_LOCKED`) yerel `state/bridge-busy.json` dosyasına yazmayı dener. Bu kayıt kuralın varlığını göstermez. Köprü her açılışta yeniden kontrol eder. Başarılı bir açılış eski kaydı silmez.

Companion notların, son oturum özetin ve not metinleri kendiliğinden gönderilmez. Ama ajan verilen komutla yalnız bu projede değil, bütün Beyin'de arama yapabilir. `visibility: private` notlar aramada çıkmaz; ajan yolunu biliyorsa onları da `note-read` ile okuyabilir.

İstersen aynı projenin son makbuz özetini ve tarihi gelmiş açık görevlerini `preferences --project-context on` ile ekletebilirsin: [PREFERENCES.md](PREFERENCES.md#projeyi-tanıyan-oturum-başı).

`--context-chars` bu notun üst sınırıdır: 0 ile 4000 arası, varsayılan 1500. `0` notu kapatır. Talimat kasa yolunun uzunluğuna göre yaklaşık 1.000 karakterdir; sınıra sığmazsa kesilmez, hiç gelmez.

Köprünün sustuğu yerler:

- Seçtiğin köklerin ve [Kapı](KAPI.md) ile bağlı klasörlerin dışı. Silinmiş bir kök diğerlerini etkilemez.
- Kasanın ve kurulu başka kasaların içi. Orada kasanın kendi kancaları çalışır.
- Antigravity'de çalışma alanlarından biri kapsam dışındaysa bütün konuşma.
- `preferences --profile manual` (yerel otomatik işleri de durdurur). `--context-mode off` yalnız açılış notunu kapatır.

## Kaynaklı kayıt ve doğrulama

Dosya düzenlenen bir oturum makbuz yazılmadan duracaksa köprü ajanı oturum başına bir kez durdurur ve önce `note-create`, sonra `receipt` ister (OpenCode'da bu hatırlatma yoktur). Kalıcı bir şey yoksa ajanın bunu söylemesi yeterlidir. Kurallar kasa içindekiyle aynıdır: [Stop'ta receipt hatırlatması](PREFERENCES.md#stopta-receipt-hatırlatması). İki fark vardır:

- `[kaydetme]` yazmak Claude Code ve Codex köprüsünde hatırlatmayı kapatmaz, çünkü mesajın okunmaz; Claude Code'da aşağıdaki ertelenmiş hatırlatma kuruluysa kapatır. Antigravity'de işaret okunur. Tamamen kapatmak için `BEYIN_V3_NO_RECEIPT_REMINDER=1` kullan.
- Kabuk komutuyla yapılan düzenlemeler görülmez. `beyin.py` ile yazılan not ve görevler Claude Code ve Antigravity'de sayılır. Komut başka bir klasörde çalıştıysa yalnız kasanın içi, Kapı ile bağlı proje ve (Claude Code'da) kendisi Git deposu olan proje kökünün altı aynı oturuma sayılır.

Ajanın gönderdiği makbuz şöyledir. `refs` kasada var olan kaynakları gösterir, `session` açılış notundaki değerdir:

```json
{"event_id":"benzersiz-is-sonucu","summary":"Kaynakta belgelenen sonuç.",
 "refs":["knowledge/concepts/proje-sonucu.md"],"session":"ACILIS_NOTUNDAKI_DEGER"}
```

```sh
python3 "/tam/yol/Beynim/beyin.py" receipt --harness claude --file receipt.json --json
```

**Çalışıyor mu?** Proje klasöründe yeni bir oturum aç ve ajana `Beyin bridge active` notunu görüp görmediğini sor. Olayın kasaya ulaştığını `python3 beyin.py doctor --human` çıktısındaki `claude: olay görüldü` gibi satırlar gösterir; bu satırlar kasa içindeki oturumları da sayar.

### Ertelenmiş hatırlatma (isteğe bağlı)

Yalnız Claude Code'da, Stop'u durdurmak yerine hatırlatmayı sonraki mesajına ekletebilirsin:

```sh
python3 beyin.py bridge --harness claude --project-root "/tam/yol/Projelerim" --install --event UserPromptSubmit
```

Tek başına verilince varsayılan olaylara eklenir; olayları daraltıyorsan `Stop` da seçili olmalıdır. Her mesajda kısa bir Python süreci çalışır. Mesajın kaydedilmez, arama yapılmaz. Oturum yeni mesaj almadan kapanırsa hatırlatma gösterilmez. Kaldırmak için kurulumu bu seçenek olmadan yinele.

## Olaylar ve kaydedilen bilgi

`--event` ile seçilebilen olaylar `SessionStart`, `Stop`, `PreCompact` ve `SessionEnd`'dir; varsayılan dördüdür. Antigravity'de yalnız `SessionStart` ve `Stop` vardır. `Stop` seçiliyken Claude Code, Codex ve Antigravity'ye dosya düzenlemesini gören `PostToolUse` kancası da yazılır.

Kasa dışındaki durum klasörüne olay adı, istemci, oturumun hash'i, proje klasörünün adı, yolunun hash'i ve zaman yazılır. Mesaj, tam yol, araç girdisi ve konuşma dökümü saklanmaz. Klasör adı açık yazıldığı için adında sır olmasın. Kök olarak bir Git deposu verdiysen alt klasörleri aynı proje sayılır (Antigravity hariç); düz bir üst klasör verdiysen her alt klasör ayrıdır.

Katkıcılar için Antigravity sözleşmesi:

- **Başlangıç:** `SessionStart` konuşma başına bir kez not verir. `invocationNum` her mesajda 0'dan başladığı için `PreInvocation` yalnız `SessionStart` görülmemiş konuşmada, bir kez başlangıç sayılır. Kullanıcı girdisi olmayan iç içe ajan ve uyanma turları not almaz. Proje, ilk `workspacePaths` girdisidir; kancanın çalışma klasörü kullanılmaz. `SessionStart` ve `PostToolUse` komutları `--native-event` taşımaz, olay `hookEventName` alanından okunur.
- **Stop:** yalnız `fullyIdle: true` iken ve tur normal bittiğinde sayılır. `error` doluysa ya da `terminationReason` `NO_TOOL_CALL` ve `UNSPECIFIED` dışında bir değerse `{"decision":"stop"}` döner, kayıt ve hatırlatma olmaz, düzenleme işareti sonraki normal Stop'a kalır. Bu alanlar yoksa tur normal sayılır. Makbuz eksikse ya da `--context-fill on` eşiği aşıldıysa `{"decision":"continue"}` döner. Devam ettirilen Stop (`continuationActive: true` ya da `executionNum` 0'dan büyük) yeniden sormaz. `rootConversationId` ile `conversationId` farklıysa olay bir alt ajanındır: alt ajan not almaz ve makbuz istenmez, yazdığı dosya ana konuşmaya sayılır. Bu alanı göndermeyen istemcide iç içe ajan turu mesaj metninden değil `lastUserInput`, `initialNumSteps` ve `transcriptPath` içindeki adım türlerinden anlaşılır. 2 MB üstündeki dökümün ilk 64 KB'ı ile son 2 MB'ı okunur; arada okunmayan adım kalırsa tur sayılır.

Canlı denemeler: Antigravity CLI 1.2.16 ile Windows 11'de (10 Ekim 2026) ve 1.5.18 ile macOS'ta (27 Kasım 2026). Linux'ta canlı Antigravity oturumu denenmedi.

<a id="vaultun-yeri-değiştiğinde"></a>
## Kasanın yeri değiştiğinde

Önce [taşıma adımlarını](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak) tamamla. Kurucu ve `--rebind-state` genel istemci ayarlarına dokunmaz; köprü eski yolu çağırmaya devam eder.

1. Yeni kasa klasöründe her istemci için `bridge --install` komutunu önceki bütün `--project-root`, `--event` ve `--context-chars` seçimlerinle yinele. `CLAUDE_CONFIG_DIR` gibi özel bir ayar klasörü kullanıyorsan aynı ortamla çalıştır. OpenBot'ta komuta `--replace` ekle. Kapı da kuruluysa ardından `kapi kur` çalıştır, yoksa `beyin-bagla` skill'i eski yolu gösterir. Yalnız Kapı kullanıyorsan `kapi kur` yeter.
2. Elle kurduysan yeni `--print-config` çıktısını al ve yalnız eski Beyin kancalarını değiştir. Pi kullanıyorsan `-e` yolunu yeni kasaya çevir.
3. `python3 beyin.py doctor --json` çalıştır. `global_bridge_paths` içinde `status: ok` olmalı. `stale` eski yolu kullananları listeler. `hook_paths` yalnız kasa içini denetler.
4. Codex'te kancaları yeniden onayla ve yeni oturum aç.

### Python kaldırıldıysa

Köprü komutu, kurulumu çalıştıran Python'un tam yolunu taşır. O Python silinirse (eski sürüm kaldırıldı, içinden kurduğun `.venv` gitti) köprü hiçbir klasörde başlamaz. `beyin.py durum` istemcinin adını söyler, `doctor` bunu `global_bridge_paths` içinde `python_missing` olarak gösterir. Kalıcı bir Python ile, Kapı kullanıyorsan `kapi kur`, köprüyü köklerle kurduysan aynı seçimlerle `bridge --install` çalıştır. `hook-reconcile` köprüyü onarmaz.

## Kaldır

Köprüyü kuran kasada çalıştır:

```sh
python3 beyin.py bridge --harness claude --uninstall
```

`codex`, `antigravity` ve `opencode` için aynıdır; `openbot` ayrıca `--project-root` ister. Yalnız Beyin'in kancaları ve `GEMINI.md` bloğu silinir. Kurulumdan sonra ayar dosyanı değiştirmediysen dosya bayt bayt eski haline döner, köprünün kendi oluşturduğu boş dosya silinir. OpenCode'da iki yönetilen dosya silinir, bunların yedeği alınmaz. Sonuçta `removed_count` 0 ise, `status` `uninstalled` dese de bir şey kaldırılmamıştır: köprü başka kasaya ait olabilir. Kapı bağların da köprüyle çalıştığından o istemcide onlar da durur; geri getirmek için `kapi kur` çalıştır.

**Güncelleme:** genel ayarlar güncellemeyle değişmez. Sürüm notu köprüde değişiklik bildirirse kurulumu aynı seçeneklerle yinele.

**Eski sürüme dönmeden veya kasayı kaldırmadan önce köprüyü kaldır.** `rollback` genel ayarlara dokunmaz. 3.25.1'den sonraki sürümlerle kurulan kanca, kasa yoksa sessizce geçer; daha eskisi her oturumda istemci hatası verir. OpenCode köprüsü 3.12.0 ve öncesinde yoktur: oraya döndükten sonra kaldırman gerekirse önce `beyin-v3-bridge.json`, sonra `plugins/beyin-v3-bridge.js` dosyasını elle sil. Kaldırma sırası: [UPDATE.md](UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et).

## Codex'te maliyeti ölçme

Kaynak depodaki betik, aynı istemle köprüsüz ve köprülü alınmış iki `codex exec --json` kaydının token sayılarını karşılaştırır:

```sh
python3 scripts/measure_codex_context.py koprusuz.jsonl koprulu.jsonl
```

Her kayıt tek bir tamamlanmış tur içermelidir, yoksa çıkış kodu 1 olur. Önbellekten gelen girdi, girdinin bir bölümüdür. Kayıtlar komut ve yanıt içerebilir, yerelde tut.
