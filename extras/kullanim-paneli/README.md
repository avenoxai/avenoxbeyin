# Kullanım Paneli (isteğe bağlı, bağımsız paket)

Token, gecikme ve hata istatistiklerini gösteren salt okunur yerel panel. Çekirdek kurulumun parçası
değildir ve `beyin.py web` sunucusunun `index_page`, `Handler`, `RUNNING` ya da `STATIC` nesnelerini
değiştirmez; kendi yerel (`127.0.0.1`) sunucusuyla ayrı çalışır.

## Kapsam ve gizlilik

- **Ham mesaj metni yok:** Kullanıcı mesajlarının metni (`prompts`), oturum başlıkları/özetleri ve
  subagent görev açıklamaları SQLite tablosuna yazılmaz ve API yanıtlarında dönmez.
- **Envanter yok:** Vault notları, `.claude` ayar dosyaları veya kimlik bilgileri okunmaz ve
  önizlenmez. Yalnız kullanım ölçümü için vault açılmadan `--state` ile doğrudan denenebilir.
- **Saf Python stdlib:** Python 3.11+ standart kütüphanesi dışında bağımlılık yoktur; dış ağa
  çıkmaz, model çağırmaz, vault'a yazmaz.
- **Ambar:** `<state klasörü>/kullanim-paneli.sqlite3`, her zaman vault dışında.
- **Ölçülen vs. tahmin:** API cevabındaki `usage` alanları (input, output, cache yazma 5m/1h, cache
  okuma) ölçülen değerlerdir. Araç çıktıları, hook bağlamı ve açılış bileşenleri karakter
  uzunluğundan (`4 karakter ≈ 1 token`) tahmin edilir ve arayüzde `tahmin` etiketiyle gösterilir.
- **Bekleyen subagent'lar:** Subagent cache'i varsayılan olarak beş dakika yaşar. Beş dakika ile
  bir saat arası bekleyip bağlamını yeniden yazan istekler ölçülen `usage` sayılarından bulunur. En
  az iki kez olmuşsa ve subagent cache yazmalarının %40'ını geçiyorsa bir gözlem satırı çıkar; bu
  payın altında 1 saatlik cache, yazması daha pahalı olduğu için API fiyatıyla kazandırmaz.
- **Jev istatistikleri:** `<state klasörü>/jev-calls.jsonl` varsa günlük çağrı sayısı, gecikme
  medyanı ve p95, degraded oranı, hata kodları ve cache isabeti gösterilir. Maliyet yalnız
  `jev-fiyat.json` dosyasına sayı yazıldığında hesaplanır; `null` ise `"fiyat girilmedi"` yazar.
- **Bağlam sıçraması:** Bağlamı önceki iki istekten 100 bin token'dan fazla büyüyen istekler ölçülen `usage`
  sayılarından bulunur ve gözlem satırında projesiyle gösterilir. Nedeni ölçülmez, olası nedenler yazılır.

## Kullanım

Doğrudan depo kopyasından veya bir kasa içine (ör. `scripts/kullanim-paneli/`) kopyalayarak:

```text
python3 extras/kullanim-paneli/panel.py ac --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py durum --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py durdur --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py guncelle --state ~/.beyin/panel-deneme
python3 extras/kullanim-paneli/panel.py ozet --state ~/.beyin/panel-deneme --json
```

`--state` verilmezse ambar `~/.beyin/kullanim-paneli-state` altında durur. Panelin oluşturduğu
state klasörleri yalnız sizin hesabınıza açıktır (`0700`), ambar dosyası `0600` ile yazılır. State
klasörünü `/tmp` gibi herkesin yazabildiği bir yere koymayın.

Açıkça `--state` verildiğinde çalışma dizini bir kasa olsa bile kasanın Python modülleri yüklenmez.

Bir beyin kasasının state klasörünü kullanmak için `--vault /kasa/yolu` verin; panel o kasanın
`.claude/scripts` modüllerini yalnız bu durumda yükler. Çalışma dizini, yalnız panelin
kopyalandığı kasanın kendisiyse (`<kasa>/scripts/kullanim-paneli/` ya da
`<kasa>/extras/kullanim-paneli/`) kendiliğinden kasa sayılır. Kasaya benzeyen başka bir klasörde,
deponun ya da kasanın üstündeki klasörler dahil, çalıştırmak o klasörün kodunu çalıştırmaz. Panel yine de kasaya hiçbir şey
yazmaz ve çekirdek web sunucusuyla çakışmaz (varsayılan port aralığı `7474–7494`, çalışma kaydı
`<state>/kullanim-paneli/running.json`).

## Oturum ve bağlantılar

- Tarayıcı tek kullanımlık giriş bağlantısıyla gelir; sunucu `HttpOnly; SameSite=Strict` bir oturum
  çerezi verir ve paneli her açılışta değişen rastgele bir yolda (`/s/<rastgele>/`) açar.
- Çerezler porta göre ayrılmaz: tarayıcı `127.0.0.1` için verilen bir çerezi o bilgisayardaki her
  porta gönderebilir. Bu yüzden oturum çerezi yalnız bu rastgele yolda geçerlidir; başka bir porttan
  yayın yapan yerel bir sunucu (bir geliştirme sunucusu ya da `127.0.0.1`'e açılmış bir konteyner)
  çerezi almaz. Kalan sınır: yol adres çubuğunda ve tarayıcı geçmişinde görünür. Yolu öğrenen bir
  yerel sunucu, tarayıcıyı kendi portunda o yola yönlendirirse çerezi yine alabilir. Böyle bir
  sunucu çalışırken işin bitince paneli `panel.py durdur` ile kapat; yol ve çerez sunucuyla birlikte
  geçersiz olur.
- Kök adres (`http://127.0.0.1:<port>/`) oturum açıkken de giriş ekranını gösterir; paneli yeniden
  açmak için `panel.py ac` çalıştır.
- Boşta kalan ya da yarım gönderilmiş bir bağlantı 10 saniye sonra kapatılır ve aynı anda en çok 32
  bağlantı kabul edilir; fazlası beklemeden kapatılır. Böylece bir yerel süreç sunucunun iş
  parçacıklarını ve dosya tanıtıcılarını tüketemez.

## Dosyalar

- `panel.py`: bağımsız loopback web sunucusu ve CLI (`ac`, `durum`, `durdur`, `guncelle`, `ozet`).
- `usage.py`: metinsiz transkript okuyucu, SQLite ambarı ve özet sorguları.
- `jev.py`: Jev çağrı günlüğü (`jev-calls.jsonl`) gecikme, hata ve maliyet özeti.
- `jev-fiyat.json`: isteğe bağlı dolar / milyon token fiyatı.
- `static/panel.css`, `static/panel.js`: yerel arayüz (satır içi betik/stil yok, `innerHTML` yok).
