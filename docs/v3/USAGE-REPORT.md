# Kullanım raporu: enjekte edilen kaynak sonradan açılıyor mu?

`scripts/evaluate_v3_usage.py` repo içi bir geliştirici aracıdır (#172). Yayın paketine girmez, `beyin.py` komutu değildir. `evaluate_v3*.py` sentetik soru setleriyle "doğru not geliyor mu?" sorusunu ölçer; bu araç gerçek kullanımda "kancanın bağlama koyduğu kaynağı ajan sonradan açıyor mu?" sorusuna bakar.

```
python3 scripts/evaluate_v3_usage.py --vault /vault/yolu            # JSON, son 14 gün
python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --human    # okunur tablo
python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --days 0   # tüm geçmiş
python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --hermes-db ~/.hermes/state.db  # isteğe bağlı Hermes v0.23.5 okuyucusu
```

## Ne okur, ne yazmaz

- Yalnız Claude Code transkriptleri: `~/.claude/projects/<klasör>/*.jsonl` ve alt ajanlar için `<klasör>/<oturum>/subagents/*.jsonl` (`CLAUDE_CONFIG_DIR` tanımlıysa onun altındaki `projects/`). Klasör adı Claude Code'un kuralıyla vault yolundan türetilir: harf ve rakam dışındaki her UTF-16 birimi `-` olur, 200 karakteri aşan adlara Claude Code'un özeti eklenir. Oturumu vault kökü dışında başlattıysanız klasörü `--projects-dir` ile verin.
- Dosyaları satır satır akışla okur; dev transkript belleğe alınmaz. `--days N` dosya değişiklik zamanına göre süzer.
- Salt okunur, ağsız, modelsiz. Vault'a, V3 state dizinine veya başka bir yere hiçbir şey yazmaz.
- Varsayılan çıktı yalnız sayaç ve orandır. Not yolları yalnız `--names` ile basılır; bu çıktıyı paylaşmadan önce kontrol edin.

## Nasıl sayar

- Bağlam yalnız `attachment.type == "hook_additional_context"` kayıtlarından ve `V3 source-backed context` işaretli metinden okunur. Tur bağlamında JSON'un `records[].source` alanları, açılış (companion) bağlamında kancanın kendi bölüm etiketleri (`[<kaynak>]`, `[Related source: ...]`, `[Knowledge map: ...]`, `Latest receipt (<kaynak>; ...`) kullanılır. Not adı serbest metinde aranmaz.
- Bir kaynak, aynı transkriptte enjeksiyondan **sonra** açıldıysa "açıldı" sayılır. İki sınır birlikte verilir:
  - `opened_read_grep` ve `rate_read_grep`: `Read` ile ya da yolu o dosya olan `Grep` ile açılan önerilerin sayısı ve oranı (alt sınır).
  - `opened_with_shell` ve `rate_with_shell`: bunlara ek olarak Bash/PowerShell komutunda adı geçen önerilerin sayısı ve oranı. Tanınan içerik okuma girişimleri ayrı `note-read` sütununa girer. Yazma gibi görünen komutlar (`git add/commit/mv/rm/stash...`, `sed -i`, `cp/mv/rm/tee`, `Set-Content`/`Out-File`, dosyaya yönlendirme, Python yazma çağrıları) elenir. Komutta geçmek okunduğunu kanıtlamaz.
- Ayrı `note-read` sütunu: aynı transkriptte enjeksiyondan sonra bu kasanın `beyin.py` başlatıcısına yapılan doğrudan bir içerik okuma girişimini sayar (ör. `python3 ./beyin.py note-read "notes/örnek not.md"` veya `py -3 .\beyin.py note-read notes/örnek.md`). Kabuk zincirleri, değişkenler, `~` ile başlayan başlatıcı yolları, komut dosyasının içi, başka kasanın başlatıcısı ve yalnız hash isteyen `--sha-only` bu sayaca girmez. Göreli başlatıcı için transkriptte çalışma dizini gerekir; POSIX kasa yolu harf büyüklüğüyle eşleşmelidir. Başlatıcı seçenekleriyle (ör. komuttan önce `--json`) yazılan çağrılar tanınmaz. Bu sayaç yalnız tanınan doğrudan, değişkensiz komut biçimlerinin alt sınırıdır; saha çalışmasının toplam `note-read` sayısını yeniden üretmez. Araç sonucuna bakılmaz: dosya bulunmamış veya okuma başarısız olmuş olabilir.
  - `attempted_note_read` ve `rate_note_read_attempt`: enjeksiyondan sonra en az bir tanınan girişim yapılan önerilerin sayısı ve oranı. Her öneri bu sütunda en fazla bir kez sayılır.
  - `note_read_attempts`: ana oturum veya alt ajan kapsamındaki tüm tanınan çağrıların sayısı. Tekrarlanan ve enjeksiyondan önce yapılan çağrılar bu toplama dahildir.
  - `vault_note_opens` ve `unsuggested_opened` içindeki `read_grep` ve `with_shell` alanları, açılış ölçümlerini aynı kurallarla verir. Ayrı çağrılar aynı önerinin birden fazla sütuna girmesine yol açabilir. Sütunları toplayarak benzersiz öneri sayısı hesaplanamaz.
- Kırılımlar: tür (`SessionStart` / `UserPromptSubmit`), sıra (1., 2., 3., 4+. kaynak), tam basılan ve kırpılan companion dosyaları ayrı satırda, bilgi haritası ve son receipt ayrı satırda.
- Oturum içi tekrar (`repeated_sources`): gerçek kullanıcı mesajlarında (`UserPromptSubmit`) enjekte edilen sıralı kaynakların (`suggested`) kaçının yolu, aynı transkriptte daha önceki bir mesaj bağlamında zaten verilmişti (`repeated`, `rate_repeated`).
  - Açılış bağlamı ve son receipt hesaba katılmaz. Sentetik turun kaynakları paydaya girmez, ama sonraki gerçek mesajda yeniden gelirse tekrar sayılır. Claude Code sıkıştırmasından (`isCompactSummary` kaydı) sonra sayım sıfırdan başlar; Hermes sıkıştırmayı bildirmediği için orada sıfırlanmaz. Hermes sayısı ve `--names` listesi (`names.repeated`) yalnız JSON'dadır.
  - Rapor yalnız yola bakar; [`--context-dedupe`](PREFERENCES.md) ise notun değişmiş halini ve henüz verilmemiş bölümünü yine gönderir. Bu yüzden oran, ayar kapalıyken ayarın tutabileceği kaynaklar için üst sınırdır. Ayar açıkken yalnız geriye kalan tekrarı gösterir.
- Sentetik turlar kancanın kendi sınıflayıcısıyla (`beyin_v3_hook.is_synthetic_prompt`, kopya değil import) ayrılır ve ana oranlara karışmaz. Alt ajan transkriptleri ayrı bölümde sayılır.
  Claude Desktop'ta sesli görüşme notunun ve araya giren düzgün biçimli durum notlarının ardından gelen konuşma metni kullanıcı istemi olarak değerlendirilir.
- Transkript biçimi belgelenmemiştir ve sürümle değişebilir. Tanınmayan kayıtlar atlanır ve `skipped` altında sayılır; sayı büyükse rapora güvenmeden önce biçimi kontrol edin.

## Yorumlama sınırı

"Açılmadı", "işe yaramadı" demek değildir: önizleme yetmiş olabilir. Rapor arama kalitesine ve gürültüye işaret eder, başarı oranı değildir. Varsayılan olarak yalnız Claude Code transkriptleri okunur; Codex, Antigravity, OpenCode ve OMP oturumları sayılmaz. İsteğe bağlı `--hermes-db` verildiğinde Hermes Agent `v0.23.5` (`schema_version = 33`) `state.db` dosyasının (ve varsa `-wal` dosyasının) geçici bir kopyası okunur; asıl veritabanı SQLite ile hiç açılmaz, yanına `-wal`/`-shm` dosyası oluşmaz ve kopya rapor bitince silinir. Kopya alınırken Hermes yazarsa (iki dosyanın kimliği, boyutu, değişim zamanı ya da başlığı değişirse) veya kopya SQLite `quick_check` denetiminden geçmezse kopya atılır ve yeniden alınır; üç denemede tutarlı kopya alınamazsa Hermes bölümü `"unavailable"` (`unstable_snapshot`) döner. İki dosya birlikte 1 GiB'ı aşarsa kopyalanmaz, bölüm `"skipped"` (`too_large`) döner. Yalnız bu kasanın oturumları sayılır. Bir oturum için ilk uyan kural karar verir: (1) kayıtlı çalışma klasörü varsa, bu makinede var olan mutlak bir klasör olmalı ve gerçek yolu kasanın kendisi ya da altında olmalı (dosya kimliğiyle karşılaştırılır; büyük/küçük harf iki ayrı klasörü birleştirmez, kasadan dışarı giden symlink dışarıda sayılır, göreli ya da çözülemeyen klasör dışarıdadır); (2) çalışma klasörü yoksa ve bu kasanın Beyin eklentisi oturuma hizmet ettiyse (`hermes-turns.json`, son 7 gün, en çok 200 oturum; Telegram gibi kanal oturumları çalışma klasörsüz kaydedilir) içeride; (3) ikisi de yoksa üst oturumun sonucu; (4) yoksa dışarıda. Oturumun kendi klasörü en güçlü kanıttır: başka bir kasanın klasöründe başlatılan alt ajan orada çalışır. Dışarıdaki oturumlar ne sayımlara ne `--names` listesine girer; yalnız `sessions_outside_vault` sayısında görünür. Kaynak adı tanınan Hermes platformu değilse `other` yazılır. Sonuç Claude sayımlarına karıştırılmadan ayrı `hermes` bölümünde raporlanır ve bilinmeyen/eksik şemada oran üretmeden `"unsupported"` (`desteklenmiyor`) döner.
