# Arama uzun bir notun hangi kararlarını getirdi?

> Limon fırını için ne teslim edildi, açılış tarihi ve rota seçimi belli mi?

Depo kökünde [deneyi](dated_evidence.py) çalıştır. Windows'ta `python3` yerine `py -3` yaz.

```sh
python3 -B bench/dated_evidence.py
python3 -B tests/v3_dated_evidence_test.py
```

Her denemede geçici bir kasada tek kurmaca not var. `cli` doğrudan aramayı,
`job` Codex için otomatik bağlamı gösterir. Sütunlarda yalnız metinde geçen
tam cümlelerin etiketleri yer alır.

| Etiket | Anlamı |
| --- | --- |
| `box` ve `old` | Kutu teslim edildi. Eski kayıtta henüz hazırlanmamıştı. |
| `open` ve `closed` | İlkinde rota belirsiz, ikincisinde seçilmiş. |
| `date` | 11 Mayıs hedeflendi. Açılışın gerçekleştiğini göstermez. |

Önce `combined` sütununu oku. `single word` yalnız “açılış” sorgusudur.
`plus focused date` ilk yanıtta “açılış tarihi” geçmiyorsa dar bir tarih
aramasının sonucunu ekler. `mention` satırında tarihten söz etmekle tarihi
vermek arasındaki farkı görebilirsin.

`source check` için betik notu bulabildiğinde üç başlığın en yeni tarihli
cümlelerini doğrudan nottan okur. Aynı gün çelişen kararları atlar.
Bu sütun karşılaştırma içindir. Beyin'in bir yanıt yazdığını göstermez.

`early` notunda açılış tarihi yoktur. `late` notuna tarih eklenir. `short`
aynı bilgileri daha kısa verir. `revised` ile `reversed` aynı bölümleri
ters sırada içerir. Bilgiler çelişiyorsa notu açıp ilgili bölümleri karşılaştır.
