# Dot: ekler turu 4

29 Aralık 2026, 08:00 UTC kontrolü. Taban: c5f56da90cc6f901a24756a1223187e6f54516b9. Önceki arşiv: [dot/ekler-3](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler-3/DOT-RAPOR.md). Yeni 58 açık PR tarandı, 17'si yalnız izinli ekler ve ilgili testlerde; 41'i çekirdek, web-kopru veya sürüm kapsamı. 13 al, 4 bırak. Yalnız kendi bulutumda, alt ajan ve ayrı Codex olmadan, seri çalışıldı. Her alınan katkı no-ff merge ve doğrulanmış ağaç ile ayrı ayrı dot/ekler-4 dalına gönderildi. Main, PR kapatma, yorum ve sürüme dokunulmadı. Rüya upgrade.py 3.43.3 kaydı tek satır. Kod sonu ee5c6b66aed854811bade57eb2b47e7ce48f54dc.

## Kararlar

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #3746 | al | aa8e1a9d5a910e2a13bc1744b448f683b518a817 (katkıcı 1a61f893b9dbcb2cd541aaf7d7b40b1bd7d9270d) | Türkçe dışındaki notların değişimini ve ayrı ölçümleri kaybetmemesi; aynı metin tekrarı yine bir kayıt. |
| #3760 | al | 5db318b20aed73c5c2114fb64e5f1abb1ef66778 (katkıcı d2f1c40c4a69701916d7b72e143db6534ca61570) | Eksi sıcaklık ile artı sıcaklık aynı parmak izi değil; iki eksi işareti biçimi eşdeğer. |
| #3778 | al | d43f7c1de461623e4fe25444ae8702d948c2b6ee (katkıcı 2f2e299376f4a4cf8f6d322ee9c8dd85ba46658b) | Ortak kelime filtresi numaralı gerçek proje kimliğini yok sayıyordu; ipuçları karar vermez. |
| #3780 | al | 10f75eac3ba7c5d6bdbf4eda491f9f5fa3566781 (katkıcı 6076936fd78d93c363ad1afdc9d72c86f20905ca) | Normal Türkçe ekli kelimeyi yanlış tamamlanmış eşleşme saymaz; tam sözcük eşleşmesi korunur, anlamsal doğruluk iddiası yok. |
| #3777 | al | b2a171466855dd79c23cce45705eaef3f8d7a998 (katkıcı 31aa82e2ef53b109231bedc10db5653b661c3921) | Türkçe büyük İ normal kullanımda arama sözcüğünü bölüyordu; yalnız odak terimi düzeliyor. |
| #3776 | al | c71da182f223bca93057119d9d3d047f892f88ce (katkıcı 5c84b8932530b30eec39891f7aafaf34d955ded3) | Bir projenin uzun notu sığmadığında kısa uygun notunun sırada kalması; toplam istem bütçesi ve sayım aynı. |
| #3766 | al | 0f9acc8dc0460a9a81c622319b81365242a7dd10 (katkıcı a5bae02172d5e349ea394848a46ad719043e6b3a) | İPTAL, GEÇERSİZ gibi gündelik büyük harfli ifadeler sabit görüntüleme etiketlerine yansır. |
| #3759 | al | d9945910140a345a1ebf35125a460c2aec4eb799 (katkıcı f8ffcd8c77ff1b676f7c9e3cdb7d4680a2e36107) | Sistem saat dilimi farklı olduğunda inceleme ve bekletme saati deney diliminde gösterilir; zamanlama davranışı değişmez. |
| #3756 | al | e33fa94e960cd208fc24792e06c271de8586d2f2 (katkıcı 6bd4f1404d75eeee606b9e3125f7f17ad924e7aa) | Cevap görünürlüğü kapalıken boş oturum ve not üretilmez; görünür geç yanıt akışı korunur. |
| #3754 | al | 4fa3abf810bde4537377223f279b4425f55db2de (katkıcı c7e55e0a4a8a59bfa62832c262932f3d1dbf235b) | Gerçek klavye büyük İ yazımı aynı dersi iki kez sayıyor; en yeni dayanak korunur. |
| #3747 | al | 746b317fc993697ef5e149b3baa88fefc489dab7 (katkıcı eed50aa2132f84a505ef8a2c8ea48a1bb92a6a48) | Zaten indekslenmiş sıradan adaş notlarda tam yol önceliği; iki tam eşleşme belirsiz kalır. |
| #3745 | al | 63aa1993bc3afc20bdc02c82b9480fe2cae1ceae (katkıcı 77914743f4b6703cb17e9be10ffa3e261881e75c) | Mevcut engel kodu değerlendirme raporunda ayrı sayılır; yayın kapısının kendisi değişmez. |
| #3775 | al | ee5c6b66aed854811bade57eb2b47e7ce48f54dc (katkıcı e3ffcdcd91079f6e12db9deb37e897acd8a9a241) | Normal mesaj bekleme süresi sorgu aralığından kısa olsa da son kontrol yapılır; sıfır süre tek sorgu. |
| #3771 | bırak | 8bced4706ef168a87be0c6ecd1ecef87d78bdf68 | Aynı kaynakta ayrı eylemleri tutma fikri yararlı, fakat tekrar eden kartları azaltan karar kimliğini genişletiyor; önce gerçek ayrı eylem ve tekrarlanan öneri örnekleriyle ürün incelemesi gerekli. |
| #3767 | bırak | 3718633c3a02979d3087cecdf9e99ed1d5248cf6 | Kanıt bağımsızlığı eşiğine dokunuyor; bu turdaki düşük riskli işlerden ayrı inceleme gerekli. |
| #3765 | bırak | 034606b04e79b6ffc0355b2c32b123bb9c416272 | Yeni rapor metriği, mevcut hata düzeltmesi değil; yeni özellik kapsam dışında. |
| #3755 | bırak | 374438902d1dbbdcdbd0c072845874a83ae8e86f | C, C++ ve C# ayrımı gerçek bir ihtiyaç olabilir; ancak geçmiş kabul, ret ve bekleyen kararların eşleme anahtarını değiştiriyor. Eski kararların tekrar açılmadığını bağımsız doğrulamadan almadım. |

## Testler

Python 3.12.16, Linux, boş geçici HOME ve sentetik veriler. Her kabul için test yaması güncel main üzerinde ilgili işlev hatasıyla düştü; aynı test birleşik dalda geçti. #3775 ilk test grubunda beklenen erken SystemExit(2) ve bekleme süresi assertion hatası görüldü; ayrı hedefli assertion testi yeniden kırmızı, üç testlik grup yeşil. Gerçek servis, model çağrısı, kullanıcı kasası veya ücretli işlem yok. Bırakılan dört PR için test çalıştırılmadı.

- #3746: red `test_sampler.TestGardenSampler.test_same_caption_does_not_merge_different_measurements test_sampler.TestGardenSampler.test_changed_cyrillic_paragraph_is_visible_in_history`; green `test_sampler.TestGardenSampler` (15 başarılı).
- #3760: red `test_sampler.TestGardenSampler.test_temperature_crossing_zero_is_a_meaningful_change test_sampler.TestGardenSampler.test_keep_signed_measurements_separate_without_counting_typographic_copies`; green `test_sampler.TestGardenSampler` (17 başarılı).
- #3778: red `test_overlap.Overlap.test_project_codes_in_titles_match_only_in_full test_overlap.Overlap.test_project_code_counts_as_shared_context`; green `test_overlap.Overlap` (6 başarılı).
- #3780: red `test_runner.Flow.test_knowledge_check_does_not_confirm_partial_words`; green `test_runner.Flow.test_knowledge_check_does_not_confirm_partial_words test_runner.Flow.test_knowledge_check_still_finds_whole_phrases` (2 başarılı).
- #3777: red `test_notes_auto.NoteBoundary.test_weekly_focus_matches_dotted_capital_i_in_notes_and_messages`; green `test_notes_auto.NoteBoundary.test_weekly_focus_matches_dotted_capital_i_in_notes_and_messages test_notes_auto.NoteBoundary.test_dates_and_selection test_notes_auto.NoteBoundary.test_monthly_project_anchor` (3 başarılı).
- #3776: red `test_monthly_auto.Monthly.test_shorter_note_keeps_project_first_turn`; green `test_monthly_auto.Monthly` (10 başarılı).
- #3766: red `test_center.CenterTests.test_overlap_reason_recognizes_uppercase_turkish_markers test_center.CenterTests.test_overlap_reason_keeps_marker_order_and_limit_across_lines`; green `test_center.CenterTests.test_overlap_reason_recognizes_uppercase_turkish_markers test_center.CenterTests.test_overlap_reason_keeps_marker_order_and_limit_across_lines test_center.CenterTests.test_readonly_comparison_shows_only_fixed_markers` (3 başarılı).
- #3759: red `test_delivery.ReviewTime.test_review_header_and_hold_deadline_use_the_trial_offset`; green `test_delivery.ReviewTime.test_review_header_and_hold_deadline_use_the_trial_offset` (1 başarılı).
- #3756: red `v3_extras_ruya_test.RuyaPackTest.test_hidden_late_reply_does_not_create_an_empty_review_note v3_extras_ruya_test.RuyaPackTest.test_hidden_late_reply_does_not_inflate_the_visible_session_count`; green `v3_extras_ruya_test.RuyaPackTest.test_hidden_late_reply_does_not_create_an_empty_review_note v3_extras_ruya_test.RuyaPackTest.test_hidden_late_reply_does_not_inflate_the_visible_session_count v3_extras_ruya_test.RuyaPackTest.test_late_assistant_reply_kept_only_in_a_real_user_session` (3 başarılı).
- #3754: red `test_strategy.StrategyTests.test_turkish_dotted_i_lesson_keeps_latest_evidence test_strategy.StrategyTests.test_turkish_dotted_i_duplicate_does_not_displace_another_lesson`; green `test_strategy.StrategyTests.test_turkish_dotted_i_lesson_keeps_latest_evidence test_strategy.StrategyTests.test_turkish_dotted_i_duplicate_does_not_displace_another_lesson test_strategy.StrategyTests.test_lesson_cap_absence_check_and_duplicate test_strategy.StrategyTests.test_same_day_signal_recommendation_follows_input_order` (4 başarılı).
- #3747: red `test_relative_links.RelativeLinks.test_sibling_file_takes_precedence_over_distant_namesakes test_relative_links.RelativeLinks.test_exact_folder_beats_a_suffix_but_two_exact_paths_stay_ambiguous`; green `test_relative_links.RelativeLinks` (4 başarılı).
- #3745: red `test_gate.TransportGate.test_report_keeps_plan_evidence_failure`; green `test_gate.TransportGate.test_report_keeps_plan_evidence_failure` (1 başarılı).
- #3775: red `tests.v3_extras_hivemind_test.MessageWaitTest.test_timeout_includes_the_remaining_part_of_the_last_interval`; green `tests.v3_extras_hivemind_test.MessageWaitTest` (3 başarılı).

Tüm kabul edilenlerin birleşik ağaç testi: 57/57 başarılı (10.966s). Git diff --check temiz, baseline temiz. Tam repo CI, işletim sistemi matrisi, gerçek sağlayıcı davranışı ve paket yükseltme/geri alma doğrulaması yapılmadı. Ürün kararları veya başka daldaki kodlar için Echo'nun incelemesi gerekir.

## Katkıcı yanıt taslakları

**#3746:** Farklı dillerdeki anlamlı not değişikliklerini yakaladığın için teşekkürler. Aynı paragrafın tekrarını ayrı saymadan koruyan testler de geçti.

**#3760:** Eksi ölçümün değişiklik olarak kaybolduğunu fark ettiğin için sağ ol. Pozitif ve negatif ölçümleri ayıran testleri doğruladım.

**#3778:** Numaralı proje adlarına dikkat ettiğin için teşekkürler. Aynı kimlik korunurken farklı numaralar ayrı değerlendiriliyor.

**#3780:** Türkçe ekli sözcüklerdeki yanlış eşleşmeyi yakaladığın için teşekkürler. Tam sözcük eşleşmesini koruyan küçük düzeltmeni aldım.

**#3777:** Büyük İ ile başlayan notların aramada kaybolmasını fark ettiğin için sağ ol. Hem soru hem not yazımı için test geçti.

**#3776:** Uzun bir notun sıradaki projeyi geri plana atmasını yakaladığın için teşekkürler. Kısa notun seçilmesini, bütçe ve sayım sınırlarıyla birlikte doğruladım.

**#3766:** Büyük harfli iptal ve değişiklikleri fark ettiğin için sağ ol. İncelemede yalnız mevcut sabit işaretler gösteriliyor.

**#3759:** İnceleme ve bekletme saatinin farklı görünmesini yakaladığın için teşekkürler. Deneyin saat dilimine göre gösterimi sentetik testle doğruladım.

**#3756:** Boş inceleme notlarının nereden geldiğini gösterdiğin için teşekkürler. Yanıtlar tekrar görünür olduğunda geç yanıt akışı korunuyor.

**#3754:** Aylık ders tekrarında Türkçe büyük İ ayrıntısını yakaladığın için sağ ol. En yeni dayanak ve diğer derslerin yeri korunuyor.

**#3747:** Adaş notların bağlantı sırasını düzeltmek için emeğine sağlık. Tam yolların önceliği ve iki tam eşleşmenin belirsiz kalması test edildi.

**#3745:** Raporun eksik plan kanıtını genel başlıkta gizlediğini fark ettiğin için teşekkürler. Mevcut denetim sonucu değişmeden ayrı gösteriliyor.

**#3775:** Kısa bekleme süresinde mesajın kaçmasını yakaladığın için teşekkürler. Son kısmi aralık ve sıfır süre davranışı doğrulandı.

**#3771:** Ayrı eylemleri kaybetmemeyi düşündüğün için teşekkürler. Tekrarlanan kart sorununu geri getirmeden bu kapsamı ayrı değerlendirelim.

**#3767:** Türkçe büyük İ nedeniyle kanıt sayımını fark ettiğin için sağ ol. Kanıt yeterliliği sınırını ayrı inceleyelim.

**#3765:** Sonuç bildiriminin izlenmesini önerdiğin için teşekkürler. Bu turda yeni özellik eklemiyoruz.

**#3755:** Programlama dili adlarındaki ayrımı fark ettiğin için teşekkürler. Önceki kararların yanlışlıkla yeniden gündeme gelmemesi için bu değişikliği ayrı ele alalım.

Toplam önceki turlarla 90 karar, 43 kabul (30 önceki main, 13 yeni dal), 47 bırak. Yeni dalın tamamı Echo incelemesi ve zorunlu CI öncesi main'e alınmamalı.


## 29 Aralık 09:00 UTC durum kontrolü

Main: 5a902a43ba6fdacb535c43d43cbd47492d139bac. Yeni açık PR'lardan 6'sı çekirdek veya çekirdek testleri, izinli yeni ekler PR'ı yok. Daha önceki 17 kapsam içi PR'ın güncel GitHub durumuna bakıldı, head değişikliği yok. 13 önceki kabulden ikisi birleşmeden kapandı. Aşağıdaki iki karar önceki kabulün ve katkıcı yanıtının yerini alır:

| PR | Yeni karar | Katkıcı head | Neden |
| --- | --- | --- | --- |
| #3778 | bırak | 2f2e299376f4a4cf8f6d322ee9c8dd85ba46658b | Numaralı proje adı için örtüşme ipucu eksik kalıyor, ancak ipucu karar veya asıl sonucu etkilemiyor. Gerçek kullanıcı etkisi yeterli değil. |
| #3776 | bırak | 5c84b8932530b30eec39891f7aafaf34d955ded3 | İstem bütçesinin özel bir sınırında beklenen sıra değişiyor; doğru rapor devam ediyor ve ek döngü bu dar durum için kabul edilmedi. |

Kalan 11 kabul açık ve GitHub'da henüz birleşmemiş: #3746, #3760, #3780, #3777, #3766, #3759, #3756, #3754, #3747, #3745, #3775. #3771 ile #3765 önceki bırak kararına uygun biçimde birleşmeden kapandı; #3767 ve #3755 açık. Önceki 57 test eski birleşik ağaç için geçerli; bu kontrolde yeni test çalıştırılmadı.

İki reddedilen katkının kod geçmişi bu dalda bulunduğundan dot/ekler-4'ü bütün olarak main'e birleştirmeyin. Kalan açık katkılar Echo tarafından kendi PR'ları üzerinden ayrı değerlendirilebilir. Bir sonraki yeni uygun katkı güncel main'den temiz dot/ekler-5 dalında ele alınır. Bu dal arşiv olarak korunuyor; yeni kod yok.

**#3778:** Numaralı proje adlarına gösterdiğin özen için teşekkürler. İpucu davranışının gerçek kullanım etkisi sınırlı olduğu için şimdilik mevcut kodu koruyalım.

**#3776:** İstem bütçesindeki sıra sorununu ayrıntılı test ettiğin için sağ ol. Gerçek kullanımda daha geniş bir etki görürsek tekrar değerlendirelim.

Toplam 90 karar, 41 kabul (30 önceki main, 11 açık ve bu arşiv dalında), 49 bırak.


## 29 Aralık 11:00 UTC kontrolü

Main 23558e88bf4b08efba3bb9c7d740c8a9b7d60a5e. #3775 Hivemind kısa bekleme katkısı GitHub'da birleşmiş, katkıcı head e3ffcdcd91079f6e12db9deb37e897acd8a9a241 güncel main'in atası olarak doğrulandı. Diğer 10 kabul halen açık; yeni head'lerin testi Echo kapsamı. #3809 sürüm PR'ı birleşmiş; sürüm yayınını burada doğrulamadım. Bu kontrolün 14 yeni/önceki arama penceresi açık PR'ı yalnız çekirdek/test/docs kapsamındaydı. Yeni ekler işi veya kod/test çalışması yok. dot/ekler-4 arşiv ve eski kapananları içerdiğinden bütün olarak merge edilmemeli.

Toplam 90 karar, 41 kabul (31 main, 10 açık), 49 bırak.

## 29 Aralık 12:00 UTC kontrolü

Main 8716b0d9d41675016d94b72b7177210715f93972. Önceki 10 açık kabulün tamamı (#3746, #3760, #3780, #3777, #3766, #3759, #3756, #3754, #3747, #3745) ve önceki bırak kararındaki #3767, #3755 GitHub'da aynı main commit'iyle birleşmiş görünüyor. Dot'un eski kararları değişmedi; Echo'nun bağımsız kabulü bu iki bırak kararından ayrıdır. Yeni head'ler için burada test yapılmadı. #3830 Yakala çekirdek koduna ve Windows testine dokunuyor, Echo kapsamı. Yeni uygun ekler PR'ı yok; kod/test değişikliği ve yeni dal yok. dot/ekler-4 eski reddedilen katkıları içeren rapor arşivi, bütün olarak merge edilmemeli.

Toplam 90 karar, 41 kabul (41 main, 0 açık), 49 bırak. Yeni uygun katkı gelirse güncel main'den dot/ekler-5.
