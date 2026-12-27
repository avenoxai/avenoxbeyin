# Windows'ta eski V2 kurulumu

Güncel kurulum için [Windows rehberini](../SETUP-WINDOWS.md), mevcut bir kasa için [V3'e geçişi](v3/MIGRATION.md) izle. [Windows'ta Bash ile yükseltme yapma](WINDOWS-PORT.md).

Yalnız yeni V2 kasası için depo kökünden başla. Önce PowerShell 7, Python 3, Git ve seçtiğin istemciyi denetle. Claude Code için şu komutu kullan.

```powershell
powershell -NoProfile -Command ". .\scripts\install.ps1 -PreflightOnly; Write-BeyinPreflightReport -Report (Invoke-BeyinPreflight)"
```

Antigravity için şu komutu kullan.

```powershell
powershell -NoProfile -Command ". .\scripts\install.ps1 -PreflightOnly; Write-BeyinPreflightReport -Report (Invoke-BeyinPreflight -Harness Antigravity)"
```

Eksik varsa kullanıcıdan izin alıp tamamla ve denetimi tekrarla. Günlükler ve özetler seçilen modele gönderilir. Kullanıcı onaylarsa yeni, kısa ve henüz var olmayan bir klasör seç. Aşağıda yol, kullanıcı adı, tanıtım, ortak adı ve kasa adını doldur. Son değer `Claude` veya `Antigravity` olmalı.

```powershell
pwsh -NoProfile -File .\scripts\install.ps1 `
  -VaultPath "<VAULT_PATH>" -UserName "<USER_NAME>" -UserBio "<USER_BIO>" `
  -Companion "<COMPANION>" -OsName "<OS_NAME>" -Harness "<Claude|Antigravity>"
```

Sıfırdan farklı çıkışta dur. Başarılıysa yeni klasörde `beyin doktor` iste.
