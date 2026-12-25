# V2'nin yerel Windows portu

> **V2 içindir.** Güncel V3 Windows'ta doğrudan kurulur: [Windows'ta kurulum](../SETUP-WINDOWS.md).

V2'yi yerel Windows'a kurma adımları [`SETUP-WINDOWS-V2.md`](SETUP-WINDOWS-V2.md) dosyasındadır. Bu
belge, Windows kancalarının ve kurucusunun POSIX sürümünden nerede ve neden ayrıldığını anlatır.

## Hangi yol kullanılır

| Ortam | Yol | Sınır |
| --- | --- | --- |
| macOS / Linux | `SETUP.md` | |
| Yerel Windows | `SETUP-WINDOWS-V2.md` ve `scripts/install.ps1` | Yalnız temiz kurulum |
| WSL | `SETUP.md`, baştan sona aynı WSL dağıtımında | Kasa Linux dosya sisteminde kalır; Windows'taki Obsidian ile karma kullanım doğrulanmadı |

Kurucu `template/` klasörünü kopyalar, sonra kurduğu kasada iki dosyayı Windows sürümüyle değiştirir:
`.claude/settings.json` yerine `scripts/settings.windows.json`, `beyin-doktor` skill'i yerine
`scripts/skill.beyin-doktor.windows.md`.

## `scripts/upgrade.sh` Windows'ta çalıştırılmaz

`upgrade.sh` yalnız POSIX `.sh` kancalarını tanır. PowerShell kancalı bir kasada `.sh` kancalarını da
ekler; her olay iki kez bağlanır ve kasa bu halde 2.3.0 damgası alabilir. Yerel
Windows'ta V2 sürümleri arasında yükseltme yolu yoktur. Mevcut kasa doğrudan V3'e geçer:
`py -3 scripts/install_v3.py --vault "VAULT_YOLU"` ([SETUP-V3.md](../SETUP-V3.md)).

## Farklar

| Katman | POSIX | Yerel Windows |
| --- | --- | --- |
| Dosya kilidi | `fcntl.flock` | `msvcrt.locking` (ikisi de `_portalock.py` içinde) |
| Arka plan derleyicisi | `start_new_session=True` | `DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` |
| Kancalar | `hooks/*.sh` | `hooks/*.ps1` |
| Kanca kaydı | Kabuk komutu | `pwsh.exe` ve `args` listesi, kabuk yok |
| Çıktı kodlaması | UTF-8 | `lib.ps1` UTF-8'e sabitler |
| Satır sonu | LF | `.gitattributes` LF'e sabitler |

### Kancaların bilinçli farkları

Kancalar bash sürümlerinin çevirisidir: oturum anahtarı (UTF-8 `session_id` değerinin küçük harf
SHA-256'sı), durum dosyası adları ve 16.000 karakterlik bağlam sınırı aynıdır. Farklar:

- **Kanca katmanı Python istemez.** `lib.sh` SHA-256 ve JSON kaçışı için `python3` çağırır;
  PowerShell ikisini kendisi yapar. Python yalnız motor (`flush.py`, `compile.py`) için gerekir.
- **Python çalıştırılarak doğrulanır.** `WindowsApps\python3.exe` Python kurulu olmasa da vardır,
  Microsoft Store kısayoludur. `lib.ps1` ve `install.ps1` bu yüzden bulunan her adayı çalıştırır ve
  kısayol öndeyse sıradakine geçer.
- **Çıktı kodlaması sabittir.** Türkçe Windows'ta varsayılan kod sayfası (cp857) Türkçe harfleri bozar,
  klasör adındaki 🔮 yerine `?` yazar. `lib.ps1` bunu tek yerde düzeltir.
- **Başlatılamayan özet kaydedilir.** Hata `.claude/scripts/.state/flush_last_error` dosyasına
  yazılır; `python3-missing` işareti de korunur.

### Kurucunun kuralları

- `install.ps1` içinde `#requires -Version 7.0` yoktur ve ön kontrol PowerShell 5.1 ile de çalışır.
  Böylece PowerShell 7'si olmayan kullanıcı sürüm hatası yerine ne kuracağını görür. Kontrol
  geçilince betik kendini `pwsh` altında yeniden başlatır.
- Ön kontrol PowerShell 7, Python 3, Git ve seçilen model CLI'ını (`claude` veya `agy`) çalıştırarak
  denetler. Biri eksikse diske hiçbir şey yazılmaz.
- Python denemesinde çift tırnak kullanma: PowerShell 5.1 dış komutlara verilen gömülü çift
  tırnakları siler, `print("X")` Python'a `print(X)` olarak gider.

## Sınırlar

- Port CI'da Windows üzerinde sınanır; Microsoft veya Anthropic'in resmi desteği değildir.
- Symlink saldırısı testi, yetki olmadan symlink açılamayan Windows'ta (`WinError 1314`) atlanır.
- Uzun yol desteği Windows'ta varsayılan olarak kapalıdır (260 karakter). Kasayı kısa bir yola kur;
  `install.ps1` derin yolda uyarır.

## Testler

Depo kökünde, Windows'ta:

```powershell
python tests/scripts_test_windows.py
pwsh -NoProfile -File tests/Test-Preflight.ps1
pwsh -NoProfile -File tests/Test-CleanInstall.ps1
```

Temiz kurulum testi yalnız `claude` komutunu taklit eder; kurulum, kancalar ve motor gerçektir.
Platform yönlendirmesini `tests/entrypoint_test.py` denetler.
