---
name: beyin-wrapped
description: Kasa ve AI IDE verilerinden Spotify Wrapped tarzında, PC ve mobil uyumlu Avenox tasarımlı özet hikâyesi ve paylaşılabilir video/PNG üretir. Tetik - "beyin wrapped", "beyin-wrapped", "yıllık özet", "aylık özet", "haftalık özet", "wrapped yap". Kullanma - tek not arama (beyin), sağlık kontrolü (beyin-doktor).
---

# Beyin Wrapped

Kasadan (`receipts/`, `Last-Session.md`, `Kurallar.md`, notlar) ve yerel AI IDE günlüklerinden (`Antigravity`, `Claude Code`, `Codex`, `OpenCode`, `Oh My Pi`, `Kiro`, `Hermes`, `Cursor`, `Windsurf`) gizliliğe saygılı veriyi çıkarır; tam ekran PC/mobil HTML hikâye, PNG ve video çıktısı üretir.

## Akış (3 adım)

1. **Veriyi çıkar (`--out` + `--render-html`):**
   - Windows: `py -3 .agents/skills/beyin-wrapped/extract_stats.py --vault . --days 365 --out .beyin-note-write/wrapped.json --render-html beyin-wrapped.html`
   - macOS/Linux: `python3 .agents/skills/beyin-wrapped/extract_stats.py --vault . --days 365 --out .beyin-note-write/wrapped.json --render-html beyin-wrapped.html`
   - Haftalık/aylık için `--days 7` veya `--days 30` kullan.
   - Betik `visibility: private` ve `Arşiv/` dosyalarını dışlar; gerçek girdi/çıktı/cache tokenlarını (`K`/`M`/`B`), IDE logolarını (`assets/logos/*.svg`) ve WebP arka planları (`assets/bg/*.webp`) gömer.

2. **Ajan yorumunu ve modülleri ayarla (isteğe bağlı):**
   - `wrapped.json` içinde `narrative.token_comment` (token hacmine ve cache oranına göre kısa yorum) ve `meta.modules` (`cover`, `tokens`, `themes`, `daily`, `journey`, `ai_stack`, `poster`) alanları bulunur.
   - `meta.low_data == true` ise sahte sayı veya övgü uydurma; mevcut veriyi dürüstçe özetle.

3. **Teslim et (`--serve` opsiyonel):**
   - Kullanıcı telefondan veya tarayıcıdan izlemek isterse `--serve` ekle (`0.0.0.0` üzerinde yayınlar; `LOCAL_URL`, `LAN_URL` ve `FILE_PATH` basar).
   - Her zaman oluşan HTML dosyasının **tam dosya yolunu ve tıklanabilir `file://` bağlantısını** ver. Kullanıcı son sahneden emojisi olmayan özet metniyle X'te paylaşabilir, PNG veya 8 saniyelik animasyonlu video indirebilir.
