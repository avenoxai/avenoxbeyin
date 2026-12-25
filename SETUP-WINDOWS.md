# Windows'ta kurulum

**İlk kez deniyorsan** [ana sayfadaki üç adımı](README.md#kurulum) izle. Orada PowerShell açman gerekmez, ajan bu sayfadaki işleri senin yerine yapar. Kendin kurmak istersen sırayla:

1. **Python'u kur.** [python.org](https://www.python.org/downloads/) adresinden 3.11 veya üstünü kur, yeni bir PowerShell penceresi aç ve dene:

   ```powershell
   py -3 --version
   ```

   `py` bulunamazsa `python --version` yaz. 3.11 veya üstünü görürsen bu sayfadaki `py -3` yerine `python` yaz.

2. **Pencere normal olsun.** PowerShell'i yönetici olarak açma. O pencerede kurulan klasörü istemcin sonradan açamayabilir (`WinError 5`).
3. **Not klasörünü hazırla.** Zaten bir not klasörün varsa bu adımı atla. Yoksa kısa bir yol seç ve oluştur, kurucu klasörü kendisi açmaz:

   ```powershell
   mkdir C:\Notlar\Beynim
   ```

4. **İndir ve doğrula.** [Son sürümden](https://github.com/avenoxai/avenoxbeyin/releases/latest) `beyin-v3-X.Y.Z.zip` ile yanındaki `.sha256` dosyasını indir. İndirdiğin klasörde iki değeri karşılaştır; büyük küçük harf farkı önemsiz:

   ```powershell
   Get-FileHash beyin-v3-X.Y.Z.zip
   Get-Content beyin-v3-X.Y.Z.zip.sha256
   ```

   Değerler farklıysa ZIP'i açma, yeniden indir.
5. **Plana bak.** ZIP'i aç, açılan klasörde terminal başlat. `C:\Notlar\Beynim` yerine **kendi not klasörünün yolunu yaz**. Bu komut hiçbir şey yazmaz:

   ```powershell
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim" --plan
   ```

   Sondaki `index_scope` içinde `skipped` aranmayacak, `review` adı özel görünen ama aranacak klasörlerdir. Türkçe harfler kodlu çıkar: `M\u00fc\u015fteriler`, `Müşteriler` demektir. Alan yoksa bu listelere giren klasör yoktur; boş klasörde böyledir. Listeler her özel adı tanımaz; `Aile`, `Günlük` gibi klasörlere kendin de bak ([gizlilik](README.md#gizlilik)).
6. **Kur.** Aranmasını istemediğin her klasör için komutun sonuna `--index-exclude-dir "Danışanlar"` ekle:

   ```powershell
   py -3 scripts/install_v3.py --vault "C:\Notlar\Beynim"
   ```

7. **İstemcide aç.** Not klasörünü Claude Code, Codex ya da kullandığın uygulamada aç, güven sorusunu onayla ve yeni bir sohbet başlat. Codex'te `/hooks` ekranındaki Beyin tanımlarını incele; onaya kadar otomatik hafıza çalışmaz.
8. **Dene.** Not klasöründe `py -3 beyin.py doctor` çalıştır, sonra [ilk 5 dakika](README.md#ilk-5-dakika) adımlarına geç.

**Ajanına not:** Bir komuta JSON verecekse onu UTF-8 bir dosyaya yazıp `--file DOSYA` ile versin. Windows PowerShell 5.1, borudan geçirilen Türkçe harfleri bozabilir.

[Günlük komutlar](docs/v3/KOMUTLAR.md) · [Güncelleme ve kaldırma](docs/v3/UPDATE.md) · [Eski V2 Windows rehberi](docs/SETUP-WINDOWS-V2.md)
