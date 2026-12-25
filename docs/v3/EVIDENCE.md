# Seçilen kanıtın taşınması

Arama kodunu değiştiren katkıcılar için. Amaç: hafıza, yalnız ajana gerçekten verilen metni hatırlasın.

## Bağlam nesnesi

`PackedContext` (`beyin_v3.py`) JSON'a yazılmayan attribute'lar taşır:

- `sources`: kırpılmamış dar pasajlar.
- `wider` ve `extensions`: bütçe kalırsa kullanılacak geniş görünümler. Biri ya bütün sığar ya da kullanılmaz ve başka
  kaynağın yerini almaz.
- `evidence`: her kaynağın kimliği, SHA-256 ve revizyonu, geldiği kanal ve gösterilen aralıklar.

Aralıklar Markdown baytlarına değil `record.text` karakterlerine göredir. Zarfı yeniden paketleyen veya kayıt süzen kod bu
attribute'ları kalan kayıtlar için korumalıdır; `render_context` ve `beyin_v3_dedupe.py` bunu yapar.

## Seçim kuralları

- Kesin (strict) aramada pasaj aynı notun bölümüne veya tamamına genişleyebilir. Aylık sohbet izi (`chat_trace`)
  genişletilmez, çünkü ilgisiz oturumların özetlerini bir arada tutar.
- Gevşek aramadan gelen uzun notta en çok 2.800 karakterlik açılış ile eşleşen pasajın 500 karakterlik penceresi
  birlikte korunur.
- Otomatik [Jev](JEV.md) kartında seçilen her pasaj temsil edilir; başlık ve `[…]` işaretleri dahil sınır 600
  karakterdir. `context --jev` için sınır 800 karakterdir.

## Devam eden konu

"Bunu detaylandır" gibi bir devamda `beyin_v3_continuity.py` önceki turun kaynaklarını kullanır:

- Durum klasöründeki `topic-refs/` dosyası yalnız kimlik, revizyon, hash, proje, zaman ve `[başlangıç, bitiş)` aralıklarını
  tutar. Not metni ve istem yazılmaz. En çok 3 kaynak, 20 dakika; belirsiz bir devam süreyi uzatmaz.
- Her turda görünürlük, güven, proje, durum, emeklilik ve hash yeniden denetlenir. Kaynak değiştiyse eski aralık
  kullanılmaz.
- İstekte önceki konuda, gösterilen metinde ve genel komut sözcüklerinde geçmeyen yeni bir terim varsa yerel arama sonucu
  korunur. Baştan sona yalnız önceki nesneye gönderme yapan kısa istek bunun dışındadır.
- Doğrulanamayan veya bozuk dosya yerel arama sonucuna düşer; pasajın yeri tahmin edilmez.

Testler: `v3_continuity_evidence_test.py`, `v3_dedupe_evidence_test.py`, `v3_jev_evidence_test.py`,
`v3_jev_evidence_integration_test.py`.
