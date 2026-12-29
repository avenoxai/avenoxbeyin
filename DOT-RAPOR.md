# Dot: Ekler turu 3

29 Aralık 2026, 04:00 UTC. Güncel main: 2f6b73472d77e498c54d6acd76142bd68ed62602. Önceki [tur 1](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler/DOT-RAPOR.md) ve [tur 2](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler-2/DOT-RAPOR.md) raporları arşivde; ikinci dalı bütün olarak merge etmeme uyarısı geçerli. Bu dal güncel main'den temiz açıldı, önceki reddedilen değişiklikler taşınmadı.

14 kapsam içi yeni PR, 14 kabul. Bütün işlemler kendi bulutumda, alt ajan ve ayrı Codex işi açmadan gerçekleştirildi. Her katkıcı commit'i merge ebeveyni olarak korunup ilgili test ardından ayrı ayrı dal gönderildi. Main, asıl PR durumları, yorumlar ve sürüm değişmedi. Kapsam dışı çekirdek ve Web Köprü PR'larına dokunulmadı.

## Kararlar

- #3601 | al | head f6c72b2f88e38e921f46b0953a5083ec239230b6, merge 35244d5a45edd811522347f1d712d2fb7fca4b56 | Kod bloğu etiketini iş saymıyor; daha önce kapatılan #3520 karşı örneğindeki girintisiz kapanıştan sonraki işler korunuyor. Main red (red), birleşik ?/? yeşil.
- #3635 | al | head 86e41ed4507e8d25c7598b165c18daa2e06eeb8e, merge 77dd3a917f81ff5785991d5e6bb0848a94d550fb | NFC eşdeğer kopya iki kanıt sayılmıyor; ham kaynak kimliği ve farklı harfler değişmiyor. Main red (red), birleşik ?/? yeşil.
- #3603 | al | head 60fbe5eed0a6f764bd6be124b7c1e6390fcbddbc, merge e2d2669b0945c6d31353f87106a0f39c20c89ea5 | Bozuk kota penceresi bilinmeyen olarak reddediliyor; gerçek kullanıma ve haftalık sınıra dokunmuyor. Main red (red), birleşik ?/? yeşil.
- #3607 | al | head 501cc130797ebaf6861f739aa0c20a0907d8ae14, merge ccc59a09e096862e5948cf20f0c513a201d09d99 | Gelecekteki plan yakın olay sayılmıyor; gerçek bir düzenleme anlık değişim olarak kalıyor. Tam sampler sınıfı yeşil. Main red (red), birleşik ?/? yeşil.
- #3609 | al | head fb66d0a2f0b034abd5645e7295bc0d522564a402, merge 1a240f108d6fbade2be017e09b93b711efd7927f | İstenen related sonuç sınırı araca taşınıyor; sıfır/negatif varsayılan ve en çok 30 korunuyor. Main red (red), birleşik ?/? yeşil.
- #3611 | al | head ba63c595ada68cdc4a12cbe07c006ccb8a11b4ea, merge 835b58b6d8c5d2449a2806c764a21989e343b689 | Tam .txt ve .markdown dosya adı bağlantıları ters yönde de bulunuyor, aynı köklü .md ile karışmıyor; mevcut hedef çözümü kullanılıyor. Main red (red), birleşik ?/? yeşil.
- #3614 | al | head edcee94a54cf92707a10b76f78e08f70658c1849, merge d0ed723467c86c8cf6d00bdeafce73bc88dfdee5 | Açık göreli bağlantı kendi klasöründeki mevcut indeks yoluna çözülüyor; uzak eş isimli notla karışmıyor, dosya okuma kapsamı genişlemiyor. Main red (red), birleşik ?/? yeşil.
- #3621 | al | head 88cca19de38c7921d1d13a3b8c3dc0e3ad9feaba, merge 3a56a93529152abe0a57e7d1dddf227ef6448367 | Son çalışma zamanı değişkeni etkinlik bayrağını ezmiyor; durdurulan/süresi dolan kart güncel değil. Main red (red), birleşik ?/? yeşil.
- #3625 | al | head a0a0edac1fc78619fcd9b14e41765dd3a5489647, merge de9989d5465f6fe6522d050d5b65872eb81675a6 | Aynı gün iç içe farklı hedef sinyalleri tarih ve giriş sırasına göre sıralanıyor; çıktı alanları aynı. Main red (red), birleşik ?/? yeşil.
- #3626 | al | head b068ccbafc5b80dcf1675a14ba92cb78a892d7ca, merge 923f889a161bebd75647fde2916ccfa638b2aa47 | Eşdeğer Unicode karar etiketi NFC biçiminde saklanıyor; kimlik ve mevcut kontrol korunuyor, uyumluluk-only biçim reddediliyor. Main red (red), birleşik ?/? yeşil.
- #3627 | al | head 17ad8ea99e70f5475cae9f0d914f7864d980c462, merge ca9d3cdb0f665d2e7ad7f328bf18efaa392fa9b1 | Aynı UUID/rol/metin ve eşdeğer ISO zaman tekilleşiyor; ayrı an ve ayrı mesaj korunuyor. Main red (red), birleşik ?/? yeşil.
- #3634 | al | head 364b3bafbc8b06c91bf1bd683a362823755d2a17, merge b848138946dda40a2030f3c8c57ee333c1046d48 | Virgül yalnız iki notun arasında bütçeden düşüyor, sınıra tam sığan not kaybolmuyor; üst sınır aynı. Main red (red), birleşik ?/? yeşil.
- #3629 | al | head e2d8af46ee81ce5c91b0cb69fb2483064de29403, merge 022e672df71bdb2b7c991d4ba6300b9d2a901584 | Başarısız Node sürüm komutu eski sürüm diye raporlanmıyor; tanı ve çıkış kodu korunuyor. Main red (red), birleşik ?/? yeşil.
- #3651 | al | head d5ef78806ee36df038d8ecaf3e5ec623c709c4ef, merge 470ba9cb6aebfac98fe359243f909df06f52aef5 | Yalnız CR ile biten satırlar birleştirilmiyor; karışık satır sonları, boş satır ve denetim karakter sayısı korunuyor. Main red (red), birleşik ?/? yeşil.

## Testler ve sınırlar

Linux Python 3.12.16, ayrı geçici HOME, yalnız sentetik veri. 14 test-only yama orijinal 2f6b73472 main üzerinde beklenen regresyonu gösterdi; her test sonrası taban çalışma ağacı temizlendi. Her kabul sonrası aşağıdaki ilgili testler ve son birleşik ağaç tekrar doğrulandı. Model/ücretli sağlayıcı çağrısı, kullanıcı kasası, gerçek insanlara mesaj yok. Windows/macOS ve tam repo CI doğrulanmadı. Güvenlik açığı deneyi veya test gevşetme yok.

Bütün komutların ortak ön eki `python3 -m unittest`; Rüya için `PYTHONPATH=tests:extras/ruya:extras/ruya/research:extras/ruya/auto:template/.claude/scripts`, `BEYIN_ENGINE_ROOT` güncel şablon script klasörü.

- #3601: `test_review.Review`
- #3635: `test_review.Review`
- #3603: `test_quota.Quota`
- #3607: `test_sampler.TestGardenSampler`
- #3609: `test_related.RelatedLimit`
- #3611: `test_corpus.TestCorpus.test_full_file_links_also_work_in_reverse test_corpus.TestCorpus.test_ranking_resolves_note_links_like_the_reader`
- #3614: `test_relative_links.RelativeLinks test_corpus.TestCorpus.test_ranking_resolves_note_links_like_the_reader test_corpus.TestCorpus.test_ranking_follows_a_link_to_the_folder_it_names_and_no_web_address`
- #3621: `test_center.CenterTests.test_a_finished_run_does_not_make_stopped_or_expired_cards_current test_center.CenterTests.test_research_read_only_outcomes_and_freshness`
- #3625: `test_strategy.StrategyTests`
- #3626: `test_weekly.Weekly.test_decomposed_topic_resolves_the_same_pending_decision test_weekly.Weekly.test_decomposed_reason_is_saved_in_canonical_form test_weekly.Weekly.test_compatibility_only_label_changes_are_still_rejected test_weekly.Weekly.test_pending_recheck_does_not_drop_old_reference`
- #3627: `v3_extras_ruya_test.RuyaPackTest.test_forked_message_is_deduplicated_across_equivalent_iso_timestamps v3_extras_ruya_test.RuyaPackTest.test_fork_deduplication_keeps_distinct_instants_and_message_ids v3_extras_ruya_test.RuyaPackTest.test_late_assistant_reply_kept_only_in_a_real_user_session`
- #3634: `test_monthly_auto.Monthly`
- #3629: `tests.v3_extras_video_motoru_onkontrol_test.NodeVersionTest`
- #3651: `tests.v3_extras_hivemind_test.MessageLineEndingsTest`

Son birleşik 82/82 test geçti. Ardından tam video ön kontrol modülü ve Hivemind 4 ilgili test (yerel sahte Git deposunda PDF sayfa sonu ve iki üye alışverişi dahil) toplam 11/11 geçti: `tests.v3_extras_video_motoru_onkontrol_test`, `tests.v3_extras_hivemind_test.MessageLineEndingsTest`, `tests.v3_extras_hivemind_test.HivemindPackTest.test_a_page_break_of_a_pasted_pdf_ends_the_line`, `tests.v3_extras_hivemind_test.HivemindPackTest.test_two_members_exchange_and_read_once`. 6 tekrar dahil 93 başarılı çalıştırma, 87 farklı test. Rüya'nın tüm alt testleri ve Hivemind'in tüm paketi çalıştırılmadı; sadece bu listelenen kapsam.

Belirsizlikler: #3607 gelecekteki planı tamamen görünmez yapmaz; gerçek düzenleme halen değişim olarak kaydedilir. #3614 mevcut yerel indeksle sınırlıdır. #3625 aynı gün için giriş sırası bilinen sıradır, yeni zaman verisi üretmez. #3603 sahte yanıtla doğrulandı, gerçek hesap/kota alınmadı.

## Katkıcı yanıt taslakları

**#3601:** Bu sorunun daha küçük çözümünü hazırladığın için teşekkürler. Girintisiz kapanıştan sonra gerçek görevler de korunuyor.

**#3635:** Türkçe karakterlerin farklı yazımlarındaki kanıt tekrarını yakaladığın için sağ ol. Ham kaynak kimliğini değiştirmeden aldık.

**#3603:** Kota yanıtında bozuk alanların geçerli görünmesini fark ettiğin için teşekkürler. Sınırları gevşetmeden düzeltmeni aldık.

**#3607:** Tarihlerin anlamını ayıran katkın için teşekkürler. İleri tarihli notların güncel olayı gölgelemediğini de doğruladık.

**#3609:** İstenen sonuç sınırının yolda kaybolmasını fark ettiğin için sağ ol. Aracın mevcut üst sınırı ve varsayılanı değişmedi.

**#3611:** Tam dosya adlarındaki geri bağlantı sorununu yakaladığın için teşekkürler. Aynı köklü farklı dosyaları ayıran test de geçti.

**#3614:** Göreli bağlantılardaki belirsizliği fark ettiğin için teşekkürler. Doğru klasörü ve eksik hedef davranışını sentetik notlarla doğruladık.

**#3621:** Durdurulan araştırma kartının güncel görünmesini yakaladığın için sağ ol. Durum ve son etkinlik birbirinden ayrı tutuluyor.

**#3625:** Sinyallerin aynı gün sırasını koruyan katkın için teşekkürler. Raporun alanlarını değiştirmeden aldık.

**#3626:** Türkçe ayrık harfler yüzünden geçerli kararın reddedilmesini yakaladığın için teşekkürler. Eşdeğer yazımlar saklanırken mevcut kontrol korunuyor.

**#3627:** Eşdeğer saat yazımlarından doğan çift sayımı fark ettiğin için sağ ol. Farklı mesajları ve ayrı anları koruyan test de geçti.

**#3634:** İstem karakter hesabındaki bir fazla virgülü yakaladığın için teşekkürler. Bütçe sınırını değiştirmeden aldık.

**#3629:** Node sürüm sorgusunun yanlış tanısını fark ettiğin için sağ ol. Komut hatası ile eski sürüm artık ayrı gösteriliyor.

**#3651:** Farklı satır sonlarından kaynaklanan mesaj kaybını yakaladığın için teşekkürler. Yerel taslak ve mesaj akışında satır ayrımı doğrulandı.

## 29 Aralık 06:00 UTC turu

Main aynı: 2f6b73472d77e498c54d6acd76142bd68ed62602. İki yeni kapsam içi PR, ikisi de güvenlik sınırı davranışını değiştirdiği için ayrıldı. Sadece dosya kapsamı, başlık, head ve değişiklik boyutu kontrol edildi; kod birleştirme veya güvenlik açığı deneyi yok, test çalıştırılmadı. #3656 sürüm PR'ı yasak dosyalar içeriyor ve Echo kapsamında, diğer yeni PR'lar çekirdek kapsamı.

- #3664 | bırak | 9fcec88d7ade496aa9cd2fbd9cb6bfb5b949ea11 | Silme onayı sınırının platforma bağlı komut yorumlamasını değiştiriyor. Bağımsız güvenlik ve yerel platform doğrulaması gerekli.
- #3663 | bırak | 1a2a45a0edf05987b4a44a18889879c35506225a | Koruyucu komut filtresinin sarmalayıcı yorumlamasını değiştiriyor. Sıradan düşük riskli hata turuna alınmadı.

**#3664:** Silme onayındaki bu ayrıntıyı fark ettiğin için teşekkürler. Onay sınırını etkilediği için ayrı güvenlik incelemesine ayırıyoruz.

**#3663:** Koruma tarafındaki katkın için teşekkürler. Bu davranışı bağımsız incelemede değerlendirmek daha doğru olacak.
