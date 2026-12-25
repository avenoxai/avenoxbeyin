Bildirim için teşekkürler, haklısın. Yolda boşluk varsa silme kapısı her Bash komutunu durduruyordu, bu can sıkıcı bir hata.

#2085 README'deki komutları düzeltiyor ve 3.36.0 ile gelecek. Komutu daha önce ayarına yapıştırdıysan güncelleme onu değiştirmez. `.claude/settings.local.json` dosyandaki yolları kendin tırnak içine alabilirsin, örneğin:

```json
"command": "python3 \"/tam/yol/extras/silme-kapisi/kapi.py\""
```

Windows'ta `python3` yerine `py -3`, yolda da `C:/Users/...` gibi düz eğik çizgi kullan.
