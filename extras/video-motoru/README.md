# Video motoru

Ajanın [HyperFrames](https://github.com/heygen-com/hyperframes) ile HTML'den video üretir.
Markanı, düzeltmelerini ve çalışan sahneleri kasandaki bir Markdown defterine kaydeder.
Defter boş başlar. İstediğin zaman düzenleyebilir, başka bir ajanla kullanabilirsin.
Ham çekim, ses ve çıktı dosyaları kasanın dışında kalır.

## Kurulum

Paket isteğe bağlıdır. Kasa klasöründe şu komutu çalıştır.

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/video-motoru
```

Sonra ajanına **"video motorunu kur"** de. Ajan araçları denetler, defterin yerini sorar
ve kısa bir marka görüşmesi yapar. Bilmediğin soruları boş geçebilirsin.
İçe aktardığın kopyayı güncellemeler ezmez.

- [Kurulum](KURULUM.md) için Node.js 22+, FFmpeg ve ilk çağrıda internet gerekir.
  HyperFrames üçüncü taraf aracıdır. Kullanım sayaçlarını kapatabilirsin.
- `skill-import --plan` ön kontrol betiğini (`on-kontrol.py`) `executable` diye gösterir.
  Betik bir şey kurmaz veya indirmez. `--vault` ile geçici bir dosyayla yazmayı dener.
- [İş akışı](SKILL.md), [örnek videodan öğrenme](REFERANS.md), [varlıkları yeniden
  kullanma](KUTUPHANE.md) ve [depodan parça seçme](REPO.md) yönergeleri pakete dahildir.
