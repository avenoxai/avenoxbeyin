# Kaynak ve dağıtım sınırları

Kod taşıyacak veya yeni modül ekleyecek katkıcılar için. Katkı akışı ve testler: [CONTRIBUTING.md](../../CONTRIBUTING.md).

## Kaynaktan kuruluma

1. [`scripts/build_v3_release.py`](../../scripts/build_v3_release.py) ZIP'e yalnız şunları koyar: `install_v3.py`,
   `beyin_v3.py` ve `beyin_entry.py` betikleri, `template/.claude/scripts/beyin_v3*.py` dosyaları ve üç temel skill
   (`beyin`, `beyin-doktor`, `beyin-guncelle`). `manifest.json` her dosyanın SHA-256 değerini taşır.
2. Kullanıcının **eski** sürümündeki güncelleyici ZIP'i denetler
   ([`beyin_v3_update.py`](../../template/.claude/scripts/beyin_v3_update.py), `allowed`). Tanımadığı dosya adı güncellemeyi
   durdurur.
3. `install_v3.py` modülleri kasanın `.claude/scripts/` klasörüne, `scripts/beyin_v3.py` dosyasını orada
   `beyin_v3_cli.py` adıyla, `beyin_entry.py` dosyasını kasa köküne `beyin.py` adıyla kurar.

İki ayrı `beyin_v3.py` vardır: `scripts/` altındaki komut satırı, `template/.claude/scripts/` altındaki motor çekirdeğidir.

## Yeni modül eklerken

- Dosya adı `beyin_v3(?:_[a-z]+)*\.py` kalıbına uymalı: yalnız küçük İngilizce harf ve alt çizgi. Rakam (`beyin_v3_x2.py`)
  veya alt klasör, ZIP'e girse bile güncelleyicinin reddetmesine yol açar.
- Yalnız Python standart kütüphanesi ve kurulu `beyin_v3*` modülleri kullanılır.
- Modüller dosya yolundan da yüklenir. Komşu modülü bulmak için `sys.path` değerinin hazır olduğunu varsayma.
- Fonksiyon taşırken eski adı yeniden dışa aktarmak yetmeyebilir: `patch.object(eski_modul, ...)` kullanan testler yeni
  modülün içindeki çağrıyı değiştirmez.
- Pakete giren her modülün adı başka bir ürün kodunda geçmeli; yalnız kendi testi kullanıyorsa
  `v3_shipped_modules_test.py` kalır.
- Test dosyaları `tests/v3_*test.py` olarak kalmalı; keşif ve workflow yol süzgeçleri bu ada bakar.

Dosya adını ve içe aktarmaları `v3_stdlib_imports_test.py`, yoldan yüklemeyi `v3_adjacent_import_test.py`, açık
parametreleri `v3_signature_contract_test.py` denetler. `patch.object` ve test adı kurallarını denetleyen test yoktur.

## Tek başına çalışan Yakala kopyası

Kısayol kurulumu `beyin_v3_yakala.py` dosyasını kasa dışındaki `state/yakala/` klasörüne **tek başına** kopyalar
(macOS, Linux ve Windows). Bu yüzden:

- Dosya yanında hiçbir Beyin modülü yokken açılabilmeli, metin yakalayıp listeleyebilmeli ve yardım gösterebilmelidir.
- Komşu modül isteğe bağlı yüklenir. Örneğin `beyin_v3_docx.py` yoksa DOCX okunmaz, kart ajan incelemesine kalır.

`tests/v3_yakala_standalone_cli_test.py` bunu komut satırı için denetler; pencereyi ve kısayol dinleyicisini denetlemez.

## Korunacak sınırlar

| Dosya | Sınır |
| --- | --- |
| `beyin_v3.py` | SQLite indeksi, arama ve bağlam. Görünürlük ve güven süzgeçleri burada uygulanır. |
| `beyin_v3_sync.py` | Markdown okuma, indeksleme, görev ve receipt yazımı. Bunların veritabanı işlemini başka modüle bölme. |
| `beyin_v3_notes.py` | Kasaya özel yazma kilidi ve not düzenleme. Nota yazan kod [bu kurala](MARKDOWN.md#notlara-yazan-kod-için) uyar. |
| `beyin_v3_files.py` | Dosyayı yarım bırakmadan yazma, yeniden adlandırma ve silme (`write_file`, `replace_file`, `rename_file`, `remove_file`); Windows'ta kısa süre tutulan dosyayı bekler. Bozuk dosyanın adını, nedenini ve sonraki adımı da verir (`names_file`, `explain`). Dosyanın içeriği iletiye girmez. |
| `beyin_v3_hook.py`, `beyin_v3_hook_main.py` | İstemci hook'ları. Hata oturumu durdurmaz, bekleme sınırlıdır. |
| `beyin_entry.py` (kasada `beyin.py`) | Giriş, `update`, `rollback`, `recover` ve bunların insana söyledikleri. `.claude/scripts/` eksik, yarım ya da başka sürümden olsa da çalışır; bu komutlar `beyin_v3_human.py` dosyasını yüklemez. |
| `beyin_v3_human.py` | Öteki komutların insana gösterilen metni. Yalnız insan çıktısı yazılırken yüklenir; dosya eksik, bozuk ya da başka sürümdense `beyin.py` sonucu JSON olarak yazar. |
| `beyin_v3_patterns.py` | Düzenli ifadeleri ilk kullanımda derler. Dosya yoksa modüller `re.compile` kullanır. |
| `beyin_v3_projections.py` | Receipt görünümleri. Kaynaktan yeniden üretilir, kaynak yerine geçmez. |
| `install_v3.py` | Kullanıcı bölümlerini, çıkarılan bileşenleri ve geri almayı korur; ZIP içinden tek başına çalışır. |

Dağıtım zincirine dokunan değişiklikte gerçek ZIP ile yeni kurulumu, eski sürümden güncellemeyi ve geri almayı dene
([Güncelleme](UPDATE.md)).
