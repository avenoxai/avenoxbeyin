# OMP (Oh My Pi)

OMP'yi vault klasöründe aç. Kurucu `.omp/hooks/pre/beyin-v3.ts` dosyasını yazmıştır ve OMP bu
klasörde başlayan oturumda onu kendisi yükler; ayrıca bağlama veya etkinleştirme adımı yoktur.
(Pi ayrı bir istemcidir: [PI.md](PI.md).)

## Çalıştığını kontrol et

1. Vault'a özel veri içermeyen bir deneme notu yaz ve `python3 beyin.py sync` çalıştır
   (Windows'ta `py -3 beyin.py sync`).
2. OMP'de yeni oturum aç, nottaki bilgiyi dosya okumadan sor.
3. Yanıt gelmezse `python3 beyin.py doctor --human` ve `python3 beyin.py context "<konu>" --harness omp`
   çıktısına bak.

Ajan işin sonunda kaydı `python3 beyin.py receipt --harness omp ...` ile yazar.

## Hook ne yapar

| OMP olayı | Beyin olayı |
| --- | --- |
| `session_start`, `reason: new` olan `session_switch`, `/clear` sonrası `session_clear` | `SessionStart`; açılış bağlamı ilk isteme kadar bekletilir |
| `before_agent_start` | `UserPromptSubmit`; bağlam bu istemle birlikte verilir |
| `edit`, `write`, `ast_edit` için `tool_result` (hata verip dosya değiştirmeyen çağrı hariç) | `PostToolUse` |
| `session_stop` | `Stop` |
| `session_before_compact` | `PreCompact` |
| `session_shutdown` | `SessionEnd` |

- Her olay `beyin_v3_hook.py --harness omp` komutunu en çok 6 saniye (Windows'ta 20) bekler. Python
  bulunamaz, süre dolar veya çıktı bozuk olursa bağlam eklenmez; OMP turu bozulmaz.
- Vault ve Python yolu kurulumda dosyaya yazılır. `BEYIN_VAULT` ve `BEYIN_PYTHON` bunları değiştirir.
  State klasörü `.beyin-runtime.json` dosyasından okunur; dosya geçersizse hook hiçbir olaya bağlanmaz.
- `rollback` ve `uninstall` dosyayı diğer yönetilen dosyalar gibi geri alır.
  `preferences --exclude-component adapters/omp`, sonraki kurulum veya güncellemede onu kaldırır.

## Sınırlar

- Hook yalnız çalışma klasörü vault'un kendisi olan oturumda çalışır. Alt klasörde veya başka
  projede bağlam vermez, kayıt tutmaz. OMP için [genel köprü](GLOBAL-BRIDGE.md) yoktur.
- Eksik receipt hatırlatması OMP'ye iletilmez; receipt'i ajan kendisi yazmalıdır.
- Alt ajan (task) oturumları yok sayılır.
- Hook'u global `~/.omp/agent/hooks/pre/` klasörüne kopyalama. Vault dışında bir şey yapmaz, vault
  içinde proje dosyası önceliklidir ve kurucu kopyayı güncellemez veya silmez. `doctor`, orada bir
  kopya bulursa JSON'da `omp_global_hook` alanını gösterir: `stale: true` kopyanın kurulu hook'tan
  farklı olduğunu söyler. Dosyaya dokunmaz; sembolik bağlantıyı bildirmez.
- `tests/v3_omp_test.py` üretilen hook'u Bun içinde sahte bir OMP nesnesiyle çalıştırır. Gerçek
  istemcide OMP 18.2.8 ve 19.8.14 ile oturum denendi ([canlı denemeler](LIVE-CLIENTS.md)).
