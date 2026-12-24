# Cursor (henüz desteklenmiyor)

Beyin'in Cursor için bir bağlantısı yok ([#1071](https://github.com/avenoxai/avenoxbeyin/issues/1071)).
Bu sayfa bugün bilineni ve küçük, güvenli ilk adımı yazar. Gerçek bir Cursor kurulumunda hiçbir şey denenmedi.
Cursor'un resmi belgeleri de bu sayfa hazırlanırken açılamadı; bu yüzden burada Cursor'un davranışı hakkında
bir iddia yoktur.

## Ölçülen (3.32.0, Linux, sentetik kasa, Cursor olmadan)

- `python3 beyin.py context "konu"` istemci adı verilmeden çalışır ve kaynağı dosya yoluyla döndürür.
  Kasa klasöründe açılan herhangi bir terminalde kullanılabilir; Windows'ta `py -3` yaz.
- `context`, `receipt`, `hook` ve `bridge` komutları `--harness cursor` değerini reddeder. `receipt` istemci
  adı olmadan da çalışmaz. Cursor'da yapılan işi başka bir istemcinin adıyla kaydetme: kayıt yanlış istemciye
  yazılır.
- Kurucu Cursor'a özel dosya yazmaz. Kasada `AGENTS.md`, `CLAUDE.md`, `.agents/skills/` ve
  `.claude/settings.local.json` bulunur. Son dosyadaki kancalar `--harness claude` ile kayıtlıdır.

## Bilinmeyen

1. Cursor bu dosyalardan hangilerini kendiliğinden okuyor?
2. Cursor `.claude/settings.local.json` içindeki kancaları çalıştırıyor mu? Çalıştırıyorsa Cursor oturumları
   Claude Code adıyla kaydedilebilir.
3. Kancanın döndürdüğü bağlam modele gerçekten ulaşıyor mu, hangi olayda?

## İlk adım

Kod yazmadan önce tek bir gözlem yeter. Gerçek notlarını kullanma:

1. Boş bir klasöre Beyin kur ve içine uydurma bir not koy.
2. Klasörü Cursor'da aç. Cursor sürümünü ve işletim sistemini yaz.
3. `AGENTS.md` dosyasının Beyin bloğunun dışına uydurma bir sözcük ekle. Yeni sohbette, dosya açtırmadan
   sözcüğü sor.
4. Sohbeti kapat, `python3 beyin.py doctor` çalıştır ve Claude Code hiç açılmadığı halde `claude` adıyla olay
   görünüp görünmediğine bak.
5. Sonuçları, not içeriği olmadan #1071'e yaz.

Sonuç uygunsa ilk kod değişikliği yalnız `context` ve `receipt` için `cursor` adını tanımak olur; kanca, köprü
ve `.cursor/` dosyası eklemez. Bu değişiklikte önceki sürüme dönüş de sınanmalıdır, çünkü eski sürümler `cursor`
adını tanımaz.
