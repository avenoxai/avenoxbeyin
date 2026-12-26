# Sonuç: daha küçük ve daha sağlam kod

Taban `cd111340`. Ürün kodu toplam **407 satır** azaldı: 87 satır bu dalda, 320 satır `patches/` içinde.
Yamalar uygulanmazsa hedef tutmaz, yalnız 87 satır azalmış olur. Test dosyaları da ayrıca 259 satır kısaldı.

## Bu dalda olanlar
- Kurucu, hook dosyası olmayan dört istemciyi tek döngüyle planlar (k07'nin küçük hali).
- `hook-reconcile` ve doktor, hook dosyalarını tek işlevle okur (k07'nin küçük hali).
- Yeniden adlandırma testleri tek tabloda (k14). Yedi test modülü `v3_file_writes_test.py` içine girdi.
- Bozulan korumayı fark eden testler (k03): 11 bozuk koddan eski testler 0, yenileri 11 tanesini yakaladı.

## Bakımcıya kalanlar (`patches/`, her biri tek başına ve hepsi birlikte uygulanır)
| Yama | Ne yapar | Satır |
|---|---|---:|
| `kapsam` | `.beyin-projects.json` dosyasını tek modül okur | eksi 154 |
| `ikizler` | Aynı dosyadaki ikiz işlevler birleşir, çağrılmayanlar gider | eksi 140 |
| `komut` | Hook komutu tek yerde kurulur | eksi 29 |
| `tek-tarama` | Makbuzda birleştirme işareti bir kez aranır (k03) | eksi 3 |
| `tek-stat` | Aramada her nota bir kez bakılır, Stop makbuzları bir kez okur (k14) | artı 2 |
| `sahip` | İki kasa aynı yeni durum klasörünü aynı anda açınca indeks paylaşmaz (f39) | artı 4 |

## Yedi önerinin kararı
- **k14 alındı.** 2.500 notta dosya sorgusu 5.130 yerine 2.630, süzme adımı yaklaşık 23 ms yerine 20 ms.
- **k20 hayır.** Uzun işlevleri böler ama ürüne 421 satır ekler.
- **k07 küçültülerek alındı.** Önerinin yeni ortak modülü yok; öneri 40 satır azaltıyordu, bu hali 87.
- **k03 testleri alındı,** 223 satırlık ölçüm aracı alınmadı.
- **f39'dan yalnız gösterebildiğim açık alındı:** B kasası A kasasının notunu görüyordu. Ortak okuma kilidi,
  kurtarma yarışları ve sabit bağ desteklemeyen diskler sonraya kalan fikir.
- **f43 hayır.** Var olan savunma 9.504 sahte başlık denemesinin hepsini durdurdu; öneri ajanın gördüğü metni değiştiriyor.
- **k05 sonraya kalan fikir.** 1.500 makbuzda bir makbuz 462 ms yerine yaklaşık 310 ms sürer, ama 48 satır ve yeni tablo
  ister. Kazanç ancak binlerce makbuzda duyulur.

## Davranış aynı mı?
- Komut ve hook çıktısı: yedi yapay kasada 483 çıktı eski ve yeni kodla karşılaştırıldı, fark 0. Saat ve süreler eşitlendi.
- İşlev düzeyinde üretilmiş girdiler: hook komutu 20.000, sözcük 60.000, indeks listesi 20.000, kapsam dosyası 6.000.
  Tek fark: aşırı iç içe JSON hatasının iç nedeni; görünen metin aynı.
- Bilerek bırakılan fark: elle bozulmuş Antigravity kaydı (`"hooks": null` ya da metin) `--force` ile artık onarılmaz.

## Testler
- Bütün takım Python 3.13 ile, yamaların hepsi uygulanmış ağaçta: 670 modülün 668'i geçti. Kalan ikisi
  (`v3_cli_context_test`, `v3_extras_kapak_codex_sandbox_test`) bu makinede tabanda da aynı biçimde kalıyor.
- Python 3.11: ilgili 8 modül geçti. Bağ arkasındaki geçici klasörle yeni testlerden üçü geçti.
- k07 ve `ikizler` için ayrı yeni test yok; davranış aynı olduğundan var olan testler ve karşılaştırma kanıttır.

## Bağımsız saldırı
Gizlilik sızıntısı ya da kayıp metin bulmadı. Gerçek bir hata buldu: `kapsam` yamasının ilk halinde yarıda kalan
güncelleme, ana sayfası olan kasada aramayı bozuyordu. Düzeltildi; güncellemenin 0 ile 17 arasındaki her durma noktası
yeniden denendi, arama ve hooklar çalıştı. Kiro kaydındaki kalıcı doktor uyarısı da düzeltildi.
Kalan küçük kusur: geri alma `managed` ile CLI arasında durursa `hook-reconcile` hata verir, `beyin.py recover` düzeltir.

## Dışarıda kalan
- Kilit yardımcısını birleştirmek (119 satır): yarıda kalan güncelleme yazamaz hale geliyordu, bırakıldı.
- `template/.claude/` altındaki bir `sed` düzenlemesi onay istedi. Bırakıldı; o klasördeki işler yama olarak duruyor.

## Denenmeyenler
Gerçek Windows ve macOS. Gerçek bir güncellemeyi yarıda öldürmek (dosyalar yan yana konarak denendi). `sahip` için iki
ayrı süreç. Ağ sürücüsü. Python 3.12 ve 3.14. Bütün takım 3.11 ile.
