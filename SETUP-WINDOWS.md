# Windows'ta kurulum

En kısa yol [README'deki kurulum mesajı](README.md#kurulum): ajan bu adımları senin yerine yapar. Kendin kurmak istersen sırayla:

1. **Python'u kur.** [python.org](https://www.python.org/downloads/) adresinden 3.11 veya üstünü kur, yeni bir PowerShell penceresi aç ve dene:

   ```powershell
   py -3 --version
   ```

2. **Pencere normal olsun.** PowerShell'i yönetici olarak açma. O pencerede kurulan klasörü istemcin sonradan açamayabilir (`WinError 5`).
3. **Not klasörünü hazırla.** Kurucu klasörü kendisi açmaz. Zaten bir not klasörün varsa onu kullan. Kısa bir yol seç:

   ```powershell
   mkdir C:\Notlar\Beynim
   ```

4. **İndir ve doğrula.** [Son sürümden](https://github.com/avenoxai/avenoxbeyin/releases/latest) `beyin-v3-X.Y.Z.zip` ile yanındaki `.sha256` dosyasını indir. İndirdiğin klasörde iki değeri karşılaştır; büyük küçük harf farkı önemsiz:

   ```powershell
   Get-FileHash beyin-v3-X.Y.Z.zip
   Get-Content beyin-v3-X.Y.Z.zip.sha256
   ```

   Değerler farklıysa ZIP'i açma, yeniden indir.
5. **Kur.** ZIP'i aç, açılan klasörde terminal başlat. İlk komut hiçbir şey yazmaz, yalnız ne olacağını gösterir. Sonundaki `index_scope` alanı hangi klasörlerin aranmayacağını söyler ([gizlilik](README.md#gizlilik)):

   ```powershell
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim" --plan
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim"
   ```

6. **İstemcide aç.** Not klasörünü AI istemcinde aç, güven sorusunu onayla ve yeni oturum başlat. Codex'te `/hooks` ekranındaki Beyin tanımlarını incele; onaya kadar otomatik hafıza çalışmaz.
7. **Dene.** Not klasöründe `py -3 beyin.py doctor` çalıştır, sonra [ilk 5 dakika](README.md#ilk-5-dakika) adımlarına geç.

**Ajanına not:** Bir komuta JSON verecekse onu UTF-8 bir dosyaya yazıp `--file DOSYA` ile versin. Windows PowerShell 5.1, borudan geçirilen Türkçe harfleri bozabilir.

[Günlük komutlar](docs/v3/KOMUTLAR.md) · [Güncelleme ve kaldırma](docs/v3/UPDATE.md) · [Eski V2 Windows rehberi](docs/SETUP-WINDOWS-V2.md)
