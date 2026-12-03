# Karar notu: Jev'e OpenRouter üzerinden erişim (faz 1)

Durum: uygulandı, dal `feat/embedding-candidates-jev-openrouter`, 2026-12-02. Kullanıcı belgesi: [JEV.md, OpenRouter bölümü](../JEV.md#openrouter-üzerinden-jev-isteğe-bağlı). Faz 2 (isteğe bağlı gömme aday kaynağı) bu notun kapsamı dışındadır.

## Sorun

İsteğe bağlı Jev danışmanı yalnız TypeSafe API anahtarıyla (`TYPESAFE_API_KEY`) çalışıyordu. Aynı model OpenRouter'ın Decisions API'sinde (`~typesafe/jev-latest`) de sunuluyor; OpenRouter hesabı olan ama TypeSafe hesabı olmayan kullanıcı Jev'i açamıyordu. İstenen: ikinci bir sağlayıcı ve kullanıcının elindeki anahtara göre sağlayıcı seçimi, mevcut kurulumların davranışı değişmeden.

## Değerlendirilen seçenekler

1. **`base_url`'i OpenRouter'a çevirmek (yeni sağlayıcı yok).** Reddedildi: yol (`/v1/systemone` ile `/api/alpha/decisions`), anahtar değişkeni, model adı ve olasılık yuvarlaması farklı; `TYPESAFE_API_KEY` OpenRouter'a gidebilirdi.
2. **Yeni `openrouter` sağlayıcısı, istek gövdesi aynen, sabit adres.** Seçildi. Canlı denemede Decisions API Jev'in `{model, state, questions}` gövdesini, `noul`/`choice`/`score` tiplerini, sözlük/liste ölçütlerini ve anahtarlı öğe adlarını (`f0_c0`, `k3`, `relation_p0`) olduğu gibi kabul etti ve aynı cevap tiplerini döndürdü. Çeviri katmanı yalnız şunlardır: model adı, adres ve anahtar; cevapta iki ondalığa yuvarlanmış olasılıklar için Vercel'in mevcut olurluk (feasibility) toleransı; `refusal` cevabı; cevaptaki `model` alanının Jev ailesinden ve sabitlenen sürümden gelmesi denetimi; `usage.cost`.
3. **Her çağrıda anahtara bakıp sağlayıcı seçmek.** Reddedildi: sessiz sağlayıcı değişimi verinin hangi şirkete gittiğini kullanıcının haberi olmadan değiştirir ve farklı sağlayıcıların puanlarını karıştırır. Seçim yalnız `jev on/shadow` komutunda, sağlayıcı kaydedilmemişken yapılır ve yazılır.
4. **Model adını üst düzey `model` alanına yazmak.** Reddedildi (geri alma nedeniyle): önceki sürümler bilinmeyen sağlayıcı adını `typesafe` gibi okur; üst düzeydeki `~typesafe/jev-latest` adını ve `TYPESAFE_API_KEY`'i TypeSafe'e gönderirdi. Laya'daki gibi ayrı bir `openrouter` bloğu kullanıldı.

## Karar

- `PROVIDERS` listesine `openrouter` eklendi; anahtar `OPENROUTER_API_KEY` (ortam veya `env_file`, aynı ayrıştırma); adres sabit `https://openrouter.ai/api/alpha/decisions`; `base_url`/`TYPESAFE_BASE_URL` bu sağlayıcıyı yönlendirmez.
- Ayar `jev.json` içinde `openrouter: {model}` bloğunda; varsayılan `~typesafe/jev-latest`; `typesafe/jev-X.Y[.Z][-YYYYMMDD]` biçiminde sabitleme serbest; başka model adı reddedilir.
- Otomatik seçim: `--provider` yok ve `provider` kaydedilmemişse `TYPESAFE_API_KEY` → `typesafe`, yoksa `OPENROUTER_API_KEY` → `openrouter`, ikisi de yoksa bugünkü davranış (yazılmaz). Açık `--provider` önceliklidir.
- Gizlilik kapıları, sır taraması, zaman aşımları, acil kapatma, `degraded` → yerel sonuç, önbellek (sağlayıcı + adres + model anahtarda) ve sayaç kaydı aynı kod yolundan geçer; kayda `reported_model` ve `cost` eklendi.
- `THRESHOLDS[('openrouter','*')]` Jev değerleriyle ve `verified: true` ile eklendi; dayanak 2026-12-02 canlı sentetik ölçümü (JEV.md tablosu).
- `jev status --check` OpenRouter'ı yoklamaz (`not_applicable`); her yoklama ücretli bir karar isteği olurdu. `doctor` ağa çıkmaz.

## Riskler

- **Alpha API.** Biçim değişirse doğrulama hatası olur ve yerel sonuç kullanılır; yanlış puan uygulanmaz. Hata kodları mevcut kodlara eşlenir (402 → `http_error`, 403 → `http_forbidden`).
- **Takma adın sürüm değiştirmesi.** `~typesafe/jev-latest` 1.14'ten sonraki bir sürüme geçebilir; eşikler o sürümde ölçülmedi. Azaltma: cevaptaki sürüm kayda yazılır; sabitleme desteklenir; belge sabitlemeyi önerir. Önbellek süresi boyunca eski sürüm puanı kullanılabilir.
- **Kalibrasyonun kapsamı.** Tek koşu, sentetik, Türkçe; aynı yazar; TypeSafe API ile yan yana çalıştırılmadı (anahtar yoktu). İki Jev sürümü OpenRouter üzerinden birbirine ve eski belgelenmiş aralıklara yakın çıktı.
- **Veri yolu.** Veri OpenRouter'dan geçer; iki şirketin politikası geçerlidir; AB içi yönlendirme yok.
- **İnsan çıktısı.** `jev status` insan çıktısına TypeSafe için de bir `Saglayici:` satırı ve anahtar satırında değişken adı eklendi; JSON alanları yalnız eklendi, hiçbiri kaldırılmadı veya yeniden adlandırılmadı (`key_variable`, `provider_choice`, `provider_notice`, `provider_hint`, `openrouter`, `missing_key_variable`, `switch_command`, `usage.cost`). İnceleme sonrası: `jev on|shadow` sağlayıcısız bir ayarda `openrouter`'ı kendiliğinden seçtiğinde çıktı bunu açık sözle, tetikleyen değişkenle ve başka sağlayıcı seçme komutuyla söyler (`provider_choice_notice`; insan çıktısında "Saglayici kendiliginden secildi"). Test: `CommandTest.test_an_automatic_openrouter_choice_is_explained_with_the_way_out`.
- **Küçük ortak değişiklikler.** `refusal` cevabı artık `answer_type` yerine `answer_refusal` teşhisi verir (sonuç aynı: `degraded`). Önbellekten okunan yuvarlanmış `choice` cevapları, yazılırken kabul edilen toleransla yeniden doğrulanır; Vercel'de önceden önbellek ıskalanıp yeniden istek atılıyordu.
- **`--model` seçeneği.** argparse artık `choices` ile sınırlamıyor; geçersiz Laya modeli eskiden argparse hatası (çıkış 2) verirken şimdi `laya_option_invalid` (çıkış 1) verir.

## Kapsam dışı

Gömme (embedding) aday kaynağı (faz 2); OpenRouter'daki başka karar modelleri (Gemini, Liquid vb.; eşikleri anlamsız olurdu); `box` soru tipi ve görsel durum; OpenRouter sağlayıcı yönlendirme veya veri politikası parametreleri; TypeSafe API ile yan yana kalibrasyon; kullanıcı rehberi (ayrı iş; sonradan JEV.md'nin OpenRouter bölümü olarak yazıldı).

## Geri alma planı

- Bu sürümü kaldırmadan: `python beyin.py jev on --provider typesafe` veya `jev off`. Blok saklanır, zararsızdır.
- Önceki sürüme `rollback`: `openrouter` bloğu önceki sürümlerde `config_invalid` sayılır, danışman kapanır, ağ çağrısı olmaz. Bu dalın değişiklik öncesi kodu (`git worktree`, HEAD `0cee56c9`) ile denendi: eski istemci ve eski `jev status` üç ayar biçiminde `config_valid: false`, `mode: "off"` döndürdü, taşıyıcı çağrılmadı. Eski sürümde Jev'i yeniden açmak için blok elle silinir.
- Yayımlanmış bir release ZIP'i ile tam paket denemesi (`scripts/verify_v3_jev_package.py`, 3.1.0 tabanı) bu çalışmada yapılmadı: taban ZIP yerelde yoktu ve indirme bu iş için kapsam dışıydı. Laya için aynı betikte bulunan kontrolün OpenRouter karşılığı release öncesinde eklenmelidir.

## Doğrulama

- Çevrimdışı: `tests/v3_jev_openrouter_test.py` (her amaç için istek/cevap çevirisi, doğrulama hataları, sağlayıcı seçim matrisi, eski ayar dosyalarının karakterizasyonu, önbellek ayrımı, kayıt alanları, acil kapatma, anahtarın çıktı/kayıt/önbellekte olmaması, geri alma bloğu, CLI ve insan çıktısı).
- Canlı (yalnız sentetik veri): `beyin-retrieval-eval/engine_runs/` altındaki kalibrasyon ve kurulu ürün üzerinden uçtan uca ölçüm betikleri ve JSON çıktıları.
