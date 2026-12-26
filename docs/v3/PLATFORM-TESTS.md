# Platform kanıtı ve kalan doğrulamalar

Kısaca: motor, kurucu, güncelleyici, kuyruk ve skill'ler Windows, macOS ve Ubuntu'da Python 3.11 ve
3.13 ile otomatik test edilir. Bu testler gerçek bir istemcinin (Claude Code, Codex, Desktop
uygulamaları...) hook'u çalıştırdığını kanıtlamaz; onlar [gerçek istemci kontrollerindedir](LIVE-CLIENTS.md).

Testler sentetik veri, geçici klasör ve geçici ev dizini kullanır; model çağırmaz, gerçek vault'a
dokunmaz. Kendi bilgisayarında çalıştırmak için:

```sh
python scripts/run_v3_tests.py
python scripts/evaluate_v3.py
```

## CI neyi kapsar

| İş akışı | Ortam | Ne çalışır |
| --- | --- | --- |
| `v3.yml` | Windows, macOS, Ubuntu; Python 3.11 ve 3.13 | Tüm V3 testleri ve sabit arama değerlendirmesi |
| `release.yml` | Aynı altı ortam | Sürüm ZIP'inden temiz kurulum; 3.0.2, 3.0.2 sonrası bir ara sürüm ve 3.1.0'dan güncelleme, geri alma, yarım işlemi tamamlama. Yayında indirilen paket yeniden doğrulanır |
| `windows.yml` | Windows ve Ubuntu, Python 3.13 | V2 motoru, PowerShell ön kontrolü, temiz kurulum, Antigravity adaptörü |
| `launcher-windows.yml` | Windows, Python 3.13 | Kullanıcı başlatıcısının npm ile kurulan gerçek Codex ve Claude Code komutlarını bulması |
| `jev-quality.yml` | Karar ölçümü Ubuntu; kurulum aynı altı ortam | İsteğe bağlı Jev'in kurulu pakette açılıp kapanması ve geri alınması |

- `v3.yml` içinde Windows testleri ikiye bölünür.
- `windows.yml` dışındaki işler yalnız ilgili dosyalar değişince başlar. Başlamayan iş, geçmiş test
  değildir.
- Tam testler yayın için elle başlatılan `release.yml` koşusunda yeniden çalışır.
- Bun kurulmaz: Pi ve OMP eklentilerini gerçekten çalıştıran testler Bun olmayan ortamda atlanır.
  OpenCode eklentisi testleri de `node` ister.
- Eski koşuların makine kayıtları [`evidence/`](evidence/) klasöründedir; bugünkü
  sürümün kanıtı değildir.

## Ne kanıtlanmadı

- Gerçek istemcide hook teslimi, güven onayı, model yanıtı ve sıkıştırma. Codex Desktop'ta otomatik
  bağlam denemesinin sonucu [gerçek istemci kontrollerindedir](LIVE-CLIENTS.md).
- Windows'ta istemcilerin genel davranışı. Orada yalnız tek tek gerçek oturumlar denendi: Antigravity
  CLI 1.2.16 ile [köprü](GLOBAL-BRIDGE.md), Claude Code 2.1.296 ve Codex 0.155.1 ile
  [Yakala ajanı](YAKALA.md).
- Genel arama kalitesi. Değerlendirme küçük ve sentetiktir: [semantik sözleşme](SEMANTIC-TEST-CONTRACT.md).
- Olayların tam bir kez teslimi. İstemci sabit bir olay kimliği göndermezse aynı olay iki kez gelebilir;
  kaynak eşitlemesi tekrarlanınca aynı sonucu verdiği için yeni bir kopya oluşmaz.

## Hook sözleşmesi

`beyin_v3_hook.py --vault PATH --state PATH --harness codex|claude|antigravity|hermes|opencode|omp|kiro|pi`
stdin'den bir JSON olayı okur. Antigravity dışındaki istemciler bağlamı
`hookSpecificOutput.additionalContext` içinde alır; [Kiro](KIRO.md), [Hermes](HERMES.md),
[OpenCode](OPENCODE.md), [OMP](OMP.md) ve [Pi](PI.md) adaptörleri bunu kendi biçimlerine çevirir.

Olay önce kuyruğa yazılır (istem metni değil, yalnız olay bilgisi), eşitleme arka planda yapılır.
Başarısız iş kuyrukta kalır ve yeniden denenir. `--drain-queue` kuyruğu hemen işler;
`BEYIN_V3_NO_SPAWN=1` arka plan sürecini kapatır, eşitlenmiş bağlam yine okunur. Windows'ta kurulu
komut yalnız yerleşik `powershell.exe` kullanır; PowerShell 7 gerekmez.

### Cursor

Güvendiğin kasa klasörünü aç. `Settings > Agents > Third-Party Imports` altında
`Include Third-Party Plugins, Skills, and Other Configs` açıksa Cursor, Beyin'in kurduğu
`.claude/settings.local.json` dosyasını okur. Aynı komutları `.cursor/hooks.json` içine
kopyalarsan iki kez çalışabilir. [Cursor ayarları](https://cursor.com/docs/reference/third-party-hooks) (23 Kasım 2026).
Komutların çalışıp çalışmadığını [Customize > Hooks](https://grok.com/product/build/changelog) bölümünde görebilirsin (16 Aralık 2026).

Ajan bir dosyayı değiştirip iş kaydı yazmadan bitirirse Beyin'in hatırlatması yeni bir mesaj
başlatabilir. Bu oturumda iş kaydı istemiyorsan ilk mesajına `[kaydetme]` ekle.

[Altı olayı](https://cursor.com/docs/agent/hooks) (9 Aralık 2026) kurulu komutlara göndererek denedik.
Aranan not komutun yanıtında yer aldı. Cursor'un bu yanıtı modele ilettiğini doğrulamadık.
Not gelmezse ajana “Beyin'de Turnusol fenerini ara” gibi bir istek yaz veya kasa klasöründe
`python3 beyin.py context "Turnusol feneri"` çalıştır. Windows'ta `python3` yerine `py -3` yaz.

### Antigravity

Dört olay kurulur: `SessionStart`, `PreInvocation`, `PostToolUse`, `Stop`. Bağlam
`injectSteps[].ephemeralMessage` ile verilir.

- **`SessionStart`** konuşmada bir kez açılışı verir, arama yapmaz. Kullanıcı girdisi olmadan başlayan
  konuşma (iç içe ajan) hiçbir şey almaz.
- **`PreInvocation`** yalnız `invocationNum` 0 iken çalışır; Antigravity bunu her kullanıcı mesajında
  sıfırlar. İlk mesaj dahil her mesajın `lastUserInput` metni için arama yapar. Konuşma `SessionStart`
  almadıysa önce açılışı bir kez verir. Aynı turun sonraki çağrıları bağlamı yinelemez.
- **Sıkıştırma:** Antigravity `PreCompact` göndermez. Mesajın ilk `PreInvocation` çağrısı transcript'te
  yeni bir `CHECKPOINT` adımı (`source: SYSTEM`) görürse o mesajı sıkıştırma sonrası ilk mesaj sayar:
  tekrar ve doluluk sayaçları sıfırlanır, oturumun kartı yeniden verilir. Tur ortasındaki sıkıştırma
  sonraki mesajda fark edilir.
- **`PostToolUse`** yalnız başarılı dosya yazımında düzenleme penceresini açar ve `{}` döner. Uyarı
  varsa `<state>/antigravity-notices/` içinde bekler ve aynı konuşmanın sonraki `PreInvocation`
  çağrısında bir kez verilir; bir saatten eski uyarı düşer.
- **Uyanma turu:** `initialNumSteps - 1` numaralı adım `PLANNER_RESPONSE` ise `PreInvocation` onu
  kullanıcı mesajı saymaz ve sessiz kalır.

`Stop` yalnız `fullyIdle: true` iken ve tur normal bittiyse kaydedilir. `error` boş değilse ya da
`terminationReason` `NO_TOOL_CALL` veya `UNSPECIFIED` dışında bir değerse (iptal, hata, çağrı veya token
sınırı) yanıt `{"decision":"stop"}` olur: kayıt ve hatırlatma yapılmaz, düzenleme işareti sonraki normal
`Stop`'u bekler. Bu iki alanı göndermeyen istemci normal sayılır. Dosya düzenlenmiş ama receipt
yazılmamışsa normal `Stop` bir kez `{"decision":"continue"}` döner; `--context-fill on` açıksa en yeni
`PLANNER_RESPONSE` doluluk eşiğini aştığında da döner. Devam ettirilmiş `Stop` (`continuationActive` true
veya `executionNum` 0'dan büyük) yeniden sormaz; diğer her durumda, atlanan ve hatalı yollar dahil, yanıt
`{"decision":"stop"}` olur. `rootConversationId` ile `conversationId` farklıysa olay bir alt ajanındır: alt ajan
bağlam almaz, `Stop` ondan makbuz istemez, yazdığı dosya ana konuşmaya sayılır. Bu alan yoksa iç içe ajan
mesaj metniyle değil öbür alanlarla ayrılır: `lastUserInput` boşsa ve
`transcriptPath` içinde `PLANNER_RESPONSE` olup `USER_INPUT` yoksa `Stop` sessiz kalır (uyanma turunu
`PreInvocation` `initialNumSteps` ile ayırır). 2 MB'ı aşan transcript'in ilk 64 KB'ı ile son 2 MB'ı satır
sınırından okunur; arada okunmamış adım kalırsa veya dosya güvenle okunamazsa `Stop` turu sayar.
