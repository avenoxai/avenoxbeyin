# V3 kurulumu

İndirme ve doğrulama dahil tüm işi ajan yapacaksa [beyin.md](beyin.md) geçerli. Buradaki adımlar doğrulanmış paketten kurulum içindir. [macOS ve Linux](README.md#kurulum) · [Windows](SETUP-WINDOWS.md) · [V1 veya V2'den geçiş](docs/v3/MIGRATION.md)

1. Kullanıcının seçtiği klasörü kullan. Yoksa önce oluştur. Notları taşıma veya silme. Kurulum bitene kadar hedefteki kodu çalıştırma.
2. Python 3.11 veya üstünü kullan. Windows'ta `python3` yerine `py -3` yaz. `VAULT_YOLU` not klasörünün tam yoludur.
3. Paket klasöründe planı al. Mevcut kurulumda `.beyin-runtime.json` içindeki `state` bu makinedeki kurulum kaydını gösteriyorsa iki komuta da `--state "KLASÖR"` ekle. [Ayrıntılar](docs/v3/UPDATE.md#paketin-kurucusuyla-güncelleme-ve-onarım)

   ```sh
   python3 scripts/install_v3.py --vault "VAULT_YOLU" --plan
   ```

   Hata varsa dur. Varsa `index_scope` içindeki `skipped` ve `review` listelerini göster. Liste dışında da özel klasörler olabilir. Hangilerinin aranmayacağını sor. Her ad için aşağıdaki komuta `--index-exclude-dir "Danışanlar"` gibi bir seçenek ekle.

   ```sh
   python3 scripts/install_v3.py --vault "VAULT_YOLU"
   ```

4. Başarıdan sonra not klasöründe `python3 beyin.py doctor --human` çalıştır. Çakışan dosyaları ezme. [Örnek notu bul](beyin.md) ve yalnız doğruladığın sonucu bildir.
5. [İstemci bağlantısını](README.md#istemciler) kullanıcı incelesin. Onayı atlama. Yeni oturumda aynı soruyu dene.

### Codex'in yazma izni

Codex “Operation not permitted” derse komutu onayla veya normal terminalde çalıştır. Kalıcı izin için kullanıcının onayıyla `~/.codex/config.toml` dosyasında yalnız `.beyin-runtime.json` içindeki `state` klasörüne yazma izni ver.

```toml
sandbox_mode = "workspace-write"

[sandbox_workspace_write]
writable_roots = ["/state/klasörünün/tam/yolu"]
```

`sandbox_mode` satırı dosyadaki ilk `[...]` başlığından önce durmalı; Windows yolunu tek tırnakla yaz. Yalnız `state` klasörünü ekle, yanındaki `beyin-v3-modules` klasörünü ekleme: oradaki kod kancalarda çalışır. Dosyada `default_permissions` varsa bu ayarları onunla birleştirme. Kaynak: [Codex ayar başvurusu](https://developers.openai.com/codex/config-reference). Windows'ta yetmezse: [state klasörü listelenemiyorsa](docs/v3/UPDATE.md#sandbox-içindeki-istemci-state-klasörünü-listeleyemiyorsa-1680).

### Terminalden `beyin` ile açma

İlk denemeden sonra istersen not klasöründe `python3 beyin.py launcher install --default codex --add-path` çalıştır. `codex` yerine kullandığın istemciyi seç. Bu işlem kullanıcı PATH ayarını değiştirebilir. Yeni terminalde `beyin` seçilen istemciyi kasada açar.

`python3 beyin.py launcher status` ayarları gösterir, `launcher configure --default claude` istemciyi değiştirir, `launcher repair` eksik komutu geri getirir, Python'u yükselttikten sonra açılmayanı yeniler. Kasayı silmeden veya komutu tanımayan bir sürüme dönmeden önce `python3 beyin.py launcher uninstall` çalıştır.
