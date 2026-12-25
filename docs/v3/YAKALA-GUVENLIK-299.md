# Yakala güvenlik güncellemesi: eski kurulumda ne yapmalı?

Yakala'yı daha önce kurduysan vault klasöründe bir kez çalıştır:

```sh
python3 beyin.py yakala kur
```

Windows'ta `py -3 beyin.py yakala kur`. Yalnız şablon ve skill kullanıyorsan sonuna `--kisayol-yok` ekle.

Beyin güncellemesi betiği yeniler, ama `beyin-yakala` skill'ini yenilemez; bunu `kur` yapar. Tuşun, kart
klasörün ve kendi yazdığın işaretsiz skill korunur.

Sonra iki şeye bak:

- **Web Clipper kullanıyorsan** kart klasöründeki `beyne-at-web-clipper.json` şablonunu eklentiye yeniden aktar.
  Yeni şablon kartı `trust: untrusted` ile işaretler.
- **Eski ham metinler** (`.ham/`) değişmez. Yeni sınır işaretlerini almasını istediğin kart için
  `python3 beyin.py yakala isle KART_ID` çalıştır.

Yeni `.ham/` kayıtlarında kaynak metni, her dosyaya özgü rastgele başlangıç ve bitiş işaretleri arasındadır. Bu,
prompt injection'a karşı tek başına güvence değildir. Hangi adreslerin reddedildiği ve korumanın sınırı:
[YAKALA.md, Kaynak güvenliği](YAKALA.md#kaynak-güvenliği).
