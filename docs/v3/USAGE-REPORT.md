# Kullanım raporu: enjekte edilen kaynak sonradan açılıyor mu?

`scripts/evaluate_v3_usage.py`, kancanın bağlama koyduğu notu ajanın sonradan açıp açmadığını Claude Code transkriptlerinden sayar. Depodaki bir geliştirici aracıdır: yayın paketine girmez, `beyin.py` komutu değildir.

| Komut | Ne yapar |
| --- | --- |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu` | JSON, son 14 gün |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --human` | Okunur tablo |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --days 0` | Tüm geçmiş |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --names` | Not yollarını da yazar |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --hermes-db ~/.hermes/state.db` | Hermes oturumlarını da sayar |

Varsayılan çıktı yalnız sayaç ve orandır. `--names` çıktısını paylaşmadan önce kontrol et.

## Ne okur, ne yazmaz

- `~/.claude/projects/<klasör>/*.jsonl` ve alt ajanlar için `<klasör>/<oturum>/subagents/*.jsonl` dosyalarını okur. `CLAUDE_CONFIG_DIR` tanımlıysa onun altındaki `projects/` kullanılır. Klasör vault yolundan bulunur; oturumu vault kökü dışında başlattıysan `--projects-dir` ile ver.
- `--days N` transkripti dosyanın değişiklik zamanına, Hermes oturumunu bitiş (yoksa başlangıç) zamanına göre süzer.
- Ağ ve model kullanmaz; vault'a, state dizinine veya transkriptlere yazmaz.
- Codex, Antigravity, OpenCode ve OMP oturumları sayılmaz.

## Nasıl sayar

Bağlam yalnız `V3 source-backed context` işaretli kanca kayıtlarından okunur; not adı serbest metinde aranmaz. Kaynak, aynı transkriptte enjeksiyondan **sonra** açıldıysa sayılır:

| Alan | Ne sayar |
|---|---|
| `suggested` | Önerilen kaynak |
| `opened_read_grep`, `rate_read_grep` | `Read` ile veya yolu o dosya olan `Grep` ile açılan (alt sınır) |
| `opened_with_shell`, `rate_with_shell` | Bunlara ek olarak adı Bash/PowerShell komutunda geçen (üst sınır; komutta geçmek okunduğunu kanıtlamaz) |
| `attempted_note_read`, `rate_note_read_attempt` | Bu kasanın `beyin.py note-read` komutuyla okunmaya çalışılan |

- `git add`, `sed -i`, `cp` veya dosyaya yönlendirme gibi yazma sayılan komutlar elenir ve `shell_commands_write_excluded` altında sayılır.
- `note-read` yalnız doğrudan ve değişkensiz komutlarda tanınır, ör. `python3 ./beyin.py note-read "notes/örnek not.md"`. Kabuk zincirleri, değişkenler, `--sha-only` ve komuttan önce yazılan seçenekler (`beyin.py --json note-read ...`) tanınmaz; bunlar sayıya girmez. Araç sonucuna bakılmaz; sayılan okuma başarısız olmuş olabilir.
- `note_read_attempts`, tekrarlar ve enjeksiyondan önceki çağrılar dahil tanınan bütün `note-read` çağrılarıdır.
- Bir öneri birden çok sütuna girebilir; sütunları toplayarak benzersiz öneri sayısı bulma.
- `unsuggested_opened`, V3 bağlamı olan transkriptte önerilmeden açılan notlardır. Ajanın iş gereği açtığı dosyalar da buraya düşer.
- `ranked` tür (`SessionStart`, `UserPromptSubmit`) ve sıraya göre kırılır. Tam ve kırpılmış companion dosyaları, bilgi haritası ve son receipt ayrı satırlardadır.
- Otomatik üretilen turlar `synthetic_turns`, alt ajan transkriptleri `subagent` bölümündedir; ana oranlara karışmaz.
- Transkript biçimi belgelenmemiştir ve sürümle değişebilir. Tanınmayan kayıtlar `skipped` altında sayılır; sayı büyükse rapora güvenme.

## Hermes oturumları

`--hermes-db` yalnız Hermes Agent `v0.23.5` veritabanını (`schema_version = 33`) okur. Sonuç ayrı `hermes` bölümündedir.

- Asıl veritabanı SQLite ile açılmaz. `state.db` ve varsa `-wal` dosyasının geçici kopyası okunur, rapor bitince silinir.
- Yalnız bu kasanın oturumları sayılır, diğerleri yalnız `sessions_outside_vault` sayısında görünür. İlk uyan kural geçerlidir:
  1. Kayıtlı çalışma klasörü varsa, bu makinede kasanın kendisi veya altı olmalı.
  2. Klasör yoksa (ör. Telegram oturumu), bu kasanın Beyin eklentisi oturuma son 7 günde hizmet etmiş olmalı (en çok 200 oturum tutulur).
  3. İkisi de yoksa üst oturumun sonucu geçerlidir; o da yoksa oturum dışarıdadır.

| `status` | Anlamı |
|---|---|
| `ok` | Sayıldı |
| `unsupported` | Dosya yok, okunamıyor veya şema farklı; oran üretilmez |
| `unavailable` (`unstable_snapshot`) | Üç denemede tutarlı kopya alınamadı, Hermes o sırada yazıyor olabilir |
| `skipped` (`too_large`) | İki dosya birlikte 1 GiB'ı aşıyor |

## Yorumlama sınırı

"Açılmadı", "işe yaramadı" demek değildir: önizleme yetmiş olabilir. Rapor arama kalitesine ve gürültüye işaret eder, başarı oranı değildir.
