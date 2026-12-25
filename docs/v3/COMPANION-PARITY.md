# V2 → V3 kişilik ve süreklilik incelemesi

İnceleme tarihi: 2026-09-17. Karşılaştırılan tabanlar: V2 `2e074cc`, yayımlanmış
V3.0.2 `55cd4e8`. Kullanıcının aktardığı “kişilik/performans azaldı” geri bildirimi
bir kullanıcı gözlemidir. Aşağıdaki nedenler koddan doğrulanır; öznel kişilik puanı
veya tüm modeller için kalite artışı ölçülmüş değildir.

## Kayıp nerede oluştu?

| Davranış | V2 | V3.0.2 | Bu düzeltme |
| --- | --- | --- | --- |
| Kimlik kurulumu | Kişiselleştirilmiş CLAUDE ve Companion şablonları | ZIP installer yalnız teknik AGENTS/CLAUDE bloğunu kuruyordu; Core ve ilişki dosyaları oluşturulmuyordu | Ortak düşünme ortağı protokolü ve bir kez oluşturulan kullanıcıya ait başlangıç notları |
| Oturum açılışı | Core okuma talimatı ve deterministik ilişki köprüsü; üst sınır 16.000 karakter | Toplam 5.000 karakter; Core/Soul öncelikli sette yok; yinelenen JSON metadata bütçeyi tüketiyor | Core/Soul, düzeltmeler, son sonuç, aktif konu gövdeleri, son Journal ve bilgi haritası kısa kaynak bölümleriyle taşınıyor |
| “Beni tanıyor musun, nerede kalmıştık?” | İlişki kaynakları açılışta vardı | Sorgudaki kelimeler notla örtüşmüyorsa boş arama sonucu | İlişki sorularında deterministik companion bağlamı; genel arama sözleşmesi korunuyor |
| Journal ve Threads seçimi | Son Journal girişi; ancak Threads yalnız başlık/durum ve 12 satırdı | Journal dosya sonundan kırpılıyor; yeni kayıt en üstteyse kaybolabiliyor; kapalı konular bütçe tüketiyor | En yeni tarihli Journal, aktif Threads gövdesi; kırpma açık ve dosya yoluyla gösteriliyor |
| İlişkiden öğrenme | Core/Journal/Threads/Last-Session/Kurallar açıkça ajanın sorumluluğuydu | beyin skill'i ağırlıklı olarak görev/receipt işlemlerini anlatıyordu | Açık kullanıcı düzeltmesi, gerekçe, açık kalan adım ve anlamlı gözlem için somut yazım protokolü |
| Bilgi damıtma | Model compiler kavram, bağlantı ve bilgi indeksi üretiyordu | Compiler emekli edildi; receipt indeksi üretiliyor, sentez talimatı çok kısaydı | Aktif ajan için kavram/bağlantı/indeks güncelleme akışı; ayrı model çağrısı yok |

Kaynaklar: `scripts/install_v3.py`, `template/CLAUDE.md`,
`template/.claude/hooks/session-start.sh`, `template/.claude/scripts/compile.py`,
`template/.claude/scripts/beyin_v3_hook.py`, `template/.agents/skills/beyin/SKILL.md`.

[Issue #27](https://github.com/avenoxai/avenoxbeyin/issues/27) boş SessionStart sorgusunda
ilişki kaynaklarının seçilmediğini doğrudan raporladı. Önceki #29 düzeltmesi dört dosyayı
önceliklendirdi ama Core/Soul ve eksik kurulum/öğrenme protokolünü tamamlamadı.
[Issue #21](https://github.com/avenoxai/avenoxbeyin/issues/21) ise V2'nin Threads gövdesini
kaybettiğini gösterir: V2'nin hatalı satır filtresi geri getirilmedi. Windows hook
arızaları da algılanan unutkanlığa katkı yapmış olabilir; bunlar V3.0.2'de ayrı olarak
düzeltildi. Yeni [#32](https://github.com/avenoxai/avenoxbeyin/issues/32) raporu V3.0.1
kurulumunu anlatır; V3.0.2'de tekrar üretildiği varsayılmadı.

## Kurulum ve veri koruması

`beyin_v3_companion.py` pakete dahil edilir. Temiz installer eksik başlangıç notlarını
bir kez oluşturur. V2 veya V3'ten yönetilen güncellemede yeni worker ilk çalışmada aynı
kontrolü yapar. Önce mevcut Companion/Echo dizini, yoksa tek yerel Core/Soul dizini
kullanılır; birden fazla kimlik adayı varsa seçim uydurulmaz. Arşiv ve symlink dizinleri
kimlik olarak keşfedilmez. Kullanıcının Soul dosyası varsa rakip bir Core oluşturulmaz.

Başlangıç notları paket manifestinin yönetilen dosyalarına eklenmez. Kişisel değişiklikler,
güncelleme ve rollback/uninstall sonrasında kalır. Bir kez başlatıldıktan sonra kullanıcının
sildiği notlar yeniden yaratılmaz. Başlatma işareti yalnız dış yerel runtime state'indedir.
Öğrenme ve ilişki yazımları aktif ajan tarafından yapılır; worker kullanıcı geçmişi uydurmaz.

Normal 5.000, Ekonomik 2.000 karakter sınırı ve kayıtlı tercihler korunur; boyut seçilmemişse
Claude Code ve Codex'te [oturum başı 8.000 karakterdir](PREFERENCES.md#oturum-başı-hafıza-bağlamı). Daha az
bağlamda bütün dosyanın sığacağı iddia edilmez: kırpılan kaynağa okuma işareti eklenir.
Açılış, `Journal.md` içinde son kaydı ve `Last-Session.md` içinde geçmiş bölümünün
başlangıcını seçerken kod bloklarındaki örnek başlıkları atlar. Geçmiş bölümündeki
kod örnekleri arşiv bağlantısı olarak da kullanılmaz.
Private/untrusted ve indekslendikten sonra değişmiş kayıtlar otomatik bağlamdan dışlanır.
`no_memory` olayları bağlam enjekte etmez ve kuyruğa yazılmaz.

Bütçe paylaşımı ([#45](https://github.com/avenoxai/avenoxbeyin/issues/45)): `Kurallar.md`
ve `Last-Session.md` eşit paylaşımdan önce bir taban pay alır; kurallar dosyası sığmadığında
yalnız sonu değil, başı ve sonu birlikte gelir ve aradaki işaret kaç karakterin atlandığını
ve dosyayı okumak gerektiğini söyler. Kesme satır sınırındadır, yarım kural gelmez. Bilgi
haritası ve ilişkili kaynaklar payını aldıktan sonra artan bütçe kırpılmış companion
bölümlerine geri verilir; sınır hiçbir durumda aşılmaz.

Açılışta yer darsa tam genel/proje kuralları (gerekçeleri çıkarmak gerekebilir), en üstteki
tarihli devir kartı ve bütün açık konuların kısa görünümü önce ayrılır. Kuralların taban
payı kategoriye aittir; genel ve proje dosyaları aynı payı bölüşür. Kimlik, üslup, Journal,
bilgi haritası, receipt ve sorgu sonuçları kalan alanı kullanır. Bu çekirdek de sığmıyorsa
önce kimlik, Journal ve öbür isteğe bağlı kaynaklar kısa bir başa iner; devir dosyası en üstteki
kartını ve en az taban payını korur, konuların kısa görünümü kalanı alır. Bu kalan, eski orantılı
paylaşımın konulara verdiğinden azsa her kaynak önce o orantılı payı (korunan kısmıyla ya da taban
payıyla sınırlı) alır; artan alan sırayla kalan kurallara, en üstteki devir kartına ve konuların
kısa görünümüne gider. Böylece kurallar ne kadar uzarsa uzasın devir kartı ve konu adımları eski
paylaşımın gösterdiğinden azına inmez. Kuralların kendisi de sığmıyorsa sınırlı paylar ve açık
kırpma işaretleri geçerlidir; keyfi uzunluktaki kuralların her sonlu bütçeye tam sığacağı
söylenmez. Kaynak dosyalar bu işlemde değiştirilmez.
Bu çekirdek bir tabandır, tavan değildir: kalan alan önce bütün kaynaklara paylaşılır. Böylece
paralel oturumların daha eski devir kartları ve konu kartlarının tamamı sığdıkça gelir; en
üstteki kart her zaman tam ve önce gelir, kesilen devir ayrıntısı `[truncated: read source]`
işaretiyle biter. Konu kartları ya tam ya kısa görünümleriyle gelir; tam kartın kullanamadığı
alan öbür kaynaklara geri döner.

Konu ve devir kartı sınırları bulunurken kod çiti yalnız aynı işaretle, en az açılış
uzunluğunda ve ardından yalnız boşluk varsa kapanır. İşaretten sonra örnek metin bulunan
satır çiti kapatmaz; içindeki başlıklar yeni konu veya eski devir kartı sayılmaz.
`checkpoint` kartı kendi bitiş işaretine kadar tek karttır; gövdesindeki `##` başlıkları onu bölmez.

`Threads.md` içindeki `###` başlıklarının her biri kısa görünümde korunur. `**Status:**` /
`**Durum:**` ile `**Next step:**` / `**Sonraki adım:**` paragrafları varsa bunlar, devam
satırlarıyla birlikte aynen alınır; kalın yazılmamış `Status:` / `Next:` alanları da tanınır.
İlk durum ve sonraki adım alanı güncel karttır; sonraki tarihli geçmiş paragrafları bu kısa
görünümü büyütmez. Ayrıntı paragrafı boş satırla ayrılır. Açık bir sonraki adımı olan
kartta satır başındaki `- Geçmiş:` veya `- History:` maddesi de boş satır olmasa bile
ayrı sayılır (liste işareti `-`, `*` veya `+`). Bu geçmiş tam kartta kalır, kısa görünümde
durum veya sonraki adımın payını büyütmez. Girintili devam satırlarını ayırmak için
bu kural kullanılmaz. Eski serbest
metin biçiminde ilk cümle ve bekleyen iş/hatırlatma belirten cümleler aynen seçilir.
Alan daralırsa bu eski biçimden bir bekleyen adım cümlesi seçilir; başlıkların kendisi de
sığamayacak kadar küçük bütçelerde bütün başlıkların görünmesi garanti edilmez.
Bu seçim anlamsal bir özet değildir; etiketsiz veya farklı ifadeli bir sonraki adımı
bulacağı garanti edilmez. Kısa görünüm ayrıntı ve etiketsiz adımlar için kaynağa yönlendirir.
Kapalı konular ve kod çitlerindeki örnek başlıklar bu görünümün parçası değildir.
`checkpoint`'in tekrar denemeyi tanımak için dosyaya yazdığı görünmez işaretler açılışa girmez.
Kod çitlerinin içindeki örnek durum/sonraki adım alanları ve bekleyen iş cümleleri de kısa
görünüme alınmaz; alan yetip tam konu kartı gösterildiğinde kod örnekleri aynen korunur.
Kısa görünüm de sığmadığında bütün başlıklar korunur; alan dosyadaki sırayla konulara en az
80 karakterlik dilimler halinde verilir, sonrakiler yalnız başlıklarıyla gelir ve bölüm
`[Thread overview clipped; read source]` işaretiyle biter. Yüzlerce konuda her başlığa bir iki
karakter düşüp anlamsız parçalar oluşmaz. Başlıklar alanın neredeyse tamamını alıp daha az konuya
durum bırakacaksa konular dosyadaki sırayla tam kısa görünümleriyle gelir, ardından sığan
başlıklar ve aynı işaret; böylece alan büyüdükçe görünen sonraki adım sayısı azalmaz.

`CLAUDE.md` içindeki bir `@yol` başvurusu, o dosyanın geçerli istemci oturumunda
başarıyla yüklendiğini kanıtlamaz ([#610](https://github.com/avenoxai/avenoxbeyin/issues/610)).
Örneğin Claude Code'un [`claudeMdExcludes`](https://code.claude.com/docs/en/settings-reference#claudemdexcludes)
ayarı başvuruyu içeren talimat dosyasını dışlayabilir. Bu yüzden başlangıç, devam,
sıkıştırma sonrası ve süreklilik sorularında companion kaynakları normal kaynak doğrulama,
gizlilik ve bütçe kurallarıyla gösterilir; başvuru bulundu diye gövdeleri düşürülmez.
İstemci aynı dosyayı ayrıca yüklerse tekrar oluşabilir; doğrulanmamış bir yüklemeye güvenip
kuralları kaybetmekten kaçınılır. Açılış `Loaded in full` iddiası üretmez; `doctor` içindeki
`companion_rules_opening` de dosya başvurusuna bakarak `imported: true` ya da kırpılmamış
sonucu vermez, gerçek companion payını raporlar. Bu düzeltme yeni ayar veya opt-out eklemez
ve gerçek Claude Code yüklemesinin doğrulandığı anlamına gelmez.

Claude/Codex açılışında yeniden üretim, istemcinin UTF-16/UTF-8 ölçüsüne sığana kadar
küçülen bütçeyle tekrarlanır. Hook'un ayrı bildirimleri de karakter bütçesinden düşülür;
sondaki güvenlik kesmesinin companion kaynaklarını kaybetmesine güvenilmez.

Bu paylaşımdan önce companion dosyaları kaynak doğrulamalı anlık görüntüden 200.000
karakterlik bir üst sınırla okunur ([#374](https://github.com/avenoxai/avenoxbeyin/issues/374)).
Payından kısa kalan dosya artanı uzun dosyalara bırakır; böylece kural kırpması ve
`rules X-Y (n of N)` işaretindeki numaralar dosyanın tam metni üzerinden hesaplanır.
Önceden pay eşit bölünüyordu ve yaklaşık 40.000 karakteri aşan bir `Kurallar.md` bu
katmanda başını kaybediyordu: dosyanın başındaki özet açılışa hiç ulaşmıyor, işaret de
kuralları kesik metinden sayıyordu. Üst sınırı aşan bir `Kurallar.md` artık bu katmanda da
başı ve sonuyla tutulur; `Journal.md` en yeni kayıtlar altta olduğu için sonuyla tutulmaya
devam eder.

Kapsamlı kurallar (#333, [#375](https://github.com/avenoxai/avenoxbeyin/issues/375)): tek bir
projeye ya da alana ait düzeltme mevcut proje klasöründeki `Kurallar.md` dosyasına yazılır (resmî
şablonda `🏰 300-Projects/<proje>/Kurallar.md`, eski düzenlerde `projects/<proje>/Kurallar.md`);
global `Kurallar.md` içinde en çok `[kapsam: <proje>]` etiketli tek satırlık işaretçi kalır. Etiket
`[kapsam: ...]` ya da `[scope: ...]` biçimindedir (köşeli parantezsiz `kapsam: ad` da tanınır;
bu biçimde ad Türkçe harf, rakam, `-`, `_` ve iç nokta taşıyabilir, boşluklu ad köşeli parantez ister),
virgülle birden çok ad alır; `genel`, `global`, `all` ve `herkes` etiketsiz kuralla aynıdır. Etiket, satır başında `-`, `*`, `+`,
`1.` ya da `1)` ile açılan liste maddesinin herhangi bir satırında durabilir; madde boş satıra
ya da başlığa kadar sürer. Ters tırnak ya da kod bloğu içindeki etiket örnek sayılır, kuralı bir projeye
bağlamaz. Ad karşılaştırması büyük/küçük harf ve Türkçe karakter farkını yok
sayar. Hook etkin projeyi kanca girdisindeki `project` alanından, yoksa çalışma klasöründen
(`cwd`), o da yoksa sorgudan bulur. Etkin proje bulunduğunda başka projelerin etiketli maddelerini
eler; o zaman önce `.beyin-projects.json` içindeki eşleşen klasörlere, ardından
vault kökündeki `projects/`, `Projeler/`, `projeler/`, `Projects/`, `🏰 300-Projects/`,
`300-Projects/` ve `-projects` / `-projeler` / `_projects` / `_projeler` ile biten üst klasörler
altında bu adı taşıyan klasörlere bakar ve ilk bulunan `Kurallar.md` (yoksa `.rules.md` veya
`rules.md`) dosyasını da ekler. Sembolik bağ ve vault dışına çıkan yol okunmaz; dosya indekslenmiş
ve `private` olmayan bir kaynak olmalıdır. Claude Code ve Antigravity kanca girdisinde `project` alanı
göndermez, çalışma klasörünü gönderir ([#288](https://github.com/avenoxai/avenoxbeyin/issues/288)).
Klasör ya da sorgu tek bir projeye çözülmezse etiketli kurallar da açılışa girer ve proje dosyası
otomatik gelmez; bu yüzden işaretçi satırı ajana dosyayı ne zaman açacağını söyler.

## Bilgi haritası ve isteğe bağlı `INDEKS.md` (#595)

Açılıştaki bilgi haritası varsayılan olarak `knowledge/index.md` dosyasıdır: derleyicinin
tuttuğu makale listesi. Bilgi tabanı büyüdükçe bu liste haritanın payında (companion kaynakları
sığarken en fazla 1.500, kırpılırken en fazla 600 karakter) kesilir ve alttaki satırlar görünmez
olur. [#595](https://github.com/avenoxai/avenoxbeyin/issues/595) bunun yerine yazarın elle
tuttuğu kısa bir yönlendirme kartını önerdi: her satır notun ne olduğunu ve ne zaman açılacağını
söyler, içerikler açılışa girmez.

Bu isteğe bağlıdır. `knowledge/` klasörünün kendisinde `INDEKS.md` varsa (Türkçe yazımlar
`İNDEKS.md`, `İndeks.md`, `Indeks.md` ve `indeks.md` de tanınır) açılış haritası olarak makale
listesinin yerine bu kart gelir; etiket `[Knowledge map: knowledge/INDEKS.md]` olur. Pay ve
kırpma kuralları aynıdır: uzun bir kart da kesilir ve kesim işaretlenir. Kart yoksa hiçbir şey
değişmez. Önerilen biçim:

```markdown
# Bilgi tabanı: ne zaman aç

42 makale; içerikleri açılışa girmez, yalnız konu açılınca ilgili makaleyi aç.

| Konu | Ne zaman aç |
| --- | --- |
| [[concepts/musteri-notlari\|Müşteri notları]] | Sözleşme maddesi ya da teslim tarihi konuşulursa |
| [[concepts/arac-listesi\|Araç listesi]] | Yeni bir araç seçilirken |
```

Kart her açılışta okunur, bu yüzden kısa tutulmalıdır: her satır tek not ve tek "ne zaman aç"
cümlesi. Derleyici (`compile.py`) kartı yazmaz ve silmez; satırları yazar ya da ajan tutar.

Kart diğer companion kaynaklarıyla aynı kapılardan geçer: indekslenmiş, son eşitlemeden beri
değişmemiş, `private` ya da `untrusted` olmayan bir kaynak olmalıdır. Bu koşullardan biri
tutmazsa açılış eski davranışla `knowledge/index.md` dosyasını gösterir; kartın metni hiçbir
durumda açılışa sızmaz. Soru taşımayan açılışta kart makale listesinin yerini tutar: alttaki
ilgili kaynaklar bölümü ne listeyi ne de kartı yeniden ekler. Soru taşıyan açılışta liste,
soruyla eşleşirse ilgili kaynak olarak gelebilir. Tam gösterilen bir harita, kart olsun ya da
olmasın, ilgili kaynaklarda tekrar edilmez.

Yalnız `knowledge/` kökündeki kart açılışa girer. Başka klasörlerdeki `INDEKS.md` dosyaları
sıradan notlardır: soru onlarla eşleşirse ilgili kaynak olarak gelirler, açılışa kendiliğinden
eklenmezler. `Threads.md` açık konuların açılış görünümünü kendisi taşır; ayrı klasördeki
konu dosyaları için bir kart, taslak üreten bir script ya da `doctor` denetimi bu sürümde yoktur.

## Bekleyen konular (#1284)

Bitmeyen ama yakında ele alınmayacak bir konu `Threads.md` içinde `## Beklemede` başlığı altına
alınabilir. `## Parked` ve `## On hold` da aynı anlama gelir; büyük/küçük harf fark etmez.
Başlığın devamında yalnız `olan`, `olanlar`, `konular`, `işler`, `threads`, `topics`, bir sayı, parantez içinde bir sayı
ya da tarih ve iki nokta olabilir (`## Beklemede olan konular`, `## Beklemede 3`, `## Beklemede:`, `## On hold (2027)`). Bölüm bir sonraki `#` ya da `##` başlığına
kadar sürer. `## Bekleyen işler`, `## Waiting` ve `## Beklemede olmayan işler` bu bölüm sayılmaz.

- Açılış bu konuları göstermez, yerine tek satır yazar: `[Beklemede (parked): 3 topic(s) not shown; read source]`.
  "Ne bekliyor" sorusunda ajan bölümü dosyadan okur. Konular olağan aramada bulunur. Açılışla birlikte gelen soruda
  arama bu dosyayı bulursa sorunun sözcüklerini en çok taşıyan bekleyen konu başlığıyla eklenir. Açılıştaki bir
  konu soruya daha çok uyuyorsa eklenmez.
- Gövdesinde `Son tarih`, `Son gün`, `Teslim`, `Vade`, `Due` ya da `Deadline` etiketiyle yazılmış tarihi yedi gün içinde
  olan veya geçmiş konunun adı ve tarihi aynı satırda görünür, çünkü o tarihi kullanıcı koymuştur.
  Önce en yakın gelecek tarih, sonra en yeni geçmiş tarih gelir. En çok üç konu yazılır, kalanı `+N more` ile sayılır.
  Tarih `2026-12-26`, `26 Aralık 2026` ya da `26.12.2026` biçiminde olmalıdır; yılsız `26.12` tanınmaz.
  Alıntı ya da kod içindeki etiketli tarih de sayılır.
- `companion-compact` bu bölümden hiçbir satırı taşımaz ve bölüm `Threads.md` sınırına sayılmaz,
  yazma uyarısı da bu yüzden gelmez. Dosyanın kalanı sınırı yine aşarsa alınan tam metin yedeği bu bölümü de içerir.
- `beyin.py checkpoint` yeni konuyu bu bölümün üstüne ekler, bekleyen konuya adım yazmaz.
- `doctor` konu sayısını ve bölümün boyunu `companion_hygiene.files` altında `parked` ve `parked_chars` olarak ve `--human` çıktısında tek satırla verir.

Aynı adlı bir bölümü başka amaçla kullanan kasada dosya değişmez, yalnız o bölüm açılıştan çıkar ve yerine
yukarıdaki satır gelir. Bölümün eskisi gibi açılışa girmesi için başlığın adını değiştirmek yeter
(ör. `## Yanıt bekleyenler`). Eski sürüme dönülürse bölüm yeniden açılışa ve sıkıştırmaya girer.

## Boyut sınırı ve arşivleme (#96)

[Issue #96](https://github.com/avenoxai/avenoxbeyin/issues/96) beş haftalık bir kasada
`Last-Session.md` dosyasının yaklaşık 94.000, `Threads.md` dosyasının yaklaşık 57.000
karaktere büyüdüğünü raporladı. Bağlam bütçesi bu dosyaları kırpıyordu, fakat kırpma işareti
ajanı dosyanın tamamını okumaya yönlendiriyordu ve büyüme hiçbir çıktıda görünmüyordu. Kök
neden talimattaydı: "güncelle" deniyor, biçim ve sınır verilmiyordu. Her mesajı ayrı görev
sayan istemcilerde güncelleme her turda yeni tarihli paragraf olarak ekleniyordu.

Düzeltme dört parçadır:

- **Talimat.** `Last-Session.md` içinde oturum başına bir devir kartı açılır (`## YYYY-MM-DD HH:MM · <etiket> · <session_id[:8]>`)
  ve oturum yalnız kendi kartını yerinde günceller; başka oturumların kartları ezilmez. `Threads.md`
  içinde konu yerinde güncellenir. Süreklilik kontrolü her cevapta değil, anlamlı bir iş parçası
  bittiğinde yapılır. `## Previous`/`## Önceki` bölümüne ajan dokunmaz; eski kartları yalnız
  aşağıdaki komut taşır.
- **Ölçülebilir sınır.** Varsayılan sınır `Last-Session.md` için 3.000, `Threads.md` için
  8.000 karakterdir. Sayım Unicode karakteridir; bayt veya UTF-16 birimi değildir, bu yüzden
  Türkçe veya emoji yoğun bir dosya olduğundan büyük görünmez. `preferences
  --last-session-chars N --threads-chars N` sınırı 1.000 ile 200.000 arasında değiştirir,
  `0` kapatır. Ayar vault içindeki `.beyin-preferences.json` dosyasına değil, runtime
  klasöründeki `companion-limits.json` dosyasına yazılır. Eski sürümler bilinmeyen tercih
  alanını reddettiği için bu seçim rollback sonrasında hook'ları bozmaz; karşılığında ayar
  makineye özeldir. Bozuk bir sınır dosyası sessizce ezilmez, varsayılanlar kullanılır.
- **Görünürlük.** Sınır aşılırsa companion bağlamı `Memory hygiene:` uyarısıyla başlar.
  Uyarı dosya adını, gerçek boyutu ve sınırı yazar. Ana companion için
  `companion-compact` önerir. Proje dosyaları için ayrı bir uyarı, eski kayıtları
  olduğu gibi ayrı bir arşiv notuna taşımayı önerir. Paralel oturum bildirimi açıkken
  proje `Last-Session.md` uyarısı arşivlemeyi diğer oturumlar bitene kadar erteler.
  Uyarı bağlam bütçesinin
  içindedir. Paralel oturum bildirimi açıkken `Last-Session.md` sınırı aşılırsa uyarı,
  başka oturumların taze kartlarını sırf uyarıyı kaldırmak için arşivlememeyi söyler.
  Mevcut dosyayı sığdıran, 1.000 karaktere yuvarlanmış `--last-session-chars` önerisini
  gösterir (en fazla 200.000); bu otomatik ayar değişikliği, oturum sayısı hesabı veya
  gelecekteki büyümeye garanti değildir. Daha büyük dosyada koordineli inceleme önerilir.
  Claude, Codex ve Pi'de aynı satır, sınırı aşan dosya yazıldığı anda (PostToolUse) da
  gelir; böylece kartı yazan ajan bunu bir sonraki oturumu beklemeden görür. Antigravity'nin
  PostToolUse yanıtı `{}` olduğundan orada satır aynı konuşmanın bir sonraki `PreInvocation`
  adımında bir kez gelir. Yalnız
  düzenlenen companion devir dosyası ölçülür, başka yazımlar dosya okumaz (#707).
  `doctor` bütün companion dosyalarının boyutunu `companion_hygiene` altında
  raporlar; `--human` çıktısında sınırı aşan her dosya için bir satır görünür. Bu bir
  senkronizasyon arızası değildir, `doctor` durumunu değiştirmez. `Kurallar.md`,
  `Core.md`/`Soul.md` ve `Journal.md` bilerek birikir; boyutları yalnız bilgi olarak
  gösterilir, bunlara sınır uygulanmaz. Hook `Kurallar.md` dosyasını doğrudan okur ve
  sığmadığında başını ve sonunu atlanan kural aralığıyla birlikte verir (#45, #196).
  `doctor` ayrıca `companion_rules_opening` altında Claude Code açılışının kural metninin
  o anki karakter payını (`share`) hook'un kendi hesabıyla verir; sayı sabit bir tavan değildir,
  daha kısa bir kural dosyası isteğe bağlı ayrıntının yerini alabilir. Pay
  öbür companion dosyalarının o anki boyutuna ve receipt'e göre değişir. Kurallar
  kırpılıyorsa `--human` çıktısında tek satır görünür. Bilgi amaçlıdır, `doctor` durumunu
  değiştirmez ve hiçbir dosya yazmaz (#374). Ayrıca açılışta `Kurallar.md` kırpılıyorsa oturum
  başı bağlamının tepesinde `Memory hygiene: Kurallar.md opens clipped (share X of Y chars)...`
  uyarısı yer alır (#461). Kimlik (`Core.md`/`Soul.md`), `Journal.md` gibi korunan çekirdek
  dışındaki bir kaynağın açılış payı kullanılabilir bir parçaya yetmiyorsa (50 karakter ve altı)
  yarım başlık yerine tek satırlık `[omitted (<N> chars); read source]` işareti gelir (#916).
  `doctor` her companion dosyasının açılış payını `companion_opening.files` altında (`chars`,
  `share`, `clipped`, `omitted`, `rendered_chars`) aynı referans açılışla verir. `chars` dosyanın değil
  açılış için değerlendirilen bölümün boyudur (örneğin `Journal.md`'de son kayıt, `Threads.md`'de
  açık konular bölümü). `share` ayrılan pay, `rendered_chars` ise kaynak başlığı hariç, varsa
  işaret dahil oluşturulan metnin boyudur. Kimlik dosyalarında `source_chars` işaretleri saymaz.
  Üst düzey `rendered_chars` ve `client_units` referans metnin tamamını sırasıyla karakter ve
  Claude Code'un UTF-16 birimiyle ölçer; gerçek oturumun ek bildirimlerini veya istemcide
  teslim edilen metni ölçmez.
  `clipped` bu bölümün tamamının gelmediğini söyler (`share` < `chars`; gerekçeleri atılan
  kurallar ve yalnız özetiyle gelen konular dahil). Etkin kimlik dosyası yalnız bu işaretle geliyorsa ya da 400 karakterin altına
  kırpılıyorsa `companion_opening.status` `warn` olur ve `--human` çıktısında tek satır görünür.
  Bu durumda kimliğin kendi boyutu belirleyici değildir: açılış payını önce `Kurallar.md`, en
  yeni devir kartı ve konu özeti alır (#528). Onlardan kalan yer, bilgi haritası, receipt, eski
  kartlar ve kırpılan açılışta gelen vadesi gelmiş görev özeti gibi isteğe bağlı parçalardan önce
  etkin kimliğe gider; kimliğin bu korunan payı bütçenin en çok dörtte biridir (`IDENTITY_SHARE`,
  #1239). Kurallar, en yeni kart ve konuların sonraki adımları bu paydan etkilenmez. Korunan
  parçalar bütçeyi doldurduğunda kimlik, bütün paylar dağıtıldıktan sonra son bir adımda bütçenin
  en çok %8'ine (`FLOORS`) çıkarılır. Yeri boş kalan karakterler, sonra konu özeti verir. Özet en
  çok dörtte bir (`IDENTITY_TOPIC_SHARE`) ve bir satır (80 karakter) kısalır, tam görünen
  başlıklarının en az dörtte üçü kalır; bu sınırlar tutmuyorsa ya da konular kısaysa (320 karakterin
  altı) onlardan yer alınmaz. Açılışın geri kalanı değişmez. Yer bulunamazsa ya da metin istemcinin
  kendi ölçüsünü (Codex'te bayt) aşıyorsa kimlik yine yalnız okuma işaretiyle gelebilir.
  Bu ölçüm de bilgi amaçlıdır, `doctor` durumunu değiştirmez ve hiçbir dosya yazmaz.
  Açılış `Threads.md`'nin açık konularını kesiyorsa `doctor` en uzun konunun adını, boyunu ve görünen
  karakter sayısını tek cümleyle söyler (`longest_topic`, `longest_topic_chars`, `visible_chars`, #1484).
  Aynı cümle `Threads.md` sınırı aşan bir yazmadan sonraki uyarıya da eklenir; ölçü, `doctor` gibi
  Claude Code referans açılışıdır. Hiçbir şey kesilmiyorsa cümle gelmez, uzun satır reddedilmez.
- **Kayıpsız arşivleme.** `python3 beyin.py companion-compact` açık bir komuttur; hook,
  worker veya zamanlayıcı onu kendiliğinden çalıştırmaz. Yalnız sınırı aşan dosyada önce
  `## Previous`/`## Önceki` (Last-Session) veya `## Closed`/`## Kapanan`/`## Kapalı`
  (Threads) bölümünün gövdesini, sonra dosya sınıra inene kadar en eski tarihli kayıtları
  taşır. Tarihli kayıt, ilk karakterlerinde ISO (`2026-10-12`) ya da yazıyla
  (`12 Ekim 2026`, `12 October 2026`) ya da noktayla (gün.ay.yıl: `12.10.2026`) yazılmış
  tarih bulunan (aralıkta son gün: `4→5 Ekim 2026`) bir
  başlık, paragraf veya liste maddesidir ve bir sonraki kayda ya da tarihsiz başlığa kadar sürer.
  `Threads.md` konusunda tek bir `**Sonraki adım:**` ya da `**Durum:**` alanı boş satırdan sonra kendi
  paragrafında duruyorsa üstündeki kaydın parçası sayılmaz ve yerinde kalır; `**Durum (2026-12-20):**`
  gibi kendi tarihi varsa da taşınmaz. Tarihli bir
  başlık bir kart açar: aynı ya da daha üst seviyedeki bir sonraki başlığa kadar içindeki
  tarihli satırlar ve alt başlıklar o kartındır; kart bölünmeden ya kalır ya da bütün
  halde taşınır (#118). Devir kartının
  ve her konu başlığının en yeni kaydı yerinde kalır. Threads'te `## Active`/`## Aktif`/`## Açık`
  bölümünün doğrudan altındaki tarihli satırlar bir konunun kendisi olabileceği için taşınmaz.
  `## Beklemede` bölümünden de hiçbir satır taşınmaz (#1284).
  Bir konunun içinde tarihi komutun çalıştığı günden sonra olan kayıt (son tarih, planlanan adım) eski
  sayılmaz ve taşınmaz; eski kayıtlar taşındıktan sonra dosya yine sığmazsa yeniden yazma istenir.
  Taşınan satırlar kelimesi kelimesine ve sırasıyla companion klasöründeki
  `Arşiv/<Dosya>-YYYY-MM.md` dosyasına eklenir. `Arşiv` yoksa ve companion klasöründe `Arsiv` ya da
  `Archive` klasörlerinden yalnız biri varsa (büyük/küçük harf fark etmez) o klasör kullanılır (#1269). `arşiv` ya da `ARŞİV` diye yazılmış klasör de `Arşiv` sayılır. İkisi ya da `Arşiv` ile biri birlikte varsa `Arşiv`
  kullanılır ve öbür klasördeki eski yedekler aranmaz; dosyaları tek klasörde topla. Tek istisna #1289: arşiv bir klasör derinde
  olduğu için düz bir paragraf satırındaki tek satırlık bağlantı ve görsellerin `../` veya
  `./` ile başlayan hedeflerinin önüne `../` eklenir. Bağlantı arşivden aynı dosyaya gider.
  Sorgu, `#başlık`, başlık metni ve `<...>` biçimi korunur. Kapsam dışı kalıp olduğu gibi taşınanlar: kod blokları
  ve satır içi kod, HTML ve HTML yorumları, `%%` yorumları ve matematik, alıntı blokları,
  girintili ya da liste içi kod, referans tanımları (`[x]: ../yol`), tablolar, dipnotlar, wiki
  bağlantıları, URL'ler, `/` ve `#` ile başlayan hedefler, yalın göreli hedefler (`not.md`)
  ve kasanın dışına çıkan hedefler. Paragrafında ya da dosyada
  ayrıştırması belirsiz bir yapı varsa bağlantı da olduğu gibi kalır. Arşiv `visibility: private` işaretlidir;
  otomatik bağlama ve olağan aramaya girmez, gerektiğinde doğrudan açılır. Var olan bir arşivin ön
  bilgisi artık `visibility: private` değilse komut ona hiçbir şey eklemez ve hiçbir şey taşımaz
  (`needs_attention`); arşivi yeniden gizli işaretleyip tekrar çalıştır. Sınırı aşan canlı dosyada
  çözülmemiş Git çakışma işaretleri (`<<<<<<<`, `=======`, `>>>>>>>`) varsa da hiçbir şey taşınmaz
  (`needs_attention`); önce çakışmayı çöz. Canlı dosyada
  arşiv yolunu gösteren tek bir satır kalır. Frontmatter, kod blokları, CRLF satır sonları
  ve tarihsiz yapı korunur. Taşınacak tarihli kayıt yoksa ya da taşımadan sonra dosya
  hala sınırı aşıyorsa komut dosyanın kalan tam metnini aynı aylık arşive yedekler
  (`backup: written`). Aynı metin SHA-256 özetiyle bu ayın arşivinde ve önceki 12 aylık
  arşivde (toplam en fazla 8 MiB okuma) aranır; bulununca yeniden yazılmaz, rapor
  `backup: exists` ve gerçek arşiv yolunu verir. Ayın ilk yedeği her zaman tam metindir.
  Dosya aynı ay içinde yalnız biraz değiştiyse (#596) yeni yedek o aylık dosyadaki son
  tam yedeğe göre fark yedeği olarak yazılır (`backup_format: delta`); fark metnin en
  fazla yarısı kadarsa. Fark başka bir aya ya da başka bir farka dayanmaz, her aylık
  dosya kendi başına geri kurulur. Her kayıt uzunluk ve SHA-256 ile doğrulanır;
  depodaki `scripts/restore_v3_compact_backup.py` doğrulanmış sürümleri listeler ve
  seçileni vault dışında yeni bir dosyaya yazar. Eksik, değişmiş, okunamayan, sembolik
  bağlı veya bu sınırların dışındaki arşiv bir yedeğin kanıtı sayılmaz; komut güvenli
  biçimde yeni yedek yazar. Eski kopyaları silmez. Kesintiden sonra yeniden çalışan
  taşıma da aynı sınırlı taramayla önceki kaydı tanır ve metni ikinci kez eklemez;
  pencerenin dışındaki bir kayıt yalnız fazladan bir kopyaya yol açar, metin kaybına
  değil. Tarama sırasında canlı dosya değişirse eski yedek kabul edilmez ve `conflict` döner.
  Komut `needs_rewrite` döner; ajan dosyayı ancak bundan sonra sınır içinde
  yeniden yazar, böylece özetleme hiçbir metnin tek kopyası olmaz (#168). Arşiv
  yazıldıktan sonra canlı dosya değişmişse arşiv eski baytlarına döner ve `conflict`
  raporlanır. Başka bir programın kilitlediği ya da okutmadığı bir dosya yalnız kendi satırında
  `needs_attention` olur; öbür dosya işlenir ve raporu kaybolmaz. `--dry-run` hiçbir şey yazmadan planı gösterir. Komut model çağırmaz ve
  bitince yeni boyutları indekslemek için `sync` çalıştırır.
- **Karar defteri.** Taşınan metindeki karar satırları (`**Karar:**`, `**Karar (Ad):**`,
  `**Karar 2 (Ad):**`, `**Decision:**`; liste maddesi ya da görev kutulu madde `- [ ]`/`- [x]` olabilir,
  kod bloğu içindekiler sayılmaz)
  ayrıca companion klasöründeki `Kararlar.md` dosyasına, geldikleri kartın başlığı ve arşiv
  yoluyla kelimesi kelimesine eklenir; alt satıra sarılan karar açık işteki kuralla tek satırda
  bütün yazılır. Aynı satır ikinci kez eklenmez; dosya yalnız eklenerek
  büyür. `Kararlar.md` `visibility: internal` bir nottur, arşivin aksine aramaya ve bağlama
  girer; böylece kartı arşive giden bir karar görünür kalır. Canlı kartta kalan karar
  kopyalanmaz. Tek başına duran `**Karar:**` etiketinin altındaki maddeler ve girintili satırlar
  da kararla birlikte, olduğu gibi kopyalanır. Rapor `decisions_added` (`--dry-run`'da `decisions_planned`) sayısını verir.
- **Açık işler.** Taşınan Last-Session kartındaki açık iş satırları (`**Açık:**`, `**Açık iş:**`,
  `**Open:**`; etiketi yalnız `iş`, `işler`, `is`, `isler`, `kalan`, `item(s)`, `work`, `task(s)`, `görevler`,
  `gorevler`, `maddeler` sözcükleri uzatır; liste maddesi
  olabilir, boş görev kutusu `- [ ]` de taşıyabilir, işaretli `- [x]` bitmiş sayılır; kod bloğu içindekiler,
  `**Açıklama:**` ve `**Açık kaynak:**` sayılmaz) kart canlı
  dosyadan çıkmadan önce `Threads.md`'nin aktif bölümünde `### Last-Session'dan taşınan açık işler`
  başlığına, kartın başlığı ve arşiv yoluyla eklenir (#1400). Değer alt satıra sarılıyorsa girintili
  devam satırları da alınır; girintisiz satır yalnız virgülden sonra alınır. Arşiv aramaya ve açılışa girmediği için
  yalnız kartta yazan açık iş başka türlü hiçbir oturuma ulaşmaz. Etiket liste işareti olmadan
  tek başına duruyorsa altındaki aynı girintideki maddeler de aktarılır (etiketle liste arasında boş
  satır olabilir), metni `**Alan:**` gibi bir
  kart alanıyla başlayan madde ve `* * *`, `---` gibi yatay ayraç listeyi bitirir. Alt satıra sarılan
  madde metni bütün olarak alınır, iç içe alt madde üst maddesiyle arşivde kalır ve sonraki
  kardeş madde yine aktarılır. Değeri yalnız bir yer tutucu olan satır ya da madde (`yok`, `none`,
  `n/a`, `-`, `hiç`, `kalmadı`, `nothing`; büyük/küçük harf ve sondaki nokta fark etmez) aktarılmaz.
  İşaretli kutuyla başlayan madde (`- [x] …`) bitmiş sayılır, o da yalnız arşivde kalır; metninde
  açık kutu da varsa (`[x] …, [ ] …`) bütün olarak aktarılır. İşaretli maddenin altındaki açık kutulu
  alt maddeler (`- [ ] …`) üst maddenin metnine eklenip onunla birlikte aktarılır.
  Yalnız çalıştırma anından en çok 14 gün önceki kartlar aktarılır; daha eskisi arşivde kelimesi
  kelimesine kalır. Aynı metin
  `Threads.md`'nin aktif bölümünde zaten varsa eklenmez; kapalı bölümdeki aynı metin yeni açık işi
  engellemez. Aktarım yazılamazsa kart canlıda kalır, durum
  `needs_attention` olur; sonraki koşu arşivdeki kopyayı yeniden kullanır. Gizli, güvenilmeyen
  veya reddedilmiş kaynaktan aktarılmaz. `remote_allowed: false` olan ya da `.beyin-remote.json`'ın
  yerel tuttuğu bir Last-Session yalnız uzak modele kapalı (ön bilgiyle ya da aynı dosyayla) bir
  `Threads.md`'ye aktarılır; `.beyin-remote.json` geçersizse hiçbir açık iş aktarılmaz. Sync'in reddettiği (birleştirme işaretli ya da ön
  bilgisi bozuk) `Threads.md` varken kart canlıda kalır. Aynı madde sayılması için metnin Threads'te
  satır, madde, etiket ya da cümle başından satır sonuna kadar bütün olarak durması gerekir; başka bir
  cümlenin içindeki sözcük sayılmaz. Rapor `open_items_carried` (`--dry-run`'da
  `open_items_planned`) sayısını verir.

`tests/v3_companion_hygiene_test.py` sentetik verilerle #96'daki iki biçimi (en üste eklenen
tarihli paragraflar ve budanmamış `## Previous Sessions`; konu başına onlarca tarihli
güncelleme ve kapalı bölüm) kurar. Uyarının her bütçede tek satır geldiğini, sınırdaki
dosyada gelmediğini, tek ek kaydın bir sonraki oturumda yakalandığını, sayımın karakterle
yapıldığını, `doctor` raporunu, ayarın doğrulanmasını ve arşivlemenin satır satır kayıpsız,
sıralı, tekrarlanabilir ve eşzamanlı düzenlemeye karşı güvenli olduğunu sınar.

## Doğrulama

`tests/v3_companion_test.py` sentetik verilerle temiz ZIP kurulumu, üç istemcide aynı
bağlam, Normal/Ekonomik/alt sınır bütçeleri, ilişki sorusu, yanlış kimlik/arşiv ayrımı,
private/untrusted/değişmiş kaynaklar, büyük ve yeni-giriş-üstte Journal, bilgi haritası,
güncelleme/rollback koruması ve tek seferlik başlangıç davranışını sınar.

İlk sekiz regresyon senaryosu aynı dosyayla yayımlanmış `v3.0.2` üzerinde çalıştırıldı:
7 başarısız, 1 başarılı. Düzeltmede sekizi de geçti. Son genişletilmiş companion paketi
13/13 geçti. Eski sürümün başarısızlıkları özellikle eksik Core/kimlik, 2.000 karakterde
kaybolan bağlam, boş ilişki sorgusu ve no-memory ihlalini görünür kıldı.

Yerel tam suite 199/199, bunun içindeki V3 suite 152/152 geçti. Donmuş semantik sözleşme
development 10/10 ve holdout 6/6 olarak korundu. Gerçek V3.0.2 kodundan kurulmuş eski
güncelleyiciyle yerel `3.0.3` aday ZIP'ine geçiş, ilk worker'da eksik notların başlatılması,
hook'tan kimlik geri okuma ve 3.0.2'ye rollback sırasında kişisel notların korunması geçti.
Bu aday paket test sürümüdür; yayımlanmış release iddiası değildir.

```sh
python3 -m unittest discover -s tests -p 'v3_companion_test.py'
python3 -m unittest discover -s tests -p 'v3_*test.py'
python3 scripts/evaluate_v3.py
# Aynı regresyonları açılmış eski checkout üzerinde çalıştırmak için:
BEYIN_TEST_REPO=/path/to/v3.0.2 python3 tests/v3_companion_test.py
```

Bunlar kaynak aktarımı, kurulum ve koruma sözleşmelerinin testleridir. Yeni canlı model
konuşmalarında kişilik kalitesi için kör kullanıcı karşılaştırması yapılmadı. Öğrenme
protokolünün uygulanması aktif ajanın talimat takibine bağlıdır; mevcut hafıza verisi
otomatik olarak geriye dönük yeniden yazılmaz.

Karar defteri kaynak kartın gizlilik ve güven sınırını genişletmez: private, untrusted veya reddedilmiş kaynaklardan karar kopyalanmaz. Yeni `Kararlar.md` yerel aramaya açık (`visibility: internal`) ve uzak danışmana kapalıdır (`remote_allowed: false`). Var olan defterin de `remote_allowed: false` veya `visibility: private` taşıması gerekir; bozuk ya da uygun olmayan defterde kartlar taşınmadan dikkat uyarısı döner. Aynı satır farklı kartlarda geçiyorsa her kartın kararı ayrı korunur; aynı kartın tekrar denemesi yeni kopya eklemez.

En yeni kuralları dosyanın sonuna ekliyorsanız, Markdown gövdesinin ilk satırına
`<!-- beyin:rules-order=latest -->` koyabilirsiniz. Kırpma gerektiğinde aynı ayrılmış
pay içinde sondaki tam kural maddeleri gösterilir. İşaret yoksa baştan ve sondan
gösterme düzeni geçerlidir. Numaralı kırpma aralığı varsa `doctor` bunu metin
içeriğini açıklamadan `companion_rules_opening.omitted_rules` alanında bildirir.
`doctor` standart bir referans açılışı ölçer. Canlı oturuma özel bildirimler
kural metnine kalan payı ve atlanan aralığı değiştirebilir.

Kırpılmaması gereken birkaç kural maddesine `<!-- beyin:pin -->` işareti
koyabilirsiniz (maddenin herhangi bir satırına, `**neden:**` gerekçesinden sonra da;
gerekçeler açılışa sığmadığı için atıldığında işaret maddede kalır; Obsidian'ın okuma görünümünde
görünmez). Kod bloğu (liste içinde girintili olanlar dahil) ya da satır içi kod içinde örnek
olarak yazılan işaret maddeyi sabitlemez. Gerekçeler atılırken kod olduğu gibi kalır: kod içinde
yazılan `**neden:**` gerekçe sayılmaz ve bir gerekçe kod bloğunu ortadan bölmez; böylece örnek
işaret canlıya dönüşmez, canlı işaret de maddesinde kalır. Kırpma gerektiğinde işaretli maddeler önce yer alır: atlanan aralıktan gelenler kırpma
işaretinin hemen önünde, tam madde olarak gösterilir ve işaretteki sayı yalnız
gerçekten gösterilmeyen maddeleri sayar. Kesilen yalnız ilk maddeden önceki metinse
işaret o metnin yerinde, sabitlenen maddelerin önünde durur. Bu iki düzende de (baştan ve sondan ya da
`rules-order=latest`) geçerlidir; ana `Kurallar.md` ile proje `Kurallar.md`
dosyalarında aynı çalışır. Sabitlenenler kural payının en fazla yarısını kullanır
(dosyadaki sırayla, sığanlar); sığmayan işaretli maddeler normal kırpılır ve
`doctor` bunları `pinned_omitted` alanında ve `--human` çıktısında bildirir.

Aynı işaret açılan kimlik dosyasında da çalışır (#1239): `Core.md`, yalnız `Soul.md`
tutan kasada `Soul.md`. `Core.md` yanındaki `Soul.md` üslup notu olarak kalır; oradaki
işaret sabitlemez. Kural ve konu sayısı arttığında kimlik açılışta kısa bir baş ya da
yalnız okuma işareti olarak gelebilir; işaretli kimlik maddeleri ise kurallardan sonra,
en yeni devir kartı ve konu özetinden önce korunan çekirdeğe girer. Açılışta önce
işaretli maddeler, ardından sığdığı kadar dosyanın başı gelir. Kimlik payına yalnızca
işaretli maddeler ve `[truncated: read source]` uyarısı sığıyorsa uyarı da gösterilir. Sabitlenen kimlik
maddeleri bütçenin en fazla %10'unu kullanır (dosyadaki sırayla, sığanlar). Kurallar
kimlik sabitlemesi yüzünden kırpılmaz. Sığmayan işaretli maddeleri `doctor`
`companion_opening.files[<kimlik>].pinned_omitted` alanında sayar. İşaret yoksa açılış
bugünkü gibidir.

`doctor`, proje klasörlerindeki (`projects/`, `Projects/`, `Projeler/`, `projeler/`,
`🏰 300-Projects/`, `300-Projects/` ve adı `-projects`, `-projeler`, `_projects` ya da
`_projeler` ile biten kök klasörler altındaki `<proje>/Kurallar.md`, ayrıca proje kapsamı
eşlemeleri; klasör adı kasadaki yazımıyla okunur) kural dosyalarını da aynı referans açılışla ölçer ve yalnız
kırpılan ya da `sync` sonrası değişmiş (`stale`) olanları
`companion_rules_opening.project_rules` altında listeler. Gizli (`visibility: private`),
güvenilmeyen ya da dışlanan klasördeki proje kuralları listelenmez; tanı salt okunurdur
ve tek çağrıda en fazla 50 proje dosyasına bakar. Bulunan ve ölçülen dosya sayısı
`project_rules_total` ve `project_rules_checked` alanlarındadır; sınır aşılırsa `--human`
çıktısı ölçülmeyen dosya sayısını tek satırla bildirir.

`doctor --query "<örnek istem>" [--harness <istemci>]` bir istemde hangi proje kuralının
geleceğini `project_rule_diagnosis` altında açıklar. `opening`, komutun çalıştığı klasörden
çözülen projeyi gösterir; bu yüzden komutu oturumu açtığınız klasörde çalıştırın. `turn`,
örnek istemi hook'un seçtiği yoldan geçirir: "nerede kaldık?" gibi süreklilik sorularında
açılış yolu (`path: opening`), diğerlerinde `tetikler` eşleşmesi (`path: trigger`) kullanılır.
Çalışma klasörü başka bir projeye aitse tetiklenen kural eklenmez (`other_active_project`).
İlk istemi açılışla birlikte gönderen Hermes ve OpenCode'da klasör bir proje göstermiyorsa
açılış da istemdeki proje adına bakar. İstem kaydedilmez; sonuç referans ölçümdür, istemciye
teslim kanıtı değildir.

Doctor, kaynak doğrulamasından geçmeyen Kurallar.md için açılış ölçümünü `stale` olarak bildirir; `beyin.py sync` sonrasında yeniden kontrol edin. Bu tanı salt okunurdur, dışlanan kural metnini göstermez ve kuralları arşive taşımaz.

### Koşulu ve istisnayı koruyarak kuralı kısaltma

Atlas projesinin `Kurallar.md` dosyasındaki eski madde şöyle olsun:

```markdown
- 2026-11-12: Atlas sürüm notlarını müşteriye göndermeden önce onayımı al. Yalnız yazım hatası düzeltilmişse tekrar onay isteme. Geçen sürümde bir özelliği hazır olmadan duyurduk.
```

Yeni kurulumda ana companion klasöründe boş bir `Kurallar-Detay.md` şablonu bulunur. Bu dosya oturum açılışındaki companion listesine girmez. Mevcut kasada veya proje klasöründe ilk ayrıntı gerektiğinde aynı adla bir not oluşturabilirsiniz. Ayrıntıyı kaynakla aynı görünürlük ve proje kapsamında tutun.

Önce maddeyi aynı proje klasöründeki `Kurallar-Detay.md` notuna **aynen** kopyalayın:

```markdown
## Sürüm notları

- 2026-11-12: Atlas sürüm notlarını müşteriye göndermeden önce onayımı al. Yalnız yazım hatası düzeltilmişse tekrar onay isteme. Geçen sürümde bir özelliği hazır olmadan duyurduk.
```

Sonra `Kurallar.md` dosyasında eski maddenin yerine koşulu ve istisnayı koruyan kısa satırı yazın:

```markdown
- 2026-11-12: Atlas sürüm notlarını müşteriye göndermeden onay al. Yalnız yazım düzeltmesinde tekrar onay isteme. [[Kurallar-Detay#Sürüm notları|Ayrıntı]]
```

Kısaltmadan sonra `beyin.py doctor --human` ana ve proje `Kurallar.md` dosyalarının açılışta
hala kırpılıp kırpılmadığını ve gösterilmeyen kural sıralarını bildirir.
