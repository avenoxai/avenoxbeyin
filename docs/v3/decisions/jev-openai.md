# Karar notu: OpenAI Decisions API, Jev için açık seçimli sağlayıcı (ölçülene kadar gölge)

Durum: uygulandı, yalnız gölge çalışır. Kullanıcı belgesi: [JEV.md, OpenAI bölümü](../JEV.md#openai-decisions-api-isteğe-bağlı-henüz-ölçülmedi). Google kararının ([jev-google.md](jev-google.md)) desenini izler; yalnız farklar burada.

## Sorun

ChatGPT aboneliğindeki API kredisi ya da bir OpenAI API hesabı olan kullanıcı Jev'i ek bir hesap açmadan kullanamıyor. OpenAI'ın Decisions API'si (`gpt-6-luna`) Jev'in üç soru türünü (`noul`, ölçütlü `score`, ölçütlü `choice`) olasılıklarla cevaplıyor.

## Değerlendirilen seçenekler

1. **Responses API, Structured Outputs ile.** Reddedildi: tek bir seçim döndürür, olasılık dağılımı döndürmez. Jev'in eşikleri olasılık üzerine kurulu.
2. **Responses / Chat Completions, `logprobs` ile.** Reddedildi: olasılık, cevabı gösteren token'lardan ayıklanmak zorunda; 0-2 `score` ve çok soruluk istek için ayrı istem tasarımı ve ayrıştırma gerekir. Decisions aynı işi tek istekte, soru başına dağılımla yapıyor.
3. **Yeni `openai` sağlayıcısı, Decisions API, ölçülene kadar her cevap gölge.** Seçildi.

## Karar

- `PROVIDERS` listesine `openai` eklendi. Seçim yalnız `jev ... --provider openai` ile olur; `OPENAI_API_KEY` yalnız kayıtlı sağlayıcı `openai` iken okunur.
- Adres sabit `https://api.openai.com/v1/decisions`, anahtar `Authorization: Bearer` başlığında (mevcut `_transport`). `base_url` / `TYPESAFE_BASE_URL` kullanılmaz; yönlendirme reddedilir.
- Ayar `jev.json` içinde `openai: {model}` bloğunda; varsayılan `gpt-6-luna`, kabul edilen biçim `gpt-N-luna[-YYYY-AA-GG]`. Blok her zaman yazılır; önceki sürümler dosyayı geçersiz sayar.
- Çeviri `openai_wire()` / `_openai_answers()`: `noul` → `predicate`, `score` → sıra numarasıyla etiketli `levels`, `choice` → `choices`; cevap listesi ada göre eşlenir ve mevcut doğrulayıcılardan geçer. `refusal` bütün cevabı düşürür.
- Kalibrasyon cevaptaki modele göre (`_calibrate`), OpenRouter gibi. `THRESHOLDS` içinde OpenAI satırı yok: `on` modunda da her cevap `mode: "shadow"`, `calibration: "unverified_for_model"`, `model_unverified`. Cevaptaki model ayardaki modelle (ya da tarihli sürümüyle) uyuşmazsa cevap atılır (`model_mismatch`).

## Sağlayıcı seçimi

`openai` ancak açık seçimle etkinleşir. Anahtar ve model ayarları [sağlayıcı tablosunda](../JEV.md#sağlayıcı-seçimi) açıklanmıştır.

## Ölçüm

Yapılmadı. Google'daki yöntemle yapılacak (aynı veri, aynı seçici, AUC dahil). Satır ölçümden sonra ayrı bir değişiklikle eklenir.

## Riskler

- Canlı cevap görülmedi: çeviri API başvuru belgesine göre yazıldı. Biçim farklıysa doğrulama hatası olur, yerel sonuç kullanılır, yanlış puan uygulanmaz (zaten gölge).
- Ücret kullanıcının OpenAI hesabına yazılır.

## Geri alma

`jev on --provider typesafe` ya da `jev off`. Önceki sürüme dönüşte `openai` bloğu `config_invalid` sayılır, danışman kapanır.

## Doğrulama

Çevrimdışı: `tests/v3_jev_openai_test.py` (açık seçim ve anahtar matrisi, her amaç için çeviri, cevap eşlemesi ve sırası, bozuk cevaplar, ret, model uyuşmazlığı, `on`'un her amaçta ve önbellekten gölge okunması, ölçülmüş satır eklenirse yalnız bildirilen modele uygulanması, eksik anahtar, `env_file`, kayıt ve önbellekte anahtar ya da metin olmaması, gerçek taşıyıcının başlığı ve yönlendirme reddi, sabit adres, geri alma bloğu, gerçek store'da `auto_context`, CLI ve insan çıktısı).
