# Kapak üretimi

“Şu video için 40 açı dene, önce maliyeti söyle.” Bu isteğe bağlı paket YouTube kapağı
ve benzeri görselleri toplu üretir. Marka, stil ve referansları sen seçersin.
Ajan önce listeyi ve tahmini gösterir. İki ya da üç örneğe bakıp onay verince devam eder.
“v07'nin yalnız yazısını beyaz yap” veya “v03 ve v07'yi yüklemeye hazırla” diyebilirsin.

## Kurulum ve üretmeden deneme

Kurulu kasada indirdiğin deponun yolunu ver. Windows'ta `python3` yerine `py -3` kullan.

`python3 beyin.py skill-import --source "/yol/avenoxbeyin/extras/kapak-uretimi"`

Aşağıdaki komutları skill klasöründe çalıştır. Tek dosyalık `uret.py` için Python 3.11 veya üstü yeter.
`kontrol` görsel üretmez. Kuruluysa oturumu sınamak için `agy usage` ile ağa çıkar.
`--kuru` yalnız listeyi ve tahmini gösterir. [Örnekleri](ornek/) değiştirebilirsin.

```sh
python3 uret.py kontrol
python3 uret.py api --temel ornek/temel.txt --acilar ornek/acilar.txt --out tur1 --kuru
python3 uret.py codex --jobs ornek/jobs.jsonl --out tur2 --kuru
python3 uret.py agy --jobs ornek/jobs.jsonl --out tur3 --kuru
```

## Hangi yolu seçeyim?

* Çok seçenek için API varsayılan olarak aynı anda 8 iş yapar. Metin, ölçü ve kalite aynen gider.
  Kullandıkça ödersin. Dört referansla tek ölçümde görsel başına yaklaşık 0,08 $ tuttu.
  Boyut, kalite ve referans sayısı fiyatı değiştirir. Güncel tutarı hesabından doğrula.
* [Codex CLI](https://developers.openai.com/codex) açık oturumla üyelik kotanı kullanır.
  İsteği yeniden yazabilir, boyutu değiştirebilir. API gibi referans kabul eder.
* [Antigravity CLI](https://antigravity.google) açık oturumla Gemini kotanı kullanır.
  OpenAI hesabı gerekmez. `agy` referans almaz, yalnız oranı gözetir. Kalan pay için `agy usage`.
* İki ajan yolu da ek ücret almadan aynı anda en çok 3 iş yapar. JPG önizleme, yükleme
  kopyası ve agy'nin JPG çıktısını PNG yapmak için ffmpeg kur. macOS'ta sips de kullanılabilir.
  Dönüştürücü yoksa API ve Codex görsellerini PNG olarak alırsın.

Üç yolda da aynı klasörde `index.html` ile seçenekleri yan yana görürsün.
Asıllar PNG olarak kalır. İstekler `istek` klasörüne, iş kayıtları `manifest.json` dosyasına yazılır.
Betik görseldeki yazıyı okuyamaz. Türkçe harfleri özellikle kontrol et.

## Gizlilik

API ve Codex isteği ve referansları OpenAI'ye, agy metni Antigravity üzerinden Google'a
gönderir. Google metni kendi koşullarına göre kullanabilir. Özel görseller için izin al.
API anahtarını yalnız `OPENAI_API_KEY` ortam değişkeninde tut. Sohbete yapıştırma.
Betik anahtarı kaydetmez, hata metnindeki parçalarını da gizler.

`--api-url` için HTTPS kullan. Düz HTTP yalnız yerel testte kabul edilir. `localhost`
DNS sorgusu yapmaz. Önce 127.0.0.1, sonra ::1 adresini dener. Başka bir yerel hesaba
gitmemesi için doğrudan `http://127.0.0.1:port` veya `http://[::1]:port` seç.
Yerel HTTP vekil sunucu kullanmaz. Yönlendirme izlenmez.

[Üretim, ajan izinleri ve teslim](SKILL.md) bölümünü oku. Codex'te
`--sandbox danger-full-access` diske tam erişim verir. Dışarıdan gelen işlerde kullanma.
