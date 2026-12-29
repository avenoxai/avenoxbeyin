# Dot: ekler turu 7

29 Aralık 2026, 21:00 UTC. Taban `2cbad8ddbb10addc4455bab19202704c62c535ba`. Önceki 107 karar: [dot/ekler-6 arşivi](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler-6/DOT-RAPOR.md), bütünü merge edilmemeli. 50 yeni PR tarandı; 36 kapsam dışı, 14 ekler. Main, yorum, PR durumları ve sürüm Echo'ya ait. Kullanıcının bilgisayarı ve alt ajan kullanılmadı.

| PR | Karar | Commit | Neden |
| --- | --- | --- | --- |
| #4034 | bırak | f539576e279e5b9e61b25f5a28d3bd8412445fb7 (katkıcı) | Kanıt tekilleştirme ve kayıtlı karar uyumu değişiyor; yayın eşiğine ayrı inceleme gerekli. |
| #4037 | bırak | 8ebbe61ca39d4eeb540f243a603de1ef43b0984b (katkıcı) | Farklı eylem/kapsamı ayırma amaçlı karar/tekilleştirme sözleşmesi değişiyor. |
| #4040 | bırak | 40281b22b1e9b8d647b5ed66fb8b1c6d4c8a879b (katkıcı) | Son yetki/kota kontrolü ile ücretli deneme sayacı birlikte değişiyor; ayrı yetki ve çağrı denetimi gerekli. |
| #4041 | al | 24e005eeaa35c4432a850d3cb8e2ec9ba00d537e (merge); 34d154e4f519c2576b139c0a3874b0244e8697db (katkıcı) | Okuma sırasında indeksin kaybolması veya geçersiz kodlaması tamamlanmış aylık raporu kesiyor. Artık eski davranıştaki belirsiz sonuç korunuyor. |
| #4049 | bırak | 05a3b068ed78b15e7c814a04773069f02f30b29d (katkıcı) | Karşı örneklerin başarı kanıtı sayılmasına ilişkin araştırma ve yayın eşiği değişiyor. |
| #4054 | bırak | 34db030a6e93bc86aa3d37b7c7f13548c513c6a5 (katkıcı) | Model çıktısı düz metin/biçim güvenliği ve merkez etiketi filtresini değiştiriyor. |
| #4060 | bırak | 72efc829d751cb7bd4a9c533b9c6e015f2c30121 (katkıcı) | Ret kararlarının eşleşmesi ve kart kimliği/başlığı değişiyor; önceki kayıt uyumu incelenmeli. |
| #4065 | al | e35b42fd1532507333a14b8dcc324d67b5748787 (merge); 2909ef3de9e1619d6773ee09d2859580680117d8 (katkıcı) | Aynı başlıklı not, gerçek dosya adı bağlantısını gölgeliyor. Yerel sıralama okuyucunun dosya adı önceliğiyle hizalandı, açık göreli yol ve yalnız başlık geri dönüşü çalışıyor. |
| #4069 | bırak | 68aa0eb894bb0ca1d456115d04dacd5e14ec34f6 (katkıcı) | Yazma koruması sınırı; ayrı savunmacı inceleme gerekli, yeniden üretim/test yok. |
| #4070 | bırak | 747b60e1d2883b93de06792f24e0621fde3d5478 (katkıcı) | BOM/satır ayırıcı ve geçersiz kayıtlar birlikte ele alınmış; normal üreticiden gerçek örnek yok, isfinite çok büyük tamsayıda ayrıca taşabilir (#3929 benzeri). |
| #4071 | bırak | c31a633d43521d232e8758a02caa5c127a51b747 (katkıcı) | Performans değişikliği; yeniden taramadan kart elemek güncellik/kanıt kararını değiştirebilir. |
| #4077 | bırak | 3779963f17859668a61afce5fc32051e36c7fcb9 (katkıcı) | İmzalı miktar anahtarı hatası makul ancak eski ret eşleşmesi ve bilgi yeterliliği kararlarını birlikte değiştiriyor. |
| #4080 | bırak | eed12862ce54cedba542ca109c47f81ad946c59e (katkıcı) | Model denetim satırını yeniden yazıyor; açık görev ve eski karar eşleştirmesi için ayrı doğrulama gerekli. |
| #4082 | bırak | 81cd09e600e291029b08055130afdbe9f468d64b (katkıcı) | NFD hata mesajı için gerçek üretici çıktısı gösterilmemiş; önceki benzer nadir NFD düzeltmeleri geri çevrildi. Normal kullanıcı örneği bekleniyor. |

## Testler

Linux Python 3.12.16, geçici boş HOME, sentetik yerel veri ve taklit model. Gerçek API çağrısı yok.
- Exact main'e yalnız iki katkıcı test yaması: `test_runner.Flow.test_unreadable_knowledge_index_keeps_the_finished_monthly_review` (UnicodeDecodeError), `test_runner.Flow.test_knowledge_index_removed_during_read_is_unknown` (FileNotFoundError), `test_relative_links.RelativeLinks.test_a_filename_wins_over_another_notes_title_in_both_directions` (beklenen dosya bulunamadı) RED; `test_a_title_still_resolves_without_a_matching_file` PASS. Test yamaları kaldırıldı, baseline temiz.
- #4041 birleşik ağaç: yukarıdaki iki runner testi + `test_runner.Flow.test_knowledge_check_does_not_confirm_partial_words`, `test_knowledge_check_respects_token_boundaries_from_topic`, `test_knowledge_check_still_finds_whole_phrases`, `test_monthly_report_counts_decisions_in_the_runner_timezone`: 6/6 GREEN.
- #4065 sonrası birleşik ağaç: aynı 6 runner testi + `test_relative_links` (6 test) + `test_corpus.TestCorpus.test_ranking_follows_a_link_to_the_folder_it_names_and_no_web_address`, `test_ranking_resolves_note_links_like_the_reader`, `test_full_file_links_also_work_in_reverse`: 15/15 GREEN.
- Koşular `python3 -m unittest` ile ilgili Rüya test yollarında; iki merge diff --check temiz, uzak ağaç SHA'ları yerel test edilen ağaçlarla birebir aynı. Ortak upgrade.py 3.45.2 satırı yalnız bir kez eklendi, hash exact main paketinden hesaplanıp doğrulandı.
- 12 bırak için statik kapsam ve kod açıklaması incelemesi (4069 yalnız metadata), yeni test yok. Tam CI, tam modül, Windows/macOS ve paket yükseltme/geri alma doğrulaması yapılmadı. Dışarıya gerçek veri gönderilmedi.

## Katkıcı yanıt taslakları

**#4034:** Türkçe İ ayrıntısını yakaladığın için teşekkürler. Kanıt sayısı ve eski karar uyumu için ayrı inceleyelim.

**#4037:** Farklı eylemleri ayrı tutmayı düşündüğün için teşekkürler. Eski kart kararlarıyla uyumunu ayrıca değerlendirelim.

**#4040:** Gönderilmeyen isteğin sayılmasını fark ettiğin için sağ ol. Kota ve izin sınırını ayrı doğrulayalım.

**#4041:** Okuma hatasında raporun kaybolduğunu yakaladığın için teşekkürler. Düzeltme ile rapor kalıyor ve doğrulanamayan bilgi belirsiz gösteriliyor.

**#4049:** Çelişkili kanıta dikkat ettiğin için teşekkürler. Beceri kabul eşiğini ayrı inceleyelim.

**#4054:** C# adını korumayı düşündüğün için sağ ol. Çıktı biçimi sınırına dokunduğu için ayrı değerlendirelim.

**#4060:** Dil adlarını ayırt etmeye dikkat ettiğin için teşekkürler. Kayıtlı retlerle uyumu ayrıca doğrulayalım.

**#4065:** Dosya adıyla başlık çakışmasını yakaladığın için sağ ol. Okuyucu ve yerel bağlantı sıralaması artık aynı notu buluyor.

**#4069:** PowerShell ayrıntısını bildirdiğin için teşekkürler. Yazma korumasına dokunduğu için ayrı güvenlik incelemesine bıraktım.

**#4070:** Panelin bozuk kayıt davranışını düşündüğün için sağ ol. Normal kullanımdaki kayıt örneğiyle daha dar bir çözümü değerlendirelim.

**#4071:** Ölçüm yaptığın için teşekkürler. Yeni eşleşmenin ertelenmesi nedeniyle bunu ayrı performans değerlendirmesine bıraktım.

**#4077:** Eksi işaretinin ayrımını yakaladığın için sağ ol. Ret ve bilgi doğrulama anahtarlarını beraber inceleyelim.

**#4080:** Başlık harf farkını fark ettiğin için teşekkürler. Denetim ve kaynak eşleştirmesini ayrı inceleyelim.

**#4082:** Türkçe ayrışık harfleri düşündüğün için teşekkürler. Gerçek bir terminal çıktısında yaşandıysa örneğini görmek isterim.

Toplam 121 karar, 44 kabul (42 main, 2 bu dal), 77 bırak.
