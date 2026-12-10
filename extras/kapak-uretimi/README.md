# Kapak üretimi (isteğe bağlı paket)

Ajanının YouTube kapağı ya da benzeri görsel seçeneklerini toplu ve kontrollü üretmesi için bir skill
ve tek dosyalık bir komut (`uret.py`, yalnız Python 3.11+ standart kütüphanesi). Stil, karakter ya da
marka getirmez; onları sen verirsin. Paket yalnız işin mekaniğini taşır: iş tanımı, önce birkaç
deneme, sonra toplu üretim, denetim, revizyon ve yükleme kopyası.

## İki yol, hangisi kime

| | API yolu | Codex yolu |
| --- | --- | --- |
| Kime | Çok seçenek isteyen, OpenAI API hesabı olan | Codex üyeliği olup kotası boşa giden |
| Gereken | `OPENAI_API_KEY` ortam değişkeni | Kurulu ve oturum açık [Codex CLI](https://developers.openai.com/codex) |
| Ödeme | Kullandıkça, API hesabından | Ek ödeme yok, üyeliğin kotasından düşer |
| Hız | Aynı anda varsayılan 8 iş | Aynı anda en çok 3 iş, daha yavaş |
| İstek | Kelimesi kelimesine gider, boyut ve kalite sabit | Codex isteği yeniden yazar, boyutu kendisi seçebilir |

İki yol aynı iş tanımını okur ve aynı klasör düzenini yazar: `<id>.png`, `istek/<id>.txt`,
`manifest.json` ve yan yana bakmak için `index.html`. Hangi yoldan geldiğine bakmadan aynı şekilde
seçer, revize eder, teslim alırsın.

## Kurulum

Bu paket çekirdek kurulumun parçası değildir. Kurulu kasada, indirdiğin ya da klonladığın deponun
yoluyla:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/kapak-uretimi
```

Windows'ta `py -3 beyin.py skill-import --source "C:\yol\avenoxbeyin\extras\kapak-uretimi"`.

Sonra hangi yolun hazır olduğuna bak (skill klasöründe):

```text
python3 uret.py kontrol
```

JPG önizleme ve yükleme kopyası için `ffmpeg` önerilir. Yoksa macOS'ta `sips` kullanılır; ikisi de
yoksa görseller PNG kalır ve betik bunu açıkça söyler.

## Ajana ne dersin

- "Bu video için kapak seçenekleri üret: konu şu, üstünde yazacak yazı şu."
- "Şu sahneyi 40 farklı açıdan dene, önce maliyeti söyle."
- "A/B için iki farklı fikirle üçer kapak hazırla."
- "Anahtarım yok, Codex ile görsel üret."
- "v07'yi seçtim, yalnız yazının rengini beyaz yap."
- "v03 ve v07'yi yüklemeye hazırla."

Ajan önce brifi netleştirir, `--kuru` ile iş listesini ve tahmini maliyeti gösterir, 2-3 görsellik
bir deneme yapar, onayından sonra taramayı başlatır. Ayrıntılı akış: [SKILL.md](SKILL.md). Uydurma
bir örnek iş: [ornek](ornek/).

## Maliyet ve gizlilik

- API yolu ücretlidir. Tek bir ölçümde (3 Aralık 2026) 2048x1152 yüksek kalite ve 4 referans görselle
  görsel başı yaklaşık 0,08 $ tuttu. Boyut, kalite ve referans sayısı değişince tutar değişir; güncel
  fiyatı kendi hesabından doğrula. `--kuru` hiçbir şey üretmeden iş listesini ve kaba tahmini basar.
- Codex yolu ek ödeme istemez ama Codex üyeliğinin kullanım kotasını harcar.
- İstek metni ve referans görseller iki yolda da OpenAI'ye gönderilir. Özel ya da başkasına ait
  görselleri referans verirken bunu bil.
- Anahtar yalnız `OPENAI_API_KEY` ortam değişkeninden okunur. Hiçbir dosyaya, loga ya da manifest'e
  yazılmaz; API'nin hata mesajındaki anahtar parçaları da silinir. Anahtarı sohbete yapıştırma.
- Codex yolu ajanı `workspace-write` ile çalıştırır: ajanın kabuk komutları yalnız o işe ayrılmış geçici
  bir klasöre yazabilir (geçici klasörün geri kalanı ve `/tmp` dahil değil), ağa çıkamaz. Görseli çıktı
  klasörüne betik kopyalar; ajanın klasörüne koyduğu bağlantı ya da düz olmayan dosya kabul edilmez. Betiğin
  yazdığı hiçbir dosya ajanın yazabildiği yerde durmaz. Bu sandbox yalnız kabuk komutlarını kapsar; dışında
  çalışan yollar bu koşu için kapatılır: yükseltme isteği (`approval_policy=never`, ayarındaki otomatik
  gözden geçirici de onaylayamaz), Codex ayarlarındaki MCP sunucuları, eklentiler, uygulama bağlayıcıları ve
  tarayıcı. Kapandıkları doğrulanamazsa ajan hiç başlamaz. Ayar dosyana dokunulmaz. Codex'te "bir daha
  sorma" ile eklediğin izin kuralları bu kipte uygulanmaz (`--ignore-rules`): böyle bir kurala uyan komut
  sandbox dışında çalışırdı. İstek metni
  ajana komut olarak değil, çizilecek resmin tarifi olarak verilir; referans görseller, ajanlar
  başlamadan alınmış, üretilmiş adlı bir kopyadan gider.
  `--sandbox danger-full-access` iş süresince diskte tam erişim verir; yalnız istek ve referanslara
  güveniyorsan ve dar kip görseli kaydedemediyse kullan.

## Sınırlar

- Betik görselin içindeki yazıyı okuyamaz. Yazının harfi harfine doğru olup olmadığına, özellikle
  Türkçe İ, Ş, Ğ harflerine, görsele bakarak sen ya da ajan karar verir.
- Model adları ve fiyatlar zamanla değişir. `uret.py` dosyasının başında tek yerde, tarihleriyle
  durur; `--model` ile tam ad verebilirsin.
- `codex` komutu yanıt vermiyorsa `uret.py kontrol` bunu zaman aşımıyla yakalar ve olası nedeni söyler.
