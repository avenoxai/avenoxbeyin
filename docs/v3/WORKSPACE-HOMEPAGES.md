# Seçilmiş Workspace bilgilerini ana sayfadan düzenleme

`homepage-create`, notlarındaki seçtiğin `facts` değerlerini tek bir Markdown sayfasında toplar. Sayfada değiştirdiğin değer `sync` ile esas nota, esas notta değiştirdiğin değer sayfaya geçer. İsteğe bağlıdır; ek servis veya model çağrısı yoktur. Görsel kurucusu yoktur, isteği çoğunlukla ajan hazırlar.

[Adım adım kurmaca örnekler](examples/workspace-homepages/README.md) aynı akışı görsellerle anlatır. Kendin çalıştırmak için: `python3 scripts/example_workspace_homepages.py --output /tmp/workspace-homepage-examples`.

## Sayfayı oluşturma

`ISTEK.json`:

```json
{"source":"notes/Kariyer/Ana Sayfa.md","expected_sha256":null,"title":"Kariyerim","project":"kariyer","selections":[{"source":"notes/Kariyer/Aksam.md","fields":[{"field":"facts.gorusme","label":"Görüşme tarihi","editable":true}]},{"source":"notes/Kariyer/Gunduz.md","fields":[{"field":"facts.gorusme","label":"Görüşme tarihi","editable":true}]}]}
```

```sh
python3 beyin.py homepage-create --file ISTEK.json
```

- Yeni sayfada `expected_sha256` `null` olur; `title` ve `project` zorunludur. Projesiz sayfa için `"project": null` yaz.
- Mevcut bir nota eklemek için `note-read` ile alınan SHA-256 değerini ver. Notun yazıları korunur, seçilen bilgiler sona eklenir.
- `editable: false` bilgiyi salt okunur gösterir.
- Değerleri ve kayıt kimliklerini komut esas notlardan okur; isteğe yazılmaz. Önceden `sync` çalıştırmak gerekmez.

Sonuç `written` olur; aynı isteğin tekrarı sayfayı yeniden yazmaz ve `unchanged` döner. Okuma görünümü:

```markdown
# Kariyerim

## Seçilen bilgiler

Düzenlenebilir değerleri bu notta değiştirebilirsin; değişiklikler olağan eşitlemede esas kayda işlenir. Kişisel notların yalnız bu sayfada kalır.

### [Mavi Pusula Akşam](Aksam.md)

- **Görüşme tarihi:** 6 Nisan 2099 _(düzenlenebilir)_

**Kişisel notum:** yol süresini ve adresi sor
```

Kaynak modunda her değerin iki yanında gizli HTML yorumları görürsün. Bunları değiştirme; yalnız aradaki değeri düzenle.

### Koşullar

- Yalnız insan notlarındaki mevcut, tek satırlık `facts` değerleri seçilebilir. Liste, nesne, görev, receipt ve üretilmiş kayıt seçilemez. Başka bir ana sayfa da kaynak olamaz.
- Sayfa ve kaynak aynı proje kapsamında, aynı `visibility` değerinde ve aynı uzak gönderim izninde olmalıdır. Kapsam `project` alanından, yoksa klasör eşlemesinden gelir. Yeni sayfa `visibility: internal` ile açılır. Kaynak `public`, `private` veya `remote_allowed: false` ise önce aynı ayarları taşıyan bir not oluşturup seçimi ona ekle.
- Güvenilmeyen (`trust: untrusted`, `trusted: false` ve benzeri) veya emekli kayıt bağlanamaz.

### Çakışma dönerse

- SHA eskiyse sayfayı `note-read` ile yeniden okuyup isteği güncelle.
- Bağlı bir sayfanın seçimi sonradan değiştirilemez; farklı seçim için ayrı bir sayfa oluştur.

## Düzenleme ve eşitleme

Değişiklik `sync` sırasında ve `note-edit` yazımından sonra işlenir. Dosyayı Obsidian'da değiştirdiysen sonraki eşitlemeyi bekle; dosyayı açmak eşitleme başlatmaz. Farklı bilgilerdeki değişiklikler birleşir, kişisel notlara dokunulmaz.

`written` yalnız not yazımını doğrular. Hücrenin eşitlendiğini söylemeden önce `workspace_homepages.conflicts` ve `workspace_homepages.warnings` alanlarına bak:

| Sonuç | Ne oldu | Ne yapmalı |
|---|---|---|
| `reason: choose_value` | Aynı bilgi iki tarafta farklı değiştirildi. `base`, `source_value` ve `homepage_value` döner; diğer bilgiler ilerler. | Seçtiğin değeri, onu taşımayan tarafa yaz ve `sync` çalıştır. |
| `reason: read_only_field` | Salt okunur hücre değiştirildi. Esas nota yazılmaz, hücre de geri alınmaz; uyarı her eşitlemede döner. | Hücreye esas nottaki güncel değeri yaz (`source_value`). |
| `reason: invalid_value` | Sayı, doğru/yanlış ya da boş bir bilgiye okunamayan bir değer yazıldı (`4,5` gibi). Esas not ve hücre değişmez, diğer bilgiler ilerler. | Ondalığı `4.5`, binlik sayıyı noktasız `18500` yaz. |
| `homepage-create did not select this field` | Hücre bu cihazda kayıtlı bir seçime ait değil. Esas nota yazılmaz. | Aşağıdaki bölüme bak. |

`sync --human` ve terminaldeki `sync` bu uyarıları sayfa, bilgi adı ve iki değerle yazar. `doctor` son eşitlemeden kalanları gösterir; özel bir sayfanın adını ve değerlerini yazmaz.

Bilginin türü sayfadan değişmez: sayı yerine sayı, metin yerine metin yazılır. Esas notta boş olan bir bilgi (`yanit:`) sayfada `null` görünür ve sayfadan doldurulamaz; değeri esas nota yaz ve yeniden eşitle.

Eşitleme yarıda kesilirse sonraki `sync` tamamlar. Esas notun elle yazılmış başlığında yalnız değişen satır yazılır, `#` yorumları kalır. Bir değer yorumlar silinmeden yazılamıyorsa dosya değişmez ve nedeni söylenir; yorumu başlığın altındaki metne taşıyıp yeniden dene.

### Geri yazma yetkisi, taşınan ve başka cihazdan gelen sayfa

Seçim, kasanın dışındaki çalışma durumunda `homepage-selections.json` dosyasında tutulur ve sayfanın yoluna bağlıdır. Bir hücre ancak burada kayıtlıysa esas nota yazabilir. Elle yazılan, başka araçtan gelen veya başka cihazda oluşturulan sayfa salt okunur görünüm olarak kalır.

- Başka cihazdan gelen sayfada düzenlemeyi açmak için aynı `homepage-create` isteğini bu cihazda bir kez çalıştır. Sayfa yeniden yazılmaz.
- Taşınan veya silinip geri getirilen sayfa yetkisini kaybeder. Sayfa eski yerindeyken aynı isteği yeniden çalıştır.
- Sayfada esas nota yazılmamış bir değer varsa istek reddedilir. Önce değeri esas nottaki haline getir, isteği çalıştır, sonra yeniden düzenle.
- İstek dosyasını sakla; komut onu kasada tutmaz.
- Bu kaydı tutmayan eski bir sürümden güncellenen kurulumda, ilk eşitleme indekste zaten bulunan ana sayfaları bir kez benimser.

## Başka alandaki esas kayıttan devam

Bir notu başka bir alandan da okunur yapmak için o notun frontmatter'ına okuyacak alanın kimliğini ekle ve `sync` çalıştır:

```yaml
workspace_readers: [bakim]
```

```sh
python3 beyin.py context "pompa bakımına nereden devam" --project bakim
```

Aynı not döner; kopyası üretilmez. Bu üyelik yalnız okuma verir: yazma veya ana sayfaya bağlama izni vermez, ana sayfadaki bir bağlantı da üyelik oluşturmaz. `private`, güvenilmeyen, engellenmiş ve dışlanan notlar üyelikle açılmaz; `remote_allowed: false` olan not uzak danışmana gönderilmez. Üyeliği kaldırınca eski indeks yanıt vermez.

`--project` vermezsen sorguda geçen etkin Workspace adı veya kimliği kapsamı seçer:

- Büyük ve küçük harf fark etmez (`İZMİR`, `IZMIR`, `izmir`). Küçük `ı` ile `i` ayrıdır: "bu tip hata", adı `Tıp` olan alanı seçmez. Kimliği `tip` ise seçer.
- Seçilen alanda not bulunamazsa yanıttaki `hint`, kasanın geri kalanına bakılmadığını söyler.
- Birden çok alan geçerse arama daraltılmaz; sonuçta `project: null` ve `named_workspaces` listesi bulunur.
- Hiç alan geçmezse genel arama yapılır.

Nottaki göreli dosya bağlantısını notun klasörüne göre çöz, URL kodunu aç ve dosyanın var olduğunu doğrula. `notes/kayitlar/pompa.md` içindeki `../belgeler/Pompa%20Bak%C4%B1m%20Formu.txt`, `notes/belgeler/Pompa Bakım Formu.txt` demektir. `[[Form.pdf]]` gibi yalnız ad veren bağlantı iki dosyaya uyuyorsa birini tahmin etme.

## Kaynak politikası sonradan daralırsa

Bağlı kaynaklar her eşitlemede ve okumada yeniden doğrulanır. Şu durumlarda **bütün ana sayfa** aramadan ve bağlamdan çıkar; dosyası yerinde kalır:

- kaynak gizli, güvenilmeyen, emekli, arşivlenmiş veya yerine yenisi geçmiş (`supersedes`),
- kaynak silinmiş, başka projeye geçmiş veya engellenmiş bir klasörde,
- kaynağın `visibility` değeri artık sayfanınkinden farklı,
- seçilen bilgi silinmiş ya da tek satırlık değer değil,
- kaynak değişmiş ama henüz eşitlenmemiş.

Kaynak uygun hale gelip eşitlenince sayfa geri gelir.

Kaynak `remote_allowed: false` olursa sayfa yerel aramada kalır ama hiçbir bölümü uzak bağlama veya Jev'e gönderilmez. İzinler farklı olduğu için eşitleme de durur; sürdürmek için sayfaya da `remote_allowed: false` yaz.

Bu bağı tanımayan eski bir sürüme dönüş engellenir: [Bağlı ana sayfalardan eski sürüme dönüş](UPDATE.md#bağlı-ana-sayfalardan-eski-sürüme-dönüş).

<a id="regresyon-doğrulaması-ve-açık-kabul-sınırları"></a>

## Testler ve sınırlar

- `tests/v3_homepage_boundaries_test.py`: güven işaretleri, kapsam, anahtarlı `note-edit` tekrarı ve kesinti sonrası toparlanma.
- `tests/v3_homepage_policy_test.py`: kaynak politikası daralınca yerel arama ve uzak gönderim.
- `tests/v3_homepage_binding_authority_test.py`: geri yazma yetkisi, taşınan sayfa ve benimseme.

Sayfa ve kaynak ayrı yazılır; çok dosyalı atomik işlem yoktur. Gerçek Obsidian arayüzü ve bir ajanın konuşmadan sayfa kurması bu testlerin kapsamında değildir.
