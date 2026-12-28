# Windows'ta kurulum

[Ajanla kurulum](README.md#kurulum) için terminal gerekmez. Elle kuracaksan PowerShell'i **yönetici olarak açma**. Aksi halde uygulama klasöre erişemeyebilir (`WinError 5`).

1. **Python'u kur.** [python.org](https://www.python.org/downloads/) adresinden 3.11 veya üstünü kur, yeni bir PowerShell penceresi aç ve sürümü kontrol et.

   ```powershell
   py -3 --version
   ```

   `py` bulunamazsa `python --version` yaz. 3.11 veya üstünü görürsen bu sayfadaki `py -3` yerine `python` yaz.

2. Not klasörünü oluştur. Var olan bir klasör kullanacaksan [yedek al](docs/v3/BACKUP.md).
3. [Son sürümden](https://github.com/avenoxai/avenoxbeyin/releases/latest) ZIP'i ve `.sha256` dosyasını indir. İndirdiğin klasörde `X.Y.Z` yerine sürümü yaz.

   ```powershell
   Get-FileHash beyin-v3-X.Y.Z.zip
   Get-Content beyin-v3-X.Y.Z.zip.sha256
   ```

   Büyük küçük harf farkı dışında özetler farklıysa ZIP'i açma.
4. ZIP'i not klasörünün dışında aç. Paket klasöründe PowerShell aç. `C:\Notlar\Beynim` yerine **kendi not klasörünün yolunu yaz**.

   ```powershell
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim" --plan
   ```

   Sondaki `index_scope` içinde `skipped` aranmayacak, `review` adı özel görünen ama aranacak klasörlerdir. Türkçe harfler kodlu çıkar: `M\u00fc\u015fteriler`, `Müşteriler` demektir. Alan yoksa bu listelere giren klasör yoktur; boş klasörde böyledir. Listeler her özel adı tanımaz; `Aile`, `Günlük` gibi klasörlere kendin de bak ([gizlilik](README.md#gizlilik)).
5. **Kur.** Aranmasını istemediğin her klasör adı için komutun sonuna `--index-exclude-dir "Danışanlar"` gibi bir seçenek ekle.

   ```powershell
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim"
   ```

6. Not klasöründe `py -3 beyin.py doctor` çalıştır. [Uygulamanı aç](README.md#istemciler) ve [örnek notu dene](README.md#ilk-5-dakika).

[Güncelleme ve kaldırma](docs/v3/UPDATE.md) · [V2'den geçiş](docs/v3/MIGRATION.md)
