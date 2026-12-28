# Avenoxbeyin'e Katkı Rehberi

## Başlamadan önce

- [README](README.md) ve ilgili [V3 belgelerini](docs/v3/README.md) inceleyin; benzer [issue](https://github.com/avenoxai/avenoxbeyin/issues), [PR](https://github.com/avenoxai/avenoxbeyin/pulls) veya mevcut çözüm olup olmadığını kontrol edin.
- Hata düzeltmesinde sorunun nasıl tekrarlandığını, özellik önerisinde hangi ihtiyacın karşılandığını açıklayın.
- Tek PR'da tek sorunu çözün. Aynı hata birden fazla yerdeyse örnekleri tek kayıtta toplayın. Küçük belge ve test düzeltmeleri için önce issue açmanız gerekmez.
- Kurulum, güvenlik, mimari veya yayın değişikliğini önce tartışın. Kullanıcıya etkisini, uyumluluğu ve geri dönüş yolunu açıklayın.

## Değişikliği sınayın

Asıl kaynak Markdown notlarıdır. [Çekirdek](docs/v3/RUNTIME.md) Python 3.11+ standart kütüphanesiyle çalışır. Yeni bağımlılık, hesap, anahtar veya arka plan hizmeti eklemeyin. [Not biçimini](docs/v3/MARKDOWN.md), gizliliği ve mevcut istemci bağlantılarını koruyun.

- Hatayı önce geçici bir klasörde uydurma verilerle gösterin. Düzeltmeden önce başarısız, sonra başarılı olan bir test ekleyin.
- Dosya yazarken, değiştirirken, taşırken veya silerken `beyin_v3_files.py` işlevlerini (`write_file`, `replace_file`, `rename_file`, `remove_file`) kullanın; `tests/v3_file_writes_test.py` başka bir değiştirme veya taşıma yolunu reddeder.
- Semantik testlerde [sabit fixture ve holdout beklentilerini](docs/v3/SEMANTIC-TEST-CONTRACT.md) yalnızca puanı yükseltmek için değiştirmeyin. Gerçek kullanıcı vault'u yerine sentetik veriler ve geçici dizinler kullanın.

Örneğin belge değişikliklerini depo kökünde sınayın.

```sh
python3 tests/v3_user_docs_test.py
```

Kod değişikliğinde `python3 scripts/run_v3_tests.py --changed` yalnız ilgili modülleri çalıştırır ve birkaç dakika sürer. Göndermeden önce bütün dal için `--changed origin/main` yazın. Bütün modülleri CI çalıştırır. Windows'ta `py -3` kullanabilirsiniz. Alt süreç açan testlerde `tests/v3_package_helpers.inherited_env()` kullanın, yoksa ajan ortamındaki `BEYIN_V3_SKIP` testi yanıltıcı biçimde geçirir.

**Rollback:** Kalıcı ayar, yeni istemci adı veya kurulum bileşeni ekleyen PR'larda önceki sürüme dönüş mutlaka test edilmelidir. Eski `validate()` sürümleri bilinmeyen anahtarları **ve desteklenen aralığın dışındaki değerleri** reddedebilir. Yeni kalıcı ayarlar, `.beyin-preferences.json` yerine `state/` altında ayrı bir dosyada tutulmalıdır.

## Sorun bildirme ve PR

**Hata bildirimi:** Sürüm/commit, işletim sistemi, Python sürümü, istemci, beklenen/gerçek davranış, tekrar adımları ve hassas bilgilerden arındırılmış hata çıktısı paylaşın. [Hata şablonunu](.github/ISSUE_TEMPLATE/bug_report.md) kullanabilirsiniz.

**Özellik önerisi:** Kullanım senaryosunu, mevcut alternatifleri, olası yan etkileri ve bakım maliyetini anlatın. [Özellik şablonu](.github/ISSUE_TEMPLATE/feature_request.md) kullanılabilir.

**PR:** Fork/branch adı için zorunlu bir yöntem yoktur. [PR şablonunda](.github/PULL_REQUEST_TEMPLATE.md) neyin neden değiştiğini, önceki/yeni davranışı, uygulanan testleri ve gerçek sonuçlarını belirtin. Gizlilik, kullanıcı verileri, istemci/platform farklılıkları, denenmeyen platformlar ve gerekiyorsa kurulum/rollback risklerini açıklayın.

- **`Fixes #N`:** Issue tamamen çözülüyorsa; merge edildiğinde issue otomatik kapanır.
- **`Refs #N`:** Kısmi çalışma veya ilgili tartışma için.

**PR nasıl ilerler:** Bakımcı iddiayı güncel `main` üzerinde doğrular. Belge, test ve küçük düzeltmeler `lane:fast`, kurulum, kanca, eşitleme, gizlilik ve büyük değişiklikler `lane:deep` etiketiyle iki incelemeden geçer; ürün yönü ve iş akışı `lane:owner` ile depo sahibine kalır. Bekletilen PR kapatılmaz, nedeni yazılır. Commit'leriniz yeniden yazılmaz, düzeltmeler ayrı commit olarak eklenir ve PR merge commit ile alınır.

**Yayın (bakımcı):** `VERSION` ile `docs/v3/releases/X.Y.Z.md` aynı sürümü taşır. [Release workflow](.github/workflows/release.yml) `main` üzerinde elle, `publish=true` ile çalıştırılır; PR yayın yapmaz.

Yapay zeka kullanabilirsiniz. **Kodun, testlerin ve açıklamaların doğruluğu sizin sorumluluğunuzda.** Ajanın beyanı tek başına test veya inceleme kanıtı sayılmaz.

## Gizlilik ve güvenlik

Gerçek notları, sohbet kayıtlarını, kişisel dosya yollarını, özel çalışma alanlarını, token veya API anahtarlarını issue, PR, test fixture'ı ya da loglara eklemeyin. Sentetik veri kullanın ve paylaşılan çıktılardaki hassas bilgileri temizleyin.

Ciddi bir güvenlik açığını herkese açık issue'da ayrıntılandırmak yerine, **kullanılabilir durumdaysa** GitHub'ın özel güvenlik bildirim kanalını veya maintainer ile özel iletişimi tercih edin. Özel kanalın etkinleştirilmesi maintainer kararıdır.
