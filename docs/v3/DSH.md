# DeepSeek Harness (DSH)

DSH ile Beyin yalnız açık komutla kullanılır. Otomatik hook, skill bağlantısı ve oturum aktarımı yoktur; DSH'nin kendisiyle canlı deneme yapılmadı.

Ajana veya terminale şu komutları ver (Windows'ta `python3` yerine `py -3`):

```sh
python3 "<kasa>/beyin.py" --vault "<kasa>" context "<soru>" --harness dsh --project <proje>
python3 "<kasa>/beyin.py" --vault "<kasa>" receipt --harness dsh --event-id "<tekil>" --summary "<özet>" --ref "<not yolu>"
```

- `context` ilgili notları getirir. `private` notlar burada da dışarıda kalır. `--project` isteğe bağlıdır.
- `receipt` iş kaydını `receipts/` altına yazar. Aynı komutu aynı `--event-id` ile yinelemek ikinci kayıt açmaz.

Kayıt dosyasında `harness: manual` ve `client: dsh` yazar. Böylece DSH'yi tanımayan eski bir sürüme dönsen de kayıt okunur; o sürümde `--harness dsh` seçeneği bulunmaz.
