# Kulak ve göz (isteğe bağlı paket)

Claude Code, Codex ve benzeri ajanlar ses dinleyemez, videoyu izleyemez. Google'ın Antigravity CLI'ı
(`agy`) ses ve video dosyasını doğrudan okuyan Gemini modellerini terminalden çağırabiliyor. Bu paket,
ajanının `agy`'yi alt ajan olarak **kulak ve göz** diye kullanmasının standart yolunu verir. İstersen aynı
işi `--motor codex` ile Codex CLI ve GPT Astra'ya yaptırırsın; hazırlık, istekler ve rapor aynıdır:

1. Dosyayı modelin okuyabileceği hale getirir: küçük kopya, örtüşen dilimler, her dilim 100 MB altında.
   Ses, ekranında kaynağın saati akan küçük bir videoya sarılır; böylece uzun seste zaman kaymaz.
2. Her dilimi sıfır bağlamlı ayrı bir `agy` çağrısıyla sorar ve modelin yalnız verilen dosyayı
   okuduğunu denetler.
3. Cevabı zaman damgalı bulgu listesine çevirir (`bulgular.md`, `bulgular.json`).
4. Ajanına her bulguyu kaynaktan doğrulatır: görüntüde kareyi çıkarır, sözde alıntıyı arar. Bulgu
   doğrulanmadan gerçek sayılmaz.

Paketin içinde yalnız `kulak_goz.py` (tek dosya, Python standart kütüphanesi), hazır istek metinleri
(`istekler/`), ajan yönergesi (`SKILL.md`) ve ölçüm notları ([SINIRLAR.md](SINIRLAR.md)) var.

## Ne ister

- Python 3.11+
- FFmpeg ve ffprobe (macOS `brew install ffmpeg`, Windows `winget install Gyan.FFmpeg`,
  Linux dağıtımının paketi)
- Antigravity CLI (`agy`) ve açık bir oturum. Kurulum için https://antigravity.google adresindeki
  adımları izle. Antigravity hesabı olan biri ek API anahtarı olmadan kullanır; çağrılar senin
  Antigravity kotandan düşer.
- Ya da `--motor codex` için Codex CLI (https://developers.openai.com/codex), `codex login` ve ChatGPT hesabında
  OpenAI'ın Video Understanding aracı. Çağrılar Codex kotandan düşer. Aracın hesabında olup olmadığını
  `kontrol --motor codex` model çağırmadan söyler.

## Kurulum

Kurulu kasada, indirdiğin ya da klonladığın deponun yoluyla:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/kulak-goz
```

Windows'ta aynı komutu `py -3` ile çalıştır. Sonra ajanına **"kulak göz kur"** de. Ajan `kontrol`
komutunu çalıştırır ve eksik olanı söyler. Elle de bakabilirsin:

```text
python3 .agents/skills/kulak-goz/kulak_goz.py kontrol
python3 .agents/skills/kulak-goz/kulak_goz.py sinav --hizli
```

`sinav --hizli` iki `agy` çağrısıyla bu makinede kulak ve gözün ne kadar doğru olduğunu ölçer. Codex için
aynı komutlara `--motor codex` ekle.

## Ajana söyleyebileceklerin

- "Şu kaydı dinle, kurgudan sonra kalan tekrarları ve yanlış başlangıçları bul."
- "Bu taslağı yayından önce izle; boş kare, ekranda kalan pencere, yazım hatası var mı bak, her
  bulguyu kareyle doğrula."
- "Bu videodan öğren: ses tasarımını ve geçişlerini çöz, tekrar eden kuralları çıkar."
- "Bu taslağı bir de Astra ile izle, iki modelin bulgularını karşılaştır."

## Neye güvenebilirsin

2 Aralık 2026 ölçümü (Gemini 4 Neon High, cevabı bilinen 136 çağrı), ayrıntısı [SINIRLAR.md](SINIRLAR.md):

- **İyi:** içerik. Taslakta saniye ölçekli hatalar (kaynak kareyle kontrol edilen 7 bulgunun 7'si
  gerçek), döküm aracının yuttuğu tekrarlar (4'te 3), saatli videoda zaman (19 dakikada hata 0,15 sn).
- **Kötü:** seviye ve hız. Müzik seviyesi, kısa efektler, kesim ek yerinin temizliği, 1-10 karelik
  olaylar, takılma ve akıcılık. Bunları modele sorma; ölç ya da kendin izle.
- Okuduğu harf ve rakam yanlış olabilir. Yer doğru, metni kareden oku.

Bu sayılar o tarihte o modelde ölçüldü, kesin hüküm değil. Kendi makinende `sinav` ile yeniden ölç.

## Gizlilik

Dosyaların Antigravity üzerinden Google'a gider. Antigravity koşullarına göre (8 Aralık 2026'da
okundu: https://antigravity.google/terms) Google gönderilen içeriği ve etkileşimleri ürünlerini ve
makine öğrenimi teknolojilerini geliştirmek için kullanır ve bunları insan incelemeciler görebilir.
Sayfa gizli bilgi göndermemeyi söyler. Bu kullanımı Antigravity ayarlarından değiştirebilirsin; Google
veriyi hizmeti sunmak için yine kullanır. İş hesapları yöneticinin koşullarına tabidir.

`--motor codex` ile dosyaların OpenAI'a yüklenir. Bireysel ChatGPT hesabında içerik model eğitiminde
kullanılabilir ve bu ChatGPT ayarlarından kapatılabilir; iş hesapları ve API içeriği varsayılan olarak
kullanılmaz (24 Aralık 2026'da okundu: https://help.openai.com/en/articles/5722486).

Bu yüzden ajan yayımlanmamış ya da özel bir kaydı ilk kez göndermeden önce sana sorar ve içinde
parola, anahtar ya da kişisel veri olduğunu bildiği dosyayı göndermez. Paket hiçbir anahtar okumaz ve
yazmaz; `agy` ve `codex` kendi oturumlarını kullanır. Çalışma kopyaları ve çıkarılan kareler varsayılan olarak
`~/kulak-goz-is/` altında, kasanın dışında durur; işin bitince silebilirsin.

## Sınırlar

- Antigravity koşulları başka bir ajandan `agy`'yi araç ya da alt ajan olarak çağırmaya izin veriyor;
  oturum jetonunu başka yazılımda kullanmak ve CLI'ı ham model vekili yapmak yasak. Ayrıntı `SKILL.md`.
- Model adları eskir. Varsayılan `gemini-4-neon-high`; `--model` ya da `KULAK_GOZ_MODEL` ile değişir,
  `kontrol` seçili model listede yoksa uyarır. Varsayılan model her hesapta yok: 25 Aralık 2026'da bir hesapta
  `agy models` yalnız Helium ve Hydrogen gösterdi. O durumda listeden bir model seç ve önce `sinav` çalıştır.
- Windows'ta `agy` motoruyla yalnız kısa göz sınavı canlı denendi; Linux'ta canlı denenmedi, yalnız birim testleri
  çalıştı.
- Paket içe aktarıldıktan sonra senindir. `istekler/` klasörüne kendi isteğini ekleyebilirsin.
