# Komut rehberi

[İlk kurulum](../../README.md#kurulum) · [Günlük komutlar](KOMUTLAR.md) · [Güncelleme](UPDATE.md)

Komutları kurulu not klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz. Örnekleri boş bir deneme kasasında sırayla uygula. JSON dosyalarını aynı klasöre UTF-8 olarak kaydet.

Arama sonucunu bir betikte okuyacaksan `--json` ekle. `abstained: true` görürsen arama sonuç döndürmedi.

## Arama: `context`

`toplanti.json` dosyasını oluştur.

```json
{"source": "knowledge/toplanti.md", "text": "# Toplantı\n\nLansman sorumlusu Deniz.", "metadata": {"project": "demo"}}
```

```sh
python3 beyin.py note-create --file toplanti.json
python3 beyin.py context "lansman sorumlusu" --project demo --limit 5
python3 beyin.py context "lansman sorumlusu" --list
```

İlk aramada Deniz ve `knowledge/toplanti.md` görünmeli. `note-create` yeni notu aramaya ekler. Aynı yolda dosya varsa üzerine yazmaz.

- Sonuç boşsa [notun aranıp aranmadığını kontrol et](KOMUTLAR.md#bir-not-bulunamıyorsa). `--project` ile aramayı tek projeyle sınırlarsın.
- `--list` kısa bir liste verir. `--no-sync` son indeksi kullanır ve yeni notu kaçırabilir.

<a id="receipt"></a>

## İş kaydı: `receipt`

```sh
python3 beyin.py receipt --event-id toplanti-notu --summary "Toplantı notu yazıldı." --ref knowledge/toplanti.md --harness claude
```

`--ref` var olan bir dosyayı göstermeli. Her yeni iş için farklı bir `--event-id` kullan.

Kayıt `receipts/` altına bir Markdown dosyası olarak yazılır. `evidence` alanı yalnız yazım gözlemini anlatır, işin doğru yapıldığını göstermez.

## Son işler: `recap`

```sh
python3 beyin.py recap --human
python3 beyin.py recap --human --days 7
```

`--human` bugünü veya seçtiğin sayıda yerel günü gösterir. Gizli kaynakların özeti gösterilmez. [Makbuz gizliliği](MIGRATION.md#özel-notlara-dayanan-makbuzlar)

### Bir receipt'i unutturmak

`HASH` yerine `receipts/` içindeki dosyanın adını `.md` olmadan yaz.

```sh
python3 beyin.py receipt-forget --hash HASH
```

Yalnız önizlemede doğru kaydı gördüysen sil.

```sh
python3 beyin.py receipt-forget --hash HASH --apply
```

`--apply` kaydı siler ve görünümleri yeniler. Yarıda kalırsa aynı komutu tekrarla.

- `receipts/HASH.forgotten` dosyasını koru ve diğer cihazlara eşitle. Kaydın geri gelmesini önler.
- Başka cihazda eski kaynak duruyorsa komutu orada da uygula. Eski sürümlü cihazı önce güncelle.
- Bu güvenli silme değildir. Metin kendi notlarında, not sürümlerinde, yedeklerde, arşivlerde ve Git geçmişinde kalabilir.

`sync` her çalıştığında `missing_receipt_source` uyarısı veriyorsa dizindeki bir makbuzun dosyası yoktur. Dosyayı yedekten, Git'ten ya da başka cihazdan geri koyarsan uyarı biter. Dosyayı bilerek sildiysen uyarıdaki hash'le yukarıdaki iki komutu çalıştır.

## Görevler ve kayıt geçmişi

İki dosyayı sırasıyla `gorev.json` ve `degisiklik.json` adlarıyla kaydet.

```json
{"source": "tasks/demo-gorev.md", "text": "# Demo\n", "metadata": {"id": "demo-gorev", "status": "active", "owner": "Ada"}}
```

```json
{"id": "demo-gorev", "expected_revision": 1, "changes": {"status": "done"}}
```

```sh
python3 beyin.py task-create --file gorev.json
python3 beyin.py task-update --file degisiklik.json
python3 beyin.py history demo-gorev
```

`revision conflict` görürsen görevi yeniden oku. `expected_revision` için güncel sürüm numarasını kullan. [Görev alanları](MARKDOWN.md#görevler)

## Bekleyen konular: `triage`

```sh
python3 beyin.py triage --human
python3 beyin.py triage --stale-days 30
```

Gelen kutusunu, açık görevleri ve bekleyen konuları gösterir. `partial` veya `unavailable` görürsen sayılar eksik olabilir. [Haftalık özet](README.md#haftalık-özet-triage)

## Benzer ve çelişen notlar: `audit`

```sh
python3 beyin.py audit --human
python3 beyin.py audit knowledge/toplanti.md
```

İlk komut tüm kasaya, ikincisi seçtiğin nota bakar. Bulguları kendin değerlendir. Komut notları değiştirmez.

## Gözlemler: `observation`

Ajanın, kullanıcının bir oturumda gösterdiği eğilimi önce yerelde bekletmesi, ancak kullanıcı onaylarsa nota yazması içindir.

```sh
python3 beyin.py observation add --session OTURUM --type tendency --text "Kısa yanıt sever" --quote "kısa yaz"
python3 beyin.py observation list
```

Komutta `KIMLIK` yerine listedeki `id` değerini, `KOD` yerine `confirm` değerini yaz. Onay not oluşturur. **İki komuttan birini** seç.

```sh
python3 beyin.py observation approve KIMLIK --confirm KOD
```

```sh
python3 beyin.py observation reject KIMLIK --reason "yanlış yorum"
```

Bekleyen gözlem yerel kalır. Onayı geri çekmek için oluşturulan notun üst bilgisine `validity: rejected`, `rejected_reason` ve `rejected_at` yaz ([örnek](MARKDOWN.md#reddedilen-çıkarım-ve-tercih)).

### Oturum kontrol noktası

Yukarıdaki toplantı notuyla devam et. Aşağıdaki örneği `kontrol.json` olarak kaydet. Kart ve açık konular yeni oturumda okunabilir. Özel notlardan bilgi aktarma.

```json
{
  "card": {"label": "Müşteri görüşmesi", "body": "Toplantı notu doğrulandı."},
  "threads": [{"heading": "Aktif İşler", "next_step": "Toplantı notunu gözden geçir."}],
  "learn": [{"candidate": "Kararı kaynak notuna bağla.", "source": "knowledge/toplanti.md"}],
  "receipt": {"event_id": "toplanti-2026-11-21", "summary": "Toplantı notu doğrulandı.", "refs": ["knowledge/toplanti.md"]}
}
```

`OTURUM_KIMLIGI` yerine oturum kimliğini koy. Yer tutucu olduğu gibi kalırsa kimlik verilmemiş sayılır. Önce yazmadan dene.

```sh
python3 beyin.py checkpoint --file kontrol.json --harness claude --session OTURUM_KIMLIGI --dry-run
```

Uygunsa kaydet. Çıkış kodu sıfır olsa bile `status` ve `steps` alanlarına bak.

```sh
python3 beyin.py checkpoint --file kontrol.json --harness claude --session OTURUM_KIMLIGI --json
```

- **Sonuç:** her adımın durumu `steps` altındadır. `partial` bazı adımların, `failed` hiçbirinin tamamlanmadığını söyler. Aynı istek, oturum kimliği ve `event_id` ile tekrar çalıştırabilirsin; yazılmış adımlar ikinci kez yazılmaz.
- **Eksik öge:** `learn` ya da `threads` içindeki bir ögenin alanı eksik ya da yanlışsa öbür ögeler yazılır, adım `needs_attention` olur. `message` hangi öge olduğunu ve beklenen alanları söyler; düzeltip isteği yeniden gönder.
- **Konu düzeltme:** `threads` içinde `{"old": "eski metin", "new": "yeni metin"}` Threads.md'de tek geçen metni değiştirir, boş `new` onu siler. `moved_to_threads`, arşive giden eski kartların Threads.md'ye geçen açık satırlarını sayar.
- **Özel kaynak:** receipt ya da `learn` özel bir notu veya aranmayan bir klasörü kaynak gösteriyorsa ya da kartın ve konunun metni ona `[[bağlantı]]` veriyorsa kart ve Threads yazılmaz (`needs_attention`), çünkü her açılışta düz metin görünürler. O bilgiyi metinden çıkar, kartı o kaynağı içermeyen ayrı bir istekle gönder.

<a id="install-lifecycle-adapters"></a>

## İstemci bağlantılarını kurma

[Kurulumdan](../../SETUP-V3.md) sonra [uygulamana göre izinleri incele](../../README.md#istemciler). Yeni sohbette “Lansman sorumlusu kimdi?” diye sor. Açıkça aratınca not bulunuyor ama kendiliğinden gelmiyorsa bağlantı çalışıyor olsa bile Beyin eşleşmeden emin olmamış olabilir.

## Beceriler

```sh
python3 beyin.py skill-sync
```

- İki kopya farklı değiştiyse hiçbiri ezilmez, `conflicts` altında görünür. Bu, not eşitlemesini durdurmaz.
- `sync` kopyaları yenilemez; bunu kasada açılan oturumun kancaları ve `skill-sync` yapar. O zamana kadar `doctor`, tek yerde düzenlenen beceriyi `skill_copies_behind` altında bilgi olarak gösterir.
- Resmi beceriye kendi kuralını eklemek: [`.agents/skills-local`](UPDATE.md#neler-değişir).

## `doctor` neleri denetler?

`python3 beyin.py doctor --human` ile başla. Betikte ayrıntıları okumak için `python3 beyin.py doctor --json` kullan.

- `skill_conflicts`, `skill_copies_behind`, `skill_unmanaged`: beceri çakışmaları, kopyası eski kalmış beceriler ve beceri olmayan komşu klasörler.
- `state_location`: yerel veritabanının yeri ([State dizinini taşımak](UPDATE.md#state-dizinini-taşımak)).

Tüm komutlar için `python3 beyin.py --help --tum` çalıştır.
