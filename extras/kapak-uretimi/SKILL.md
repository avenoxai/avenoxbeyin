---
name: kapak-uretimi
description: YouTube kapağı ve benzeri görselleri toplu üret, denetle, düzelt ve teslim et. Ücretli OpenAI API'si, Codex veya Antigravity CLI (agy) kullan. “kapak üret”, “thumbnail”, “kapak seçenekleri”, “40 farklı açı”, “A/B için kapak”, “Codex ile görsel üret”, “Antigravity ile görsel üret”, “toplu görsel” isteklerinde uygula. Kullanma - video üretimi, tasarım defteri tutma (gorsel-tasarim), tek not kaydetme (beyin).
---

# Kapak üretimi

## Brif ve izin

Kullanım yerini, ölçüyü, birebir yazıyı, referansları ve yasakları (yazı, logo, renk, yüz)
netleştir. Stil kullanıcıdan gelir. Varsa projenin `gorsel-tasarim` defterinden onaylı
kararları, referansları ve yasakları al. Kabul edilen düzeltmeleri oraya yaz.

Model sohbeti ve dosyaları görmez. Ortak brifi `--ortak B.txt` ile her isteğe ekle.
Kullanım yerini, oranı, tırnak içinde “exactly” ile yazıyı, başka yazı ve filigran
istemediğini ve “fully opaque, no transparency” koşulunu belirt. Referansları sırayla tanıt.

Gerçek yüz, tescilli logo ve karakter için uyar. API ve Codex metni ve görselleri OpenAI'ye,
agy yalnız metni Antigravity üzerinden Google'a gönderir. Google kendi koşullarını uygular.
Özel veya başkasına ait görseli açık izin almadan kullanma. Anahtarı yalnız `OPENAI_API_KEY`
ortam değişkeninden oku. Anahtarı sohbete, dosyaya, loga veya manifest'e yazma. Paylaşıldıysa iptal edip yenilemesini öner.

## İş listesi ve seçim

Skill klasöründen `python3 uret.py kontrol` çalıştır veya betiğin tam yolunu ver.
Windows'ta `py -3` kullan. [Kurulum ve deneme komutları](README.md) için hazır
[örnekler](ornek/) var. Üretimde `python3 uret.py api --jobs isler.jsonl --out tur1 --kuru`
komutundaki `api` ve `--jobs` yerine aşağıdan uygun yolu ve iş tanımını seç.

* Tek görsel veya yorum gerektiren fikir için kendi aracın ya da `codex` yeter.
* En az 8 seçenek, açı, poz veya A/B seti için `api` kullan. `--paralel` normalde 8, en çok 32.
  Metin, boyut ve kalite aynen gider. API ücretlidir.
* Anahtar yoksa `codex`, o da yoksa `agy` kullan. Oturum açık olmalı. Ajanlar metni
  yeniden yazabilir ve ölçüyü seçebilir. Üyelik kotasını kullanırlar. Aynı anda en çok 3 iş yürütürler.
  agy yalnız oranı gözetir ve referans kabul etmez.
  Codex yanıt vermiyorsa `kontrol` zaman aşımını ve olası nedeni bildirir.

İş tanımı için birini seç. `--refs` ile ortak referans verebilirsin.

* `--temel T.txt --acilar A.txt` ortak sahneyi her dolu satırla birleştirir.
  `#` ile başlayan yorumları atlar, işleri `v01`, `v02` diye adlandırır.
* `--prompts klasör/` veya `--prompts a.txt b.txt` her metin dosyasından aynı adlı bir iş açar.
* `--jobs isler.jsonl` satır başına bir nesne alır. Alanlar `id`, `prompt` veya `prompt_file`,
  `refs`, `size`, `quality` ve yalnız API için `model`. Yollar JSONL konumuna göredir.
  `prompt_file` bu klasörde kalmalı. Referans dışarıda da olabilir (PNG, JPEG, WebP, en çok 50 MB).

## Önce deneme, sonra toplu üretim

Önce `--kuru` ile okunacak tam yolları kontrol et. İş sayısını, maliyeti veya kota kullanımını
bildir. Ücretli toplu işe onaysız başlama. Fikri, pozu veya kadrajı farklı iki ya da üç
görsel üret, açıp brife göre denetle ve göster. Yalnız onaydan sonra aynı komutu `--kuru` olmadan çalıştır.

Her turda yeni `--out` kullan. Aynı klasörde aynı komut eksik, yarım, hatalı ve kopya
işleri tekrar üretir. Bitmiş, elle değiştirilmiş veya elle konmuş görseli korur.
Elle değişen, hatalı işin yerine konan veya içeriği PNG olmayan dosyaları uyarıyla bildirir.
Tek işi yenilemek için görselini taşı. `--yeniden` hepsinin üzerine yazar, yalnız açık istekle kullan.

Her iş hemen kaydedilir. `<id>.png` asıl, `istek/<id>.txt` gönderilen istek, `index.html`
galeridir. `manifest.json` durum (tamam, atlandi, hata, kopya), ölçü, alfa, md5, süre,
API kullanımı ve maliyeti tutar. Ajan çıktısı `kayit/<id>.log`, agy için ayrıca `.json`.
Kendi aracında da dönen tam yoldaki görseli hemen kaydet. Ortak önbellekten en yeniyi seçme.

## Denetim, revizyon ve teslim

`python3 uret.py denetle tur1` gerçek ölçü, oran, alfa, dosya boyutu, kopya, eksik ve
hatalı işleri ve teslim kopyalarını inceler. Hatada çıkış kodu 1 olur. 100 KB altı PNG
kodla çizilmiş olabilir. Aynı md5 ile üretilenler tekrar yapılır. Gerekirse `--paralel 1` dene.
Elle konan kopyalar da bildirilir. Her görseli aç. Telefonda okunurluğu, logo ve kimliği,
fazladan yazı, filigran ve arayüz parçalarını kontrol et. İ, Ş, Ğ, Ü, Ö, Ç dahil tek harf hatasını reddet.

Revizyonda seçilen aslı referans ver, tek değişiklik iste. JSONL dosyasını aynı tur
klasörüne koy ve orayı `--out` ver. Yeni kimlikle manifest'e ekle, aslıyla yan yana bak.

```json
{"id":"v03-v2","prompt":"Keep reference 1 exactly. Change only the headline color to white.","refs":["v03.png"]}
```

Kullanıcı seçince `python3 uret.py teslim tur1 v03 v07` ile `teslim/<id>.jpg` hazırla.
Asıl korunur. Varsayılan 1280x720, opak, 2 MB altıdır. `--boyut 1080x1080` gibi başka ölçü
ayrı klasöre gider (`teslim/1080x1080/<id>.jpg`). Oran tutmazsa durur, merkezden
kırpma için `--kirp` kullan. ffmpeg teslim ve 1280 genişlikteki `onizleme/<id>.jpg` için
alfayı koyu zemine düzleştirir. sips bunu yapamaz ve durur. Son JPG'de gri leke ara.

## Ajan izinleri

İstek işaretler arasında veridir. Her iş boş geçici klasörde çalışır. Kayıtlı ayarlar değişmez.

* Codex `workspace-write` kabuğu yalnız iş klasörüne yazabilir, ağa çıkamaz.
  `--ignore-rules` kayıtlı izinleri, `approval_policy=never` yetki yükseltmeyi engeller.
  MCP, eklenti, uygulama ve tarayıcı kapatılamazsa iş başlamaz. Referanslar önce yeni
  adlarla kopyalanır. Betik yalnız düz çıktı dosyasını alır, bağlantıyı reddeder.
  `--sandbox danger-full-access` tam disk ve ağ erişimi verir. Dar kip kaydedemediyse
  yalnız kullanıcı açıkça isterse ve girdiler ona aitse riski anlatıp kullan.
* agy `--settings` ile `toolPermission: strict`, `--sandbox`, `--disable-slash-commands`
  ve `--mode accept-edits` kullanır. Yalnız sistem, vekil ve oturum ortamını alır.
  Bulut anahtarları, `GH_TOKEN` ve `OPENAI_API_KEY` geçmez. Kayıtlı otomatik izinler kapatılır.
  Onay gereken işlem reddedilir. `denied_actions` varsa iş hatalıdır, görsel alınmaz.
  `istek/<id>.txt` içinde komut ara, izinleri gevşetme. Kota bitişi denenmedi.
  Hata durumunda `status` ve `error` alanlarına bak. Kalan payı `agy usage` ile gör.

## Modeller

`--model` veya `KAPAK_API_MODEL`, `KAPAK_CODEX_MODEL`, `KAPAK_AGY_MODEL` ile seç.
PATH dışında `--codex-bin`, `--agy-bin`, `KAPAK_CODEX_BIN` veya `KAPAK_AGY_BIN` kullan.
agy konuşmasının en yeni görseli `~/.gemini/antigravity-cli/brain/<konuşma>/` içinden
alınır. Başka konum için `KAPAK_AGY_BRAIN` ver.

Fiyat ve ölçümler `uret.py` başındadır. 3 Aralık 2026'da dört referansla sunburst 35,
flare 13 saniye, Codex yaklaşık 2 dakika sürdü. Güncel fiyatı hesaptan doğrulat.
9 Aralık'ta Windows'ta agy 1.5.27 üç paralel işi 44 saniyede bitirdi. Her biri 1344x756
JPG döndü, Türkçe başlıklar doğruydu. macOS ve Linux'ta bu ölçüm yapılmadı. Dar izinler
sonradan eklendi. `gemini-4-neon-low` bazı hesaplarda çalışmadığı için varsayılan
`gemini-helium-low` oldu. Hesaptaki adları `agy models` listeler.
