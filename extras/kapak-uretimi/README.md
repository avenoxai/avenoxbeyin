# Kapak üretimi (isteğe bağlı paket)

Ajanının YouTube kapağı ya da benzeri görsel seçeneklerini toplu ve kontrollü üretmesi için bir skill
ve tek dosyalık bir komut (`uret.py`, yalnız Python 3.11+ standart kütüphanesi). Stil, karakter ya da
marka getirmez; onları sen verirsin. Paket yalnız işin mekaniğini taşır: iş tanımı, önce birkaç
deneme, sonra toplu üretim, denetim, revizyon ve yükleme kopyası.

## Üç yol, hangisi kime

| | API yolu | Codex yolu | agy yolu |
| --- | --- | --- | --- |
| Kime | Çok seçenek isteyen, OpenAI API hesabı olan | Codex üyeliği olup kotası boşa giden | Antigravity (Gemini) hesabı olan, OpenAI hesabı olmayan |
| Gereken | `OPENAI_API_KEY` ortam değişkeni | Kurulu ve oturum açık [Codex CLI](https://developers.openai.com/codex) | Kurulu ve oturum açık Antigravity CLI (`agy`), [kurulum](https://antigravity.google) |
| Ödeme | Kullandıkça, API hesabından | Ek ödeme yok, üyeliğin kotasından düşer | Ek ödeme yok, Antigravity kotasından düşer (Gemini havuzu) |
| Hız | Aynı anda varsayılan 8 iş | Aynı anda en çok 3 iş, daha yavaş | Aynı anda en çok 3 iş, ölçümde iş başı 37 ile 44 sn |
| İstek | Kelimesi kelimesine gider, boyut ve kalite sabit | Codex isteği yeniden yazar, boyutu kendisi seçebilir | agy isteği kendi görsel alt ajanına iletir, boyutu seçer (ölçümde hep 1344x756), yalnız oranı uyar |
| Referans görsel | Var | Var | Yok, betik reddeder |

Üç yol aynı iş tanımını okur ve aynı klasör düzenini yazar: `<id>.png`, `istek/<id>.txt`,
`manifest.json` ve yan yana bakmak için `index.html`. Hangi yoldan geldiğine bakmadan aynı şekilde
seçer, revize eder, teslim alırsın. agy görseli JPG yazar; betik onu PNG'ye çevirir (ffmpeg ya da macOS sips
gerekir).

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

`agy` kuruluysa bu komut oturumu denemek için `agy usage` çalıştırır, yani ağa çıkar; görsel üretmez.

JPG önizleme ve yükleme kopyası için `ffmpeg` önerilir. Yoksa macOS'ta `sips` kullanılır; ikisi de
yoksa görseller PNG kalır ve betik bunu açıkça söyler.

## Ajana ne dersin

- "Bu video için kapak seçenekleri üret: konu şu, üstünde yazacak yazı şu."
- "Şu sahneyi 40 farklı açıdan dene, önce maliyeti söyle."
- "A/B için iki farklı fikirle üçer kapak hazırla."
- "Anahtarım yok, Codex ile görsel üret."
- "OpenAI hesabım yok, Antigravity ile görsel üret."
- "v07'yi seçtim, yalnız yazının rengini beyaz yap."
- "v03 ve v07'yi yüklemeye hazırla."

Ajan önce brifi netleştirir, `--kuru` ile iş listesini ve tahmini maliyeti gösterir, 2-3 görsellik
bir deneme yapar, onayından sonra taramayı başlatır. Ayrıntılı akış: [SKILL.md](SKILL.md). Uydurma
bir örnek iş: [ornek](ornek/).

## Maliyet ve gizlilik

- API yolu ücretlidir. Tek bir ölçümde (3 Aralık 2026) 2048x1152 yüksek kalite ve 4 referans görselle
  görsel başı yaklaşık 0,08 $ tuttu. Boyut, kalite ve referans sayısı değişince tutar değişir; güncel
  fiyatı kendi hesabından doğrula. `--kuru` hiçbir şey üretmeden iş listesini ve kaba tahmini basar.
- Codex yolu ek ödeme istemez ama Codex üyeliğinin kullanım kotasını harcar. agy yolu da ek ödeme istemez,
  Antigravity'nin Gemini kotasından düşer; `agy usage` kalan payı gösterir.
- API ve Codex yolunda istek metni ve referans görseller OpenAI'ye gönderilir; agy yolunda istek metni
  Antigravity üzerinden Google'a gider ve Google bunu Antigravity koşullarına göre kullanabilir.
  Özel ya da başkasına ait görselleri referans verirken (API ve Codex yolu) bunu bil.
- Anahtar yalnız `OPENAI_API_KEY` ortam değişkeninden okunur. Hiçbir dosyaya, loga ya da manifest'e
  yazılmaz; API'nin hata mesajındaki anahtar parçaları da silinir. Anahtarı sohbete yapıştırma.
- `--api-url` https olmalıdır; düz http yalnız bu makinedeki bir test sunucusu için kabul edilir:
  `http://localhost:<port>`, `http://127.0.0.1:<port>` ya da `http://[::1]:<port>`. `localhost` adı hiç
  çözülmez (hosts dosyası ya da DNS onu başka yere gösterebilir); istek önce 127.0.0.1'e, orada dinleyen
  yoksa [::1]'e gider. Test sunucun yalnız [::1] üzerinde dinliyorsa `http://[::1]:<port>` yaz; böylece
  aynı porttaki 127.0.0.1'i başka bir yerel hesap tutsa bile istek ona gitmez. Bu yerel istekler tanımlı
  proxy'yi kullanmaz, yönlendirme izlenmez. Başka adlar
  (`ornek.localhost`, `localhost.localdomain` dahil) düz http ile reddedilir.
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
- agy yolunda da istek metni ajana komut olarak değil, çizilecek resmin tarifi olarak verilir. agy başsız
  koşuda (`-p`) kendi kayıtlı ayarlarını uygular; orada `always-proceed` ya da "hep izin ver" kuralların
  varsa bunlar istekteki bir cümleye de açık olurdu. Betik bu koşu için agy'yi daraltır, ayar dosyana
  dokunmaz: `--settings` ile `toolPermission: strict` (yalnız bu oturum için; onay isteyen her araç başsız
  koşuda reddedilir), `--sandbox` (kısıtlı terminal), `--disable-slash-commands`, `--mode accept-edits`. Ajan
  her iş için boş bir geçici klasörde çalışır (iş bitince silinir) ve ortamdan yalnız sistemin, vekil
  sunucunun ve agy oturumunun ihtiyacı olan değişkenleri alır; `GH_TOKEN`, bulut anahtarları ve
  `OPENAI_API_KEY` ona verilmez. agy ajanın bir işlemini reddettiyse (JSON'daki `denied_actions`) iş `hata`
  sayılır ve görsel alınmaz: istekte ajana komut veren bir cümle olabilir, `istek/<id>.txt` dosyasına bak.

## Sınırlar

- Betik görselin içindeki yazıyı okuyamaz. Yazının harfi harfine doğru olup olmadığına, özellikle
  Türkçe İ, Ş, Ğ harflerine, görsele bakarak sen ya da ajan karar verir.
- Model adları ve fiyatlar zamanla değişir. `uret.py` dosyasının başında tek yerde, tarihleriyle
  durur; `--model` ile tam ad verebilirsin.
- `codex` komutu yanıt vermiyorsa `uret.py kontrol` bunu zaman aşımıyla yakalar ve olası nedeni söyler.
- agy yolu 9 Aralık 2026'da yalnız Windows'ta, agy 1.5.27 ile ve 3 işle denendi (3 iş, 3 paralel, 44 sn,
  Türkçe başlıklar doğru çıktı). macOS, Linux ve 3'ten fazla paralel denenmedi. agy görseli hedef yola
  yazmaz, konuşma klasörüne yazar (`~/.gemini/antigravity-cli/brain/<konuşma>/`); betik oradan alır. Klasör
  başka yerdeyse `KAPAK_AGY_BRAIN`. agy bir istekte birden çok deneme çizerse betik en yenisini alır.
  Koşu için daraltılmış izinler (`toolPermission: strict`, `--sandbox`, boş geçici klasör) bu ölçümden sonra
  eklendi; agy görsel aracını da reddederse iş `hata` olur ve reddedilen işlem hata satırında yazar.
- agy boyutu seçer ve ölçümde hep 1344x756 döndü; `--boyut` yalnız oranı etkiler. `teslim` 1280x720'ye ölçekler.
- Kota bitince agy'nin ne döndürdüğü denenmedi. Betik agy'nin `status` ve `error` alanını işin hatasına
  yazar ve işi `hata` sayar; aynı komutla yeniden çalıştırınca yalnız eksikler üretilir. Kalan payı `agy usage` gösterir.
