# Sonuç: belge denetiminde bulunan hatalar

Dal, 3.36.0 dalıyla (`maint/train-20261225-3360`, `9413d755`) `--no-ff` birleştirildi: `e772ea33`. Belge denetimindeki 20 maddenin 14 dışında hepsi içeride.

## Ne girdi
**Birleşmede korunanlar:** checkpoint'te #2001'in reddi ve iletileri; bilinmeyen alanı bildiren kendi kodum çıktı, yalnız boş kart ya da madde koruması kaldı. Görev güncellemede #2037'nin iletisi, #2091'in BOM/CRLF kuralı ve eksik `id`/`revision` desteği. Geri almada #2018, #2097 ve taşımadan sonraki ret.

**Birleşmeden sonra:**
- Üç UTC yeri yerel saate geçti: Rüya özetindeki ileti saatleri (Jev satırlarıyla birlikte), çakışma kopyasının adı, "Son kontrol". Her biri ayrı commit ve test.
- **19** `SETUP.md` PHASE 2 kırık bağ bırakmıyor; ikinci kez çalıştırılırsa skill silmiyor. **20** Windows belgeleri ve Windows doctor skill'i V3'e geçişi söylüyor; skill'in yeni özeti `install_v3.py` listesinde. İzin sorulmadı, `patches/` gerekmedi.
- Dosya değiştiği için `recover` ile bitirilemeyen yarım taşımada `rollback`, hafızanın hangi klasörde kaldığını söylüyor.
- 3.36.0 dalında kalan iki test düzeldi: 3.35.0 Rüya paketi yayımlananlar listesine eklendi (yoksa yükseltilemezdi); satır sonu testi #2097'nin yeni kuralına uyarlandı.
- Birleşmede bozulan bir test düzeldi: reddedilen arama dizini testi artık yalnız dizini engelliyor, benim 0600 kilit dosyamı değil.

**Önceki düzeltmeler** (`c9896e4f` üstünde 29 commit, testleriyle):
- **3** `rollback`, kurucunun onardığı dosyayı yeniden silmiyor. Asıl durum tabanda düzelmişti; kalan, kurulum kaydındaki kopyanın eksik ya da bozuk olmasıydı.
- **4** State ya da kasa taşındıktan sonra `rollback` eski klasöre dönmüyor, hiçbir şeyi değiştirmeden duruyor. Yarıda kalan taşımada `recover` komutunu söylüyor.
- **5** `--uninstall` state klasörünü kasadan buluyor. Kopya kasada asıl kasanın kaydını silmiyor; yarıda kalırsa aynı komut bitiriyor.
- **6** İlk kurulumu geri alan `rollback`, `beyin` komutunu da kaldırıyor. **7** ve **8** Kurucu ve doctor doğru adımı söylüyor; `update` davranışı değişmedi.
- **9** Doctor silinen kanca kaydını bildiriyor, JSON `status` bozuk exclusions dosyasını sayıyor, ilk `sync` öncesi `not_synced` diyor. **10** Hariç tutulan AGENTS.md bloğuna yönlendirme yok.
- **11** `revision` ya da `id` olmayan görev güncelleniyor. **12** Boş `checkpoint` başarılı demiyor; boş kart eski kartı silmiyor.
- **13** Sayaç, öğrenme kaydı ve işaret dosyaları 0600. **15** Kilitli indekste `busy`. **16** Salt okunur hücre onarılabiliyor. **17** Eksik tarama `partial`; `--modes foo` kullanım hatası veriyor.
- **18** Dört parça: kısayol örneği, `--help`, `kaldir` ve Hatırla'nın önerdiği arama.

## Sayılar
- Birleşik dal, 3.13 (`ed0c8baa`, son kod commit'i; dört parça halinde): 535 modülün 443'ü bitti, kalan 92'si koşuyor; şimdiye dek yalnız `v3_extras_kapak_codex_sandbox_test` kaldı (tabanda da kalıyor).
- `scripts/evaluate_v3.py`: 16/16 geçti; çıktı tabandan yalnız çalışma kodunun özetiyle ayrılıyor.
- Python 3.11: değişen modüllerden sekizi geçti.
- Ayrı bir ajan birleşmeyi ve ilk beş commit'i bozmaya çalıştı. PHASE 2'nin ikinci çalıştırmada skill sildiğini, Rüya paketi testini ve sessiz yarım taşımayı buldu; üçü de düzeltildi. Bu düzeltmelere ayrıca bakılmadı, testleri var.

## Dışarıda bırakılan
- **14:** Hedef temizliği denendi; özellik açıkken 30 günü geçen hedef her sıradan mesajda siliniyor. `receipt_evidence_snapshot` yalnız okundu: özet, durum ve tarih tutuyor, kullanıcı metni yok. Ek koda değmez.
- **#2053:** Yapılmadı. `args` 2.1.139 ile geliyor, daha eski sürümde hafıza kancası çalışmıyor; Beyin genel bir alt sınır koymuyor. Ayrıntı: `replies/issue-2053.md`.
- Yalnız `include_goal` içeren kart artık `failed` döner (eskiden hedefi yazardı). Belgelenmemiş bir biçim; eski kart korunur.

- Yalnız etiketi olan ya da görünmez karakterli kart hâlâ eski kartın yerine geçiyor. Rüya özeti okunamayan bir zaman damgasında, eskisi gibi duruyor.

## Bakımcı için
- `VERSION` 3.36.0 olunca `tests/v3_ruya_package_test.py` içindeki `PACKAGES` yeni bir satır ister; test satırı kendisi yazar.

## Sürüm notu cümleleri
- State klasörünü ya da kasayı taşıdıktan sonra `rollback` artık eski klasöre dönüp boş bir hafıza başlatmıyor.
- `--uninstall` özel state klasörünü kendisi buluyor, yarıda kalırsa aynı komutla tamamlanıyor.
- Doctor, silinmiş kanca kaydını ve nasıl geri getirileceğini söylüyor.
- Boş bir `checkpoint` artık başarılı görünmüyor ve kayıtlı kartı silmiyor.
- Elle yazılmış, `id` ya da `revision` alanı olmayan görevler güncellenebiliyor.
- İndeks kullanımdayken `state-compact` hata yerine meşgul olduğunu söylüyor.
- Ana sayfadaki salt okunur bilgiyi kaynağın güncel değerine döndürünce uyarı kapanıyor.
- Yakala'nın önerdiği kısayol her sistemde geçerli; kaldırırken bilgisayarda kalan AudD anahtarı ve kopya kaydı söyleniyor.
- Rüya özetindeki ileti saatleri, çakışma kopyalarının adı ve doctor'daki "Son kontrol" artık bilgisayarının saatini gösteriyor.
- Windows'taki eski bir kasa için belgeler artık "yol yok" demiyor, V3'e geçiş komutunu veriyor.

## Denenmeyen
- Gerçek Windows ve macOS, PowerShell, zsh, Python 3.14, gerçek istemciler. Saat testleri `tzset` olmayan Windows'ta atlanıyor.
- 15: bağımsız denetimin kilit denemesi izin istediği için bırakıldı; yalnız kendi testleri var. Komut `busy` demeden önce yine yaklaşık 10 saniye bekliyor.
- State klasörü kurucu çalıştırılmadan elle taşınırsa `sync` eski yolda yine boş veritabanı açar. Yarıda kalan taşıma çok erken durduysa eski sürümün `rollback` kodu çalışır.
- Belge dalları (`docs-n-z`, `docs-a-m`) `rollback` ve `--uninstall` uyarılarını eski davranışla anlatıyor; birleştirirken güncellenmeli.
