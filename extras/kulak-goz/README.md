# Kulak ve göz

“Şu kaydı dinle, tekrarları ve yanlış başlangıçları bul.” Ya da “Taslağı izle, açık
kalan pencereleri ve yazım hatalarını kareyle doğrula.” Ajanın kaydı parçalar,
seçtiğin modele sorar ve sana zamanı belli bulgular getirir.

**Kayıt bilgisayarından çıkar.** Varsayılan `agy` ile Google'a gider. Google içeriği
eğitimde kullanabilir, insan incelemeciler görebilir. `--motor codex` ile OpenAI'a
yüklenir. Bireysel ChatGPT hesabında eğitim için kullanılabilir. Ayarlar ve iş hesabı
koşulları için [Gizlilik](SKILL.md#gizlilik) bölümüne bak. Parola, anahtar, müşteri
bilgisi veya kişisel veri içeren kısımları önce kes ya da gizle. Ajan özel veya
yayımlanmamış kayıt için önce onayını ister. Komutu kendin çalıştırırsan onay sormaz.

## Kurulum

Python 3.11 veya üstü, FFmpeg ve ffprobe gerekir. FFmpeg'i macOS'ta `brew install ffmpeg`,
Windows'ta `winget install Gyan.FFmpeg` ile, Linux'ta dağıtımının deposundan kur.
Ek Python paketi veya API anahtarı gerekmez. Şu iki seçenekten biri yeterli.

* [Antigravity](https://antigravity.google) kurup terminalde `agy` ile oturum aç.
* [Codex CLI](https://developers.openai.com/codex) kurup `codex login` çalıştır.
  Hesabında OpenAI'ın Video Understanding aracı açık olmalı.

Kasanın içinde depo yolunu düzelterek çalıştır. Windows'ta `python3` yerine `py -3` yaz.

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/kulak-goz
python3 .agents/skills/kulak-goz/kulak_goz.py kontrol
```

İkinci komut için ajana “kulak göz kur” da diyebilirsin. Codex için `kontrol --motor codex`
kullan. Kontrol modeli çağırmaz. Dinleme ve izleme seçtiğin hesabın kotasından düşer.
Model hesabında yoksa listedeki birini `--model` ile seç. `sinav --hizli` iki çağrıyla
örnek bir ses ve videoda sonucu ölçer.

## Sonucu okuma

`bulgular.md` içindeki zamanı ipucu say. Yazıyı kaynak kareden, sözü kayıttan doğrula.
Model kısa olayları ve tekrarları kaçırabilir. Ses seviyesi ve akıcılık için
[ölçümlere ve sınırlara](SINIRLAR.md) bak. İşin bitince `~/kulak-goz-is/` altındaki
çalışma kopyalarını ve kareleri silebilirsin. [Komutlar ve kendi isteğini ekleme](SKILL.md#komutlar).
