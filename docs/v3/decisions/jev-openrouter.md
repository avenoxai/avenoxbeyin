# Karar notu: Jev'e OpenRouter üzerinden erişim

Durum: uygulandı, dal `feat/jev-openrouter-provider`. Kullanıcı belgesi: [JEV.md, OpenRouter bölümü](../JEV.md#openrouter-üzerinden-jev-isteğe-bağlı). İlk taslak, isteğe bağlı bir embedding aday kaynağıyla birlikte avenoxai/avenoxbeyin#1177'de önerildi; bakımcının isteğiyle ayrıldı. Bu not yalnız Jev sağlayıcısını kapsar.

## Sorun

İsteğe bağlı Jev danışmanı yalnız TypeSafe API anahtarıyla (`TYPESAFE_API_KEY`) çalışıyordu. Aynı model OpenRouter'ın Decisions API'sinde de sunuluyor; OpenRouter hesabı olan ama TypeSafe hesabı olmayan kullanıcı Jev'i açamıyordu. İstenen: ikinci bir sağlayıcı, mevcut kurulumların davranışı değişmeden.

## Bakımcı koşulları

1. Mevcut `jev on|shadow` davranışı `main`'deki gibi kalır.
2. Ortamda `OPENROUTER_API_KEY` bulunması, not metnini alan bir sağlayıcı için onay sayılmaz. OpenRouter açık seçim ister (`jev on --provider openrouter`, `jev.json`'a yazılır). İlk taslaktaki "hangi anahtar varsa onu kullan" otomatik seçimi kaldırıldı.
3. Tek modelde yapılan kalibrasyon bütün model adlarına uygulanmaz. İlk taslaktaki `('openrouter', '*')` doğrulanmış satırı kaldırıldı; ölçülmemiş modeller davranışı değiştirmez.

## Değerlendirilen seçenekler

1. **`base_url`'i OpenRouter'a çevirmek (yeni sağlayıcı yok).** Reddedildi: yol (`/v1/systemone` ile `/api/alpha/decisions`), anahtar değişkeni, model adı ve olasılık yuvarlaması farklı; `TYPESAFE_API_KEY` OpenRouter'a gidebilirdi.
2. **Yeni `openrouter` sağlayıcısı, istek gövdesi aynen, sabit adres.** Seçildi. Canlı denemede Decisions API Jev'in `{model, state, questions}` gövdesini, `noul`/`choice`/`score` tiplerini, sözlük/liste ölçütlerini ve anahtarlı öğe adlarını olduğu gibi kabul etti ve aynı cevap tiplerini döndürdü.
3. **Anahtara bakarak sağlayıcı seçmek (komutta ya da çağrıda).** Reddedildi (koşul 2): verinin hangi şirkete gittiğini, kullanıcının o sağlayıcıyı seçmeden değiştirirdi.
4. **Model adını üst düzey `model` alanına yazmak.** Reddedildi (geri alma nedeniyle): önceki sürümler bilinmeyen sağlayıcı adını `typesafe` gibi okur; üst düzeydeki model adını ve `TYPESAFE_API_KEY`'i TypeSafe'e gönderirdi. Laya'daki gibi ayrı bir `openrouter` bloğu kullanıldı.
5. **Ölçülmemiş modelleri mevcut "doğrulanmamış" işaretiyle bırakmak.** Reddedildi (koşul 3): `main`'de bu işaret yalnız `auto_context`'in bağlamı değiştirmesini durduruyor; `context --jev` işarete bakmıyor, `jev-answer`/`jev-memory` sonucu uygulayıp yalnız `calibration` alanı ekliyor. Bunun yerine ölçülmemiş modelin cevabı her yolda `shadow` gibi işlenir.
6. **Doğrulamayı ayardaki model adına bağlamak.** Reddedildi: `~typesafe/jev-latest` takma adı haber vermeden yeni sürüme geçebilir. Doğrulama, cevabın bildirdiği modele (`model` alanı) bağlandı.

## Karar

- `PROVIDERS` listesine `openrouter` eklendi; adres sabit `https://openrouter.ai/api/alpha/decisions`; `base_url`/`TYPESAFE_BASE_URL` bu sağlayıcıyı yönlendirmez.
- **Açık seçim.** `openrouter` yalnız `set_mode(provider='openrouter')` (`jev ... --provider openrouter`) ile yazılır. `_environment` `OPENROUTER_API_KEY`'i (ortamdan ya da `env_file`'dan) yalnız kayıtlı sağlayıcı `openrouter` iken okur; başka her ayarda değişken yokmuş gibidir. Anahtar yoksa çağrı diğer sağlayıcılardaki gibi `credentials_missing` ile yerel sonuca düşer; başka sağlayıcının anahtarı kullanılmaz.
- **Modele göre kalibrasyon.** `THRESHOLDS`'ta tek OpenRouter satırı `('openrouter', 'typesafe/jev-1.14-20261014')`, `verified: true`. `thresholds('openrouter', model)` bu satırı yalnız tam bu model adı için verir; başka her ad (takma ad, sürüm, `None`) Jev değerlerini `verified: false` ile döndürür. `evaluate` her OpenRouter cevabında (önbellekten okunan dahil) bildirilen modele bakar; ölçülmemişse sonucu `mode: "shadow"`, `calibration: "unverified_for_model"`, `model_unverified` teşhisiyle döndürür. `auto_context`, `context --jev` (paketli havuz dahil), `jev-answer` ve `jev-memory` kararlarını bu `mode` üzerinden verdiği için hiçbiri ölçülmemiş modelin puanını uygulamaz.
- **Varsayılan model** `typesafe/jev-1.14-20261014` (sabit). 2026-12-03'te üç canlı istek (sentetik metin): `typesafe/jev-1.14-20261014`, `~typesafe/jev-latest` ve `typesafe/jev-1.14` istekleri 200 döndü ve üçünün de `model` alanı `typesafe/jev-1.14-20261014` idi. Takma ad ve sürüm `--model` ile seçilebilir; onlarda yalnız ölçülen modelden gelen cevaplar uygulanır.
- Ayar `jev.json` içinde `openrouter: {model}` bloğunda; `typesafe/jev-X.Y[.Z][-YYYYMMDD]` ya da `~typesafe/jev-latest`; başka model adı reddedilir.
- Gizlilik kapıları, sır taraması, zaman aşımları, acil kapatma, `degraded` → yerel sonuç, önbellek (sağlayıcı + adres + model anahtarda) ve sayaç kaydı aynı kod yolundan geçer. Yalnız OpenRouter satırlarında kayda `reported_model` ve `cost` eklenir.
- `jev status --check` OpenRouter'ı yoklamaz (`not_applicable`); her yoklama ücretli bir karar isteği olurdu. `doctor` ağa çıkmaz.

## Main ile denklik

OpenRouter seçilmemiş her ayarda (sağlayıcısız, `typesafe`, `vercel`, elle yazılmış başka bir ad) davranış `main` ile aynıdır. Laya yolu değişmedi; mevcut Laya testleri (`tests/v3_jev_laya_test.py`, `tests/v3_jev_toggle_test.py`) geçiyor, aşağıdaki karşılaştırma betiği Laya ayarlarını içermiyor.

- `--provider` argümanına yeni bir seçenek eklendi; `--model` artık Laya checkpoint'lerinin yanında Jev model adlarını da kabul eder. İkisi dışındaki değerler `main`'deki gibi argparse tarafından reddedilir (çıkış 2, aynı ileti). `main`'de de geçersiz olan tek girdi sınıfı farklı hata verir: OpenRouter seçili değilken verilen bir Jev model adı (ör. `jev on --model typesafe/jev-1.14`) artık çıkış 2 yerine `laya_option_requires_laya_provider` (çıkış 1) döndürür; `jev.json` yine değişmez. `jev --help` metni değişti.
- OpenRouter'a özgü teşhisler (`answer_refusal`, `usage.cost`, iki ondalıklı olasılığın önbellekten okunması, kayıtta `reported_model`/`cost`) yalnız `openrouter` sağlayıcısında etkindir; TypeSafe ve Vercel'de `main`'deki kodlar ve alanlar korunur. İlk taslakta Vercel'in önbellekten okunan yuvarlanmış `choice` cevaplarını da kabul eden düzeltme vardı; davranışı değiştirdiği için bu değişikliğe alınmadı.
- Doğrulama: `tests/v3_jev_openrouter_test.py` (`ExplicitChoiceTest`: 5 anahtar durumu × 6 kayıtlı ayar × 5 komut; `OPENROUTER_API_KEY` varken ve yokken `jev.json`, `status`, istek, sonuç ve kayıt birebir aynı; `CommandTest`: CLI çıktısı ve `jev.json` aynı). Ek olarak, `origin/main` (84dcdcca) ve bu dalın ağaçları aynı betikle karşılaştırıldı: 7 anahtar durumu (ortam ve `env_file`) × 6 kayıtlı ayar × 6 komut için CLI'ın JSON ve `--human` çıktısı, çıkış kodu, `jev.json`; süreç içinde `set_mode`/`status`, `auto_context`, `context --jev`, `jev-answer`, `jev-memory` sonuçları, giden istekler, çağrı kaydı ve önbellek dosya sayısı. 504 durumun hepsi aynı çıktı. Aynı betik ilk taslağın ağacında 504 durumun 504'ünde farklılık buldu.

## Riskler

- **Alpha API.** Biçim değişirse doğrulama hatası olur ve yerel sonuç kullanılır; yanlış puan uygulanmaz. Hata kodları mevcut kodlara eşlenir (402 → `http_error`, 403 → `http_forbidden`).
- **Model alanının biçimi.** Doğrulama, cevaptaki `model` alanının ölçülen adla birebir aynı olmasına dayanır. OpenRouter bu alanın yazımını değiştirirse ölçülen modelin cevapları da `shadow` sayılır (güvenli yön: yalnız uygulanmaz).
- **Kalibrasyonun kapsamı.** Tek koşu, sentetik, Türkçe; aynı yazar; TypeSafe API ile yan yana çalıştırılmadı (anahtar yoktu). `typesafe/jev-1.13` de OpenRouter üzerinden ölçüldü ve 1.14'e yakın çıktı, ama koşul 3 gereği doğrulanmış satır yalnız 1.14-20261014 içindir; 1.13 için satır eklemek ayrı bir karar.
- **Veri yolu.** Veri OpenRouter'dan geçer; iki şirketin politikası geçerlidir; AB içi yönlendirme yok.
- **JSON alanları.** Yalnız OpenRouter sonuçlarına eklendi: `status` içinde `key_variable`, `openrouter` (`model`, `endpoint`, `measured_model`), `calibration`, `auto_context_applied`; `jev` komutunda `provider_notice`, `calibration_notice`; danışman sonucunda `calibration`, `usage.cost`.

## Kapsam dışı

Embedding aday kaynağı (ayrı değişiklik); OpenRouter'daki başka karar modelleri (Gemini, Liquid vb.; eşikleri anlamsız olurdu); `typesafe/jev-1.13` ya da sonraki sürümler için doğrulanmış satır; `box` soru tipi ve görsel durum; OpenRouter sağlayıcı yönlendirme veya veri politikası parametreleri; TypeSafe API ile yan yana kalibrasyon.

## Geri alma planı

- Bu sürümü kaldırmadan: `python beyin.py jev on --provider typesafe` veya `jev off`. Blok saklanır, zararsızdır.
- Önceki sürüme `rollback`: `openrouter` bloğu önceki sürümlerde `config_invalid` sayılır, danışman kapanır, ağ çağrısı olmaz. Eski sürümde Jev'i yeniden açmak için blok elle silinir. İlk taslakta bu, değişiklik öncesi kodla (0cee56c9) denendi; `main` (84dcdcca) üzerinde de denendi: istemci ve `jev status` `config_valid: false`, `mode: "off"` döndürdü, taşıyıcı çağrılmadı.
- Yayımlanmış bir release ZIP'i ile tam paket denemesi (`scripts/verify_v3_jev_package.py`) bu çalışmada yapılmadı. Laya için aynı betikte bulunan kontrolün OpenRouter karşılığı release öncesinde eklenmelidir.

## Doğrulama

- Çevrimdışı: `tests/v3_jev_openrouter_test.py` (her amaç için istek/cevap çevirisi, doğrulama hataları, açık seçim ve anahtar matrisi, eski ayar dosyalarının karakterizasyonu, eksik anahtar, modele göre kalibrasyon ve her yolda `shadow` davranışı, önbellek ayrımı, kayıt alanları, acil kapatma, anahtarın çıktı/kayıt/önbellekte olmaması, geri alma bloğu, CLI ve insan çıktısı).
- Canlı (yalnız sentetik veri): kalibrasyon ve kurulu ürün ölçümü `beyin-retrieval-eval/engine_runs/` altındaki betikler ve JSON çıktılarıyla (2026-12-02); varsayılan model denetimi için üç Decisions API isteği (2026-12-03).
