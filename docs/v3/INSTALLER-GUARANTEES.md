# Kurucunun güvenceleri

Kurucuyu, `update`, `recover` ya da `rollback` kodunu değiştirecek katkıcılar için. Kullanıcı rehberi: [UPDATE.md](UPDATE.md).
Kod: [`beyin_v3_update.py`](../../template/.claude/scripts/beyin_v3_update.py) (yazma, bitirme, geri alma) ve
[`install_v3.py`](../../scripts/install_v3.py) (plan, ilk kurulum, kaldırma). Yanında adı geçen test `tests/` altındadır.

## Yazma sırası

Hepsi iki kilit altında çalışır: `update-lock.sqlite3` ve varsa `memory.sqlite3`. İşlem tek dosyada durur:
state klasöründeki `update-journal.json`. Her dosyanın eski ve yeni baytı bunun içindedir ve ilk değişiklikten önce yazılır.

| İşlem | Sıra |
| --- | --- |
| Kurulum, güncelleme | günlük → yeni modüller → değişen dosyalar → çekilen modüller → `v3-install.json` → sağlık denetimi ve yazılanların yeniden okunması → `.beyin-version` → `last-update.json` → günlük silinir |
| Geri alma | arama dizini silinir (dönülen sürüm onu tanımıyorsa) → dizini yazan modül → dosyalar → eski sürümde olmayan modüller → `.beyin-version` → `last-update.json` ve günlük silinir |
| Kaldırma | `beyin` komutu ve Kapı → günlük → skill bağları → arama dizini silinir → dosyalar → `v3-install.json` → `.beyin-runtime.json` → `last-update.json` ve günlük silinir |

Kurucu, günlükten önce yalnız şunları yapar: istenen indeks dışlama listesini yazar, `.pyc` önbelleğini siler, kaybolan dosyaları kayıttan geri koyar,
`--restore-changed` kopyalarını state'e koyar, `--rebind-state` ile indeksi yedekleyip yeni yola bağlar.

## Ne korunur?

- **Kullanıcının dosyası ezilmez.** Her dosya, yazılmadan hemen önce yeniden okunur; ne eski ne planlanan baytlardaysa
  işlem durur. Plan ile kilit arasında değişen dosyada hiçbir şey yazılmaz (`v3_install_plan_integrity_test`).
- **Ortak dosyalarda kullanıcının bölümü kalır:** `AGENTS.md` ve `CLAUDE.md` içinde blok dışı metin, ayar dosyalarında kendi
  kancaları ve süreleri, Codex tabloları. Biten bir güncellemeden sonra eklenenler geri almada da kalır (`v3_update_test`).
- **Dosya izni içerik sayılmaz.** Kullanıcı izni değiştirdi ya da sürücü izin tutmuyor diye işlem durmaz. Özel dosya özel,
  salt okunur dosya salt okunur kalır (`v3_update_file_modes_test`).
- **Satır sonu düzenleme sayılmaz.** Geri alma, CRLF'ye çevrilmiş dosyayı kabul eder (`v3_update_recovery_exits_test`).
- **Gizlilik geri almada azalmaz.** Bağlı ana sayfa varken onu korumayan sürüme dönülmez (`v3_homepage_rollback_test`).
  Silinemeyen arama dizini boşaltılır ve kullanıcıya söylenir.

## Durursa ne olur?

- **`recover` bitirir**, kurucuyu yeniden çalıştırmak da bitirir. İkinci kez durması bir şeyi değiştirmez.
- **`rollback` iptal eder.** Bu arada değişen dosyaya dokunmaz, adını söyler ve günlüğü `update-journal.abandoned-*.json`
  olarak saklar. Önceki başarılı güncellemenin yedeği yerinde kalır.
- Yarım bir geri almayı **ikisi de** ileriye, yani eski sürüme doğru bitirir. Yarım kaldırma yalnız ileri gider.
- `.beyin-version` yeni sürümü ancak bütün dosyalar yerindeyken gösterir.
- Durmuş yazarın kasadaki `.beyin-update-*` kopyaları sonraki işlemde, state klasöründekiler bir gün sonra silinir. Biri
  kilitliyse işlem yine sürer.
- Başka bir makine kanca kararını bu arada değiştirdiyse o istemcinin dosyası yazılmaz (`v3_hook_ownership_test`).
- Bozuk günlük, tek dosya yazılmadan adıyla bildirilir.

Bilinen sınırlar:

- Günlük yazılmadan önce durduysa iptal edilecek işlem yoktur: `rollback` bir önceki işlemi geri alır.
- Yarım kalmış bir **geri almada** kullanıcının düzenlediği ortak dosya birleştirilmez, olduğu gibi kalır. İçinde yeni
  sürümün kancaları varsa sonraki güncelleme durur ve `--restore-changed` yolunu gösterir.

## Ne geri alınır?

Bir adım: son güncelleme. Aynı sürümü yeniden kurmak bu adımı tüketmez, `rollback` yine önceki **sürüme** döner. İlk kurulumun
geri alınması kaldırmadır. İçerik, izin ve değişiklik zamanı döner. Bitmiş bir güncellemede Beyin'in kendi metni değişmişse
geri alma hiçbir şey yazmadan durur. Kaldırma ve biten bir klasör taşıması geri alınmaz.

## Hangi sistemlerde?

Test takımı Linux, macOS ve Windows'ta çalışır. Windows'a özgü kurallar:

- Başka programın tuttuğu dosya için bir saniyeye kadar yeniden denenir; her denemeden önce dosyaya yine bakılır.
- Salt okunur işaret yalnız yazma anında kalkar.
- MSIX yönlendirmesi kabul edilir, klasörün dışına çıkan bağ edilmez (`v3_update_redirect_test`).
- Kasa yolunun başka harf büyüklüğüyle ya da Unicode biçimiyle yazılması aynı kasadır.
- Geçici ad kısadır (22 karakter): uzun yol sınırındaki kasalar güncellenmeye devam eder.
- Klasör `fsync` çağrısını reddeden sürücü (ağ sürücüsü) işlemi durdurmaz. Sabit bağ (hard link) kullanılmaz.

## Günlüğün biçimi sürümler arası bir sözleşmedir

- Güncellemeyi kullanıcıda kurulu **eski** güncelleyici yazar. Yeni sürüm o güncelleyicinin `last-update.json` ve
  `update-journal.json` dosyalarını bitirebilmeli ve geri alabilmelidir.
- Geri almada güncelleyicinin kendisi de eskiye döner. İşlem bundan sonra durursa onu **eski** kod bitirir. Eski kodun
  okuyamadığı bir günlük, kasayı iki sürümün karışımında bırakır ve `recover` "yapacak iş yok" der.

Bu yüzden biçimi değiştiren bir motor eski okuyucuyu ve yazıcıyı silemez. Eskileri okuyan kod kaldıkça yeni biçim ikinci bir
yoldur; kazancı bu bedele değmelidir.
