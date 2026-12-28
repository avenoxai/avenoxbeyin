# DeepSeek Harness (DSH)

DSH ile Beyin yalnız açık komutla kullanılır. Otomatik hook, skill bağlantısı ve oturum aktarımı yoktur; DSH'nin kendisiyle canlı deneme yapılmadı.

Kasa klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz. Örnekte [yayın günü notunu](MARKDOWN.md#örnek-not) kullanıyoruz.

```sh
python3 beyin.py context "bülten hangi gün yayınlanır" --harness dsh --project bulten
python3 beyin.py receipt --harness dsh --event-id bulten-gunu --summary "Yayın günü kontrol edildi" --ref notes/yayin-gunu.md
```

- `context` ilgili notları getirir. `private` notlar burada da dışarıda kalır. `--project` isteğe bağlıdır.
- `receipt` iş kaydını `receipts/` altına yazar. Aynı komutu aynı `--event-id` ile yinelemek ikinci kayıt açmaz.
