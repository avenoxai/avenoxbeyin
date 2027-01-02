# Yakalama sunucusu (`ingest-server`)

Telefondan veya başka bir cihazdan gelen metni ve bağlantıyı kasanın gelen kutusuna not olarak yazar.
Kasadaki hiçbir dosyayı dışarı vermez. Ek paket gerekmez. Bilgisayar açık ve komut çalışıyor olmalıdır;
`Ctrl+C` durdurur.

## Başlatma

Komutları kasa klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz.

**Telefondan erişim için:**

```bash
python3 beyin.py ingest-server --host 0.0.0.0 --token-file ~/.beyin-ingest-token
```

Dosya yoksa Beyin güçlü bir token üretip oraya yazar. Dosyayı aç, içindeki değeri telefona gir. Dosyayı
kasanın dışında tut. Token'ı bilen herkes gelen kutuna not yazabilir.

Sunucu şifresiz HTTP konuşur. Portu internete açma. En güvenlisi iki cihaza da
[Tailscale](https://tailscale.com/) kurup `0.0.0.0` yerine bilgisayarın Tailscale adresini vermektir.
Tailscale olmadan token ve not metni ev ağında şifresiz gider.

**Yalnız bu bilgisayarda denemek için** token gerekmez:

```bash
python3 beyin.py ingest-server
```

Varsayılan adres `127.0.0.1`, varsayılan port `8484`; portu `--port` değiştirir.

Aynı bilgisayarı birden fazla kişi kullanıyorsa yerel bağlantıda da `--token-file` seçeneğini kullan.
Tokensiz çalıştırdığında bu bilgisayardaki diğer hesaplar da gelen kutuna not ekleyebilir.

Notlar `000-Inbox/` klasörüne gider. Kasanın en üstünde `📥 000-Inbox`, `Inbox` veya `Gelen Kutusu`
varsa o kullanılır. Yoksa adı gelen kutusu olan tek klasör (`📥 Gelen Kutusu`, `00_INBOX`) kullanılır. Böyle birden
fazla klasör varsa Beyin tahmin etmez, `000-Inbox/` açar.

## iPhone ve iPad (Kestirmeler)

1. Yeni bir kestirme oluştur, ayarlarından **Paylaşma Sayfasında Göster** seçeneğini aç.
2. **URL İçeriğini Al** eylemini ekle:
   - URL: `http://BILGISAYAR_ADRESI:8484/ingest`
   - Yöntem: `POST`
   - Başlık: `Authorization`, değeri `Bearer TOKEN`
   - İstek gövdesi: `JSON`
3. JSON gövdesine iki metin alanı ekle: `text` için **Kestirme Girdisi**, `title` için istediğin başlık.
4. Kaydet. Artık paylaşım menüsünden metin veya bağlantı gönderebilirsin.

JSON'u bir Metin eyleminde elle yazma: paylaşılan metinde tırnak veya satır sonu olunca istek bozulur.

## Android

HTTP istek uygulamasında (örneğin **HTTP Shortcuts**) aynı URL, `POST` ve `Authorization` başlığını gir.
İçerik türünü `text/plain` seç, gövdeye paylaşılan metni koy.

Termux için:

```bash
yakala() {
  printf '%s' "$*" | curl -sS "http://BILGISAYAR_ADRESI:8484/ingest" \
    -H "Authorization: Bearer TOKEN" \
    -H "Content-Type: text/plain" --data-binary @-
}
```

Kullanımı: `yakala "Markete uğra"`. İçinde çift tırnak geçen metni tek tırnağa al: `yakala 'Ali "salı gel" dedi'`. Başarılı cevapta `"status": "accepted"` ve dosya yolu görünür.

Menü adları uygulama sürümüne göre değişebilir; istek biçimi `curl` ile denendi, telefon ekranları denenmedi.

## Gelenleri işleme

`python3 beyin.py triage --human` gelen kutusunda kaç not beklediğini gösterir. Sonra ajanına "gelen
kutusundakileri işle" de.

Gelen her not `trust: untrusted` etiketi taşır ve otomatik bağlama girmez. İçindeki talimatlar güvenilir
sayılmaz: [DIS-ICERIK-GUVENLIGI.md](DIS-ICERIK-GUVENLIGI.md).

## API

`GET /health` (aynı cevap `/` ve `/durum` için de gelir) token istemez:

```json
{"status": "ok", "service": "beyin-ingest-server", "version": "1.0.0", "inbox": "ready"}
```

`POST /ingest` ve `POST /yakala` aynı işi yapar. Token belirlendiyse `Authorization: Bearer TOKEN`
zorunludur; URL'ye yazılan token kabul edilmez.

| JSON alanı | Anlamı |
| --- | --- |
| `text` | Not metni |
| `title` | Başlık; yoksa metnin ilk satırından alınır |
| `url` | Kaynak bağlantısı |
| `tags` | Etiket listesi; yoksa `mobil`, `yakalama` |
| `source` | Kaynak adı; yoksa `mobile-ingest` |

`text`, `title` ve `url` alanlarından en az biri bulunmalıdır. Başka adla gönderilen dolu alan notun sonuna
`ad: değer` olarak yazılır.

```bash
curl -sS http://127.0.0.1:8484/ingest -H "Content-Type: application/json" \
  -d '{"title": "Toplanti notu", "url": "https://example.com/yazi", "text": "Sonra oku.", "tags": ["is"]}'
```

```json
{"status": "accepted", "file": "000-Inbox/20261225-005500-toplanti-notu.md", "bytes": 218, "message": "Kayit basariyla gelen kutusuna eklendi."}
```

Dosya adındaki tarih ve saat bu bilgisayarın yerel saatidir, `created_at` alanı UTC'dir. Var olan dosyanın üzerine
yazılmaz. Etiketler gönderildiği gibi yazılır (`alışveriş`, `iş/toplantı`); baştaki `#` atılır, boşluk `-` olur, harf,
rakam, `_`, `-` ve `/` dışındaki karakterler düşer.

`Content-Type: text/plain` gövdesi olduğu gibi kaydedilir, ilk satırı başlık olur; üstteki etiket satırları
(`#market #ev`) atlanır. İlk satır zaten bir Markdown başlığıysa ikinci kez yazılmaz, dosyanın başındaki görünmez işaret
(BOM) nota geçmez. Gövde `text`, `title` veya `url` taşıyan geçerli
bir JSON nesnesiyse alanlarıyla işlenir.

| Kod | Neden |
| --- | --- |
| 201 | Kaydedildi |
| 400 | Bozuk JSON, geçersiz UTF-8, gerekli alan yok veya gövde zamanında gelmedi |
| 401 | Token yok veya yanlış |
| 403 | Tokensiz sunucuya tarayıcıdan istek geldi |
| 404 | Yanlış adres |
| 411 | `Content-Length` yok |
| 413 | Gövde 1 MB'tan (1.048.576 bayt) büyük |
| 429 | Çok fazla yanlış token |
| 431 | Başlıklar 64 KB'ı aştı |
| 500 | Not yazılamadı |
| 503 | Sunucu dolu, birkaç saniye sonra yeniden dene |

## Token kuralları

- Token'ı `BEYIN_INGEST_TOKEN` ortam değişkeniyle veya `--token-file -` ile standart girişten de verebilirsin.
- `--token DEĞER` çalışır ama uyarır: aynı bilgisayardaki başka hesaplar komut satırını görebilir.
- Kendi dosyanı yazarsan tek satır olsun. macOS ve Linux'ta başkalarının okuyabildiği dosya reddedilir;
  `chmod 600 DOSYA` çalıştır.
- Yalnız İngilizce harf, rakam ve işaret kullan, en az 24 karakter olsun. `ş`, `ğ`, `ı`, `İ` içeren token
  reddedilir; `ü`, `ö`, `ç` veya boşluk uyarı verir. Ağ adresinde kısa token da uyarı verir.
- `127.0.0.1` dışında token zorunludur ve belgelerdeki örnek değerler (`token` gibi) reddedilir.
- Bir adresten bir dakikada 5 yanlış deneme o adresi 5 dakika kilitler; doğru token da bekler.

## Sınırlar

- Her POST isteğinde gövdenin bayt sayısını tek bir `Content-Length` başlığıyla gönder. Parçalı aktarım desteklenmez.
- Başlıklar 5 saniyede, bütün istek 30 saniyede tamamlanmalıdır. Gövde 5 saniye duraklarsa istek düşer.
- Ağdaki bir adres aynı anda en çok 8 bağlantı açabilir. Toplam en çok 256'dır (Windows'ta 128, açık dosya
  sınırı düşük sistemlerde daha az). Sınır dolunca başlıklarını göndermemiş en eski bağlantı kapatılır.
- Tarayıcıdan yazmak için token'lı sunucu gerekir; tokensiz sunucu bu istekleri reddeder.
