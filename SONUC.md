# SONUC: hata listelerinin elenmesi ve onarımı (3.39.0 için)

Taban: `maint/train-20261225-3380` @ b29a5981. Hiçbir pull request ele alınmadı. Ürün düzeltmelerinin beşi de yalnız yama dosyasıdır; `template/` bu dalda değişmedi.

## Yamalar (her biri dal başına tek tek ve birlikte uygulanıyor; her birinin düzeltme olmadan kalan testi var)
| `patches/` | Kimin başına gelir, bedeli | Ürün satırı |
| --- | --- | --- |
| `second-machine-receipts` | İki bilgisayar kullanan: iş kayıtları `daily/v3` içinde yok, CRLF ile gelen kayıt her yerde gizleniyor | +5 -2 |
| `note-edit-header-secret-1838` | Sır süzgecini açan: on iki alana ya da `parola:` altındaki listeye bölünmüş sır nota yazılıyor | +31 -1 |
| `checkpoint-text-fields` | Ajanı sayı gönderen: kart kaydolmuyor, ham Python iletisi, çıkış 0 | +6 |
| `day-first-updated-at` | `updated_at: 20.12.2026` yazan: yeni not 2020 notunun arkasında | +2 |
| `single-alias` | `aliases: Ali` yazan (`note-create` de öyle yazıyor): arama o adı bulmuyor | +2 |

## A-M listesi (13)
| Giderilmiş | Hâlâ var, yama | Hâlâ var, bırakıldı |
| --- | --- | --- |
| 1 (iç içe `metadata: private` dışında), 3 (koddan), 7, 10, 12 (`plugin.json`) | 2, 4, 5, 6 | 1 iç içe, 8 (`::1`, afiş), 9, 11, 12 (komut satırı), 13 |

## N-Z listesi (20)
| Giderilmiş | Bırakıldı |
| --- | --- |
| 1, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 15, 17, 18, 19 (`ln -s`), 20 | 2, 7, 14, 16, 19 (öbür ikisi) |

Bırakılanlar ve nedeni:
- A1 iç içe `private: true`: bilerek böyle (`GATE_KEYS` üstündeki açıklama). A8, A9, A13: nadir ya da yalnız çirkin satır. A11: kayıt dosyasının büyümesi ve anahtar satırı küçük; `jev off` sınırı JEV.md içinde yazılı.
- A12: SKILL.md içindeki komut satırını inceleme göstermiyor; DIS-PARCALAR.md bunu söylüyor.
- N2: değişmemiş tabanda da kalıyor. N7: ileti artık çözümü söylüyor. N14: yalnız geç temizlik. N16: çakışma iki değeri de gösteriyor, veri kaybı yok.
- N19: V2 günlük sınırı ve `_run_claude` yazma yolu yalnız okundu; V2 için küçük bir düzeltme değil.
- Yalnız koddan bakılanlar: A3, A9, A13, N14, N16, N19 (öbür ikisi). A11 yarı denendi.

## Bugün bildirilenler
- (a) 3.37.0'da var: elle `sync` sonrası doctor uyarıyı gösteriyor. Kalan boşluk: kanca ve `sync` hiç çalışmadan yalnız `context` kullanıldıysa göstermiyor; ilk oturum ya da `sync` kapatıyor, bırakıldı.
- (b) Vardı, yama. (c) Vardı, yama; `facts` altında tek satırlık liste zaten reddediliyordu.

## Bağımsız deneme (3.36.0 ve `origin/main`, artık 3.37.0, ile karşılaştırma)
- Yamaların ilk halinde üç gerileme buldu, üçü de giderildi: kasa dışından düzenleme eski sır yüzünden reddediliyordu; iki eski sırdan biri silinemiyordu; checkpoint önce kaydettiği istekleri reddediyordu. Betikleri onarımdan sonra yeniden koşuldu.
- Kayıp not ya da yeni gizlilik sızıntısı bulmadı (iki makine, 3.36.0'dan geçiş ve dönüş, 5.376 üst bilgi bileşimi).
- Bilerek kalan: `parola:` listesindeki "KeePass2" gibi bir ad da reddedilir; `aliases` taşıyan not aynı puanda biraz geriye düşebilir (listede hep öyleydi); not gövdesindeki `parola:` listesi hâlâ yazılır (3.37.0 gibi).

## Testler
- Tam koşu, 648 modül, 3.11 ve 3.13: ikisinde de 2 modül kaldı. Biri bilinen `v3_extras_kapak_codex_sandbox_test`. Öbürü `v3_receipt_view_isolation_test`: iki testin kurulumu V3 kaydını V2 geçmişi sayıyordu. Gizli özet yine gizli kalıyor; kurulum yamada düzeltildi.
- Bundan sonra yalnız o test dosyası değişti: ilgili 7 modül (319 test) iki sürümde de geçti. Tam koşu son kez yinelenmedi.

## Belgelerde değişecek cümleler (docs/ değiştirilmedi)
- MARKDOWN.md:47 "Tek ad için de liste yaz": tek metin de aranır.
- MARKDOWN.md:61-62 "`updated_at` alanına yalnız `2026-12-20` biçimini yaz": üç biçim de geçer. RUNTIME.md:349 aynı konu.
- MULTI-MACHINE.md:224-225 "yoksa kasa dışı işlerin özetleri bütün makinelerde gizlenebilir": yeni sürümde olmaz; eski `.private-*.json` dosyaları kalır.
- MULTI-MACHINE.md'ye: önceden bozulmuş ikinci makinede `recover-views` bir kez çalıştırılır.
- QUICKSTART.md:153: metin yerine sayı gelen alan da hiçbir şey yazmadan hata verir.

## Denenmeyen
- Windows, macOS, gerçek istemci oturumları, gerçek Git/Syncthing eşitlemesi, Python 3.12 ve 3.14, canlı ana sayfa yenilemesi ve triage.
