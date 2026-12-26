# Hız ve yer: c18, k02, c19, c22, c23, c24, k15 (3.39.0 için)

**Önce `patches/yarim-guncelleme-adresi.patch` uygulanmalı.** Onsuz dalın başı `v3_file_writes_test` ve `v3_cli_context_test` içinde kırmızıdır.
Ürün kodu: dalda +52 satır, iki patch ile +61 satır (sınır 250). Taban: 7c712981.

## Giren
| Commit | Kaynak | Ne |
|---|---|---|
| 72fb1cca | c23, küçültüldü, açılışa da yayıldı | `context` ve oturum açılışı yalnız getireceği notu okur |
| de0547e9 | c18, küçültüldü | Kanca adres ayrıştırıcısını ve kullanılmayan desenleri yüklemez |
| fda6720e | c24, küçültüldü | Yeni kasada olay defteri anahtarı bir kez tutar, boşluk listesi tek okumadan çıkar |
| 070193fa, f63c4bec | c22, yeniden yazıldı (480 yerine 30 satır) | `audit` ortak kelimeleri bit sayılarıyla sayar |

## Yalnız patch (bakımcıya kalan)
1. `patches/yarim-guncelleme-adresi.patch`: de0547e9 içindeki hatamın onarımı. Yarım güncellemede veya geri dönüşte kancalar bağlam vermiyordu.
2. `patches/audit-gereksiz-yol.patch`: bir satır eksilir, neredeyse boş 1.000 formda 7,3 yerine 4,8 saniye.

İkisi tek başına da birlikte de uygulanır.

## Önce ve sonra
Kendi verim, Linux, her ölçüm yeni süreç, dönüşümlü, ortanca ms. Parantez: yeni kodun hızlı olduğu tur.

| | 3.13, 300 not | 3.13, 3.000 not | 3.14, 300 not | 3.14, 3.000 not |
|---|---|---|---|---|
| İstem | 216 → 216 (21/40) | 483 → 463 (5/12) | 292 → 237 (9/10) | 490 → 460 (7/10) |
| Açılış | 271 → 252 (10/12) | 722 → 477 (12/12) | 317 → 251 (8/10) | 820 → 494 (10/10) |
| Düzenleme | 76 → 69 (9/12) | 77 → 69 (28/40) | 93 → 67 (10/10) | 98 → 64 (10/10) |
| Durma | 66 → 64 (6/12) | 65 → 60 (27/40) | 89 → 53 (10/10) | 78 → 57 (10/10) |

3.13 üzerinde istem hızlanmadı. Aynı kodu kendisiyle ölçünce de yüzde 10 kadar oynuyor.
Tablo patchlerden önceki koddandır; patchlerle 300 notta yeniden ölçüldü, sonuç aynı yöndedir.

| 5.000 not, 3.13 (5 tur) | önce | sonra |
|---|---|---|
| context | 1.483 | 949 |
| doctor | 1.833 | 1.432 |
| recap | 1.118 | 737 |
| triage, lint, moc, journey | 480, 2.206, 1.612, 1.822 | 447, 2.340, 1.760, 1.903 (değişmedi; lint aynı kasada iki yönde oynuyor) |
| durum, help | 111, 69 | 103, 66 (gürültü) |
| audit, 4.000 not | 21,7 sn, 781 MB | 2,1 sn, 82 MB, rapor aynı |
| audit, 8.000 not | ölçülmedi | 5 sn, 118 MB |
| olay defteri, 150.000 olay | 27,1 MB | 16,0 MB |

## Girmeyen
- **k02:** hayır. İkinci bir istem kancası, kendi listesine göre 24 davranışı eksik; kazancının çoğu eşitlemeyi atlamaktan geliyor.
- **c19:** hayır, raporun kendi sonucu da bu. 636 satırlık ölçüm dosyası da alınmadı.
- **k15:** hayır. Bir not değişince 20.000 notta 11 saniyelik yeniden kurma.
- **c23'ün lint, moc, journey, triage kısmı:** sonraya fikir. Profilde tek bir ağır yer yok; gizlilik denetimleri birkaç yüzde için yeniden dizilirdi.
- **c24'ün saklama süresini 7 günden 1 güne indirmesi, c18'in tembel `subprocess` yüklemesi:** kazanç yok ya da ölçülemiyor.

## Denetim
- Bağımsız alt ajan sızıntı ve kayıp metin bulmadı. İki küçük bulgu: yarım güncelleme (1. patch) ve değişiklik zamanını geri alan araçta sayımın şaşması (RUNTIME.md bunu zaten söylüyor).
- Tam takım, 3.13, iki patch ile: 655 modülün 651'i yeşil. Kalan dördü: `v3_recall_deadline_test` ve `v3_folder_memory_test` eski davranışı bekliyordu, düzeltildi ve yeşil. `v3_install_legacy_test` git geçmişi olmayan kopyada düştü, gerçek çalışma ağacında yeşil. `v3_extras_kapak_codex_sandbox_test` tabanda da kırmızı. Takım bu düzeltmelerden sonra baştan koşulmadı.

## Bilinen sınır ve bakılmayan
- `audit`: çiftlerin çoğu gerçekten benzerse yavaş kalır. 2.500 boş form 50 saniye; dar kelimeli 5.000 notluk kasam 110 saniyede bitmedi.
- Gerçek Windows ve macOS, ağ paylaşımı, gerçek kasa denenmedi. 3.11 ve 3.14'te yalnız ilgili testler koştu.
- Eski kasanın olay defteri küçülmez, eski biçiminde çalışmaya devam eder.
