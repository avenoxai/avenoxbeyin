# Not biçimi ve notları güvenle değiştirme

Kasandaki Markdown dosyaları asıl kaynaktır. Beyin bunlardan yerel bir indeks kurar; indeks silinse bile notların
durur. Bu sayfa bir notun başına neler yazabileceğini, bunların ne yaptığını ve notları komutla nasıl güvenle
değiştireceğini anlatır.

Komutlar kasa klasöründe çalışır. Windows'ta `python3` yerine `py -3` yaz. `<<'JSON'` blokları Windows'ta
çalışmaz; JSON'u bir dosyaya kaydedip `--file istek.json` ver.

## Örnek not

`notes/yayin-gunu.md`:

```markdown
---
id: yayin-gunu
title: Yayın günü
kind: decision
project: bulten
status: active
visibility: internal
updated: 2026-12-20
review_at: 2027-03-01
tags: [bulten, takvim]
---
# Yayın günü

Bülten her salı saat 10:00'da yayınlanır.
```

```bash
python3 beyin.py sync
python3 beyin.py context "bülten hangi gün yayınlanır"
```

`sync` değişen notları indekse alır, `context` ilgili notları kaynağıyla getirir (önce kendisi `sync` yapar; ayrı bir
`search` komutu yoktur). Kısa liste için `--list`, tek proje için `--project bulten` ekle.

Baştaki alanların hiçbiri zorunlu değildir. Düz bir Markdown dosyası da tüm metniyle indekslenir.

<a id="source-format"></a>
## Alanlar

| Alan | Değer | Ne yapar |
| --- | --- | --- |
| `id` | boş olmayan metin | Notun kalıcı kimliği. Yoksa dosya yolundan üretilir; dosyayı taşırsan kimlik değişir. |
| `title`, `aliases` | metin; metin (`ad`) veya liste (`[ad, diğer ad]`) | `context` aramasına katılır. |
| `kind` | metin, varsayılan `note` | `task`, `inference` ve `preference` aşağıda anlatılır. `receipt` indekslenmez. |
| `project` | metin | `--project AD` yalnız bu projenin notlarını getirir. |
| `status` (veya `durum`) | metin | Emekli sayılan bir durum notu bağlamdan çıkarır (aşağıda). Başka kelimeler çıkarmaz. |
| `visibility` | `public`, `internal` (varsayılan), `private` | `private` notu bağlama sokmaz. `--audience public` yalnız `public` notları getirir. |
| `trust` | `untrusted` | Notu bağlama sokmaz. Dışarıdan aldığın metinler için kullan. |
| `remote_allowed` | `false` | Not yerel bağlamda kalır, isteğe bağlı uzak danışmana ([Jev](JEV.md)) gönderilmez. |
| `supersedes` | not kimliği veya yolu, ya da liste | Gösterdiği eski notu bağlamdan çıkarır (aşağıda). |
| `review_at` | `2027-03-01` veya zaman damgası | Günü gelince, `sync` sonrasında `doctor` ve `triage` notu listeler. Notu gizlemez. |
| `updated_at` | ISO tarih | Eşit puanlı notlarda yenisini öne alır. |
| `facts` | `ad: değer` eşlemesi | Değerleri `context` aramasına katılır. |
| `revision` | 1 veya büyük tam sayı | Görev güncellemesinde çakışmayı yakalar. |
| `generated` | `true` | Dosya indekslenmez. |

- `updated_at` yoksa `updated`, `modified`, `last_modified` veya `date_modified` okunur. Bu beş
  alanda da `2026-12-20`, `2026/12/20` ve `20.12.2026` (`5.1.2027` de) biçimleri geçer.
- Boş `project`, `kind`, `status` ve `updated_at` yok sayılır (`project: []` de boştur). Tek öğeli liste (`status: [aktif]`)
  o değer olarak okunur. Uzun liste veya sayı yazılırsa not indekse girmez.
- `id` ve `supersedes` içindeki tam sayı metin sayılır: `id: 202300005` ile `id: "202300005"` aynıdır.
- Görevin `next_action` ve `completion_criterion` alanları ile `project` adı da aranır. Diğer alanlar (`tags` dahil)
  notla birlikte saklanır, `context` aramasında eşleşmez.
- Son kullanma tarihi alanı yoktur: `valid_until` gibi bir alan notu gizlemez. Eskiyen notu `status: retired` veya
  yeni notta `supersedes` ile çıkar.

### Gizli ve güvenilmeyen notlar

Gizlemek için en üst düzeye tam olarak `visibility: private` yaz. Bu, Beyin'in bağlamını sınırlar; dosyayı şifrelemez
ve kasaya erişen bir ajanın dosyayı açmasını engellemez. `note-read` de özel notu okur.

| Yazdığın | Sonuç |
| --- | --- |
| `Visibility: Private`; `private`, `gizli` veya `özel` alanında `true` ya da `evet` | Not özel sayılır, `sync` doğru yazımı önerir. |
| `tags`, `tag`, `etiketler` veya `etiket` alanında `private`, `gizli` ya da `özel` etiketi: `etiketler: [ev, özel]`, `tags: "#ev #gizli/aile"` | Not özel sayılır, `sync` doğru yazımı önerir. `özel gün` ve `ev/gizli` gibi etiketler notu gizlemez. |
| `visibility: gizli`, boş `visibility:` | Not indekse hiç girmez, `sync` uyarır. |
| `is private: true`, `erişim: [[gizli]]` gibi, alışılmadık yazılmış ama gizlilikten söz eden satır | Not indekse girmez. `sync` satırı söyler; gizlemek için `visibility: private`, hafızada tutmak için `visibility: internal` yaz. `internal` yetmezse alanın adını değiştir. |
| `gizlilik: gizli`, `durum: gizli`, `is_private: true`, `hassas: true`, `kişisel: true`, `secret: true`, yazım hatası (`visibilty: private`), boş satırın altında başlayan başlık, not metninde kalan `visibility: private` | **Not gizlenmez**, `sync` uyarır. |
| `metadata:` altında `private: true` | **Not gizlenmez ve `sync` uyarmaz.** Yalnız `visibility: private` yaz. |
| `metadata:` altında `visibility: private` | Not indekse girmez, `sync` alanı üste taşımanı ister. |
| `trusted: false`, `trust: no`, `kind: untrusted`, `status: untrusted` | Not güvenilmeyen sayılır. |

3.39.0 öncesindeki sürümler `etiketler: [özel]` yazan notu gizlemez. Kasayı eski sürümlü başka bir cihazda da
kullanıyorsan nota `visibility: private` satırını da ekle.

### Emekli durumlar

`status` alanının ilk kelimesi şunlardan biriyse not varsayılan bağlama girmez: `superseded`, `retired`, `archived`,
`archive`, `deprecated`, `obsolete`, `replaced`, `arşiv`, `arşivlendi`, `eski`, `emekli`, `geçersiz`. Büyük küçük harf
fark etmez. Biten görevler bağlamdan çıkmaz, geriye düşer.

Emekli notu bilerek görmek için notta yazan kelimeyi ver: `status: eski` için `context "konu" --status eski`,
`status: retired` için `--status retired`.

### Okunan YAML

Tek satırlık değerler, `[a, "b c"]` listeleri, `- öğe` satırları, `|` veya `>` ile açılan çok satırlı metin ve tek düzey iç
içe eşleme okunur. Boşluk, emoji, parantez veya eğik çizgi taşıyan alan adları (`son tarih: 2027-01-15`, `📅 tarih:`,
`Fiyat (TL):`), Obsidian'ın tırnaksız yazdığı bağlantı ve etiketler (`up: [[Not]]`, `tags: #proje`), değerden sonra
` # açıklama` ve `{{TODAY}}` gibi şablon işaretleri de geçer.

`{a: b}`, daha derin yapı, `|` veya `>` olmadan alt satıra taşan değer, liste satırında açıklama ve iki kez yazılan alan
okunmaz. Böyle bir not kısmen alınmaz; tamamı indeks dışında kalır, `sync` satırı ve doğru yazımı söyler. Karmaşık veri için
iki `---` arasına JSON nesnesi koy. Komutların açtığı notlar da bu biçimdedir:

```markdown
---
{"id": "yayin-gunu", "project": "bulten", "facts": {"gun": "salı"}}
---
```

### İndekse girmeyenler

- `.` ile başlayan klasör ve dosyalar, `node_modules`, `__pycache__`, `receipts`, sembolik bağlantılar ve kasanın
  içindeki başka Git depoları.
- Adında kasa, şifre, parola, kimlik, finans, müşteri, vergi, fatura, maaş, özel, gizli, private, secret, password veya
  credential kelimesi geçen klasörler.
- [Yakala](YAKALA.md)'nın dosya kopyalarını tuttuğu `dosyalar/` klasörü. Başka yerdeki aynı adlı klasörün indekslenir;
  `Yakala/dosyalar/` içine kendi notunu koyma, aramada çıkmaz.
- Ajan ve kurulum dosyaları: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `SKILL.md`, `CONFIG.md`, `SETTINGS.md`, `SETUP.md`,
  `INSTALL.md`, `setup-*.md` ve benzerleri.
- 16 MiB'tan büyük, UTF-8 olmayan veya çözülmemiş Git çakışması taşıyan notlar ve eşitleme araçlarının damgalı çakışma
  kopyaları. `sync` bunları uyarıyla gösterir.
- `preferences --index-exclude-dir AD` ile çıkardığın klasörler ([Tercihler](PREFERENCES.md)). `vendor` veya `archive`
  gibi adlar kendiliğinden atlanmaz.

## Sync sonucu

| `status` | Anlamı |
| --- | --- |
| `succeeded` | Bütün uygun notlar indekste. Yazım önerisi gibi bilgi uyarıları yine olabilir. |
| `degraded` | Bazı notlar dışarıda kaldı; `warnings` hangileri olduğunu söyler. `context` kalanlarla çalışır ve `partial: true` yazar. |
| `conflict` | Kasadaki bir kayıt indekstekiyle çelişiyor, örneğin [aynı kimlikte iki farklı makbuz](MULTI-MACHINE.md#eşitleme-çakışmaları). **`context` ve `history` sorun çözülene kadar çalışmaz.** |

Aynı `id` iki notta varsa (Obsidian'da "Make a copy" kimliği de kopyalar) Beyin birini seçmez: hepsi indeksten çıkar, `sync`
adlarını yazar, kasanın geri kalanı çalışır. Fazla kopyayı sil ya da `id` satırını değiştir. O notlara dayanan makbuzların
özeti de tek `id` kalana kadar gizlenir.

Düzenleme, silme ve taşıma bir sonraki `sync` ile işlenir. `sync`, boyutu ve zaman damgası değişmeyen dosyayı yeniden
okumaz. exFAT gibi değişiklik zamanı tutmayan disklerde her notu okur. Zaman damgasını eski haline getiren bir araç kullandıysan
`python3 beyin.py sync --full` her notu okur.

<a id="supersedes-references"></a>
## Eski notu yenisiyle değiştirme

Yeni nota eski notun `id` değerini veya tam kasa yolunu yaz:

```yaml
supersedes: ["notes/eski-plan.md"]
```

Eski dosya yerinde kalır, bağlama girmez. Yeni not `private` olsa bile eskisi emekli olur; `trust: untrusted` bir not
kimseyi emekli edemez.

Değer şu sırayla aranır, ilk uyan kural geçerlidir:

1. Notun `id` değeri.
2. `./` veya `../` ile başlıyorsa, yazan notun klasörüne göre tam yol.
3. Kasa köküne göre tam yol (`.md` yazmasan da olur; `[[bağlantı]]` da geçer).
4. Klasör içeriyorsa, yolu bu değerle biten tek not. `kavramlar/plan.md`, `knowledge/kavramlar/plan.md` notunu bulur;
   başka klasördeki `plan.md` notuna düşmez.
5. Yalnız dosya adıysa, o adı taşıyan tek not.

Birden çok not uyarsa, hedef yoksa, not kendini gösteriyorsa veya notlar birbirini halka halinde emekli ediyorsa hiçbir
şey emekli olmaz. `sync` ve `doctor` nedenini gösterir (JSON: `supersedes_issues`, `supersedes`), `note-create` yazdığı
notunkini `warnings` içinde verir; çıkış durumu değişmez. Düzeltmek için `id` veya tam yol yaz ve `sync` çalıştır.

Eşleşme her `sync` sırasında yeniden hesaplanır. Yalnız dosya adı yazdıysan sonradan eklenen aynı adlı bir not eşleşmeyi
bozabilir ve eski not geri döner. Kasa köküne eklenen aynı adlı not ise tam yol sayılır: uyarı çıkmadan o emekli olur,
eski hedef geri döner. Büyük küçük harf ve Unicode biçimi fark etmez, ama Türkçe `İ`/`i` ve `I`/`ı` ayrı harflerdir;
klasör adını diskteki gibi yaz.

## Reddedilen çıkarım ve tercih

Ajanın hakkında yazdığı bir çıkarım (`kind: inference`) veya tercih (`kind: preference`) yanlışsa notu silmeden reddet:

```yaml
kind: inference
validity: rejected
rejected_reason: Kullanıcı düzeltti
rejected_at: 2026-12-20
```

Neden ve tarih zorunludur; eksikse not indekse girmez. Reddedilen not `--status rejected` ile bile bağlama gelmez,
`python3 beyin.py history KIMLIK` ile görülür. Bu iki türde `status: rejected` da aynı işi yapar. Başka türlerde
`validity` etkisizdir ve `doctor` bunu bildirir.

Ret yalnız o notu çıkarır. Aynı iddia `Core.md` gibi başka bir notta yazıyorsa orayı da düzelt. `doctor`, reddedilen nota
bağlantı veren güncel notları `validity.rejected_dependents` altında listeler.

`history`, silinen notun son 30 günlük kaydını da gösterir. Özel ve güvenilmeyen notların geçmişini göstermez.

## Notu komutla değiştirme

Notu Obsidian'da veya başka bir düzenleyicide serbestçe değiştirebilirsin. Ajanlar ve betikler aşağıdaki komutları
kullanmalı; araya giren bir değişikliğin üstüne yazmazlar.

Yeni not:

```bash
python3 beyin.py note-create --file - <<'JSON'
{"source": "notes/toplanti.md", "text": "# Toplantı\n\nPazartesi yapılacak.", "metadata": {"project": "bulten"}}
JSON
```

`text` yalnız gövdedir, alanlar `metadata` içine yazılır. Not `notes/`, `knowledge/` veya bir proje klasörüne girer.
Dosya ya da `id` zaten varsa komut hiçbir şey yazmadan durur. Başka bir yere dosya açmak için `note-edit` komutuna
`"expected_sha256": null` ve `content` ver.

Var olan notu değiştirme: önce oku, sonra dönen `sha256` değeriyle yalnız değişecek parçayı gönder.

```bash
python3 beyin.py note-read notes/toplanti.md
python3 beyin.py note-edit --file - <<'JSON'
{"source": "notes/toplanti.md", "expected_sha256": "NOTE_READ_CIKTISINDAKI_SHA256",
 "edits": [{"old": "Pazartesi", "new": "Salı"}]}
JSON
```

- Not bu arada değiştiyse komut `conflict` ile durur. Yeniden oku ve değişikliği yeni metne göre hazırla.
- `old` notta tam bir kez geçmelidir. Boş dosyaya yazmak için tek düzenlemede `"old": ""` kullan.
- Eski hali `.beyin-note-write/backups/` altına yedeklenir. Klasörü Git'e ve bulut eşitlemesine koyma.
- `.beyin-note-write/` içine yazıp `--file` ile verdiğin `.json` isteği, komut başarıyla bitince silinir. Çakışmada, hatada ve
  `--dry-run` ile kalır. Bu, isteği kasaya yazan bütün komutlarda böyledir; başka yerdeki dosyana dokunulmaz.
- İstekte komutun okumadığı dolu bir alan varsa hiçbir şey yazılmaz; hata o alanı ve okunan alanları sayar. Dosyayı düzeltip
  aynı komutu yeniden çalıştır.
- Cevapta `write_occurred: true` olan bir hata, dosyanın değiştiğini ama sonraki bir adımın bittiğinin doğrulanamadığını
  söyler. Tekrar denemeden önce notu oku ve `sync` çalıştır.
- `note-read` ve `note-edit`, `tasks/`, `receipts/`, `daily/v3/` ve `knowledge/v3/` altında çalışmaz. Buradaki bir
  dosyayı okumak için doğrudan aç.
- Hassas adlı klasörler ve ajan dosyaları da `note-read` ile `note-edit` için kapalıdır.
- Sabit bağlantılı (hard link), özel izinli veya genişletilmiş ACL taşıyan notu komut değiştirmez, dosya olduğu gibi kalır.
  Böyle bir notu düzenleyicide değiştir.

İki isteğe bağlı alan:

- `idempotency_key` (`--idempotency-key`): Aynı istek aynı anahtarla yeniden gelirse not ikinci kez yazılmaz, cevapta
  `idempotent: true` görünür. Anahtar 1-128 İngilizce harf, rakam, `_` veya `-` olur; başka bir istekte kullanılamaz.
  Son 256 anahtar en çok 7 gün tutulur.
- `evidence_refs` (`--evidence-ref`): Dayandığın kasa dosyaları. Var olmalı ve notun kendisi olmamalıdır. `note-create`
  bunları nota yazar; `note-edit` yalnız cevapta ve yedekte tutar.

## Görevler

```bash
python3 beyin.py task-create --file - <<'JSON'
{"source": "tasks/rapor.md", "text": "# Rapor\n\nAylık raporu yaz.",
 "metadata": {"id": "rapor-1", "title": "Rapor", "status": "active", "owner": "Ayşe", "due_at": "2027-01-15"}}
JSON
python3 beyin.py task-update --file - <<'JSON'
{"id": "rapor-1", "expected_revision": 1,
 "changes": {"status": "waiting", "next_action": "Rakamları bekle",
             "text": "# Rapor\n\nAylık raporu yaz.\n\nTaslak hazır."}}
JSON
```

- `id`, `status` ve `owner` zorunludur. `id` İngilizce harf veya rakamla başlar; yalnız İngilizce harf, rakam, `_` ve `-`
  içerir, en çok 100 karakterdir. Durumlar: `inbox`, `active`, `waiting`, `blocked`, `done`, `cancelled`.
  Silinen görevin `id` değeri yeniden kullanılamaz.
- `task-update` ile `changes.text` gönderirsen gövdenin tamamı değişir. Ekleme yaparken görev dosyasını oku,
  mevcut gövdeyi yeni satırlarla birlikte gönder. Boş metin ve üst bilgi kabul edilmez. Gövde, ilk boşluklar
  atlandığında `---` ile başlayamaz. Komut dosyanın
  satır sonu biçimini korur ve gerekirse sona bir satır sonu ekler. `text` yoksa gövde aynı kalır.
- Aynı istekte `changes` içinde şu üst bilgi alanlarını da değiştirebilirsin: `title`, `status`, `project`, `visibility`,
  `facts`, `next_action`, `owner`, `priority`, `due_at`, `updated_at`, `supersedes`, `completion_contract`, `completion_criterion`,
  `evidence_refs`. `"next_action": null` ve `"due_at": null` alanı boşaltır.
- Her güncelleme `revision` değerini bir artırır; elle yapılan düzenleme de `sync` sonrası artırır. `revision conflict`
  alırsan numarayı tahmin etme: `context` ile görevi yeniden oku ve oradaki `revision` değerini kullan. Özel görev
  `context` ile gelmez; dosyasını aç.
- Elle yazdığın görev dosyasında `kind: task` ve `status` olsun. `id` ve `revision` yoksa `context` çıktısındaki değerleri
  kullan.
- `task-update` elle yazdığın başlıkta yalnız değişen satırları yazar; `#` açıklamaları kalır. Değişiklik bir açıklamayı
  silecekse komut durur; açıklamayı başlığın altındaki metne taşı.
- `done` yapılan görevin bitiş günü `completed_at` alanına yazılır, `task-update` ile yeniden açınca silinir. Elle açtığın
  görevden o satırı kendin sil. Görevde `updated_at` varsa o da güncellenir.
- Elle yazdığın son tarih `due_at` ya da `due` alanında durabilir ve `2026-12-31`, `2026/12/31`, `31.12.2026`, `31/12/2026`
  ya da `31-12-2026` olabilir. Okunamayan tarihi `sync` ve `recap --human` söyler; o görevin günü hiç gelmez. Komutlar
  yalnız `due_at` alanına yazar ve `2026-12-31` biçimini alır.
- En üstteki `📋 Templates` ya da `Şablonlar` klasöründe duran görev kalıbı açık görev sayılmaz. Orada son tarihi olan görev sayılır.
- `tasks/` veya `Görevler/` içindeki `Arşiv`, `Arşivler`, `Archive` ve `Archives` alt klasörlerindeki işleri arayabilirsin.
  Bu işler açılışta hatırlatılmaz, günlük özette ve görev panosunda listelenmez. Dosyadaki durum değişmez.
- Beyin, metne bakarak bir görevi tamamlandı saymaz.

<a id="strict-evidence-identity-validation"></a>
### Sıkı tamamlama

Görevin kanıtsız kapanmasını istemiyorsan açarken `"completion_contract": "strict"` ve
`"completion_criterion": "Rapor yayında"` ekle. Sonra kapatmak için kanıt gerekir:

```json
{"id": "rapor-1", "expected_revision": 2, "changes": {"status": "done", "evidence_refs": ["notes/sonuc.md"]}}
```

- Kanıt kasada var olan bir dosyadır, görevin kendisi olamaz ve ilk 1 MiB içinde görevin tam kimliğini taşır. `rapor-10`
  veya `rapor-1.2`, `rapor-1` yerine geçmez. Değişme zamanı 48 saatten fazla ileride olan dosya reddedilir.
- Kapatan güncelleme ölçütü değiştiremez ve sıkı sözleşmeyi o anda açamaz. `task-update` sözleşmeyi kaldıramaz.
- `cancelled` kanıt istemez. Kapanmış görevin eski kanıtları sonradan yeniden denetlenmez; yalnız yeni eklenen denetlenir.
- Kanıt dosyası silinirse `doctor` görevi `task_completion.strict_issues` altında gösterir. Görevi aynı güncellemede
  `done` dışında bir durum ve `"evidence_refs": []` ile yeniden aç.
- Bu kural elle düzenlemeyi durdurmaz ve işin gerçekten bittiğini kanıtlamaz; nereye bakılacağını gösterir.

`doctor` listelerinde özel not adıyla yazılmaz, yalnız sayılır (`1 özel not`). Adını `sync` çıktısında ya da kasanda
arayarak bulursun.

<a id="receipts-and-recovery"></a>
## Receipt

Receipt, bir ajanın ne yaptığını ve hangi nota dayandığını yazdığı değişmez kayıttır:

```bash
python3 beyin.py receipt --harness codex --event-id rapor-1-bekliyor --summary "Rapor için rakamları bekliyoruz" --ref tasks/rapor.md
python3 beyin.py recap
```

- `--ref` var olan bir kasa dosyası ister. Kasa dışındaki iş için `--evidence none --reason "kısa neden"` yaz. Dış sonuç
  için `--link https://...` ekleyebilirsin; bağlantı açılıp denetlenmez.
- Aynı `event-id` ve aynı içerik yeniden gelirse ikinci dosya oluşmaz, ilk yazan istemci korunur. Farklı içerik
  `event id collision` hatası verir.
- Dosyalar `receipts/` altındadır. Elle değiştirme; `context` bunları not olarak getirmez, `recap` listeler.
- Dayandığı not özelse, güvenilmezse veya artık yoksa `recap` özeti göstermez. Özet `receipts/` altındaki dosyada açık
  metin olarak kalır; oraya gizli bilgi yazma.
- Receipt ajanın beyanıdır, doğrulanmış bilgi değildir ve kendiliğinden göreve dönüşmez.

Yazma yarıda kalırsa niyet kasa dışındaki durum klasöründe durur ve sonraki `sync` tamamlar. Hata aldın diye işlem iptal
oldu sayma: önce `sync` çalıştır, sonra kaynağı oku. Dosya bu arada başka biri tarafından değiştiyse Beyin üstüne yazmaz,
`conflict` bildirir.

## Kapsam

Bütün bunlar aynı makinedeki yerel dosyalarla çalışır; model, ağ veya arka plan servisi gerekmez. Obsidian ve bulut
eşitleme araçları Beyin'in kilidini tanımaz, son denetim ile yazma arasına yine girebilirler. Birden çok cihaz için:
[Birden çok makine](MULTI-MACHINE.md).

### Notlara yazan kod için

- Nota yazan her kod `SyncEngine.note_read` / `note_edit` kullanır ya da ilk okumadan son yazmaya kadar
  `beyin_v3_notes.vault_locked(vault)` kilidini tutar. Yalnız hash denetlemek yetmez.
- Kilit sırası: not kilidi, gerekiyorsa companion kilidi, gerekiyorsa veritabanı işlemi. Veritabanı işlemi zaten açık olan
  kurtarma yolu not kilidini yalnız `timeout=0` ile dener. Olağan bekleme 15 saniyedir, sonra `conflict` döner.
- `.beyin-note-write/writer.lock` dosyasını silme ve kilidi almadan içine yazma; silmek kilidi ikiye böler.
- `note-read`, yazma izni olmayan istemcide kilidi salt okunur ve paylaşımlı alır; kilit dosyası yoksa kilitsiz okur.
- Var olan notun yerine geçen dosya sahip, grup, izin ve desteklenen ek öznitelikleri korur; koruyamadığında yazmaz
  (`beyin_v3_note_metadata.staged_note`). Yeni not var olan bir dosyanın üstüne hiç yazılmaz.
- `snapshot_context`, sorgu olmadan yeni ve açık kayıtları verir. Oturum açılışı onu `plain_notes=False` ile çağırır: tarihi,
  durumu ve türü olmayan not sıralanamadığı için açılışa girmez.
- CRLF kullanan notta `old` içindeki satır sonu CRLF ve LF ile eşleşir, `new` CRLF olarak yazılır. Diğer notlar bayt bayt
  korunur. Geçersiz UTF-8 onarılmaz, reddedilir.

Motorun iç yapısı ve arama kuralları: [Runtime](RUNTIME.md).
