# V2'nin yerel Windows portu

> **V2 içindir.** Güncel V3 Windows'ta doğrudan kurulur: [Windows'ta kurulum](../SETUP-WINDOWS.md).

## `scripts/upgrade.sh` Windows'ta çalıştırılmaz

V2'de [PowerShell kurucusu](SETUP-WINDOWS-V2.md) yalnız temiz kurulum içindir. Bash betiği PowerShell kancalarını tanımaz ve aynı işi iki kez bağlayabilir.

Mevcut kasada [geçiş adımlarını](v3/MIGRATION.md) izle. Pakette `py -3 scripts/install_v3.py --vault "VAULT_YOLU" --plan` ile başla.

- **Kanca katmanı Python istemez.** `lib.sh` SHA-256 ve JSON kaçışı için `python3` çağırır;
  PowerShell ikisini kendisi yapar. Python yalnız motor (`flush.py`, `compile.py`) için gerekir.
- **Python çalıştırılarak doğrulanır.** `WindowsApps\python3.exe` Python kurulu olmasa da vardır,
  Microsoft Store kısayoludur. `lib.ps1` ve `install.ps1` bu yüzden bulunan her adayı çalıştırır ve
  kısayol öndeyse sıradakine geçer.
