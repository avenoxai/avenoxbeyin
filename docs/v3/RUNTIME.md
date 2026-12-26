# Yerel çalışma sözleşmesi

Bu belge Beyin'in yerel motorunun ne yaptığını, neyi nerede sakladığını ve sınırlarını anlatır. Komutlar kasa klasöründe çalışır; Windows'ta `python3` yerine `py -3` yaz.

**Komutlar:** [Çalışma alanları, lint ve MOC](#çalışma-alanları-bağlantı-denetimi-ve-moc) · [Proje klasörleri](#proje-klasörü-kapsamlarını-yönetme) · [Açık arama](#açık-arama) · [Not geri bildirimi](#not-kullanımı-ve-geri-bildirim) · [Oturumu geri alma](#onaylanan-oturum-geri-alması) · [Receipt görünümünü kurtarma](#receipt-görünümü-çakışması-ve-kurtarma) · [Öğrenim incelemesi](#öğrenim-incelemesi) · [Öğrenim adayları](#öğrenim-adayları) · [Yolculuk](#aylık-yolculuk) · [Oturum hedefi](#oturum-hedefi) · [Kayıt bildirimi ve kasa dışı iş](#kayıt-bildirimi-ve-kasa-dışı-iş)

**Çalışma ve sınırlar:** [Pasaj önbelleği](#pasaj-önbelleği-ve-süre-sınırı) · [Kanca süreleri](#kanca-süreleri) · [Otomatik arama](#otomatik-arama) · [Depo ve kasa bağı](#depo-ve-kasa-bağı) · [Geçmiş ve saklama süresi](#geçmiş-ve-saklama-süresi) · [Yazım kaydı](#oturum-yazım-kaydı) · [Yönetilen yollar](#yönetilen-yollar-ve-kullanıcı-katmanı)

## Çalışma alanları, bağlantı denetimi ve MOC

```sh
python3 beyin.py workspace plan kariyer
python3 beyin.py workspace provision kariyer
python3 beyin.py lint --folder notes
python3 beyin.py moc --folder knowledge
```

`workspace`, `lint` ve `moc` yalnız çağrıldığında çalışır; SessionStart, `sync` ve `doctor` bunları çalıştırmaz. `workspace list`, `inspect`, `plan`, `provision --dry-run` ve `lint` salt okunurdur ve durum klasörü oluşturmaz.

### Çalışma alanı

- Ad, tür, yaşam döngüsü, kural dosyası, not kökleri ve kurulum durumu kasa kökündeki `.beyin-workspaces.json` dosyasındadır. Klasör bağlantıları `.beyin-projects.json` içindeki `folders` haritasında kalır; kaynaklar her okumada bu haritadan türetilir. Kaydı olmayan projeler `registered: false` ile listelenir. Bozuk ya da daha yeni şemalı kayıt dosyası değiştirilmez.
- `provision <id>` klasörleri, `Kurallar.md` ve `MOC.md` şablonlarını oluşturur, klasörleri bağlar ve doğrular. Var olan dosya korunur. Proje klasörü kasadaki proje üst klasörünün altında açılır (sırayla `projects`, `Projeler`, `🏰 300-Projects` gibi adlar aranır); hiçbiri yoksa `projects/<id>` olur. `--source` verilse de bu klasör ve not kökü bağlanır (`plan` çıktısındaki `bindings`).
- Kurulum başlarken `provision.status: pending` yazılır. Hatada yalnız bu denemenin kendi dosyaları, boş klasörleri, bağlantıları ve kaydı geri alınır. Geri alınamayan kalırsa durum `failed` olur ve `reconciliation` ne kaldığını söyler; aynı komut kaldığı yerden tamamlar.
- `disconnect <id> --source <klasör>` yalnız bağlantıyı kaldırır; klasöre ve notlara dokunmaz. `archive` kapsamı değiştirmez, alanı listeden gizler (`list --all` gösterir, `unarchive` geri getirir).

Alan ana sayfaları: [WORKSPACE-HOMEPAGES.md](WORKSPACE-HOMEPAGES.md).

### lint

`lint [--folder <klasör>]` kırık wikilink'i, eksik başlık veya eki, yetim notu ve gelen bağlantısı olmayan notu raporlar. Hiçbir dosyayı değiştirmez.

- Kısmi yol (`[[klasör/not]]`) ve ekler Obsidian'daki gibi ad ve yol sonuyla çözülür. Kod blokları, satır içi kod ve `%% yorum %%` sayılmaz. `[etiket] (açıklama)` bağlantı değildir; `]` ile `(` bitişik olmalıdır.
- `[Kılavuz](not.md#kurulum-kılavuzu)` biçimi başlıktan üretilen kısa adresle eşleşir: aynı adresi üreten başlıklar `-1`, `-2` alır, satır içi kodun metni adrese katılır, `İ` için `i̇` ve `i` kabul edilir. Wikilink başlık metniyle, `[[not#^kimlik]]` hedefteki satır sonu `^kimlik` işaretiyle eşleşir.
- Hassas ve arşiv klasörleri, kurulum klasörleri, `visibility: private` notlar, ön bilgisi okunamayan veya UTF-8 olmayan notlar ve `AGENTS.md`, `Setup.md` gibi hiç indekslenmeyen adlar taranmaz. Diskte duran böyle bir nota ya da hassas veya arşiv klasöründeki bir eke giden bağlantı `broken_links` yerine `withheld_targets_count` içinde sayılır. UTF-8 olmayan notları `sync` uyarısı ve doctor adıyla gösterir.
- Kökteki `receipts/` klasörünün düz `.md` dosyalarına tam kasa yoluyla verilen bağlantı çözülür; gövde ve `#başlık` denetlenmez. Yalın ad veya olmayan receipt kırık sayılır.
- Kısa ad birden çok görünür nota uyuyorsa `ambiguous_links` kaynağı, satırı, hedefi ve `candidate_count` değerini verir. Bu uyarı tek başına `status` değerini değiştirmez; aday yolları listelenmez.
- `index.json` ile dışlanan notlar yetim ve bağlantısız bulgularına girmez. Bağlantı hedefi olmaya devam ederler ve kendi kırık bağlantıları görünür.
- Toplam sayılar tamdır; listeler en çok 100 kayıt taşır, kalanı `truncated` sayar; tamamı için daha dar bir `--folder` ver. `folder_counts` kırpmadan önceki bulguları kaynak notun klasörüne göre sayar (`.` kasa kökü, en çok 100 klasör); kalanı `folder_counts_remaining` içindedir.

### moc

`moc [--folder knowledge] [--file MOC.md]` hedef klasördeki düz bir `.md` dosyasına not haritası yazar. Notlar Türk alfabesine göre sıralanır.

- Dosya yoksa oluşturulur. Varsa yalnız tek bir `<!-- beyin-moc:start -->` ve `<!-- beyin-moc:end -->` çiftinin arası yenilenir; işaretsiz dosyaya dokunulmaz, işaretleri istediğin yere elle ekle. `CLAUDE.md`, `AGENTS.md`, `Kurallar.md` gibi talimat ve companion adları kabul edilmez.
- MOC yalnız kendi okurlarının görebileceği notları listeler: proje kapsamı aynı olmalı, görünürlük MOC'unkinden dar olmamalı, not güvenilmeyen ya da reddedilmiş olmamalıdır. Atlananlar `skipped` içinde sayılır. Proje klasörleri için ayrı `moc --folder <klasör>` çalıştır.
- Jev'e gönderilmeyen notun başlığı (`remote_allowed: false`, `sensitivity: sensitive`, `.beyin-remote.json`, `daily/`) yalnız kendisi de yerelde tutulan bir MOC'a yazılır (`skipped.local_only`). Hepsini listelemek için MOC'un ön bilgisine `remote_allowed: false` ekle.
- Etiket ön bilgideki `title`, yoksa kod bloğu dışındaki ilk H1, o da yoksa dosya adıdır. Yolunda `[`, `]`, `|`, `#`, `^`, satır sonu veya MOC işareti geçen not bağlanamaz (`skipped.unlinkable`).
- Kapsam dosyası değişince `moc` komutunu yeniden çalıştır. Değişiklik yoksa dosyaya yazılmaz.
- Dosya yazımdan hemen önce yeniden karşılaştırılır; bu arada değiştiyse yazılmaz ve komutu yeniden çalıştırman istenir. Obsidian Beyin kilidini kullanmaz: bir editör dosyayı tam yeniden adlandırma anında yeni bir dosyayla değiştirirse bu engellenemez.

## Proje klasörü kapsamlarını yönetme

```sh
python3 beyin.py project-scope list
python3 beyin.py project-scope add --folder "Projeler/Deneme" --project deneme
python3 beyin.py project-scope remove --folder "Projeler/Deneme"
python3 beyin.py project-scope prune
```

`list` (eylemsiz çağrı da) yalnız okur; ötekiler `.beyin-projects.json` dosyasını düzenler. `prune` bulunamayan klasörleri ve geçersiz yolları çıkarır. Bozuk veya symlink dosyanın üzerine yazılmaz; önce onu onar.

`--shared-unscoped on`, hiçbir projeye atanmamış uygun notları bütün açık proje sorgularına ekler; dış proje köprüsü de buna dahildir. Başka projenin veya `private` notlarını açmaz. Varsayılan kapalıdır. Yalnız `add` ile kullanılır; var olan bir eşlemede ayarı değiştirmek için aynı `add` komutunu yeniden çalıştır:

```sh
python3 beyin.py project-scope add --folder "Projeler/Deneme" --project deneme --shared-unscoped on
```

Kapatmak için aynı komutu `--shared-unscoped off` ile çalıştır. Bayrağı vermezsen kayıtlı değer korunur.

- Bulunamayan klasör uyarı verir, öteki projelerin sorguları sürer.
- Kasa dışına çıkan, mutlak ya da `.` içeren yol, boş proje adı veya iki projeye atanmış klasör stderr uyarısıyla atlanır. İşaret ettiği klasör hiçbir projeye açılmaz ve girdi düzeltilene kadar `shared_unscoped` kapalı sayılır.
- Bozuk JSON veya bilinmeyen anahtar, açık proje çağrısını hatayla durdurur.

## Açık arama

```sh
python3 beyin.py context "Kombi bakımı ne zaman"
python3 beyin.py context "Kombi bakımı ne zaman" --also "boiler service"
python3 beyin.py context "Xorblat" --near-name
```

Arama kelime tabanlıdır; embedding veya model kullanmaz. En çok 5 kayıt ve 8.000 karakter döner (`--limit`, `--budget-chars`). `--no-sync` var olan indeksi okur, hiçbir şey yazmaz.

- **İkinci ifade.** `--also` aynı kapsamda bir ifade daha arar ve sonuçları sırayla karıştırır; ilk ifade önce gelir. İki ifade farklı çalışma alanları adlandırıyorsa `--project` ver. `--file` ve `--jev` ile kullanılamaz.
- **Eksik kelimeler.** `unmatched_terms`, dönen kayıtlarda geçmeyen soru kelimeleridir (`--also` için `also_unmatched_terms`). Konunun kasada olmadığını kanıtlamaz: kırpma, sonuç sınırı, gizlilik süzgeci veya eş anlamlı da neden olabilir.
- **Soru kalıpları.** `--strip-fillers` Türkçe soru kalıplarını aramadan çıkarır; `--jev` ile kullanılmaz.
- **Yazım hatası.** Tek yakın aday bulunursa sonuç gelir ve `corrected_terms` düzeltmeyi gösterir; örneğin `{"zorbat": "zorblat"}`.
- **Yakın ad.** `--near-name` en az beş harfli bilinmeyen bir kelime için görünür başlık ve takma adlarda tek yakın adı arar. Dikte hataları için `knowledge/v3/query-aliases.json` dosyasına `{"zorbat":"zorblat"}` yazabilirsin (bayrak gerekmez). Kullanılan düzeltme `query_corrections` alanındadır.

**Terim sözlüğü.** Notta "kimlik doğrulama" geçerken "auth" diye arayabilmek için `knowledge/Sozluk.md` notuna satırlar ekle: `- auth = kimlik doğrulama = login`. Çok sözcüklü terimin bütün sözcükleri soruda geçmelidir.

- Eş anlamlıları yalnız elle çalıştırılan `beyin.py context` kullanır; otomatik bağlam ve `--jev` kullanmaz. Sözlük yine sıradan bir nottur: soruyla eşleşirse otomatik bağlama girebilir, Jev açıksa ona da gönderilebilir. İstemiyorsan ön bilgisine `remote_allowed: false` ekle; bu, Jev'e gönderimi kapatır, otomatik bağlamı kapatmaz.
- Doğrudan eşleşmeler ve sıraları değişmez, eş anlamlıdan gelenler kalan yerlere girer.
- İlk 64 KiB ve 512 satır okunur. Terim başına en çok 8, sorgu başına en çok 16 kelime eklenir.
- Gizli, arşivlenmiş veya `supersedes` ile yerine geçilmiş sözlük kullanılmaz.

Bütçe paylaşımı ve aday listesi (`--share`, `--list`), projesiz aramanın isteğe bağlı kuralları ve `retrieval.json`: [PREFERENCES.md](PREFERENCES.md).

## Not kullanımı ve geri bildirim

Otomatik bağlamın getirdiği not yanlış veya eskiyse:

```sh
python3 beyin.py feedback notes/pompa.md wrong --session OTURUM
python3 beyin.py feedback --list
```

Değer `ok`, `wrong` (yanlış) veya `stale` (eskimiş) olur. `--session` için kancanın `Receipt session` değerini veya istemcinin oturum kimliğini ver; verilmezse geçerli istemci sürecinin kimliği kullanılır. Hedef, o oturumun son turunda sunulan notlardan biri olmalıdır. Geri bildirim notu değiştirmez.

- `feedback --list` ve açılıştaki `Notes marked wrong or stale more often than ok: N` satırı, olumsuz oyu `ok` sayısından fazla olan görünür notları sayar. Notu düzeltmek eski oyları silmez. Açılış denetimi en çok 64 işaretli not ve 512 KiB okur; aşılırsa satır çıkmaz. `--list` sınırsızdır.
- Aynı not **aynı sürümüyle** yeniden sunulursa yanında `local_feedback` görünür: ajan kullanmadan önce kaynağı kontrol etmelidir. Aynı sürüme verilen `ok` bunu kaldırır; düzenlenen veya taşınan nota geçmez. Sıralamayı ve açık `context` sonucunu değiştirmez.
- `doctor`, son 30 günde en az 10 kez sunulup hiç receipt atfı ve `ok` almayan notları sayar.

Sayaçlar makineye özel `note-usage.sqlite3` dosyasındadır. Not kimliği, yol, sayılar, zaman ve oturum özeti tutulur; not ve istem metni tutulmaz. Yalnız `public` ve `internal` notlar sayılır; hassas, özel ve güvenilmeyenler sayılmaz. Yolunda `key`, `token`, `secret`, `password`, `credential`, `private` ya da `.env` geçen not da sayılmaz (`keyword` gibi sözcükler engel değildir); ona verilen geri bildirim kaydedilmez, hata nedenini söyler. En çok 2.000 not, 2.000 oturumun son turu ve 2.000 sürüm uyarısı saklanır; son 20.000 teslimattan biri yinelenirse iki kez sayılmaz. Dosya kilitliyse kayıt atlanır, bağlam yine gelir; o oturum yeni bir tur kaydedene kadar geri bildirim kabul etmez.

## Onaylanan oturum geri alması

```sh
python3 beyin.py session-undo --session-key ANAHTAR --plan
python3 beyin.py session-undo --session-key ANAHTAR --apply PLAN_ID
```

`ANAHTAR`, kancanın ve receipt'lerin gösterdiği 24 haneli değerdir; istemcinin ham kimliği için `--session ID` kullan. `--plan` varsayılandır ve bir şey değiştirmez. Çıktıdaki `apply_actions` değişecek dosyaları, `plan_id` onay kodunu gösterir. `--note notes/A.md` tek notla sınırlar; `--apply` ile de aynı seçimleri ver. Anahtarda birden çok istemcinin satırı varsa `--client` gerekir (OMP için `pi`).

- Plan her not için `candidate` (bayt bayt aynı yedeği var), `already_at_target` veya sebebiyle `skip` verir. Yalnız oturumun notun sonundaki kendi CLI yazımları adaydır. Araya başkasının yazımı girdiyse (`chain_break`) not geri alınmaz; editör düzenlemeleri de geri alınmaz.
- Oturumun `notes/` veya `knowledge/` altında oluşturduğu not silinmez, `.beyin-note-write/session-undo/` içine taşınır; çıktı yolu gösterir. Böyle bir not `notes` listesinde `skip` görünse de `apply_actions` içinde `archive` olarak yer alır ve taşınır. Bunun için dosya sisteminin sabit bağlantı desteği gerekir.
- **`ownership: unverified`:** kayıt, notu son kimin yazdığını kesin kanıtlamaz. Uygulamadan önce notu ve yedeği kontrol et.
- Dosyalardan biri sonradan değiştiyse plan geçersizdir. Uygulama hedefleri kasa yazım kilidi altında yeniden denetler ve her notu önce yedekler. Sonradan elle değiştirilmiş dosyanın üzerine yazılmaz. Eski metne dönüş geçmişte yeni bir sürümdür.
- Bir hata öteki yazımları geri çevirir. İşlem yarıda kesilirse aynı kodla `--apply` önce onu geri çevirir (`rolled_back`), bir kez daha çalıştırmak planı uygular.
- Aynı notlarda kesilmiş işlem varken yeni plan reddedilir. Bekleyen kod `pending_transactions` alanındadır; önce onu yeniden çalıştır, sonra yeni plan al. Okunamayan işlem kaydı da bekleyen sayılır. `foreign_pending_transactions` başka cihazın ya da eski durum klasörünün kaydıdır ve engellemez.
- Dosyalar tek tek değişir; kasayı o sırada okuyan başka bir program ara durum görebilir.

## Receipt görünümü çakışması ve kurtarma

`daily/v3/YYYY-MM-DD.md` ve `knowledge/v3/outcomes.md` receipt'lerden üretilir. Bunları elle düzenlediysen veya bu makinede takip geçmişi yoksa Beyin dosyayı korur, yenilemez ve `kind: receipt_view` uyarısı verir (`status: degraded`). Notlar, bağlam ve yeni receipt'ler çalışmaya devam eder. Kurtarmak için:

```sh
python3 beyin.py sync --recover-views
```

Çakışan dosya görünümün yanındaki `.archive/` klasörüne kopyalanır, sonra görünüm yeniden üretilir. Çıktı arşivin yolunu gösterir. Kendi eklemelerini oradan uygun bir nota taşı. Komut receipt'leri ve veritabanını silmez; arşiv yazılamazsa görünüm değişmez, symlink arşiv kabul edilmez.

- Uyarı `receipt`, `task-update`, `context` ve `recap` JSON'unda `source_sync.warnings` altındadır; `history` onu stderr'e yazar. Doctor'da güncel durum `sync_status` ve `receipt_view_conflicts` alanlarındadır; `hook-health.json` yalnız son kanca çalışmasının ham kaydıdır.
- **Obsidian'da ad değiştirme çakışma değildir.** Bir notu yeniden adlandırınca ya da taşıyınca Obsidian eski receipt'lerdeki ve görünümlerdeki bağlantıları da günceller. Receipt'te yalnız not bağlantısının hedefi değiştiyse Beyin yeni hedefi izler; görünüm de yenilenmeye devam eder. Bağlantının görünen metni, web adresi veya özetin başka bir yeri değiştiyse çakışma (`receipt_divergence`) bildirilir; receipt'i eski metnine döndür.
- Yalnız satır sonu (CRLF/LF) farkı elle düzenleme sayılmaz. Eski sürümün ürettiği görünüm, içeriği kayıtlı özetle kanıtlanabiliyorsa kendiliğinden yenilenir; kanıtlanamıyorsa korunur ve yukarıdaki komut gerekir.
- Üretilen görünüm, başlığı silinse veya sabit bağlantıyla başka adla dursa bile not olarak dizine girmez. Önceden yanlışlıkla girmişse otomatik bağlamdan saklanır. Yerine sonradan yazılan gerçek not dizine girer.
- Arşivin yanında `.provenance.json` varsa ikisini birlikte sakla; durum klasörü kaybolduğunda sabit bağlantılı kopya onunla tanınır.
- macOS ve Linux'ta arşiv, görünüm değişmeden önce diske `fsync` ile yazılır. Windows'ta klasör `fsync` desteği yoktur. İkisi de elektrik kesintisine karşı kesin güvence değildir.

## Öğrenim incelemesi

```sh
python3 beyin.py learn --review
```

Son 7 UTC gününün en yeni 100 receipt'inde, bir kavram notuna bağlanmamış öğrenimleri gösterir. Son eşitlemenin dizinini salt okunur açar; dosyalar değiştiyse önce `sync` çalıştır. Model çağırmaz, not yazmaz, aday defterini değiştirmez.

- `missing_label` "Öğrenilen:" satırı olmayan, `empty_label` satırı boş, `declared` en az bir öğrenim bildiren receipt sayısıdır. `Öğrenilen: yok` bildirim sayılmaz.
- `with_concept_ref` bir kavram notuna atıf sayar; notun güncellendiğini veya dersin doğru olduğunu kanıtlamaz. Üretilmiş notlar (`generated: true`) ve `knowledge/index.md` kavram notu sayılmaz.
- `pending` ayrı madde sayısıdır. `items` en çok 10 maddeyi, önce en çok farklı oturumda tekrarlananları verir. Aynı beyan ve aynı kaynaklar tek maddedir. Aynı beyanla ve kaynaklarla daha yeni bir receipt kavram notu da gösterirse madde düşer.
- `missing_sources` en yeni 10 etiketsiz receipt'in yoludur. `truncated` bir sınıra takılındığını söyler. Özet metni ve oturum kimlikleri çıktıya girmez.
- Özel, güvenilmeyen veya eksik kaynaklı, elle girilmiş, gizlenmiş özetli ve kasa dışı iş receipt'leri listeye girmez. 16.384 karakteri geçen veya dizinden farklı olan receipt atlanır.

`doctor` aynı incelemeyi özetler. SessionStart yalnız açılışta gösterilen son receipt'e ve en çok 8 kaynağına bakar. Sonraki adım: [doğrulama ve kavram notuna aktarma](PREFERENCES.md#yeni-oturuma-kalan-öğrenimleri-gözden-geçirme).

## Öğrenim adayları

```sh
python3 beyin.py learn --candidate "Ders metni" --source notes/kombi.md --scope PROJE
python3 beyin.py learn --list --all
python3 beyin.py learn --resolve distilled --scope PROJE --session OTURUM
```

Adaylar durum klasöründeki `learning-state.jsonl` defterinde bekler; not olmaz. `--resolve` değeri `distilled` ya da `discarded` olur.

- **Kapsam.** `--list --scope PROJE` o projenin ve global adayları gösterir. `--resolve --scope PROJE` yalnız o projeyi, `--scope global` yalnız globali sonuçlandırır; kapsamsız `--resolve` seçilen oturumun bütün kapsamlarını kapatır. `--source YOL` eklersen yalnız o kaynağın adayları kapanır.
- **Oturum.** `--list` oturum verilmezse hepsini gösterir. `--resolve` varsayılan olarak geçerli oturumu kullanır; hepsi için `--all` gerekir. Varsayılan oturum, ilk bulunan istemci kimliğidir: `CLAUDE_CODE_SESSION_ID`, `ANTIGRAVITY_CONVERSATION_ID`, `BEYIN_V3_SESSION_ID`, `PI_SESSION_ID`, `CODEX_THREAD_ID`, `OPENCODE_SESSION_ID`; hiçbiri yoksa `cli`.
- **Kaynak denetimi.** Verilen `--source` hem dizinde hem canlı dosyada görünür ve güvenilir olmalıdır. Sonradan özel yapılan, dışlanan veya taşınan kaynağın adayı defterden silinmez, listeden gizlenir ve sonuçlandırılmaz. Kimlik veriyorsan ve notu düzenlediysen önce `sync` çalıştır ya da yolu ver. `checkpoint` aynı denetimi uygular.
- **Otomatik kapanış.** Receipt, aynı oturumdaki aynı kaynağın adayını kapatır; o kaynağın birden çok kapsamda adayı varsa karar vermez.
- **Hatalar.** Defter okunamıyor, yazılamıyor veya geçersiz UTF-8 içeriyorsa komut 1 koduyla `learning candidate listing failed` ya da `learning candidate resolution failed` der; dosya korunur. Defter yoksa liste boştur, bozuk satırlar atlanır. Receipt ve kancalar bu hatadan etkilenmez.
- **Açılış.** 512 KiB'ı aşmayan defterde yalnız kaynaksız adaylar varsa sayı ve en eski tarih gösterilir. Kaynaklı adaylar varsa sayı verilmez, en çok listeye bakman önerilir.

## Aylık yolculuk

`python3 beyin.py journey --months 3` kaynağı ve tarihi doğrulanabilen kayıtları aylara göre sayar (1 ile 120 ay; verilmezse tüm geçmiş). `--details` kavram başlıklarını, tarihli konu açılışlarını ve bir projenin, etiketin veya istemcinin ilk görüldüğü tarihi ekler. Silinmiş geçmiş ve dosya değişiklik zamanı kullanılmaz.

Tamamlanan görev, `task-update` görevi `done` yaparken yazdığı `completed_at` gününün ayında sayılır; tarihi olmayan görev aylara girmez. Kapanan konular yalnız `Threads.md` içinden sayılır: `companion-compact` bir konuyu arşive taşıyınca geçmiş ayın sayısı azalır ve çıktı bunu bir satırla söyler.

`--write` yalnız sayıları `knowledge/v3/journey.md` sayfasına yazar ve onu `knowledge/v3/MOC.md` ile bağlar. İkisi de özel ve üretilmiş dosyadır, ama senkronize kasada öteki cihazlara gider. Bu adlarda elle düzenlenmiş veya başka programa ait dosya varsa ikisi de korunur.

## Oturum hedefi

```sh
python3 beyin.py preferences --session-goal on
python3 beyin.py goal --session ID --harness claude
python3 beyin.py goal --session ID --harness claude --set "Yeni hedef"
```

Varsayılan kapalıdır. Açıkken Claude Code, Codex ve Pi'de oturumun ilk mesajının en çok 240 karakteri sır süzgecinden geçirilip bu makinede tutulur; ilk mesajda ve sıkıştırmadan sonra bağlama eklenir. `goal` hedefi ve öncekileri gösterir.

Checkpoint, yazım kaydındaki notlardan adı hedefte geçmeyenleri ayrıca listeler; hedefe uyup uymadıklarına sen karar verirsin. Hedefi taşınabilir Last-Session kartına da yazmak için kartta `"include_goal": true` ver. `--session-goal off` yeni kaydı ve aktarımı kapatır; önceki hedefler durum klasöründeki `session-goals-*.sqlite3` dosyasında kalır.

## Kayıt bildirimi ve kasa dışı iş

`python3 beyin.py preferences --receipt-notice on`, Claude Code ve Codex'te tur bitince o turda düzenlendiği gözlenen farklı kasa dosyalarının sayısını ve ajana eksik kayıt hatırlatması gönderildiyse bunu gösterir. Varsayılan kapalıdır. Ad ve yol gösterilmez. Desteklenmeyen araçların yazımları sayılmayabilir.

Kasada dosyası olmayan bir iş için receipt'e gerekçe yaz, `--ref` gerekmez:

```sh
python3 beyin.py receipt --harness claude --session ID --event-id OLAY --summary "Sonuç" --evidence none --reason "Dış hizmette inceleme"
```

Açılış, haftalık denetim ve günlük özet bunu "kasa dışı iş" olarak ayırır. Bu, ajanın beyanıdır; doğrulanmış kanıt değildir.

## Benzer kural uyarısı

`note-edit` ile `Kurallar.md` dosyasına aynı kapsamdaki bir maddeye benzeyen madde eklenirse çıktıda `similar_rule` görünür. Yazım engellenmez. Benzerlik kelime örtüşmesidir; tekrarı, tersine çevrilmiş kuralı ve bağımsız kuralı ayıramaz.

- Tekrar sayısı yalnız birebir aynı satır yeniden yazıldığında artar. Tek bir `old`/`new` düzenlemesi eski maddeyi benzer yenisiyle değiştirirse sayı taşınır, artmaz.
- `rule_change`, bir düzenlemenin hangi kuralı hangisiyle değiştirdiği belliyse ikisini `old` ve `new` olarak verir. Yalnız bilgidir ve yalnız ilk yazımın yanıtında döner.
- Eski notta 1.000'den fazla kural veya düzenlemede 20'den fazla ek kural varsa ikisi de çalışmaz. Denetlenecek Markdown 2 MiB'ı aşarsa `rule_change` çıkmaz. Eski metinde sır bulunursa ikisi de gösterilmez.
- `doctor` tekrar sayılarını bildirir. Açılış bütçesi daralınca önce kullanıcının sabitledikleri, sonra tekrarlanan kurallar korunur.

## İndeks kilidini beklemeden rapor alma

`recap`, `history KAYIT_KİMLİĞİ` ve `journey` komutlarına `--no-wait` eklersen yerel indeks kilitliyken yaklaşık 10 saniye beklemek yerine hemen 1 koduyla çıkar. Birkaç saniye sonra yeniden dene. Eski indeks sonradan gizlenen notları içerebileceği için sonuç gösterilmez. `journey --write` ile kullanılmaz; komutun toplam süresini sınırlamaz.

## Hafıza denetimi hataları

`beyin.py audit` bir notu veya klasörü okuyamazsa 1 koduyla `audit source scan failed` der; eksik taramayı tam rapor gibi göstermez. Dosya izinlerini denetleyip yeniden çalıştır. Ön bilgisi geçersiz, özel, güvenilmeyen, üretilmiş ve emekli notlar hatasız atlanır. Komut not değiştirmez.

## Pasaj önbelleği ve süre sınırı

Otomatik bağlam notların pasajlarını durum klasöründeki `passages.sqlite3` önbelleğinden arar. Önbellek kendiliğinden kurulur ve boyut sınırı yoktur. Elle kurmak veya tazelemek için:

```sh
python3 beyin.py sync --passages
```

Düz `sync` önbelleğe dokunmaz. Kancaların yerine başka araç kullanıyorsan bu komutu düzenli çalıştır ([PARTS.md](PARTS.md#pasaj-önbelleğini-ve-indeksi-güncel-tutmak)).

**Süre.** İstem kancasının başlangıçtan itibaren 3,8 saniyesi vardır. Yetişmezse o turda not getirmez ve bunu [oturumda bir kez bildirir](PARTS.md#receipt-kapısını-devretmek); kısmi sonuç verilmez. `hook-error.json` son hatayı tutar (`ContextDeadlineExceeded`), başarılı bir işçi onu silebilir. Son yedi günün aşımları `context-timeouts.json` içinde kalır ve doctor'da `context_timeouts` olarak görünür. İstem metni saklanmaz. Bağımsız `hook run prompt-context` bir şey yazmaz, süre dolarsa `timed_out` döndürür. Elle aramada bu sınır yoktur.

**Arka planda ısıtma.** Yalnız `context_mode: turn` iken eşitleme işçisi, önbellek yoksa, başka sürümün biçimindeyse, son ısıtmadan sonra bir istem süreyi aştıysa veya bir gün geçtiyse onu tamamlar. En çok 100 notluk yeni kasada bunu ilk istem yapar.

| Sınır | Değer |
| --- | --- |
| Isıtmanın başlamadan önce beklemesi | 3 saniye |
| Biten ısıtmadan sonra yeniden deneme | 1 saat (500'den çok yeni not varsa hemen) |
| Yarıda kalan ya da önbelleği silinen ısıtmadan sonra | 5 dakika |
| Bir istemin kurma adımı / `--passages` adımı | 1 saniye / 5 saniye, her adım kaydedilir |
| Bir pasaj | yaklaşık 900 karakter |
| Bir notun pasajlara bölünen metni | ilk 1.000.000 karakter |
| Bir notun başlık, takma ad ve `facts` kelimeleri | 256 kelime ve 2.048 karakter |
| Başlık yolundaki her başlık | 160 karakter |
| Not başına pasaj | 1.024; aşınca kısa komşu bloklar birleşir |
| Pasajlara kopyalanan başlık ve üst veri | 2.048 bayt + metnin 8 katı; aşınca birleşir |

`passage-warm.lock` aynı anda tek ısıtma çalıştırır; `passage-warm.json` yalnız zamanı, biçimi, sayıyı, dosya boyunu ve sonucu tutar.

**Silinen notların kelimeleri.** Silinen, gizlenen ve düzenlenen notların eski kelimelerini sonraki istem ya da `sync --passages` önbellekten çıkarır. SQLite sayfa boşluklarında tek tük kelime bir süre daha kalabilir. Hiçbiri kalmasın istersen durum klasöründeki `passages.sqlite3` ve `token-counts.json` dosyalarını sil; yeniden kurulurlar. Notların eski metni ayrıca [geçmişte](#geçmiş-ve-saklama-süresi) durur.

**Güncelleme ve geri dönüş.** 3.34.0 ve öncesinin `passages.json` dosyasını Beyin kendisi siler ve önbelleği bir kez baştan kurar. Python sürümünü değiştirmek de (örneğin 3.11'den 3.12'ye) bunu gerektirebilir. Büyük kasada o arada birkaç istem yavaş ya da notsuz gelebilir; beklememek için `sync --passages` çalıştır. `beyin.py rollback`, dönülen sürüm yeni önbelleği tanımıyorsa onu siler. Windows'ta dosya açık olduğu için silinemezse çıktı yolunu verir ve durum klasörüne `arama-dizini-silinemedi.txt` notu bırakır: açık istemcileri kapatıp dosyayı elle sil.

### Derlenmiş modüller

Kanca ve `beyin.py`, Beyin modüllerini her seferinde yeniden derlememek için varsayılan `beyin-v3/` klasörünün yanındaki `beyin-v3-modules/` içinde tutar (yaklaşık 3 MB; sürüm değiştikçe artar).

- Klasörü istediğin zaman silebilirsin; sonraki komut ya da istem yeniden kurar. Eski sürümlerin dosyaları kendiliğinden silinmez.
- **Bu klasörü sandbox'ın yazma izinli yollarına ekleme:** içindeki kod sandbox dışındaki kancada çalışır.
- Her dosya kaynağıyla birlikte SHA-256 ile denetlenir; tutmayan dosya yok sayılır ve modül yeniden derlenir.
- Özel `--state` yolunda, kasanın içinde, bağlantı veya junction üzerinden, başka hesabın yazabildiği ya da Beyin'in `.beyin-v3-modules` işaretini taşımayan klasörde kullanılmaz. `python -B` ve `PYTHONDONTWRITEBYTECODE` da kapatır. O zaman modüller her çalışmada derlenir.

## Kanca süreleri

`python3 beyin.py doctor --human`, Claude Code bu kasada kullanıldıysa istem ve oturum açılışı kancalarının son yedi gündeki ortanca, en yavaş yüzde 5 (p95) ve en uzun süresini gösterir (JSON'da `claude_hook_times`). Claude Code'un zaten tuttuğu yerel oturum kayıtlarını okur; bir şey yazmaz.

- İstem süresi bir üst sınırdır (`upper_bound: true`): istem ile eklenen bağlam arasındaki farktır. Açılışta istemcinin yazdığı süre kullanılır.
- `timeouts` süresi aşılan, `unmeasured` kayıt bırakmayan istemlerin sayısıdır. Alt klasörde açılan oturumlar ve başka araçların kancaları ölçülmez.
- En yeni 200 dosyadan toplam en çok 32 MiB okunur; büyük dosyanın ilk 256 KiB'ı ve son 2 MiB'ı (`partial: true`). Çıktıda metin, istem ya da yol yoktur.
- `slow: true`, en az 20 ölçümün en az yüzde 5'i 3,8 saniyeye ulaştıysa ve son 20 istemin içinde böyle biri varsa çıkar; yanında tek cümlelik öneri gelir.
- Kayıt yoksa veya biçimi tanınmıyorsa tek bilgi satırı çıkar. Bu biçim belgelenmemiştir; Claude Code 2.1.107 ile 2.1.358 arasında denendi.

## Otomatik arama

Otomatik bağlam (`UserPromptSubmit`) açık aramadan daha seçicidir: notun tamamını değil, başlık yoluyla birlikte en uygun pasajını getirir. Bütçe kalırsa aynı nottan ikinci bir pasaj eklenebilir. Eşik ve ayarlar: [PREFERENCES.md](PREFERENCES.md#tur-başı-bağlam-pasaj-düzeyinde-strict-arama).

- **Kapılar her yolda aynıdır.** `public` okur yalnız public, `internal` okur public ve internal notları görür; `private` yalnız motor API'sinde açıkça istenir, CLI sunmaz. Güvenilmeyen kayıt bağlama girmez. Proje süzgeci tamdır. Süzgeçler sıralamadan önce uygulanır.
- **Emekli notlar.** Başka bir güvenilir notun [`supersedes`](MARKDOWN.md#supersedes-references) ile yerine geçtiği notlar ve durumu `superseded`, `retired`, `archived`, `deprecated`, `obsolete`, `replaced`, `arşiv`, `eski`, `emekli`, `geçersiz` ile başlayanlar gelmez. `--status` ile açıkça isteyebilirsin.
- **`daily/` ve `receipts/`** otomatik aramaya girmez.
- **Kısa devam mesajları.** Son 20 dakikadaki konu yeni mesajı da yanıtlıyorsa en çok üç kaynağı, güncel dosyayla doğrulanarak yeniden okunur. Yalnız onay sözcüğü olan mesaj arama yapmaz.
- **Proje adı.** En çok 160 karakterlik soru yalnız seçili projenin adından ve bir notun adından oluşuyorsa o not önce gelir: `Lale Bahçe kararları`, projenin `Kararlar.md` notunu bulur. Beşten çok not uyarsa bu kural uygulanmaz.
- **Codex.** IDE bağlamı açıkken eklenen etkin dosya, seçim ve sekmeler aranmaz, yalnız senin mesajın aranır. Yanıt açıklamalarında yalnız yorumların ve isteğin aranır; ikisi de yoksa seçilen metin.
- **`unmatched_terms`** getirilen kayıtlarda geçmeyen en çok sekiz soru kelimesidir. Yer yoksa yazılmaz, kayıtlardan yer almaz. `BEYIN_V3_ABSTAIN_COVERAGE` ile zayıf eşleşmeyi tümüyle tutabilirsin: [eşik ve bedeli](PREFERENCES.md#eşleşmeyen-terimler-ve-isteğe-bağlı-çekimserlik-909).

**Türkçe ekler.** Kelimeler aramadan önce sözlüksüz bir ek ayırıcıyla köke indirgenir: `farkı` `fark` notunu, `kitabı` `kitap` notunu, `kaydı` `kayıt` notunu bulur. Bilinen sınırlar: t/d ve nk/ng yumuşaması (`ümit`/`ümidi`, `renk`/`rengi`), ünsüz ikizleşmesi (`hak`/`hakkı`; açık arama çoğunu bulur) ve kısa köklere gelen çoğu ek (`ev`/`evden`) buluşmaz. Fiil çekimlerinin yalnız bir bölümü buluşur (`kaydediyor`/`kaydetti` evet, `yazıyor`/`yazdım` hayır). Birkaç İngilizce kelime karışır (`quota`/`quote`). Kelime sayıları `token-counts.json` içinde önbelleklenir (en çok 64 MiB, silinebilir).

### GitHub Copilot ile açılış

Copilot CLI ve VS Code'daki Copilot ajanı, güvendiğin depoda `.claude/settings.local.json` dosyasını okur. Aynı komutları `.github/hooks` içine de koyarsan iki kez çalışabilirler. Açılış gelmezse VS Code'da `/hooks` ekranına ve kullanıcı ayarlarındaki `chat.useHooks` seçeneğine bak. CLI'da deponun `disableAllHooks` ayarını kontrol et.

Copilot oturum açılırken ilk mesajını da gönderirse Beyin o mesajla ilgili notları arar. Sonraki mesajlarda arama sonucu ajana ulaşmayabilir. Gerekirse kasa klasöründe `python3 beyin.py context "konu"` çalıştır.

26 Aralık 2026'da [GitHub](https://docs.github.com/en/copilot/reference/hooks-reference) ve [VS Code](https://code.visualstudio.com/docs/agent-customization/hooks) belgelerinde anlatılan olaylarla çevrimdışı denendi. Canlı oturumda doğrulanmadı.

### Hatırlama sorusunda ilgili notlar

"Nerede kalmıştık", "son oturumda ne yaptık" sorularının yanıtı devir notlarından gelir. İlgili notlar ektir:

- Önbellekteki notlar toplam 13,4 milyon karakteri geçmediyse bütün olarak aranır.
- Daha büyükse önce sorunun konusu pasajlarda aranır ("son oturumda Bahçe Planı için ne yaptık" için "Bahçe Planı"). Adı soruda geçen bir not çıkmazsa kalan sürede bütün notlar da aranır.
- Büyük kasada konusu olmayan soru arama yapmaz.
- Arama kancanın 3,3 saniyesinde bitmezse kesilir; elde not yoksa `[Related notes: the search ran out of time]` yazar.

### Kaynak tazeliği

Dizin her kaynağın SHA-256 özetini tutar; değişmiş veya silinmiş kaynak getirilmez ve `stale_count` içinde sayılır. İstem araması, `context` araması ve oturum açılışı boyutu, zamanları ve dosya kimliği değişmeyen kaynağı yeniden okumaz, ama getireceği her notu okur; biri değiştiyse aramayı bütün kaynakları okuyarak yineler. Değişiklik zamanı tutmayan dosya sisteminde (FAT, exFAT) hep hepsini okur. Değişiklik zamanını da geri alan bir araç fark edilmez: o not getirilmez, ama sayıma girmeyebilir ve sıralamada başka bir notun yerini alabilir. Yolu özel veya dışlanmış bir klasöre giden bağlantıya dönüşen kaynak değişmiş sayılır.

## Kaydedilmemiş düzeltme sinyali

Kullanıcı bir düzeltme veya tercih söyledi, ama sonra hiçbir kural dosyası değişmediyse sonraki açılışta bir satır çıkar: `Earlier sessions with a possible user correction or preference and no change to Kurallar.md, Core.md or Soul.md since: N (...)`. Ajan o oturumu okuyup geçerli olanı kaydeder. Claude Code'da sohbet izi açıksa satır okuma komutunu da verir.

- Kanca, kullanıcının yazdığı en çok 500 karakterlik mesajda `hayır` veya `no,` ile başlama, `yanlış anladın`, `öyle değil`, `bundan sonra`, `her zaman`, `istemiyorum`, `demiştim`, `that's wrong`, `from now on`, `I prefer`, `I told you` gibi ipuçlarını arar. Bu kelime eşleşmesidir, anlam denetimi değildir.
- `correction-cues/<istemci>-<oturum>.json` yalnız son ipucunun zamanını ve kural dosyalarının imzasını tutar. İmza yol, boyut ve değişiklik zamanının özetidir. İstem metni saklanmaz.
- İzlenen dosyalar: companion klasöründe `Kurallar.md`, `Core.md`, `Soul.md`; proje kökünün hemen altındaki klasörlerde `Kurallar.md`, `.rules.md`, `rules.md`. `.beyin-projects.json` ile eşlenen ve daha derindeki klasörler izlenmez.
- Bu dosyalardan herhangi birinin herhangi biri tarafından değiştirilmesi önceki bütün oturumları kapatır. Sinyal 7 gün sonra düşer; dosyaları işçi siler. Bir kural dosyası okunamazsa hiçbir oturum adlandırılmaz.
- Alt ajan, sentetik ve gözetimsiz turlar (`claude -p`, `codex exec` gibi) ipucu sayılmaz. Claude Code'a telefondan ya da claude.ai'dan Uzaktan Kontrol ile yazdığın mesaj, oturumun ilk mesajı dışında sayılır. `[kaydetme]` (veya `[nosave]`) oturumun ipucunu siler ve sonrakileri durdurur.
- [Sohbet izi](CHAT-TRACE.md) defterinde `written` veya `skipped` olan Claude Code oturumu sayılmaz; defter okunamıyorsa hiçbir Claude Code oturumu sayılmaz.

## Düzenleme gözlemi ve Stop hatırlatması

Editör düzenlemesi, istemcinin PostToolUse olayı kurulu kancanın tanıdığı aracı bildirirse gözlenir. Codex yalnız dıştaki `exec` çağrısını bildirirse içteki `apply_patch` görünmez ve `receipt_coverage` eksik sayabilir; anlamlı işten sonra receipt'i kendin yaz. Kasa dışındaki düzenlemeler de görülmez: son 7 günün eksik receipt'lerinin hiçbirinde düzenleme gözlenmediyse açılış uyarısı çıkmaz, sayı doctor'daki `missing_no_observed_edit` alanında kalır.

Stop'taki öğrenim hatırlatması bir kavram notuna atfı tek başına yeterli saymaz. Düzenleme penceresinde değişmiş ve `refs` içinde verilmiş bir kavram notu, aynı pencerede editörle yazılmış bir kavram notu veya bu oturumda eklenmiş bir aday onu susturur. Bu bir zaman denetimidir; dersin gerçekten yazıldığını kanıtlamaz. Hatırlatmanın kendisi: [PREFERENCES.md](PREFERENCES.md#stopta-receipt-hatırlatması).

## Depo ve kasa bağı

`template/.claude/scripts/beyin_v3.py` içindeki `MemoryStore(state_dir, vault_root)` bütün istemcilerin ortak motorudur. Kayıtlar kasanın dışındaki durum klasöründe, `memory.sqlite3` içindedir. Esas veri kasadaki Markdown'dır; dizin ondan yeniden kurulabilir. Yazımlar bu makinede SQLite kilidiyle sıralanır; cihazlar arası eşitleme değildir. Motor model çağırmaz.

- Veritabanı, kurulduğu kasanın yolunu kaydeder ve başka kasayı `runtime belongs to another vault` hatasıyla reddeder. İki kasa bir dizini paylaşmaz ve bağ kendiliğinden değişmez.
- Taşınan veya adı değişen kasa için `beyin.py update --rebind-state` (ya da kurucuda `--rebind-state`) kullanılır. Bağ yalnız eski klasör yoksa, aynı klasörse ya da kanıtlı olarak başka durum klasörü kullanıyorsa ve kasa bu durumun kurulum imzasını taşıyorsa değişir; önce `memory-before-rebind.sqlite3` kopyası alınır. Adımlar: [MULTI-MACHINE.md](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak).
- Durum klasörünün izni yalnız bu hesaba verilir. Ev klasörü veya paylaşılan bir klasör verme.

Katkıcılar için motor çağrıları:

| Çağrı | Sözleşme |
| --- | --- |
| `ingest(record)` | `id`, `text`, `source` ister. Kaynak kasa içinde var olan bir dosya olmalıdır. Aynı kayıt yinelenebilir; aynı kimlikle farklı içerik hata verir. |
| `update_task(id, expected_revision, changes)` | Sürüm tutarsa günceller. Yalnız dizindeki kaydı değiştirir; Markdown görevi için `task-update` kullanılır. |
| `submit_receipt(event_id, summary, refs, harness)` | Aynı yük yinelenirse ilk receipt döner; aynı olay kimliğiyle farklı özet veya kaynak hata verir. |
| `retrieve(query, project, audience, statuses, limit, budget_chars)` | Kayıtlar, atıflar, `abstained`, `truncated`, `omitted_count`, `stale_count` döndürür. |
| `context_for(harness, query, ...)`, `shared_context(store, harness, query, ...)` | Bütün istemcilerde aynı arama ve aynı çıktı. |
| `history(record_id, audience)` | Kaydın sürümleri, sıra numarasıyla. |
| `optional_provider()` | Açıkça sağlayıcı verilmezse `None`. |

`updated_at` boşsa `updated`, `modified`, `last_modified`, `date_modified` alanlarından ISO tarihle başlayan ilki kullanılır. Dosya zamanı kullanılmaz, çünkü eşitleme araçları onu değiştirir.

## Geçmiş ve saklama süresi

`python3 beyin.py history KAYIT_KİMLİĞİ` önce eşitler, sonra notun saklanan sürümlerini verir. Olay türleri `ingest`, `update` ve `delete`dir. Güncel not görünmüyor, güvenilmiyor veya dizinden farklıysa geçmişi boş döner; tek tek sürümler de görünürlük süzgecinden geçer. Bu yerel bir denetim izidir, yedek değildir.

| Veri | Ne kadar kalır |
| --- | --- |
| Güncel kaydın en yeni sürümü | hep |
| Eski sürümler ve silinmiş kaydın izi | kayıt başına en yeni 10, en çok 30 gün |
| Yazım kaydı ve receipt bağlamı (`writes.sqlite3`) | 30 gün |
| Receipt hatırlatma dosyaları | 30 gün; `[kaydetme]` işareti kalıcı |
| Düzeltme ipuçları | 7 gün |
| Oturum hedefleri (`session-goals-*.sqlite3`) | 30 gün; yalnız yeni hedef yazılırken temizlenir |
| Antigravity konuşma işaretleri ve bekleyen bildirimleri | 1 gün; bir günden uzun boş kalan konuşma açılışını bir kez daha alır |
| Süresi dolmuş Jev puanları (`.cache/jev/`) | 1 gün (yalnız macOS ve Linux'ta silinir) |
| Yarım kalmış geçici dosyalar | 1 gün |
| İşlenmiş kanca olaylarının özetleri | süresiz (aşağıda) |

Bunları arka plan işçisi günde bir, en çok 500 satırlık adımlarla temizler; bir istemin beklediği işçi temizlik yapmaz. Yaş, `metadata` içindeki günlük sıra numarası işaretlerinden hesaplanır; ilk işaretten önceki olaylar 30 gün boyunca yeni sayılır. Yanlış saat geçmişi boşaltmasın diye, son temizlikten sonra iki günden uzun bir boşluk varsa ya da saat geri gittiyse yeni tarih bir gün boyunca geçerli kalana kadar yaş ilerlemez; yazım kaydında bu boşluk yarım yıldır.

Silinen satırların yeri yeniden kullanılır, dosya kendiliğinden küçülmeyebilir. Küçültmek için:

```sh
python3 beyin.py state-compact --dry-run
python3 beyin.py state-compact
```

`--dry-run` neyin gideceğini söyler. Komut vadesi gelenleri siler ve indeksi `VACUUM` eder; indeks meşgulse yaklaşık 10 saniye bekler, hiçbir şeyi değiştirmeden `status: busy` yazar; sonra yeniden çalıştır. Doctor bunu, boş alan en az 64 MiB ve dosyanın dörtte biri olduğunda önerir (`state_storage`). Receipt'lere dokunmaz.

Kasada yalnız Beyin'in yarıda kesilmiş yazımlarından kalan geçici kopyaları siler: tam Beyin adını taşıyan, bu kullanıcıya ait, 15 dakikadan eski ve Beyin'in yazdığı klasörlerde duranları. Kasayı baştan sona taramaz, not silmez.

### İşlenmiş kanca olayları

Her işlenen olay `hook-done/<sha256>.json` işareti bırakır; aynı olay yeniden gelirse iki kez işlenmez. Yedi günü geçen işaretler, çalışma başına en çok 256 tane, `memory.sqlite3` içindeki `hook_done_ledger` tablosuna geçer. Önce tablo yazılır, sonra dosya silinir. Tabloda yalnız olay özeti, istemci ve olay adı vardır. Çok geç yinelenen olaylar tanınsın diye bu özetler silinmez. Yedek alırken veya geri yüklerken `memory.sqlite3` ve `hook-done/` birlikte taşınmalıdır.

`hook-error.json` son kanca hatasının zamanını, türünü ve varsa `errno` değerini tutar; ayar dosyası bozuksa onun adını da. Hata iletisi ve istem saklanmaz.

## Oturum yazım kaydı

```sh
python3 beyin.py session-writes --session-key ANAHTAR
python3 beyin.py session-writes --source notes/pompa.md
```

İlki bir oturumun yazdığı notları, ikincisi bir notu yazan oturumları gösterir. İkisi de eşitleme ve yazım yapmaz. Oturumu `--session HAM_KİMLİK` veya istemcinin kabuğunda `--harness claude|antigravity|pi|codex|opencode` ile de verebilirsin. `--client` tek istemciyi seçer; `omp` için `pi` etiketli satırlar da okunur, çünkü OMP kabuğu `PI_SESSION_ID` verir. `log` alanı `present`, `absent` (kayıt yok) veya `unavailable` (kayıt bu dizine ait değil ya da okunamıyor) olur.

**Ne kaydedilir.** İstemci kabuğundan `note-create`, `note-edit`, `homepage-create`, `task-create`, `task-update` (`cli`), bunların ana sayfa yenilemesi (`refresh`) ve editörün bildirdiği yazım (`editor`; çağrı başına en çok 20 yol, dosya başına 8 MB). Satır oturumun, yolun ve önceki ile sonraki baytların özetini tutar; yol ve metin tutulmaz.

**Ne kaydedilmez.** Düz kabuktan ve insan eliyle yapılan yazımlar, birden çok istemci kimliği taşıyan ortamdaki CLI yazımları, köprüyle dış projeden yapılan editör düzenlemesi, büyük/küçük harfi notun kayıtlı adından farklı yazılmış editör yolu. Satır olmaması değişiklik olmadığını kanıtlamaz.

Bir satır, notun saklanan bütün sürümlerini görmene izin varsa ve not hassas ya da reddedilmiş değilse gösterilir. Gizli not, bilinmeyen not gibi görünür. `--audience` yalnız `public` veya `internal` olur.

### Kayıt kanıtı

`receipt` ve `checkpoint`, `evidence.status` ekler. Bu yalnız yazım gözlemini gösterir, işin doğruluğunu değil:

| Durum | Anlamı |
| --- | --- |
| `verified` | her kaynak için bu oturumun CLI yazımı var |
| `partial` | bazı kaynaklar için var ya da yalnız editör veya yenileme gözlemi var |
| `claim_only` | hiçbir kaynak için satır yok |
| `external` | `--evidence none` ile bildirilen kasa dışı iş |
| `unknown` | karşılaştırılamadı: kayıt, oturum ya da yetki yok veya receipt başka yerden geldi |

Terminal `Kayıt kanıtı: <durum>` yazar; `verified` dışındakiler `Uyarı:` ile başlar.

`checkpoint` ayrıca `touched` ile oturumun değiştirdiği en çok 20 görünür notu ve kalanın sayısını (`more`) verir; karta yazmaz. Oturumun önceki kartı doğrulanmış biçimde arşivdeyse `previous_card_archived: true` ekler; bunun için o ayın ve toplam 8 MiB'a kadar önceki 12 ayın arşivine bakar. `companion-compact`, son 45 dakikada etkin olan oturumun kartını canlı dosyada bırakır.

### Dosyası

Kayıt dizinden ayrı `writes.sqlite3` dosyasındadır (0600) ve ilk oturumlu yazım veya receipt ile oluşur. Yoksa, kilitliyse veya bozuksa not yazımı sürer; her kilitte en çok yarım saniye beklenir. Dosya dizinin kimliğine ve kasa köküne bağlıdır. Dizin yeniden kurulurken eski dosya yerindeyse yeni kayıt `writes-<dizin kimliği>.sqlite3` içine yazılır. `--rebind-state` ikisini birlikte taşır; kilit yüzünden olmazsa eski bağ kalır, komutu yeniden çalıştır.

## Yönetilen yollar ve kullanıcı katmanı

Kurulum ve güncelleme şu dosyaları yönetir:

- Giriş ve üst veri: `beyin.py`, `.beyin-runtime.json`, `.beyin-version`
- Motor: `.claude/scripts/beyin_v3*.py`
- Hazır skill'ler: `.agents/skills/`, `.claude/skills/` ve `.kiro/skills/` altında `beyin`, `beyin-doktor`, `beyin-guncelle`, `beyin-kontrol`, `veri-cek`. Aynı adda kendi `beyin-kontrol` ya da `veri-cek` skill'in varsa olduğu gibi kalır; öteki üç adda ilk kurulum [çakışma bildirip durur](PARTS.md#birlikte-yaşama-kuralları).
- Güncelleme başlatıcısı (sisteme göre): `Beyni Guncelle.cmd`, `Beyni Güncelle.sh`, `Beyni Güncelle.command`, `Beyni Güncelle.desktop`
- İstemci uyarlayıcıları: `.claude/hermes-plugin/`, `.claude/hermes-compat/`, `.opencode/plugins/beyin-v3.js`, `.omp/hooks/pre/beyin-v3.ts`, `.pi/extensions/beyin-v3.ts`
- Kanca kayıtları: `.claude/settings.local.json`, `.codex/hooks.json`, `.codex/config.toml`, `.agents/hooks.json`, `.kiro/hooks/beyin-v3.json`
- `AGENTS.md` ve `CLAUDE.md` içindeki Beyin bloğu

Motorun kasada ürettiği dosyalar `receipts/`, `daily/v3/`, `knowledge/v3/` ve companion klasöründedir. Yazım yedekleri ve kilidi `.beyin-note-write/` içindedir.

Öteki yollar kullanıcınındır. `.brain/` ve `custom/` özellikle kullanıcıya ayrılmıştır: kurulum, güncelleme ve doctor buradaki dosyaları yönetmez ve çakışma saymaz.
