# Kullanım Paneli

Claude Code oturumlarının token kullanımını ve varsa Jev çağrılarını gösterir.
İsteğe bağlıdır. Python 3.11 veya üstü yeterlidir. Dış ağa çıkmaz, model çağırmaz.

## Kasasız deneme

Depo klasöründe ilk komut paneli tarayıcıda açar ve o terminalde açık kalır; durum ve
durdurma komutlarını başka bir terminalde çalıştırın. Yalnız özet için son komut yeterlidir.

```text
python3 extras/kullanim-paneli/panel.py ac --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py durum --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py durdur --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py guncelle --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py ozet --state ~/.beyin/panel-deneme --json
```

## Kayıt yeri ve gizlilik

- `--state` ile kasanın dışında bir klasör seçin. Panel kasa kodunu yüklemez.
  Kasasız kullanımda varsayılan klasör `~/.beyin/kullanim-paneli-state` olur.
- Kasanın kendi kayıtlarını görmek için `--state` yerine `--vault /kasa/yolu` verin.
  Paneli kasanın `scripts/kullanim-paneli/` veya `extras/kullanim-paneli/` klasörüne
  kopyalayıp kasa kökünden çalıştırırsanız kasayı kendisi tanır. Yalnız bu iki durumda
  klasörü bulmak için kasanın `.claude/scripts` kodunu yükleyebilir. Üst klasörleri taramaz.
- `/tmp` gibi herkesin yazabildiği bir yer seçmeyin. Yeni klasörler `0700`,
  içlerindeki `kullanim-paneli.sqlite3` ambarı `0600` izniyle oluşturulur.
- Panel kasa notlarını, Claude ayarlarını ve kimlik bilgilerini okumaz. Kasaya yazmaz.
  Mesaj metinleri, oturum başlıkları, özetler ve alt ajan görev açıklamaları
  ambara ve API yanıtlarına girmez. Döküm silinse de sayaçlar kalır.

## Sayıları okuma

- `usage.py` girdi, çıktı, önbellek okuma ve yazma sayılarını API yanıtından alır.
  Araç çıktısı, hook bağlamı ve açılış için dört karakteri yaklaşık bir token sayar.
  Bunlar panelde “tahmin” olarak görünür.
- Panel, bağlamın 100 binden fazla token arttığı projeleri gösterir. Önceki iki
  dolu isteğin büyük olanını temel alır. Sıçramanın nedeni ölçülmez.
- Alt ajanlar beş dakika ile bir saat arası bekleyip bağlamı en az iki kez yeniden
  yazmışsa ve bu yazımlar önbelleğe yazdıklarının en az %40'ını tutuyorsa panel bildirir.
  Bir saatlik önbelleğe yazmak beş dakikalık olana göre daha pahalıdır.
- `jev.py`, kayıt klasöründeki `jev-calls.jsonl` dosyasından günlük çağrı sayısını,
  gecikmeyi (medyan ve p95), hata kodlarını, degraded oranını ve önbellek isabetini gösterir.
  Maliyet için `jev-fiyat.json` dosyasına milyon token başına dolar fiyatını yazın.
  Girdi fiyatı `null` ise “Fiyat girilmedi” görünür.

## Tarayıcı oturumu

`panel.py`, `beyin.py web` sunucusundan ayrı olarak yalnız `127.0.0.1` üzerinde çalışır.
Önce 7474 ile 7494 arasındaki portları dener. Çalışma kaydı `<state>/kullanim-paneli/running.json`
dosyasındadır. Aynı anda en çok 32 bağlantı kabul eder. Boşta kalan veya yarım gönderilen
bağlantıları 10 saniye sonra kapatır. Arayüz dosyaları `static/panel.css` ve `static/panel.js`
aynı sunucudan gelir.

Giriş bağlantısı tek kullanımlıktır. Kök adres her zaman giriş ekranını gösterir.
Yeniden açmak için `panel.py ac` çalıştırın. Tarayıcı çerezleri portlara göre ayırmaz.
Panelin `HttpOnly` ve `SameSite=Strict` çerezi yalnız her açılışta değişen
`/s/<rastgele>/` yolunda geçerlidir. Bu yol adres çubuğunda ve geçmişte görünür.
Yolu öğrenen başka bir yerel sunucu tarayıcıyı kendi portunda aynı yola yönlendirip
çerezi alabilir. İşiniz bitince `panel.py durdur` ile yolu ve çerezi geçersiz kılın.
