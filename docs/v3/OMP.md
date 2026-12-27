# OMP (Oh My Pi)

OMP'yi vault klasöründe aç. Kurucu `.omp/hooks/pre/beyin-v3.ts` dosyasını yazmıştır ve OMP bu
klasörde başlayan oturumda onu kendisi yükler; ayrıca bağlama veya etkinleştirme adımı yoktur.
(Pi ayrı bir istemcidir: [PI.md](PI.md).)

[Bağlantıyı dene](LIVE-CLIENTS.md#denemeyi-yinelemek)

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
