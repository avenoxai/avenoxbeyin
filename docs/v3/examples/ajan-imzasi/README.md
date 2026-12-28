# Bu bölümü hangi ajan yazdı?

Bir notu birkaç ajanla düzenliyorsan kendi ekledikleri bölümleri imzalamalarını isteyebilirsin.
Örneğin bir bahçe notunda şöyle görünür.

> Yağış 10 mm'yi geçerse perşembe sulamasını atla.
>
> *Yazan: Claude · 2026-05-09*

Bir kez denemek için aşağıdaki isteği ajana gönder. Kalıcı olmasını istersen
mevcut `Kurallar.md` dosyana ayrı bir madde olarak ekle. Yeni kurulumda bu dosya
genellikle `🔮 850-Companion` klasöründedir. Yalnız bir projede kullanacaksan
o projenin kural dosyasını seç.

```markdown
- Yazdığın yeni notun veya eklediğin bölümün sonuna *Yazan: <ajan adı> · YYYY-MM-DD* koy.
  Eski imzaları koru. Benim yazdığım metne, notun başındaki bilgi alanlarına,
  kodlara, dizinlere ve otomatik üretilen dosyalara imza ekleme.
```

Kuralı kaldırırsan eski imzalar notta kalır. İmza ajanın beyanıdır, yanlış veya eksik olabilir.

## Yazımı kontrol et

Kasaya gir. Tırnak içine kendi notunun yolunu, kasa adını atlayarak yaz.
Windows'ta `python3` yerine `py -3` kullan.

```sh
python3 beyin.py session-writes --source "notes/Sulama planı.md"
```

Sonuç yalnızca [kayda geçen yazımları](../../RUNTIME.md#oturum-yazım-kaydı) gösterir.
Hangi cümleyi hangi modelin yazdığını söylemez. Elle yaptığın değişiklikler burada görünmez.
