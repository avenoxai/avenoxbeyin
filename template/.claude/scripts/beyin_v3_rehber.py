"""The steps of one memory job, printed for the agent: `beyin.py rehber <ad>` (#1422).

The beyin skill's SKILL.md keeps what every job needs and names these sections; an agent reads one
when its job comes up. Text only: no note, index, state or network is touched. It lives here, beside
the commands it describes, so an update or rollback always moves both together.
"""
import json
import sys

IDENTITY_PART = 'seed/companion'
GOAL_TO_CARD = ' Hedefi paylaşılan Last-Session kartına aktarmak istendiğinde karta `"include_goal": true` ekle.'

# name: (when to read it, text only a vault with the identity protocol gets, text every vault gets).
SECTIONS = {
    'kucuk': ('tek notta tek küçük değişiklik (tarih, satır, yazım, silme, tek kural) ya da görev kapatma; becerinin kalanı ve `kapanis` gerekmez', r"""Yeni oturum kartı açma; bu oturumda kart yazdıysan değişikliği o karta da işle. Threads.md'deki açık bir konu değişiklikle yanlış kalıyorsa onu da aynı yolla düzelt. Gizli nottaki bilgiyi ikisine de yazma. Her işte geçerli kuralı Kurallar.md'ye tarihiyle tek satır yaz, benzeri varsa onu düzelt.
""", r"""Yalnız tek bir küçük değişiklik için. Mesajda başka iş de varsa ya da yeni karar (gerekçe, fiyat, kapsam, takvim), yeni not, yeni görev, kişi bilgisi geliyorsa bunu bırak, beceriyi ve `rehber kapanis` adımlarını izle. `.agents/skills-local/beyin.md` varsa ona da uy.

1. `python3 beyin.py note-read "klasor/not.md"` metni ve `sha256` değerini verir. `note-read` görev açmaz: `tasks/` altındaki dosyayı doğrudan oku, `id` ve `revision` değerini al.
2. İsteği dosya yazma aracınla `.beyin-note-write/` içinde yeni bir JSON dosyasına yaz; klasör hazır, kabukta `mkdir` ve `cat >` izne takılır. `old` notta tam bir kez geçmeli; silerken `new` boş kalır. Not ve görev için:

```json
{"source":"klasor/not.md","expected_sha256":"note-read-sha256","edits":[{"old":"mevcut metin","new":"yeni metin"}]}
{"id":"gorev-id","expected_revision":1,"changes":{"status":"done"}}
```

3. Değişikliği ve sonuç kaydını tek komutta gönder; görevde `note-edit` yerine `task-update` yaz. `--harness` ve `--session` hook başlığındaki değerlerdir, `--session` verilmediyse yazma. `&&` kabul etmeyen kabukta (Windows PowerShell 5.1) komutları sırayla ver:

```sh
python3 beyin.py note-edit --file ISTEK_JSON && python3 beyin.py receipt --harness claude --session SESSION --event-id bu-ise-ozel-id --ref "klasor/not.md" --summary "Ne değişti ve kimin sözüyle. Öğrenilen: yok (küçük değişiklik)"
```

Çıkış 2 çakışmadır: notu yeniden oku, isteği yeniden kur. Notun adı değişiyorsa dosyayı `mv -n` ile taşı, `python3 beyin.py sync` çalıştır; `python3 beyin.py lint` eski ada giden bağlantıları `broken_links` içinde gösterir.

Yanıta doğrudan sonuçla başla (ör. "Teslim tarihi artık 22 Ocak."); adımları ve kaydı anma.
"""),
    'kapanis': ('anlamlı bir iş ya da oturum bitince yapılacaklar ve sonuç kaydı (receipt)', r"""Anlamlı bir iş parçası bittiğinde son adım olarak kısa bir süreklilik kontrolü yap. Bu kontrol her cevapta tekrarlanmaz. Yanıta doğrudan kullanıcının istediği sonuçla başla; adımları ve kaydı anma. Codex gibi her mesajı ayrı görev sayan istemcilerde de aynı oturumdaki ikinci güncelleme yeni kayıt eklemez, mevcut kaydı yerinde düzeltir. `visibility: private` nottan ya da aranmayan klasörden gelen bilgiyi Last-Session.md, Threads.md veya Journal.md dosyasına yazma.

- Last-Session.md: oturum başına bir devir kartıdır, oturum günlüğü değildir. Oturum kartını en üste `## YYYY-MM-DD HH:MM · <etiket> · <session_id[:8]>` başlığıyla aç (etiket serbest metin, son parça Receipt session kimliğinin ilk 8 karakteri); aynı oturumdaki güncellemelerde (sonradan gelen küçük değişiklik dahil) yalnız kendi kartını baştan yeniden yaz, başka oturumların kartlarını ezme, dosyanın tamamını yeniden yazma. Kartta: ne yaptık, neden o kararı verdik, ne açık kaldı, sonraki somut adım, kaynak bağlantıları ve belirsizlikler. Kullanıcının verdiği kararı `**Karar:**` (ya da `**Karar (Ad):**`) ile başlayan tek satıra yaz; kart arşive taşınırken bu satır `Kararlar.md`'ye kopyalanır. Açık kalan işi `**Açık:**` ile başlayan tek satıra yaz; kart arşive taşınırken bu satır `Threads.md`'ye aktarılır. Ayrıntısı receipt, `daily/` ve knowledge notlarında yaşar, gerekirse oraya tek bağlantı ver. Varsa `## Previous`/`## Önceki` bölümüne ve arşiv bağlantısına dokunma; eski kartları yalnız `companion-compact` taşır. Tarih ve saati kartı yazdığın turdaki hook bağlamının `now=` değerinden al; o turda verilmediyse yerel sistem saatini oku, tahmin etme. Varsayılan sınır 3.000 karakter.
- Threads.md: açık konunun gövdesini, sahibini ve sonraki adımını yerinde güncelle; her güncellemede yeni tarihli paragraf ekleme. Biten konuyu kapalı bölümüne kısa bir satırla al. Kullanıcı bir konuyu beklemeye almanı isterse gövdesini olduğu gibi `## Beklemede` bölümüne taşı (bölüm yoksa kapalı bölümünün üstüne aç), geri isterse aktif bölüme al; oradaki konular açılışta yalnız sayılır, gövdesinde `**Son tarih:** YYYY-MM-DD` olan konunun adı son yedi günde ve sonrasında yine görünür; "ne bekliyor" sorusunda bölümü dosyadan oku. Başlıklardan ibaret bir listeye indirgeme. Varsayılan sınır 8.000 karakter.
- Core.md / Soul.md: kullanıcı hakkında yeni, kalıcı ve açıkça desteklenen tercih varsa ekle. Kimlik değişikliği talebini uygula; görev sonuçlarından kişilik uydurma.
- Journal.md: anlamlı ortak öğrenim veya açık soru varsa kısa tarihli gözlem ekle. Çıkarımı çıkarım olarak işaretle. İç muhakeme dökümü veya her tur zorunlu günlük yazma.
""", r"""Öncelikle `python3 beyin.py receipt --harness codex --event-id EVENT_ID --summary "Sonuç özeti" --ref notes/kaynak.md` komutunu kullan; mevcut istemciye göre `claude`, `antigravity`, `hermes`, `opencode`, `omp`, `kiro` veya `pi` seç. Birden çok kaynak için `--ref` tekrarlanır. İşin sonucu vault dışındaysa (açılan PR, yayınlanan sayfa) `--link https://...` ile ekle; tekrarlanabilir, yalnız http(s), `--ref`'in yerine geçmez. Çok satırlı UTF-8 özet dosyası için `--summary` yerine `--summary-file PATH` kullan; `--summary` içindeki iki karakterli `\n` satır sonuna çevrilmez. Özet çift tırnak içeriyorsa ya da `\` ile bitiyorsa (Windows PowerShell 5.1 bunları programa bozarak geçirebilir) `--summary-file` kullan.

JSON alternatifi: `python3 beyin.py receipt --file RECEIPT_JSON --harness codex`. `--file` ile receipt alan bayraklarını birleştirme. Şema:

```json
{"event_id":"bu-sonuca-ozel-kararli-id","summary":"Yapılan iş, doğrulama ve açık kalan adım.\nÖğrenilen: yok (rutin kontrol)","refs":["notes/kaynak.md"]}
```

summary içinde kalıcı öğrenimi ayrı bir satırda `Öğrenilen: <tek cümle>` olarak beyan et. Receipt'ten önce `knowledge/concepts/` altında notu oluştur ya da mevcut notu güncelle ve bu notu refs içine ekle. Henüz damıtılmaya hazır olmayan öğrenimi `python3 beyin.py learn --session SESSION --candidate "Öğrenim" --source notes/kaynak.md --scope PROJE` ile yerel aday defterine kaydet; hook bir session değeri verdiyse aynen kullan. `learn --list` adayları listeler; `--scope` verilmezse aday global olur. Öğrenim yoksa gerekçeyi aynı satırda belirt: `Öğrenilen: yok (rutin kontrol)`. Dosya düzenlenmiş oturumda yalın `Öğrenilen: yok` bir kez sorgulanır. Bu düzenleme penceresinde kaydedilmiş aday veya yazılmış bir knowledge notu varsa sorgu geçer; kalıcı not gerekmiyorsa bunu tek cümleyle söylemen yeterli.

Hook bağlamında `Receipt session=...` verilmişse `--session` ile (JSON modunda `session` alanına) bu değeri aynen ekle; değer yoksa session uydurma. Bu, sonucun doğru istemci oturumuna bağlanmasını sağlar.

refs mevcut vault-relative dosyalardır. Aynı gönderimi yeniden denerken aynı event_id ve gövdeyi kullan; farklı sonuç için yeni ID seç. Geçici JSON'u `.beyin-note-write/` içine yaz. Günlük/knowledge otomatik görünümlerini CLI/worker üretir; kaynağını düzenle. Son kaydı ve gerektiğinde `doctor` çıktısını kontrol et; failed/pending/conflict durumunu başarı diye sunma.
"""),
    'gorev': ('görev ekleme, değiştirme, kapatma; iş bitince `kapanis` da gerekir', '', r"""Dosya yazma aracınla `.beyin-note-write/` içinde UTF-8 JSON dosyası hazırla ve `python3 beyin.py task-create --file TASK_JSON` çalıştır. Windows'ta `py -3 beyin.py task-create --file TASK_JSON` eşdeğerdir.

```json
{"source":"tasks/ornek-gorev.md","text":"Görevin kullanıcının istediği gerçek açıklaması.","metadata":{"id":"benzersiz-gorev-id","title":"Görev başlığı","kind":"task","revision":1,"status":"active","owner":"kullanıcının belirttiği sorumlu","visibility":"internal","project":"proje-adi"}}
```

`text` yalnız açıklama gövdesidir; içine `---`, YAML veya JSON frontmatter koyma. `id`, `status`, `owner` ve diğer alanların tamamı `metadata` içinde bulunur. Komut tek frontmatter üretir, revision'ı 1 yapar ve kaynağı geri okuyarak alanları doğrular. `status` için `inbox`, `active`, `waiting`, `blocked`, `done` veya `cancelled` kullan. Son tarihi `metadata` içinde `due_at` alanına `YYYY-AA-GG` biçiminde yaz (`due` değil); kullanıcı tarih vermediyse alanı ekleme. Sorumluyu uydurma; kullanıcı bağlamından belirle veya eksikse sor. Yeni dosya `tasks/` altındadır; mevcut farklı konumdaki görevleri taşımadan `task-update` ile güncelle.

Başarılı çıkışa ek olarak dönen `id`, `kind`, `revision`, `status`, `owner` ve `source` alanlarını istekle karşılaştır. Yalnız status doğruysa veya dosya oluşmuşsa tamam sayma. Aynı ID veya dosya zaten varsa üzerine yazma.

Görev değişikliğinde mevcut revision'ı görevin dosyasından oku (`note-read` görev açmaz) ve `python3 beyin.py task-update --file PATCH_JSON` kullan. Dosya şeması:

```json
{"id":"benzersiz-gorev-id","expected_revision":1,"changes":{"status":"done"}}
```

Görev dosyası elle düzenlendiyse içindeki `revision` geride kalır; güncel sayıyı `python3 beyin.py context "görev başlığı" --compact-json` ya da `sync` sonrası `python3 beyin.py history GOREV_ID` gösterir. Çakışmada güncel kaydı yeniden oku; revision'ı tahmin ederek tekrar deneme. Başarı için komutun çıkış kodu ve geri okunan kaynak birlikte doğrulanır. Kaydı oluşturma, ödeme/gönderim gibi dış eylemin gerçekleştiği anlamına gelmez.

İşin bitişi önceden tanımlanmalıysa yeni görev metadata'sına `"completion_contract":"strict"` ve gözlenebilir `"completion_criterion":"..."` ekle. Bu görev `done` yapılırken `changes` içinde vault içindeki mevcut kaynak yollarından oluşan `"evidence_refs":["notes/sonuc.md"]` ver; eksik veya olmayan kaynak yazma işlemini durdurur. Bu kaynak görev kimliğini (`id`) ayrı bir sözcük olarak içermeli; `T-10` veya `T-1.2`, `T-1` yerine geçmez. Kimliği yalnız sonucu gerçekten kaydeden kaynağa yaz; ilgisiz bir dosyaya eklemek kanıt değildir. Ölçütü `done` güncellemesinde değiştiremezsin; değişmesi gerekiyorsa bunu önce ayrı bir güncellemeyle yap ve kullanıcıya söyle. Görevin kendi dosyası kanıt ref'i olamaz. Kanıt kaynağı kaybolursa görevi `done` dışı bir duruma alırken aynı güncellemede `"evidence_refs":[]` gönder; yeni kaynak eklemeden yeniden `done` yapma. `cancelled` için kanıt zorunlu değildir. Eski görevler opt-in yapmadan çalışır. `doctor` tamamlanmış eski görevleri bilgi olarak, bozuk strict sözleşmeleri dikkat gerektiren bulgu olarak listeler. Kanıt yolu bulunması işin bağımsız doğrulandığı anlamına gelmez.
"""),
    'bilgi': ('tekrar kullanılabilir sonucu `knowledge/` notuna dönüştürme, kullanıcının ileride kullanmak istediği fikir', '', r"""Kavram ve bağlantı notlarını konuşma içinde sen yazarsın. Bir sonuç tekrar kullanılabilir bilgi içeriyorsa önce `knowledge/index.md` ve yalnız ilgili kavramı oku. Mevcut notu kaynaklarıyla geliştir veya `knowledge/concepts/<konu>.md` oluştur: kısa açıklama, önemli noktalar, gerekçe/sınırlar ve kaynaklar. Kaynak kullanıcı beyanıysa bunu açıkça belirt. İki konu arasında gerçek bir ilişki varsa `knowledge/connections/` altında gerekçeli bağlantı kur; yapay bağlantı veya sırf kota doldurmak için kavram üretme. Mevcut knowledge/index.md kaydını tek satır olacak biçimde güncelle. Kullanıcının farklı bilgi düzeni varsa onu koru. Çelişkileri ve düzeltilen kararı kaynak/tarihle açıkla.

Kullanıcı ileride kullanmak istediği bir fikir verirse (tasarım, video, sunum, hediye) onu konusunun tek notunda topla: fikir başına bir iki satır, nereden geldiği ve hangi işe yarayacağı. Arama kelime eşleştirir, eşanlamlıyı bilmez; bu yüzden notun `aliases` alanına kullanıcının o işi isterken yazacağı sözleri koy, ör. `"aliases":["takvim ekranı","randevu sayfası"]`. Fikir bir işte kullanılınca satırının sonuna işin adını ve tarihi yaz.
"""),
    'kisi': ('konuşmada bir kişi hakkında kalıcı bilgi', '', r"""Kullanıcının hayatındaki insanlar (iş arkadaşı, hoca, müşteri, aile) dağınık notlarda değil, kişi başına bir notta yaşar: `notes/kisiler/<ad-soyad>.md`, `kind: person`. Kullanıcının mevcut bir kişi klasörü varsa onu kullan; yeni düzen dayatma. Konuşmada bir kişi hakkında kalıcı bilgi geçtiğinde (rol, kurum, kullanıcıyla ilişkisi, temas, söz verilen sonraki adım) önce `python3 beyin.py context "Ad Soyad" --compact-json` ile mevcut notu ara; varsa onu güncelle, yoksa `note-create` ile aç:

```json
{"source":"notes/kisiler/ayse-yilmaz.md","text":"# Ayşe Yılmaz\n\n## Beyan\n- 2026-10-12 (kullanıcı): Bölümde danışman hocam.\n\n## Çıkarım (onay bekliyor)\n\n## Temaslar\n\n## Kaynaklar\n","metadata":{"kind":"person","title":"Ayşe Yılmaz","aliases":["Ayşe hoca"],"facts":{"kurum":"Örnek Üniversitesi","rol":"Doçent","iliski":"danışman"},"visibility":"internal"}}
```

- `title` kişinin tam adı, `aliases` kullanıcının ona hitap ettiği kısa adlar ve kullanıcı adlarıdır; ikisi de aramada eşleşir, bu yüzden kişi adıyla sorulan soruda kart bağlama gelir. Aynı kişiye ikinci not açma; isim yazımı farklıysa alias ekle.
- Kullanıcının söylediği **Beyan** bölümüne tarihli girer ve istenmesini beklemeden kaydedilir. Senin tahminin (ör. iki kişinin birlikte çalıştığı) **Çıkarım** bölümüne gider ve kullanıcıya sorulana kadar olgu sayılmaz. Beyan ya da açık kaynakla zaten cevaplanmış şeyi tekrar sorma.
- Açık kaynaktan (kurum sayfası, yayın listesi) eklenen bilgi kaynağıyla birlikte **Kaynaklar** bölümüne bağlanır; kişinin kamusal mesleki faaliyetinin ötesine geçme.
- Sağlık, mahrem hayat, siyasi/dini görüş, finansal durum gibi hassas bilgiyi kişi notuna yazma; kullanıcı açıkça isterse notu `visibility: private` yap. Kullanıcı bir kişinin notunun silinmesini isterse sil.
- Kişiyle ilgili görev (ör. "Ayşe hocaya taslağı gönder") `task-create` ile görev olur; kişi notunda yalnız bağlantısı durur.
"""),
    'calisma-alani': ('çalışma alanı (Workspace) içinde arama, ana sayfası, kayıttaki belge bağlantısı', '', r"""Yeni sohbette bir Workspace işi sorulursa önce `python3 beyin.py workspace list`/`workspace inspect` ile kullanıcının söylediği görünen adı alan kimliğine eşleyin; iç kimliği kullanıcıdan istemeyin. Sonra `python3 beyin.py context "kullanıcının iş tarifi" --project ALAN --compact-json` çalıştırın. Normal `context` de sorguda tek bir aktif Workspace adı/ID'si geçiyorsa bu alanı otomatik seçer; birden fazla alan adı geçerse `--project` ile ayırın. Alan dışı sonuçlara dönmek için sorgudan alan adını çıkarıp genel arama yapmayın.

Esas kaydın `id`, `source` ve gövdesindeki güncel sonraki adımı doğrulayın. Alan sonucunda yalnız ana sayfa bağlantısı varsa, hedefi `note-read` veya kapsamsız aramayla açmayın; eksik üyeliği bildirin. Ana sayfa bağlantısı ikinci bir esas kayıt veya okuma/yazma izni değildir.

Başka projeye ait tek bir kaydı bu alanda okumak kullanıcıca önceden seçilmiş veya açıkça yetkilendirilmişse, esas notun frontmatter'ına normal `note-read`/`note-edit` ile `workspace_readers: [alan-id]` üyeliğini ekleyin ve eşitleyin. Yalnız devam sorusu veya bağlantı varlığı bu yetkiyi vermez. Var olan üyeleri koruyun; üyelik yalnız o kaydın okunmasına izin verir. İptalde yalnız ilgili üyeyi kaldırın. `private`, güvenilmeyen, engellenmiş veya dışlanan kaydı bu yolla açmayın; `remote_allowed: false` değerini değiştirmeyin. Ana sayfadan esas kayda yazmak için mevcut aynı proje ve görünürlük koşulları ayrıca geçerlidir.

Esas kaydın belge bağlantısını açmadan önce bağlantının yazıldığı **esas notun** `source` klasöründen çözün; `%20` gibi URL kodlarını çözün ve dosyanın halen var olduğunu doğrulayın. Eski yol artık yoksa güncel yolu kanıt olmadan tahmin etmeyin. Kesin göreli yol tek hedefe gidiyorsa onu verin. Yalnız basename taşıyan `[[Form.txt]]` gibi bağlantıda aynı isimli iki aday varsa hedefi belirsiz bildirin ve kullanıcıdan ayırıcı bilgi isteyin; `lint` bulduğu ilk adayı kesin hedef saymayın. Adayları yalnız kullanıcının izin verdiği alan ve kaynak envanterinde arayın; bütün kasayı dosya adıyla taramayın. Kasa dışındaki dosyaya erişim de kullanıcının verdiği dosya kapsamıyla sınırlıdır.

### Amaca uygun Workspace ana sayfası

Kullanıcı bir çalışma alanı istediğinde anlattığı amacı ve izin verdiği dosya kapsamını esas alın. Kayıtları, kaynak bağlantılarını, takip bilgilerini, planı ve kişisel not bölümlerini bu amaca göre önerin; sabit konu veya bölüm şablonu dayatmayın. Kullanıcının işini, tarihlerini veya ilerlemesini uydurmayın; dosyanın varlığı görev anlamına gelmez. Yalnız dosya adlarını görme izni varsa içerikleri açmayın. Amaç taslak için yeterliyse taslağı gösterin; yalnız taslağı değiştirecek bir belirsizlik varsa soru sorun. Açıkça verilmiş kapsam, seçim veya yazma iznini tekrar sormayın.

Kurulum yolunu istenen davranışa göre bir kez seçin:

- Yalnız gezinme, dosya envanteri veya serbest metin isteniyorsa göreli kaynak bağlantılarıyla normal `note-create`/`note-edit` kullanın. Olmayan `facts`, tarih, ilerleme veya görev üretmeyin. Yeni gerçek görev için `task-create` kullanın.
- Kullanıcı izinli mevcut notlardan seçilmiş tek satırlık skaler `facts` bilgisini sayfada eşitlemek istiyorsa doğrudan aşağıdaki `homepage-create` akışını kullanın. Önce boş sayfa oluşturmayın. Yalnız gösterilecek bilgi için `editable:false`, esas kaydı sayfadan da düzenleme isteği için `editable:true` seçin.

### Seçilmiş bilgileri esas kayda bağlama

Bağlanacak mevcut esas notları ve bilgileri kullanıcının isteğinden belirleyin; yalnız eksik seçim sonucu değiştirecekse sorun. JSON'u kullanıcıya doldurtmadan hazırlayın. Mevcut sayfa için `note-read` ile alınan `sha256` değerini, yeni sayfa için `null` kullanın. Kaynak ve sayfa güvenilir, aynı etkin proje kapsamında ve görünürlükte olmalıdır. Açık `project` alanı klasör eşlemesinden önce gelir; engellenmiş klasör kapsamı bağlanmaz. Proje alanı olmayan sayfa için `project:null` yazın; kaynakların projesini sırf bağlamak için değiştirmeyin.

```json
{"source":"notes/Başvurularım.md","expected_sha256":null,"title":"Başvurularım","project":"basvurular","selections":[{"source":"notes/Başvuru-Akşam.md","fields":[{"field":"facts.gorusme_tarihi","label":"Görüşme tarihi","editable":true}]}]}
```

İsteği geçici UTF-8 JSON dosyasına yazıp `python3 beyin.py homepage-create --file ISTEK_JSON` çalıştırın. Kaynak kimliği, değer ve gizli işaretleri komut güncel nottan okur. Eski SHA çakışmasında yeniden okuyup niyeti koruyan istek hazırlayın. Farklı seçimle zaten bağlı sayfayı yeniden oluşturma reddedilir; aynı denemeyi tekrarlamayın veya eski seçimleri silmeyin, ayrı sayfa gibi desteklenen bir seçenek sunun.

Mevcut başlık, gövde ve kişisel yazı korunur; esas kayıtlar bağlı alt başlıklarda, bilgiler ayrı maddelerde görünür. Düzenlenebilir değer esas kayda, kişisel not yalnız sayfaya aittir. Normal `note-edit`/`sync` iki yönü uzlaştırır; yalnız dosya açmak eşitleme değildir. `choose_value` çakışmasında ilgili iki değeri sunup seçimi yalnız o bilgiye uygulayın. `read_only_field` durumunda kaynağa yazmayın; sayfadaki hücreyi güncel kaynak değerine döndürün. `written`/`unchanged` yanında `workspace_homepages.conflicts` ve `warnings` alanlarını da kontrol edin; esas notun yazılması hücrenin eşitlendiğini kanıtlamaz. Yalnız doğruladığınız sonucu bildirin. Aynı oluşturma isteği eski sayfayı yeniden biçimlendirmez. CLI kabulü veya hazır taslak, konuşmalı kurulumun uçtan uca kabulü değildir.

### Örnek · Çalışma alanının ana sayfasını güncelleme

Aşağıdaki B-17 örneği, bağlı `facts` hücresi olmayan düz Markdown durum satırı içindir. Bilgi ana sayfaya `homepage-create` ile bağlanmışsa esas notu normal `note-edit` ile güncelle; sayfayı geri okuyup sonucu ve `workspace_homepages.conflicts`/`warnings` alanlarını kontrol et, aynı değişiklik için bağlı hücreye ikinci bir yazım yapma.

Kullanıcının amacına ve mevcut notlarına göre bir düzen öner. “İki kayıt da ana sayfanın yanında dursun” derse seçtiği klasörde mevcut notları kullan, yalnız eksikleri oluştur.

“Yanıt geldi, cuma tekrar bakacağım” dendiğinde proje içinde benzer kayıtları bul ve esas metinlerini oku. Örneğin gelen belgede B-17 yazıyorsa bu numarayı taşıyan kayda yanıtı, cuma günkü adımı ve özgün belgenin bağlantısını ekle. Kasa dışındaki dosyayı yerinde bırak ve mutlak yolundan bir Markdown bağlantısı üret (ör. `[Yanıt](file:///Belgeler/B-17%20yanit.pdf)`). Kanıt iki kaydı ayırmıyorsa yazmadan önce tek ayırıcı soru sor.

Esas kaydı geri oku. Ardından ana sayfanın son sürümünü oku ve `note-edit` ile yalnız `[[B-17]]` bağlantısının yanındaki eski durumu güncelle. Aynı satırdaki kullanıcı ekini ve diğer satırları koru. Ana sayfayı geri okuyup durumun kayıtla uyuştuğunu doğrula. İki yazım arasında kesinti olursa her ikisini yeniden oku ve yalnız eksik değişikliği uygula.
"""),
    'tercihler': ('`preferences` ayarları (ekonomik ya da manuel mod, otomatik kontroller, bağlam ve hafıza sınırları, bileşen susturma), sürüm sorusu, oturum hedefi', '', r"""Kullanıcı “ekonomik moda geç”, “otomatik kontrolleri kapat” veya “kontrol aralığını değiştir” dediğinde aşağıdaki ortak CLI'ı kullan. Önce `python3 beyin.py preferences` ile mevcut tercihleri oku; yalnız istenen alanları değiştir, sonucu geri oku. Windows'ta `py -3` kullan. Bu ayarlar Claude, Codex ve Antigravity için ortaktır ve güncellemede korunur.

- Ekonomik mod: `python3 beyin.py preferences --profile economical`
- Normal mod: `python3 beyin.py preferences --profile normal`
- Otomatik kontrolleri kapat / manuel kullanım: `python3 beyin.py preferences --profile manual`
- Aralığı 30 dakika yap: `python3 beyin.py preferences --interval-minutes 30`
- Otomatik bağlamı kapat, yerel kontroller devam etsin: `python3 beyin.py preferences --context-mode off`
- Daha az bağlam: `python3 beyin.py preferences --context-chars 2000`
- Receipt/note/task yazımlarında opt-in sır süzgeci: `python3 beyin.py preferences --secret-filter on`
- Oturum başı hafıza bağlamı kırpılıyorsa ayrı bütçe: `python3 beyin.py preferences --companion-context-chars 8000` (1000-24000, 0 `context-chars` kullanır; ayar bu makinedeki runtime klasöründe tutulur). Claude Code 10.000 karakteri aşan hook bağlamını dosyaya taşıyıp modele yalnız ilk ~2.000 karakteri gösterir; bu yüzden Claude Code oturumlarında otomatik bağlam 9.500 karakterde tutulur. Codex de 10.000 baytı aşan hook bağlamının ortasını keser; Codex oturumlarında bağlam bu yüzden 10.000 baytın altında tutulur. Daha büyük değeri yalnız kullandığın istemcinin bağlamı tam ilettiğini biliyorsan seç.
- Hafıza dosyası sınırları: `python3 beyin.py preferences --last-session-chars 3000 --threads-chars 8000` (0 kapatır; ayar bu makinedeki runtime klasöründe tutulur)
- Global köprüde projeyi tanıyan oturum başı (aynı projenin son receipt özeti ve tarihi gelen görevleri, başka projelerden yalnız sayı): `python3 beyin.py preferences --project-context on` (varsayılan kapalı; ayar bu makinedeki runtime klasöründe tutulur)
- Aynı vault'ta açık başka oturum varsa ilk istemde tek satırlık uyarı (yalnız oturum kimliği ve süre, istem metni yok): `python3 beyin.py preferences --parallel-sessions on` (varsayılan kapalı; ayar bu makinedeki runtime klasöründe tutulur). Satır gelirse aynı dosyaya dokunmadan önce diskten yeniden oku ve commit öncesi `git status` bak.
- Bileşen veya skill susturma: `python3 beyin.py preferences --exclude-component skills/beyin-doktor` (geri açmak için `--include-component`; ayarlar `.beyin-exclusions.json` dosyasında tutulur, sonraki güncelleme veya kurulumda uygulanır)

Normal: her hook olayında yerel kontrol, oturum başı ve mesajlarda en çok 5000 karakter ek bağlam; hiç tercih kaydedilmemişse Claude Code ve Codex'te oturum başı 8000. Ekonomik: yeni oturumda taze kontrol ve en çok 2000 karakter bağlam; sonraki olaylarda kontroller arası en az 15 dakika. Manuel: otomatik iş başlatma ve bağlam kapalı; açık `context`, `sync`, not/görev ve receipt komutları çalışır. Sadece aralığı değiştirmek manuel modu açmaz; kullanıcı kontrolleri yeniden açmayı istiyorsa `--auto-sync on` kullan.

Aralık bir zamanlayıcı değildir: süre dolduktan sonraki istemci olayında kontrol yapılır. Uygulamalar kapalıyken çalışmaz. Seyrek kontrol veya manuel modda bilgi gerektiğinde `context` komutuyla kaynağı tazele; eski oturum bağlamını güncel varsayma. Önceden başlamış iş bitmiş olabilir; kapatma sonraki işleri durdurur.

Varsayılan V3 motoru Luna, Sonnet veya başka bir modele otomatik çağrı yapmaz. Kullanıcının ayrıca açıkça etkinleştirdiği Jev auto_context özelliği bunun dışında, sınırlı ve opsiyonel uzak danışmadır. Yerel kontrol token tüketmez; ajanın yazdığı sonuçlar ve okuduğu/eklenen bağlam istemcinin kullanımına girer. Karakter sınırı token sayısı veya ücret garantisi değildir. Kullanıcının ayrıca kurduğu 15 dakikalık ajan otomasyonu bu ayarla yönetilmez; onu ayrı incele. İstek olmadan ücretli zamanlayıcı, model runner veya yeni bağımlılık ekleme.

`doctor` içindeki `updates` en son sürüm kontrolünü gösterir; ağ hatası güncel olunduğunu kanıtlamaz. Yalnız sürüm sorusunda `beyin.py update --check --metadata-only` kullan. Güncelleme talebini beyin-guncelle skill'ine yönlendir.

Oturum hedefi özelliği açıksa kullanıcı yön değiştirdiğinde `goal --session ID --harness claude|codex|pi --set "yeni hedef"` ile kısa hedefi güncelle (`--harness` yalnızca `claude`, `codex` veya `pi` kabul eder). Checkpoint çıktısındaki hedefte adı geçmeyen notları kullanıcıyla değerlendir. Hedefi paylaşılan Last-Session kartına aktarmak istendiğinde karta `"include_goal": true` ekle.
"""),
    'jev': ('kullanıcı Jev ya da Laya isterse, kaynaklı karar incelemesi', '', r"""Jev varsayılan kapalıdır. Kullanıcı istemeden açma, API anahtarı isteme veya her tur yeni danışma işi kurma. `python3 beyin.py jev status` ile mevcut ayarı oku. Kullanıcı kapatmayı istediğinde `python3 beyin.py jev off` çalıştır ve sonucu doğrula. Açık proje içinde isteğe bağlı arama: `python3 beyin.py context "konu" --project PROJE --jev`. Otomatik tur danışması ayrıca `jev on --enable auto_context` gerektirir. Kullanıcı anahtarsız yerel model isterse ayrı kurulmuş `laya-serve` (`LAYA_HOST=127.0.0.1`, `LAYA_PORT=8765`) için `python3 beyin.py jev shadow --provider laya`, ardından `jev status --check`. Laya'yı veya PyTorch'u Beyin ortamına kurma. Laya yalnız gölge modda çalışır: puanları ölçüm için kaydedilir, hiçbir sonucu değiştirmez; `jev on --provider laya` reddedilir (`laya_shadow_only`). Gönderim kuralları Jev ile aynıdır. Jev'e dönüş: `jev on --provider typesafe`.

Önerilen kalıcı bilgi için önce özgün kaynağı, kapsamı, tarihi ve tam alıntıyı incele. Kullanıcı bu danışmanı etkinleştirmişse `python3 beyin.py jev-memory --project PROJE --file PROPOSAL_JSON` mevcut `review` özelliği altında tek istekte destek, kesinlik, bilgi türü ve önceki kayıtla ilişkiyi değerlendirebilir. JSON: `status: proposed`, `project`, `claim`, `evidence` listesinde `record_id`, `source_sha256` (`context --json` çıktısında), `quote`; isteğe bağlı `prior_record_ids` en fazla dört aynı-proje kaydıdır.

Sonuç hiçbir zaman kayıt onayı veya görev tamamlandığının kanıtı değildir. Geçici fikirleri tercihe dönüştürme, başka projedeki farkı çelişki sayma. Belirsiz, eski, iptal edilmiş veya tam bağlamı sığmayan kaynakları açıp incele. Son karardan sonra yalnız gerekli `note-create`, `task-update` ve receipt akışını kullan. Jev olmadan aynı kaynak incelemesini mevcut konuşmada yap; temel hafıza akışını durdurma.

`remote_allowed: false` kaydı yerelde tutar, başlığı dahil Jev'e göndermez. `visibility: private` otomatik bağlama da girmez. Kullanıcının mahremiyetini model puanıyla aşma. Yerel devam referanslarını geçmiş konuşmanın tamamı gibi sunma.
"""),
    'kural': ('kullanıcının düzeltmesi ya da kalıcı kuralı (Kurallar.md, kapsam etiketi)', r"""- Kurallar.md: kullanıcı açıkça düzelttiğinde kuralı beklemeden, bir iki satırda ve tarihiyle kaydet; ama önce hedefini seç. Düzeltme tek bir projeye ya da alana aitse kuralı `mevcut-proje-klasörü/Kurallar.md` (resmî şablonda `🏰 300-Projects/<proje>/Kurallar.md`, eski kasalarda `projects/<proje>/Kurallar.md`; aynı proje için ikinci klasör açma) dosyasına yaz; Kurallar.md'de yalnız `[kapsam: <proje>]` etiketli tek satır kalsın (ör. `- [kapsam: <proje>] <proje> işinde önce mevcut-proje-klasörü/Kurallar.md dosyasını oku.`). Kurallar.md'ye tam metin yalnız her işte geçerli kural girer. Bu dosya her oturum başında karakter bütçesiyle yüklenir; uzun dosyada önce gerekçeler, sonra ortadaki kurallar kırpılır. Ayrıntı gerekiyorsa eski maddenin tam metnini aynı klasördeki `Kurallar-Detay.md` notuna tarihiyle aynen kopyala ve kısa kuraldan oraya bağlantı ver. Kaynağın görünürlüğünü ve proje kapsamını koru. Tek seferlik biçim isteğini evrensel kişilik kuralı yapma. Eklemeden önce aynı kapsamdaki kurallara bak: benzerini birleştir, çelişeni açıklayarak düzelt; kısaltırken ve birleştirirken koşulu ve istisnayı koru.
- Kapsam etiketi: `[kapsam: <proje>]` ya da `[scope: <proje>]`, satır başında `-`, `*`, `+` veya `1.` ile açılan bir liste maddesinin içinde durur (madde boş satıra ya da başlığa kadar sürer); virgülle birden çok proje ya da alan adı verilir, `genel` ve `global` etiketsiz kuralla aynıdır. Hook etkin projeyi istemci etiketinden, çalışma dizininden veya sorguda geçen tek bir bilinen projeden çözer; belirsiz eşleşmede proje seçmez. Etkin proje çözülürse bu etiketle başka projelerin maddelerini eler; o zaman vault kökündeki resmî `🏰 300-Projects/` veya keşfedilen numaralı proje klasörlerinde, eski `projects/`, `Projeler/` ya da `projeler/` altında o adı birebir taşıyan klasörün `Kurallar.md` dosyasını da ekler. Claude Code proje adı göndermese de hook çalışma dizini ve sorgudan yerel çözümleme yapar; proje çözülemezse etiketli kurallar korunur, işaretçiyi görünce dosyayı kendin aç. Bu seçim yalnız proje kurallarını etkiler, arama kapsamını değiştirmez.
""", ''),
    'arsiv': ('`Memory hygiene:` uyarısı, `companion-compact`', r"""Hook bağlamının başında `Memory hygiene:` uyarısı varsa dosyaya özel yönlendirmeyi izle ve yalnız ilgili bölümü oku. `python3 beyin.py companion-compact` komutunu yalnız ana companion dosyası için uyarı açıkça önerirse çalıştır (Windows'ta `py -3 beyin.py companion-compact`; önizleme için `--dry-run`). Komut ana companion klasöründeki sınırı aşan Last-Session.md ve Threads.md dosyalarında `## Previous`/`## Önceki` ve `## Closed`/`## Kapanan` bölümlerini, ardından en eski tarihli kayıtları kelimesi kelimesine companion klasöründeki `Arşiv/` altına, aylık ve `visibility: private` bir dosyaya taşır. `## Beklemede` bölümü taşınmaz ve sınıra sayılmaz. Devir kartının ve her konunun en yeni tarihli kaydı yerinde kalır; hiçbir metin silinmez, özetlenmez, model çağrılmaz. Taşımadan sonra hala sınırı aşan dosyanın kalan tam metnini de aynı arşive kelimesi kelimesine yedekler; `--dry-run` hiçbir şey yazmaz. Çıktı `needs_rewrite` derse önce yedeği doğrula (`tam metin arşive yedeklendi`, JSON'da `backup: written` veya `exists`), sonra dosyayı sınır içinde kendin yeniden yaz ve çıkardığın ayrıntı için arşiv dosyasına bağlantı bırak. Yedek yoksa yeniden yazma. Arşivi bağlama yükleme; eski bir ayrıntı gerekirse yalnız ilgili arşiv dosyasını aç.
""", ''),
}


def sections(vault):
    """{name: (when, text)} for this vault: the installer cuts the same identity steps from SKILL.md."""
    from beyin_v3_parts import read_switches, stopped
    identity = IDENTITY_PART not in stopped(read_switches(vault))
    found = {}
    for name, (when, own, shared) in SECTIONS.items():
        text = '\n'.join(filter(None, (own, shared))) if identity else shared.replace(GOAL_TO_CARD, '')
        if text:
            found[name] = (when, text)
    return found


def main(names, vault, as_json, print_error):
    found = sections(vault)
    unknown = [name for name in names if name not in found]
    listing = '\n'.join(['Kullanım: beyin.py rehber <ad> [<ad> ...]', *(f'- {name}: {when}' for name, (when, _) in found.items())])
    if unknown:  # nothing is handed out for a call that is partly wrong
        message = 'Bu kasada olmayan bölüm: ' + ', '.join(unknown)
        if as_json:
            print_error({'error': 'SystemExit', 'message': message + '. Olanlar: ' + ', '.join(found)})
        else:
            print(listing + '\n' + message, file=sys.stderr)
        return 2
    if as_json:
        print(json.dumps({name: found[name][1] for name in names} or {name: when for name, (when, _) in found.items()},
                         ensure_ascii=True, indent=2))
    elif names:
        print('\n'.join(f'# beyin: {name}\n\n{found[name][1]}' for name in names), end='')
    else:
        print(listing)
    return 0
