# Karar notu: Gemini Decisions API, Jev için açık seçimli sağlayıcı

Durum: uygulandı. Kullanıcı belgesi: [JEV.md, Google bölümü](../JEV.md#google-gemini-decisions-api-isteğe-bağlı). Bu not yalnız Jev'in karar (yeniden sıralama ve susma) adımını kapsar. Embedding ile aday bulma ayrı bir konudur ve #1195 / #1177 çizgisinde ele alınır.

## Sorun

Jev bugün TypeSafe API anahtarıyla ya da OpenRouter hesabıyla çalışıyor. Google AI Pro / Ultra aboneliği ya da Google Developer Program üyeliği olan kullanıcının elinde zaten bir Gemini API anahtarı ve aylık kredi olabiliyor; Gemini API'de de aynı türden tipli karar soruları soran bir Decisions uç noktası var (`gemini-decision-1`, 2026-12-15'ten beri `gemini-decision-2`). Bu kullanıcı Jev'i ek bir hesap açmadan kullanamıyor.

## Değerlendirilen seçenekler

1. **`base_url`'i Google'a çevirmek.** Reddedildi: yol, anahtar başlığı (`x-goog-api-key`) ve gövde (`state` yerine `input`) farklı; `TYPESAFE_API_KEY` Google'a gidebilirdi.
2. **Yalnız gölge sağlayıcı.** İlk taslak buydu (2026-12-11). Ölçümden sonra gereksiz bulundu: OpenRouter'daki gibi ölçülen modele ayrı eşik satırı vermek ve ölçülmeyen modeli gölgede tutmak aynı güvenceyi veriyor, kullanıcıya da bir yarar sağlıyor.
3. **Yeni `google` sağlayıcısı, model başına ölçülmüş eşik satırı, ölçülmeyen model gölgede.** Seçildi. OpenRouter kararının (#1194) üç koşulu korunur: varsayılan davranış değişmez, anahtarın ortamda bulunması onay değildir, kalibrasyon yalnız ölçülen modele uygulanır.

## Karar

- `PROVIDERS` listesine `google` eklendi. Seçim yalnız `set_mode(provider='google')` (`jev ... --provider google`) ile olur. `GEMINI_API_KEY` yalnız kayıtlı sağlayıcı `google` iken okunur (ortamdan ya da mevcut `env_file`'dan).
- Adres sabit `https://generativelanguage.googleapis.com/v1beta/decisions`; anahtar `x-goog-api-key` başlığında. `base_url` / `TYPESAFE_BASE_URL` kullanılmaz; yönlendirme reddedilir (`_NoRedirect`).
- Ayar `jev.json` içinde `google: {model}` bloğunda; `gemini-decision-N[-sürüm]` dışında model reddedilir. Blok her zaman yazılır, böylece önceki sürümler dosyayı geçersiz sayar (danışman kapalı). Varsayılan model `gemini-decision-2`; `--model` ile seçilir.
- Gövde çevirisi `google_wire()`: `{model, input: json.dumps(state), questions}`. Cevaplar mevcut doğrulayıcılardan (`_nouls`, `_scores`, `_choices`) değişmeden geçer; canlı cevaptaki fazladan `legend` ve `confidence` alanları zararsız. Kullanım sayacı `total_input_tokens` / `total_output_tokens`'tan okunur.
- Eşikler: `THRESHOLDS` içinde `('google', 'gemini-decision-1')` 0,20 / 0,40 / 0,60 / 0,80 ve `('google', 'gemini-decision-2')` 0,30 / 0,40 / 0,70 / 0,80 (kapı / tutma / kurtarma / güven), ikisi de `verified: true`.
- Cevapta model adı yok. Bu yüzden OpenRouter'dan farklı olarak satırı **ayardaki model** seçer (`_calibrate`). Başka her ad `on` modunda bile gölge gibi işlenir: `mode: "shadow"`, `calibration: "unverified_for_model"`, `model_unverified`. Kural `auto_context`, `context --jev`, `jev-answer` ve `jev-memory` yollarının hepsinde geçerlidir; önbellekten okunan cevaba da uygulanır. Önbellek anahtarı istek gövdesini, dolayısıyla modeli içerir; model değişince eski cevap kullanılmaz.
- Önbellek anahtarına sağlayıcı ve adres zaten giriyor; ayrıca `wire: google_input_json` eklendi. Önbellekte yalnız doğrulanmış puanlar durur; anahtar, istem ve not metni yazılmaz.

## Sağlayıcı seçimi

`google` ancak açık seçimle etkinleşir. Anahtar ve model ayarları [sağlayıcı tablosunda](../JEV.md#sağlayıcı-seçimi) açıklanmıştır.

## Ölçüm

Ayrıntı ve tablo: [JEV.md, Google ölçümü](../JEV.md#google-ölçümü). Özet: herkese açık sentetik küme [Pirkn/beyin-retrieval-eval](https://github.com/Pirkn/beyin-retrieval-eval) (`paraphrase_v2_*`, `controls_v2_*`), depodaki `decision_quality.json` ve 12 sentetik `memory_assessment` vakası; istekleri motorun kendi istemcisi kurdu. Eşikler dev'de seçildi, holdout'a değiştirilmeden uygulandı. İki modelde de holdout'ta 58/58 hedef tutuldu ve kurtarıldı, kontrollerde not teslimi 0, kurtarma eşiğinin üstünde konu dışı not 0/654; 45 `answer_check` + `memory_assessment` kararında güven ≥ 0,8 iken yanlış ama emin karar 0. v1 2026-12-11'de ölçüldü, 2026-12-16'da aynı isteklerle aynı sayıları verdi.

## Riskler

- **API'nin belgesi ve sürümü.** Decisions bir `v1beta` uç noktası. Biçim değişirse doğrulama hatası olur ve yerel sonuç kullanılır.
- **Model adı cevapta yok.** Google aynı adın arkasındaki modeli değiştirirse cevaptan anlaşılmaz. Belge ve `jev status` önce gölge modla bakmayı önerir.
- **Hız sınırı.** v2 ölçümünün bir koşusunda 281 isteğin 31'i 429 döndü (o koşu atıldı, yeniden koşuda 0). 429 yerel sonuca düşer.
- **Ücret ve kota.** Çağrılar kullanıcının Gemini API hesabına yazılır. `jev status --check` Google'ı yoklamaz; `doctor` ağa çıkmaz.
- **Veri yolu.** İstem ve aday kesitleri Google'a gider; seçim açık, kapsam Jev ile aynı.

## Kapsam dışı

Embedding aday kaynağı (#1195); Vertex AI uç noktası; `box` soru tipi; Google için `jev status --check` yoklaması; işletim sistemi anahtar deposundan anahtar okuma; `context --jev` kesiminin (`score >= 1,0`) satıra taşınması; eşik kalibrasyon betiği.

## Geri alma

- Bu sürümde: `python beyin.py jev on --provider typesafe` ya da `jev off`. Blok saklanır, zararsızdır. v1'e dönmek için `jev on --provider google --model gemini-decision-1`.
- Önceki sürüme `rollback`: `google` bloğu önceki sürümlerde `config_invalid` sayılır, danışman kapanır, ağ çağrısı olmaz.

## Doğrulama

- Çevrimdışı: `tests/v3_jev_google_test.py` (açık seçim ve anahtar matrisi, `--model` doğrulaması, iki ölçülmüş satırın değerleri, ölçülen modelde `on` uygulanması, ölçülmeyen modelin önbellekten de gölge okunması, model değişince önbelleğin paylaşılmaması, her amaç için gövde çevirisi, cevap eşlemesi, bozuk cevaplar, eksik anahtar, `env_file`, önbellek ve kayıtta anahtar ya da metin olmaması, gerçek taşıyıcının başlığı ve yönlendirme reddi, sabit adres, geri alma bloğu, gerçek store üzerinde `auto_context`, CLI ve insan çıktısı).
- Canlı (sentetik metin): 2026-12-11'de ilk dalın istemcisiyle `auto_context`, `retrieval` ve `answer_check`; 2026-12-16'da aynı sağlayıcı koduyla iki modelin ölçüm koşuları. Bozulma yok, anahtar kayıtta ve önbellekte yok. Bu dalın son hali canlı API'ye karşı ayrıca koşulmadı; çevrimdışı testler aynı istek ve cevap biçimini kullanır.
