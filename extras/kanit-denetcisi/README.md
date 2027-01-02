# Kanıt denetçisi (isteğe bağlı)

“Mail sorulunca üç kutuya da bak” gibi bir kuralı Claude Code'da tur sonunda denetler.
İşi yapan araç `kaydet` ile kanıt bırakır. Kanca, son kullanıcı isteğinde ve ajan çalışırken
yazılan mesajlarda kurala uyan en son isteği bulur. Kanıt o istekten eskiyse sayılmaz.

## Kurulum

1. [Örnek kuralı](ornek-kurallar.json) `kurallar.json` olarak kopyalayın. `ad` kurala, `kanit` kayda ad verir.
   `niyet` listesindeki desenlerden biri eşleşmeli, `haric` listesinden hiçbiri eşleşmemeli.
   `mesaj` alanına kanıt eksikse ajana gösterilecek metni yazabilirsiniz.
2. Aynı işi yapan her araç bitince sonucu aşağıdaki gibi kaydetsin. `--durum` klasörünü kasa dışında tutun.

   ```bash
   python3 extras/kanit-denetcisi/kanit.py kaydet --durum ~/.local/state/kanit \
     --ad posta-kontrol --parca Gmail=tamam --parca Outlook=hata
   ```

   Parçaları ayrı komutlarla da kaydedebilirsiniz. Her parçanın istekten sonraki en yeni durumu geçerlidir.

3. Yolları değiştirin. Kasanın `.claude/settings.local.json` dosyasında `Stop` listesi varsa yalnız
   yeni öğeyi ekleyin. Beyin'in kancasını koruyun. Windows'ta `python3` yerine `py -3` yazın,
   Git Bash yoksa `test -f … &&` bölümünü silin.

   ```json
   {"hooks": {"Stop": [{"hooks": [{"type": "command", "timeout": 5,
     "command": "test -f \"/tam/yol/extras/kanit-denetcisi/kanit.py\" && python3 \"/tam/yol/extras/kanit-denetcisi/kanit.py\" stop --durum \"/home/kullanici/.local/state/kanit\" --kurallar \"/tam/yol/kurallar.json\""}]}]}}
   ```

## Sonucu okuma

Varsayılan `rapor` modunda kanca yalnız sayar. Bir süre sonra şu komutla sonucu okuyun.

```bash
python3 extras/kanit-denetcisi/kanit.py rapor --durum ~/.local/state/kanit
```

- `istek` kurala uyan tur sayısıdır. `tamam` kanıt var, `eksik` kanıt yok demektir.
- `bildirilmedi` araç çalıştığı halde yanıtta sorunlu kutunun adının geçmediğini gösterir.
  Örnekte Outlook açılamadıysa “yeni mail yok” demek yetmez.
- Yanlış eşleşmeleri ayıklayın. Kuralın `mod` alanını `engelle` yaparsanız son iki sorun
  (`eksik` ve `bildirilmedi`) turu bir kez geri çevirir. Taşınan betik veya kanca arızası turu durdurmaz.

## Kayıt ve kaldırma

Python 3.11+ yeterlidir. Ağ ve model kullanılmaz. Kanca dökümün son 8 MB bölümünü, kuralları ve
kanıtları okur. `kanitlar.jsonl` ad, zaman ve parça durumlarını, `olaylar.jsonl` oturum, zaman, kural,
mod ve sonucu tutar. İstek ve yanıt kaydedilmez. **Kanıt zamana bağlıdır.** Aynı anda açık iki
oturumdan biri ötekinin isteğini karşılayabilir. Kaldırmak için kanca öğesini ve durum klasörünü silin.
