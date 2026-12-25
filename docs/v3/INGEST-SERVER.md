# Mobil ve Harici Yakalama Sunucusu (`ingest-server`)

İkinci beyin masaüstü başında kısayollar, CLI ve hook mekanizmalarıyla çok hızlı çalışır. Ancak masadan kalktığınızda yolda, mobilde (iOS / Android) veya harici bir cihazda aklınıza gelen bir fikri, okuduğunuz bir makaleyi veya tweet'i anında kasaya göndermek istediğinizde `beyin.py ingest-server` devreye girer.

Bu sunucu, **yerel-first ve mutlak mahremiyet** prensipleriyle tasarlanmıştır:
- **Tek yönlü (Append-only):** Dışarıdan gelen veriler doğrudan `000-Inbox/` (veya mevcut inbox) klasörüne zaman damgalı Markdown dosyaları olarak yazılır. Vault'un en üstünde adı gelen kutusu olan tek bir klasör varsa (`📥 Gelen Kutusu`, `00_INBOX`) o kullanılır; birden fazlaysa tahmin edilmez, `000-Inbox/` açılır.
- **Sıfır veri sızıntısı:** Sunucu kasa içindeki hiçbir dosyayı HTTP üzerinden dışarıya servis etmez. Yalnızca sağlık yoklaması (`GET /health`) ve veri alımı (`POST /ingest` veya `POST /yakala`) açıktır.
- **Sıfır ek bağımlılık:** Python standart kütüphanesiyle (`http.server`) çalışır; pip veya ek paket gerektirmez.
- **Sertleştirilmiş güvenlik:** Zamanlama saldırılarına karşı sabit zamanlı (`hmac.compare_digest`) token doğrulaması, 1MB üst sınır, frontmatter enjeksiyon koruması ve güven etiketiyle çalışır: gelen her not `trust: untrusted` ve `untrusted: true` taşır, Beyin bu notları otomatik bağlama koymaz.

---

## 1. Sunucuyu Başlatma

### Yerel Test (Sadece bu bilgisayar)
```bash
python3 beyin.py ingest-server --port 8484
# Windows:
py -3 beyin.py ingest-server --port 8484
```

### Ev Ağı veya Tailscale Üzerinden Erişim (Token Korumalı)
Telefonunuzdan veya harici cihazınızdan erişmek için yerel ağ arayüzüne bağlayın ve token'ı bir dosyadan verin. Dosya yoksa Beyin onu rastgele, güçlü bir token ile oluşturur ve yalnız sizin hesabınızın okuyabileceği izinle (`600`) kaydeder:
```bash
python3 beyin.py ingest-server --host 0.0.0.0 --port 8484 --token-file ~/.beyin-ingest-token
cat ~/.beyin-ingest-token   # telefona girilecek değer
```
- Token dosyasını kasanın dışında tutun; kasa eşitlenen veya paylaşılan bir klasör olabilir.
- Kendi dosyanızı kullanırsanız tek satırlık token yazın ve `chmod 600` ile yalnız size açın; macOS ve Linux'ta başka hesapların okuyabildiği dosya reddedilir.
- Token ortam değişkeniyle de verilebilir: `BEYIN_INGEST_TOKEN`. `--token-file -` token'ı standart girişten tek satır olarak okur.
- `--token <değer>` eski kurulumlar bozulmasın diye çalışmaya devam eder, ama sunucu açılışta bir kez uyarır: komut satırı aynı bilgisayardaki diğer hesaplara süreç listesinde görünür. Uyarı token'ı yazmaz. Bir launchd, systemd veya Görev Zamanlayıcı kaydında, takma adda ya da betikte `--token <değer>` varsa onu `--token-file <dosya>` ya da `BEYIN_INGEST_TOKEN` ile değiştirin.
- `ş`, `ğ`, `ı`, `İ` gibi harflerin tek baytlık bir karşılığı yoktur: tarayıcı, Python ve Android istemcileri bunları başlıkta gönderemez ve böyle bir token 3.25.0'da hiçbir istemciden doğrulanmıyordu. Satır sonu da başlığı bitirir. Bu karakterleri içeren token açılışta reddedilir. `ü`, `ö`, `ç` ve şapkalı harfler çalışır: tarayıcı ve Python istemcileri bunları tek bayt, curl ve Termux UTF-8 olarak gönderir, sunucu ikisini de kabul eder. Bazı Android uygulamaları (OkHttp) bu harfleri gönderemez, bu yüzden sunucu açılışta uyarır. Sekme gibi kontrol karakterleri de uyarıyla çalışır. Boşluklu token çalışır ama uyarı verir; bazı telefon istemcileri başlıktaki boşluğu kırpar. En sorunsuzu yalnız ASCII harf, rakam ve işaretlerden oluşan bir token'dır; `--token-file` böyle bir token üretir.
- Yerel ağ modunda belgelerdeki örnek değerler reddedilir; büyük-küçük harf, ayraç ya da Türkçe harf farkıyla yazılmış halleri ve tek başına `token` ya da `<token>` da. 24 karakterden kısa veya az çeşitli bir token çalışır ama açılışta uyarı verir; en az 24 karakterlik rastgele bir token önerilir. Kendiniz üretmek isterseniz: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- Aynı adresten bir dakika içinde 5 hatalı token denemesi o adresi 5 dakika kilitler (HTTP 429); bu sürede doğru token da beklemek zorundadır.

> [!TIP]
> **Güvenli Ağ Önerisi (Tailscale / WireGuard):** Sunucu portunu doğrudan genel internete (modem port yönlendirmesiyle) açmak yerine ücretsiz bir mesh VPN olan [Tailscale](https://tailscale.com/) kullanmanız önerilir. Bu sayede yalnızca sizin cihazlarınız (telefonunuz ve bilgisayarınız) şifreli bir tünel üzerinden haberleşir. Sunucu düz HTTP konuşur: ev Wi-Fi'ında Tailscale olmadan token ve not metni ağdaki diğer cihazlara şifresiz gider.

---

## 2. API Uç Noktaları

### `GET /health`
Sunucunun ayakta olup olmadığını kontrol eder.
```json
{
  "status": "ok",
  "service": "beyin-ingest-server",
  "version": "1.0.0",
  "inbox": "ready"
}
```

### `POST /ingest` veya `POST /yakala`
Gelen kutusuna yeni bir not fırlatır.

**İstek Başlıkları (Headers):**
- `Content-Type: application/json`
- `Authorization: Bearer <token>` *(Eğer token belirlenmişse)*

`application/json` ile gönderilen bozuk JSON ve geçersiz UTF-8 gövdeleri HTTP 400 ile reddedilir; gelen kutusuna dosya yazılmaz. Düz metin göndermek için `Content-Type: text/plain` kullanın. Gövdenin başındaki UTF-8 BOM (Not Defteri ya da PowerShell 5 ile kaydedilen dosya) nota yazılmaz.

**Örnek JSON Gövdesi:**
```json
{
  "title": "Dağıtık Sistemlerde SQLite Kilitleri",
  "url": "https://example.com/sqlite-locking",
  "text": "WAL modunda dahi Windows üzerinde açık handle'lar silme işlemlerini kilitliyor.",
  "tags": ["sqlite", "mimari", "mobil"]
}
```

**Başarılı Cevap (HTTP 201 Created):**
```json
{
  "status": "accepted",
  "file": "000-Inbox/20261012-073000-dagitik-sistemlerde-sqlite-kilitleri.md",
  "bytes": 284,
  "message": "Kayit basariyla gelen kutusuna eklendi."
}
```

Etiketler gönderildiği gibi yazılır (`alışveriş`, `iş/toplantı`); baştaki `#` atılır, boşluk `-` olur, harf, rakam, `_`, `-` ve `/` dışındaki karakterler düşer. Dosya adının başındaki tarih ve saat bu bilgisayarın yerel saatidir; `created_at` alanı UTC olarak kalır.

Düz metin (raw text) gönderildiğinde de otomatik olarak ayrıştırılıp ilk satırı başlık yapılarak gelen kutusuna kaydedilir. Üstte yalnız etiketlerden oluşan satırlar (`#market #ev`) varsa başlık onların altındaki ilk satırdan alınır; o satır zaten bir Markdown başlığıysa ikinci kez yazılmaz.
Düz metin olarak gönderilen sayılar, diziler, mantıksal değerler ve tırnaklı alıntılar JSON sözdizimine uysalar da düz metin olarak kaydedilir. Python’un çözümleyebildiği JSON nesneleri `text/plain` başlığıyla da başlık, metin ve diğer alanlarıyla işlenir. Nesne çözümlemesi başarısız olursa gövde düz metin olarak kaydedilir. `text`, `title` ve `url` alanlarının hiçbiri yoksa `text/plain` gövdesi olduğu gibi kaydedilir, `application/json` isteği HTTP 400 (`missing_fields`) ile reddedilir.

---

## 3. Apple Kestirmeler (iOS Shortcuts) Entegrasyonu

iPhone veya iPad'inizden Safari'de gezinirken veya herhangi bir metni seçtiğinizde tek tıkla ikinci beyninize göndermek için:

1. **Kestirmeler (Shortcuts)** uygulamasını açın ve **+ (Yeni Kestirme)** oluşturun.
2. Sağ alt köşedeki ayar simgesine basıp **"Paylaşma Sayfasında Göster" (Show in Share Sheet)** seçeneğini açın.
3. Şu eylemi ekleyin:
   - **URL İçeriğini Al (Get Contents of URL):**
     - URL: `http://<bilgisayar-tailscale-ip>:8484/ingest`
     - Yöntem: `POST`
     - Başlıklar:
       - `Content-Type`: `application/json`
       - `Authorization`: `Bearer <token-dosyasındaki-değer>`
     - İstek Gövdesi: `JSON`. Altına iki metin alanı ekleyin:
       - `text`: **Kestirme Girdisi** değişkeni
       - `title`: `Mobil Paylaşım`

   JSON'u ayrı bir Metin eyleminde elle yazmayın: paylaşılan metindeki tırnak ya da satır sonu onu bozar ve sunucu notu HTTP 400 ile reddeder. Alanları Kestirmeler kendisi JSON'a çevirir.
4. Kestirmeyi kaydedin. Artık iOS paylaşım menüsünden herhangi bir link veya metni seçip doğrudan kasanıza atabilirsiniz.

---

## 4. Android Entegrasyonu (HTTP Shortcuts / Termux)

- Google Play'den ücretsiz **HTTP Shortcuts** uygulamasını indirerek tek tıkla ana ekranınıza bir yakalama widget'ı ekleyebilirsiniz.
- Ya da Termux üzerinden basit bir alias:
```bash
yakala() {
  curl -X POST "http://100.x.y.z:8484/ingest" \
    -H "Authorization: Bearer <token-dosyasındaki-değer>" \
    -H "Content-Type: text/plain; charset=utf-8" \
    --data-raw "$*"
}
```
Metin düz metin olarak gider; satır sonu, tırnak ve ters bölü içeren notlar da olduğu gibi kaydedilir. Komut satırında böyle bir metni tek tırnak içine alın: `yakala 'Ali "salı gel" dedi'`.

---

## 5. Yakalananları İşleme (Sindirim)

Mobil veya harici cihazlardan toplanan girdiler `000-Inbox/` (veya mevcut inbox) klasöründe birikir. Masanıza döndüğünüzde:
1. `python3 beyin.py triage` çalıştırarak gelen kutusunda kaç kaynak olduğunu ve en eskilerini görün.
2. Ajanınıza `"Gelen kutusundakileri işle"` veya `"beyin-yakala"` diyerek ham kayıtların kalıcı `knowledge/` notlarına ve görevlere dönüştürülmesini sağlayın.

Güvenlik: yerel ağda dinleme bir Bearer token gerektirir; örnek token reddedilir, zayıf token uyarı verir. Token yalnız Authorization başlığıyla kabul edilir, URL sorgusuna yazılmaz; komut satırında verilen token uyarıyla kabul edilir. Hatalı token denemeleri adres başına sınırlanır. Bağlantı başına 5 saniye okuma zaman aşımı uygulanır.

Tokensiz loopback modunda Origin taşıyan tarayıcı yazma istekleri ve cross-site Fetch Metadata reddedilir; yerel CLI yakalamaları çalışır. Tarayıcı CORS erişimi token korumalı mod gerektirir.

Yavaş istemci sınırı: istek satırı ve başlıklar bağlantı açıldıktan sonra 5 saniye içinde, gövde dahil tüm istek 30 saniye içinde tamamlanmalıdır; süreyi aşan bağlantı kapatılır. Açık bağlantı sayısı sınırlıdır: işlemin dosya tanıtıcı sınırına göre en fazla 256 (macOS'un varsayılan 256 sınırında 153, Windows'ta 128), yerel ağdaki tek bir adresten en fazla 8. Sunucu istek satırını ve başlıkları kendi döngüsünde okur, yavaş bir bağlantı bu sırada iş parçacığı tutmaz; başlık bölümü 64 KB'ı aşan istek HTTP 431 alır. Bu makinedeki istemciler aynı loopback adresini paylaştığı için adres sınırı onlara uygulanmaz. Sınır doluyken yeni bağlantı, başlıklarını henüz göndermemiş en eski bağlantının yerini alır; başlıklarını göndermiş bir istek kesilmez. Yerini alacak bağlantı yoksa yeni bağlantı HTTP 503 alır veya kapatılır ve birkaç saniye sonra yeniden denenebilir. Gövdesi okunmadan reddedilen istekte (yanlış token, 1 MB üstü gövde gibi) sunucu yanıttan sonra gelen baytları en çok 2 saniye okuyup atar, saklamaz; böylece istemci bağlantı kopması yerine yanıtı görür. Açık bağlantılar sınırın yarısını aşmışsa bu bekleme yapılmaz, bağlantı hemen kapanır.
