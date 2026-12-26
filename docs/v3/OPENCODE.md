# OpenCode

OpenCode'u vault klasöründe aç. Kurucu `.opencode/plugins/beyin-v3.js` dosyasını yazmıştır ve
OpenCode bu klasörde onu kendisi yükler; ayrıca bağlama veya etkinleştirme adımı yoktur.

OpenCode 1.3.4 ve sonrası ile 2.x aynı dosyayı kullanır. Daha eski bir sürüm eklentiyi yüklerken
hata verir: OpenCode'u güncelle, yönetilen dosyayı düzenleme (`beyin.py update` değiştirilmiş
yönetilen dosyada durur).

## Çalıştığını kontrol et

1. Vault'a özel veri içermeyen bir deneme notu yaz ve `python3 beyin.py sync` çalıştır
   (Windows'ta `py -3 beyin.py sync`).
2. OpenCode'da yeni oturum aç, nottaki bilgiyi dosya okumadan sor.
3. Yanıt gelmezse `python3 beyin.py doctor --human` ve `python3 beyin.py context "<konu>" --harness opencode`
   çıktısına bak.

Ajan işin sonunda kaydı `python3 beyin.py receipt --harness opencode ...` ile yazar.

## Başka projelerden kullanma (isteğe bağlı)

```sh
python3 "/tam/yol/Beynim/beyin.py" bridge --harness opencode --project-root "/tam/yol/Projelerim" --install
```

Köprü iki dosya yazar (`XDG_CONFIG_HOME` varsa `~/.config` yerine o dizin kullanılır):

- `~/.config/opencode/plugins/beyin-v3-bridge.js`: eklenti; her kurulumda aynıdır.
- `~/.config/opencode/beyin-v3-bridge.json`: Python yolu, köprü komutu ve proje kökleri. Eklenti
  bunu her olayda yeniden okur; bu yüzden kökleri daraltmak veya `--uninstall`, OpenCode'u yeniden
  başlatmadan bir sonraki olayda geçerli olur.

`--print-config` iki yolu ve içeriği yazmadan gösterir. `--uninstall` yalnız bu iki dosyayı kaldırır;
aynı yolda sana ait bir dosya varsa değiştirilmez ve silinmez.

Köprü yalnız `SessionStart`, `Stop`, `PreCompact` ve `SessionEnd` olaylarını iletir. Vault içinde,
seçilen köklerin dışında ve klasörü okunamayan oturumda sessiz kalır; bu yüzden vault eklentisiyle
birlikte kurulu olması olayları iki kez kaydetmez. Verdiği metnin kapsamı ve eski sürüme dönüş:
[genel köprü](GLOBAL-BRIDGE.md).

## Eklenti ne yapar

| Beyin olayı | OpenCode 1.x | OpenCode 2.x |
| --- | --- | --- |
| `SessionStart` (oturumun ilk istemi) ve `UserPromptSubmit` (sonrakiler) | `chat.message` | `session` hook'u `prompt` |
| Bağlamın modele verilmesi | `experimental.chat.system.transform` | `session` hook'u `context` |
| `PostToolUse` (`edit`, `write`, `patch`, `apply_patch`, `multiedit`) | `tool.execute.after` | `tool` hook'u `execute.after`, hata yoksa |
| `Stop` | `session.idle` | `session.execution.succeeded`, `failed` veya `interrupted`; istem başına bir kez |
| `PreCompact` | `experimental.session.compacting` | `session` hook'u `compaction` |
| `SessionEnd` | `session.deleted` | `session.deleted` veya servis durunca ya da eklenti yeniden yüklenince |

- Açılış bağlamı oturumun her isteğine, son istemin bağlamı kendi turuna eklenir. Açılış çağrısı
  başarısız olursa sonraki istemlerde yinelenir; toplam en çok üç deneme yapılır.
- 100.000 karakterden uzun istemin yalnız başı aramaya gönderilir. Kesilen bölümdeki `[kaydetme]`
  işareti yine geçerlidir.
- Proje adı oturumun kendi klasöründen alınır, OpenCode servisinin çalıştığı klasörden değil.
- Her olay `beyin_v3_hook.py --harness opencode` komutunu en çok 6 saniye (Windows'ta 20) bekler.
  Python bulunamaz, süre dolar veya çıktı bozuk olursa bağlam eklenmez; OpenCode turu bozulmaz.
- Python yolu kurulumda dosyaya yazılır, `BEYIN_PYTHON` onu değiştirir. Vault dosyanın yerinden,
  state klasörü `.beyin-runtime.json` dosyasından bulunur; dosya geçersizse eklenti hiçbir olaya
  bağlanmaz.
- OpenCode 2.x kabuğu `OPENCODE_SESSION_ID` verir (2.6.7'de görüldü). Buradan çalışan `note-create`, `note-edit`,
  `homepage-create`, `task-create` ve `task-update` o oturumun yazımı sayılır; `--session` verilmeyen
  `receipt` ve `feedback` de aynı kimliği kullanır. Ortamda başka bir istemcinin oturum kimliği de
  varsa yazım kaydedilmez, `feedback` `--session` ister. OpenCode 1.19.6 bu kimliği vermez: orada `receipt` için
  bağlamda gelen değeri `--session` ile yaz; not ve görev yazımları bir oturuma bağlanmaz.
- `rollback` ve `uninstall` dosyayı diğer yönetilen dosyalar gibi geri alır.
  `preferences --exclude-component adapters/opencode`, sonraki kurulum veya güncellemede onu kaldırır.

## Sınırlar

- Eksik receipt hatırlatması OpenCode'a iletilmez; receipt'i ajan kendisi yazmalıdır.
- Alt ajan oturumları (`parentID` taşıyanlar) yok sayılır.
- 2.x eklentiyi TUI kapandıktan sonra da çalışan arka plan servisinde yükler. `SessionEnd` bu yüzden
  pencereyi kapatınca değil, oturum silinince veya servis durunca gelir (`opencode service stop`).
  Zorla öldürülen servis `SessionEnd` göndermez. Servis yokken `opencode run` hemen kapandığından son
  `Stop` yarıda kalabilir; kapanıştaki `SessionEnd` aynı kaydı tutar.
- `tests/v3_opencode_test.py` üretilen eklentiyi Node içinde sahte 1.x ve 2.x nesneleriyle çalıştırır.
  Gerçek oturumlar 1.17.18, 1.18.25, 1.19.5, 1.19.6, 2.0.18, 2.2.6 ve 2.6.7 ile denendi. OpenCode Desktop ve web
  denenmedi.
