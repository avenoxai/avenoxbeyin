# Kullanım raporu: enjekte edilen kaynak sonradan açılıyor mu?

`scripts/evaluate_v3_usage.py`, kancanın bağlama koyduğu notu ajanın sonradan açıp açmadığını Claude Code transkriptlerinden sayar. Depodaki bir geliştirici aracıdır: yayın paketine girmez, `beyin.py` komutu değildir.

| Komut | Ne yapar |
| --- | --- |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu` | JSON, son 14 gün |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --human` | Okunur tablo |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --days 0` | Tüm geçmiş |
| `python3 scripts/evaluate_v3_usage.py --vault /vault/yolu --names` | Not yollarını da yazar |

Varsayılan çıktı yalnız sayaç ve orandır. `--names` çıktısını paylaşmadan önce kontrol et.

## Ne okur, ne yazmaz

- `~/.claude/projects/<klasör>/*.jsonl` ve alt ajanlar için `<klasör>/<oturum>/subagents/*.jsonl` dosyalarını okur. `CLAUDE_CONFIG_DIR` tanımlıysa onun altındaki `projects/` kullanılır. Klasör vault yolundan bulunur; oturumu vault kökü dışında başlattıysan `--projects-dir` ile ver.
- Ağ ve model kullanmaz; vault'a, state dizinine veya transkriptlere yazmaz.
- Codex, Antigravity, OpenCode ve OMP oturumları sayılmaz.

## Nasıl sayar

Bağlam yalnız `V3 source-backed context` işaretli kanca kayıtlarından okunur; not adı serbest metinde aranmaz. Kaynak, aynı transkriptte enjeksiyondan **sonra** açıldıysa sayılır:

| Alan | Ne sayar |
|---|---|
| `suggested` | Önerilen kaynak |
| `opened_read_grep`, `rate_read_grep` | `Read` ile veya yolu o dosya olan `Grep` ile açılan (alt sınır) |
| `opened_with_shell`, `rate_with_shell` | Bunlara ek olarak adı Bash/PowerShell komutunda geçen (üst sınır; komutta geçmek okunduğunu kanıtlamaz) |
