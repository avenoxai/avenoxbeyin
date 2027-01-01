# Bir notu taşırken cevabın korunduğunu sınama

Atölye planını yeni bir klasöre taşıyacaksın. Eski dosyada yalnız yönlendirme kalabilir. Arama eski yolu bulduğunda bile ajanın elinde doğru tarih olmayabilir. Aynı soruyu hem **izin verilen kaynak** hem de **beklenen ifade** ile sına.

## Taşımadan önce

Örneği boş bir deneme kasasında uygula. `notes/tezgah.md` dosyasına şu iki satırı yaz.

```markdown
# Torna tezgâhı
Torna tezgâhı bakımı 14 Mart günü yapılacak.
```

Kasa kökünde `bakim-sorulari.json` dosyasını oluştur. İki denemede de dosyayı aynı tut. Yeni yolu ancak o dosyayı da doğru kaynak kabul ediyorsan ekle.

```json
{
  "questions": [
    {
      "query": "Torna tezgâhı bakımı ne zaman?",
      "sources": ["notes/tezgah.md", "notes/atolye/tezgah.md"],
      "sentence": "14 Mart"
    }
  ],
  "controls": ["Zümrüt limanı kaç kilometre?"]
}
```

Kasa kökünde çalıştır. Windows'ta `python3` yerine `py -3` kullan.

```bash
python3 beyin.py sync
python3 beyin.py selftest --mode context --questions bakim-sorulari.json --limit 3 --budget 8000 --json
```

İlk JSON sonucunu yerelde sakla. Sonuçta soru ve dosya yolları bulunabilir. Bağlam kipi önceki sonucu kendiliğinden kaydetmez. İlk ölçümde `passed` ve `controls_passed` değerlerinin ikisi de 1 olmalı.

## Taşıdıktan sonra

Notu `notes/atolye/tezgah.md` yoluna taşı. Eski dosyayı yönlendirme olarak tutacaksan içine yalnızca `Torna tezgâhı bakımı için [[notes/atolye/tezgah]] sayfasına bak.` yaz. Aynı iki komutu tekrar çalıştır. Kapsam, erişim izinleri ve arama ayarları da aynı kalsın.

İki çıktıda her soruyu `missed` listesindeki `query` ile karşılaştır. Bu yöntem için soru metinlerini benzersiz seç. Önce iki çalıştırmanın da başarılı olduğunu, aynı sorularla aynı sayıda kontrol içerdiğini doğrula.

| Önce | Sonra | Yorum |
| --- | --- | --- |
| Listede yok | Listede yok | Her iki turda da izinli bir kaynağın içinde beklenen ifade bulundu. |
| Listede yok | Listede var | Önceden geçen soru artık kaçıyor. Aşağıdaki ayrımı yap. |
| Listede var | Listede yok | Önceden kaçan soru şimdi geçiyor. |
| Listede var | Listede var | Sorun taşımadan önce de vardı. |

- `reason` değeri `truncated` ise ifade kaynakta bulundu ama ajana ayrılan metne sığmadı.
- Diğer kaçışlarda `got_sources` içinde izinli yol var mı bak. Varsa beklenen ifade o yoldan gelen metinde doğrulanamadı. Yoksa yalnız bu sonuçtan dosyanın silindiği sonucunu çıkaramazsın.
- `controls_missed` içinde yeni bir soru varsa ilgisiz bir arama sonuç vermeye başlamıştır. Toplam puan aynı kalsa da bu değişimi ayrıca incele.

**Hangi dosya cevap verdi?** Geçen sorunun kaynağı özette yazmaz. Taşımadan sonra bunu ayırmak için soru dosyasının iki kopyasını hazırla. İlkinde `sources` listesinde yalnız eski, ikincide yalnız yeni yolu bırak. İfadeyi değiştirmeden her kopyayı `--questions` ile ayrı sına. Örnekte yalnız yeni yol geçer. Her ikisi de geçerse iki yerde de aynı ifade vardır.

Kontrol için yeni nottaki tarihi çıkarıp yalnız `notes/taslak.md` içine yaz. İki izinli yolun bulunduğu ilk soruyu yeniden sına. Taslakta doğru tarih görünse bile soru kaçmalıdır. Kaynakla ifade aynı kayıtta eşleşir.

[Bağlam sınamasına dön](../../README.md#kasanın-verdiği-cevabı-sınama)
