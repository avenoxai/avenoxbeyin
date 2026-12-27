# Seçilen kanıtın taşınması

Arama kodunu değiştiren katkıcılar için. Amaç: hafıza, yalnız ajana gerçekten verilen metni hatırlasın.

## Bağlam nesnesi

[`PackedContext`](../../template/.claude/scripts/beyin_v3.py) şu bilgileri JSON çıktısının dışında tutar.

- `sources`: kırpılmamış dar pasajlar.
- `wider`: bütçe kalırsa kullanılacak geniş görünümler. Biri ya bütün sığar ya da kullanılmaz ve başka
  kaynağın yerini almaz.
- `evidence`: her kaynağın kimliği, SHA-256 ve revizyonu, geldiği kanal ve gösterilen aralıklar.

Aralıklar `record.text` içindeki karakterleri sayar. Bağlamı yeniden oluştururken veya notları elerken
kalan kaynakların bu bilgilerini koru. `render_context` işlevinde ve `beyin_v3_dedupe.py` dosyasında örneklerini bulabilirsin.

## Devam eden konu

"Bunu detaylandır" gibi bir devamda `beyin_v3_continuity.py` önceki turun kaynaklarını kullanır:

- Durum klasöründeki `topic-refs/` dosyası yalnız kimlik, revizyon, hash, proje, zaman ve `[başlangıç, bitiş)` aralıklarını
  tutar. Not metni ve istem yazılmaz. En çok 3 kaynak, 20 dakika; belirsiz bir devam süreyi uzatmaz.
- Her turda görünürlük, güven, proje, durum, emeklilik ve hash yeniden denetlenir. Kaynak değiştiyse eski aralık
  kullanılmaz.
- Doğrulanamayan veya bozuk dosya yerel arama sonucuna düşer; pasajın yeri tahmin edilmez.

Testler: `v3_continuity_evidence_test.py`, `v3_dedupe_evidence_test.py`, `v3_jev_evidence_test.py`,
`v3_jev_evidence_integration_test.py`.
