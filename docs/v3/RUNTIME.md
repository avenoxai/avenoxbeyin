# V3 local memory foundation

This module is an opt-in foundation, not a replacement installer or lifecycle migration. Existing hooks and the isolated compiler are unchanged. It makes no model calls and imports no remote provider. It must be given an existing synthetic or explicitly authorized vault and a runtime directory outside that vault.

`template/.claude/scripts/beyin_v3.py` exposes `MemoryStore(state_dir, vault_root)`. SQLite records and receipts persist in `state_dir/memory.sqlite3`; the runtime directory is private to the local account. Each operation owns and closes its connection. Write operations use `BEGIN IMMEDIATE` transactions; this is local process coordination, not distributed cloud synchronization.

The database records the resolved vault root it was created for (`metadata.vault_root`) and refuses any other root with `runtime belongs to another vault`, so two vaults never share one index. Nothing rebinds it implicitly. For a moved vault, `install_v3.py --state <state> --rebind-state` moves the binding after verifying that the recorded folder is gone or is the same folder, or provably uses another state root, and that the vault carries this state's installation pin; it copies the database to `memory-before-rebind.sqlite3` first. See [MULTI-MACHINE.md](MULTI-MACHINE.md#vaultu-başka-klasöre-ya-da-hesaba-taşımak).

## Hook acknowledgement retention

Every processed hook event is first acknowledged as a private `state/hook-done/<sha256>.json` marker. These recent markers prevent duplicate work without needing to read the database when the same event is immediately replayed.

On successful queue drains, `beyin_v3_hook_done.py` migrates markers older than seven days into the local `memory.sqlite3` table `hook_done_ledger` (at most 256 per run). Its row stores only the event hash, harness and lifecycle event name, not prompt or session text. The SQLite transaction commits **before** the JSON is removed: if a worker crashes between those steps, both copies are harmless and `doctor` counts the event once. A failed migration never deletes its marker. When no old markers are found, the scan is limited to once per day.
A malformed, non-finite, or future scan timestamp bypasses the daily limit. Recording a fresh timestamp after a completed scan restores the limit.

Newly delivered events are checked against both the live markers and this ledger. `doctor` combines recent JSON and archived lifecycle metadata so migration does not reset previously observed clients or inflate `acknowledged_events`. This is local-only and requires no extra service or dependency.

The ledger intentionally **retains event hashes indefinitely**, because removing old hashes would allow very late event-ID replays. This change bounds the number of individual JSON files during ordinary use; it does not promise bounded SQLite storage or a measured speed-up. A state reset, backup or restore should keep `memory.sqlite3` and `hook-done/` together.

The local `hook-error.json` diagnostic, also available in JSON `doctor` output, records the last hook error's timestamp and exception type. When an `OSError` carries an integer `errno`, the diagnostic records that number too. It does not store exception messages, filenames or prompts. A successful drain can clear the diagnostic; if the state cannot be written, recording the error remains best-effort.

## Event retention and state size

Every real record change stores a full snapshot in the `events` table, so a vault that is edited daily, or reindexed by an upgrade, grew `memory.sqlite3` without bound before #585. Only `history` reads old snapshots; the receipt-view quarantine stores `MAX(sequence)` as a cutoff, and sync, receipts, `doctor` and the usage report never read old rows. `beyin_v3_retention.py` therefore keeps:

- the newest event of every record that still exists, which is exactly what a fresh sync of the same vault writes, so `history` of a current record is never empty;
- at most the 10 newest events of each record, and only for 30 days; a deleted record keeps its trail, ending in its `delete` event, for that window;
- the newest row of the table, so `MAX(sequence)` never moves back. `AUTOINCREMENT` never reuses a sequence number.

The `events` table has no time column and gets none, because a release before this one reads the same database after a rollback. Age comes from sequence marks in `metadata`: at most once a day the current `MAX(sequence)` is saved with the time, and an event at or below a mark saved 30 days ago is at least that old. Events written before the first mark count as new for one full window, so an upgraded vault loses nothing older for 30 days except snapshots beyond a record's newest 10.

A wrong clock must not age that window. After a gap of more than two days since the last check, only what was already old at that check goes, and the gap counts once the new date has held for a day. After the clock moved back nothing goes for its age for a day. The wait is kept in `metadata` apart from the time of the last check, so a `state-compact` in between follows it too. While the clock stands before a date it has shown before, new marks wait apart and age nothing, until the clock passes that date or a full window has gone by without it. A date that stays too far ahead for two checks, or too far back for a full window, cannot be told from a real one.

The background queue worker prunes at most 500 rows per successful drain on the same SQLite writer lock, after acknowledgement and hook-done compaction, and never in a worker started by a `SessionStart` or `UserPromptSubmit` hook, which may wait for it. Once the backlog is gone it checks at most once a day. It never reads the vault. In the same run it removes leftover temp files older than one day from the state root and its direct subfolders, matching only the temp names this runtime writes there (`.beyin-xxxxxxxx`, or `hook-health.json.<hex>.tmp` and the like from older releases). It also removes Antigravity's per-conversation markers in `antigravity-sessions/` and its undelivered post-edit notices in `antigravity-notices/` that are older than one day, like the other per-session state files (a conversation idle longer than that gets its opening once more); the folder's `key.json`, which keys the marker's prompt digest, stays. The receipt reminder's own files (`receipt-reminders/<sha256>.done`, `.edited` and the like) go 30 days after their last change; a session's `[kaydetme]` marker stays. The hook's own atomic writer now removes its temp file when the replace fails. On POSIX, the same run and `state-compact` also delete Jev score entries (`<state>/.cache/jev/<sha256>.json`) whose file modification time and valid JSON `created_at` are older than one day, the longest `cache_ttl` Jev accepts. Directory-descriptor-relative operations prevent a concurrent symlink swap from redirecting deletion. Cleanup and this version's Jev cache publisher share a nonblocking directory lock; a busy or unsupported lock skips cleanup (and skips cache publication for that call, without discarding the returned score). Windows cleanup is disabled until equivalent reparse-point-safe deletion is available. `state-compact --dry-run` and `doctor` count safely sweepable entries as `expired_jev_cache`; zero can also mean unsupported or busy, not an empty cache. Malformed old entries cannot be cache hits and may be removed; files larger than 1 MiB are conservatively retained. Older runtime versions do not participate in the publication lock: do not run an old cache writer concurrently with cleanup.

The state-root sweep also covers temporary files from the Hermes local-context marker, the offline mutation queue and the context-sharing preference, with the prefixes `.hermes-local-context-`, `.mqueue-` and `.context-share-`.

Deleted rows become free pages that SQLite reuses, so the file stops growing; it does not shrink by itself. A database created by this release uses incremental auto-vacuum and the worker returns at most 1024 free pages per run. A full `VACUUM` rewrites the whole file under an exclusive lock, so it runs only from the explicit command `python3 beyin.py state-compact` (Windows: `py -3 beyin.py state-compact`; `--dry-run` reports what would go without writing). The command prunes everything due now, removes stale temp files, switches an older file to incremental auto-vacuum and runs `VACUUM`; a busy index is reported and left as it was. `doctor` reports `state_storage` (index size, free bytes, event count, auto-vacuum mode, stale temp files) as information only and suggests the command when at least 64 MiB and a quarter of the file are free pages. Neither path touches the receipts or `hook_done_ledger`. Only the command touches the vault, and there only the staging copies a killed write left beside its target (a write stages the new bytes next to the note and renames them into place): it removes, under the vault writer lock, entries with this engine's exact temp names (`.beyin-xxxxxxxx`, `.beyin-note-xxxxxxxx` folders and `.tmp` files, `.yakala-xxxxxxxx` and the like) that are regular files or folders of this user, not links, and older than 15 minutes, and only in the folders the engine writes (`receipts/`, `daily/v3/`, `knowledge/v3/`, the vault root, the folders of indexed notes and receipt views, and those named by a pending journal entry); it never walks the vault. `--dry-run` counts them as `stale_vault_temp_files`; a busy writer skips the sweep until the next run.

## Records and source references

`ingest(record)` requires `id`, `text`, and `source`. The source must be an existing relative file resolving inside the vault. Traversal and escaping symlinks are rejected. Records preserve all supplied structured fields, including `facts`, `kind`, `project`, `status`, `visibility`, `updated_at`, and `supersedes`. Facts default to an empty mapping, revision to 1, visibility to internal, and supersedes to an empty list. When `updated_at` is absent or blank it is filled from the first of `updated`, `modified`, `last_modified`, `date_modified` whose value is a string beginning with an ISO date; other values are ignored and file modification time is never used, because synchronized vaults rewrite it. The alias stays in the record and the source file is not rewritten.

Ingesting the exact same record is idempotent. Reusing an existing ID for different content fails. `update_task(id, expected_revision, changes)` performs a locked revision comparison and increments the revision; it does not permit changing the record ID or directly setting its revision. These updates affect the local record store, not source Markdown files. They do not claim external verification or completion.

`submit_receipt(event_id, summary, refs, harness)` requires existing source references. Replaying the same semantic payload, including from the other harness, returns the original receipt. Changing summary or references under an existing event ID fails. First-writer harness attribution is retained. Receipts are stored locally and do not automatically append to daily notes or project views.

### Oturum yazım kaydı

Hangi istemci oturumunun hangi notu yazdığı, durum dizinindeki ayrı `writes.sqlite3` veritabanında tutulur (#771 madde 4). `memory.sqlite3` içine tablo eklenmez. Kayıt isteğe bağlıdır: bozuk, kilitli ya da eksik bir `writes.sqlite3` dizini bozmaz ve gözlediği yazımı düşürmez. SQLite her kilit beklemesine en çok yarım saniye ayırır. Kilit devam ederse receipt, bağlamı yazarken ve kanıtı okurken iki kez bekleyebilir. Checkpoint bunlara ek olarak dokunulan notları okurken de bekleyebilir. Eski sürümler bu dosyayı açmaz.

Dosya (izni 0600) iki yoldan oluşur. Birincisi, Claude Code, Antigravity, Pi, Codex veya OpenCode kabuğundan gelen ilk CLI yazımı (`note-create`, `note-edit`, `homepage-create`, `task-create`, `task-update`) ya da işçinin yazdığı ilk editör gözlemidir; bu yol `write_log` tablosunu kurar. İkincisi, oturumu ve istemcisi belli ilk receipt'tir (`receipt` ya da `checkpoint` receipt adımı); bu yol `receipt_write_context` tablosunu kurar. Yani hiç not yazılmadan, yalnız bir receipt ile de dosya oluşabilir ve içinde `write_log` tablosu olmayabilir. Oturumlu yazım ve receipt olmayan kasada dosya yoktur. Dizin ilk yazılabilir açılışta rastgele bir kimlik alır (`metadata.index_id`). Yazım kaydı bu kimliği ve kasa kökünü `log_binding` tablosunda tutar. Aynı yolda yeniden kurulan dizin farklı kimlik alır. Kimlik veya kök uyuşmazsa ya da eski bir deneme kaydında yalnız kasa yolu varsa okuyucu `log: unavailable`, kanıt `unknown` verir. `install_v3.py --rebind-state` dizinin ve ona ait yazım kaydının kasa kökünü tek işlemde değiştirir. Kilit yüzünden işlem tamamlanamazsa önceki bağ korunur. Kilit kalkınca aynı komut yeniden çalıştırılabilir. Dizin yeniden oluşturulurken önceki `writes.sqlite3` yerindeyse yeni gözlemler `writes-<dizin kimliği>.sqlite3` dosyasına yazılır. Eski dizinin yedeği geri yüklenirse kendi kayıt dosyasını kullanmaya devam eder.

Bir `write_log` satırı şunları tutar: `operation` ve `ordinal` (bir teslimatın bir yazımı; tekrar gelen teslimat ikinci satır eklemez), hook kuyruğundaki gibi karmalanmış oturum, `harness`, `at`, `kind` (komutun istediği yazım için `cli`, komut sırasındaki ana sayfa yenilemesi için `refresh`, editör gözlemi için `editor`), kasaya göre yolun karması ve yazımdan önceki ile sonraki baytların karması. Yol ve metin tutulmaz. Kasa dışında oturum, global köprünün cwd ad alanıyla karmalanır. Köprünün dış projede açtığı bir oturum komutu kasa içinde çalıştırırsa satır yine köprünün o oturuma verdiği anahtarla yazılır (#1738). Codex için CLI, ortamda varsa `CODEX_THREAD_ID`, OpenCode için `OPENCODE_SESSION_ID` değerini kullanır. Claude, Pi, Antigravity, Codex ve OpenCode oturum kimliklerinden birkaçı birlikte varsa yazan belli değildir ve CLI yazım satırı eklenmez. Komut kaynağı değiştirdikten sonra hata verse de (örneğin `NotePartialWrite`) o yazımın satırı yazılır. Anahtarlı tekrar, değişmeyen düzenleme, yalnız indekslenen dosya ve `mutation-queue` tekrarı satır eklemez.

Editör gözlemi, PostToolUse yükü dosya yolunu verdiğinde oluşur (Claude Code `Write`/`Edit`, Codex `apply_patch`; çağrı başına en çok 20 yol, dosya başına en çok 8 MB okunur). Hook yalnız taramanın okuyacağı notlar için göreli yolun ve baytların karmasını kuyruğa koyar; işçi bunu önceki karması olmayan bir `editor` satırı olarak yazar. Bilinen iki sınır var. Global köprü üzerinden kasa dışındaki bir projeden kasa dosyasına yapılan editör düzenlemesi gözlenmez; aynı projeden CLI yazımı gözlenir. Büyük ve küçük harfe duyarsız bir diskte editörün verdiği yol notun kayıtlı yazımından farklıysa (örneğin `NOTES/` ile `notes/`) gözlem hiçbir nota bağlanmaz. İki durumda da sonuç gözlem yokluğudur, yanlış bir not değildir. Yalnız Unicode biçimi farklıysa (Finder `ç` harfini `c` ve çengel olarak saklar, istemci tek harf yazar) gözlem dosyanın kayıtlı adına bağlanır; receipt'teki ad da aynı dosyayı açıyorsa o notun kanıtını verir.

Yazım satırı eklenirken 30 günü geçen yazım satırlarından, receipt bağlamı eklenirken de süresi dolmuş receipt bağlamlarından bir parti silinir. Son kayıttan bu yana yarım yıldan uzun bir boşluk varsa eski satırlar yeni tarih bir gün boyunca geçerli kalana kadar bekler; saati bir gün ileri yıl gösteren bilgisayar kaydı boşaltmaz. İşçinin günlük bakımı ve `state-compact` iki türü de temizler. Sayılar `write_log_removed` ve `state-compact --dry-run` içindeki `write_log_prunable` alanındadır. `state-compact` bu dosyayı VACUUM etmez; silinen sayfalar yeniden kullanılır.

`beyin.py session-writes` kaydı senkron ve yazım olmadan okur: tek oturum için `--session RAW`, `--session-key KEY` ya da `--harness claude|antigravity|pi|codex|opencode`, bir notu yazan bütün oturumlar için `--source PATH`. `--client` bir anahtarın tek istemcisini seçer; `--harness` ile birlikte verilemez, boş `--session` reddedilir. OMP kabuğu `PI_SESSION_ID` verdiği için CLI satırları `pi` etiketiyle yazılır; `omp` makbuzunun kanıtı, `touched` ve `session-writes --client omp` aynı oturum anahtarının `pi` satırlarını da okur (#1736). `session-undo --client` ise satırdaki etiketi ister (OMP için `pi`). `--audience` yalnız `public` ya da `internal` olabilir (varsayılan `internal`); `context` gibi CLI `private` kitleyi sunmaz. Bir satırın notu ancak `history` notun saklanan her sürümünü kitleye gösteriyorsa, not hassas ya da reddedilmiş çıkarım değilse ve dosya kasa içinde normal bir dosyaysa adlandırılır; yalnız yazılan baytları o notun saklanan sürümlerinden biri olan satırlar gösterilir. Yetkisi doğrulanamayan satır bütünüyle dışarıda kalır, gizli not bilinmeyen not gibi görünür. Çıktıdaki `source` yalnız görünür bir satır varsa dolar. `before_sha256` yalnız görünür bir sürüme aitse gösterilir; zamanı okunamayan satır dışarıda kalır. `log` alanı `absent`, `present` ya da `unavailable` olur. Okuyucu dizinde uzun bir okuma işlemi açık tutmaz, bu yüzden yavaş bir disk bile not yazımını bekletmez. Kurulu `beyin` komutu JSON çıktısını terminalde de basar.

`beyin.py session-undo (--session RAW | --session-key KEY) [--client NAME]` varsayılan olarak salt okunur bir plan verir. `session-writes`'in göstereceği her not için `candidate` (bayt bayt aynı, kitlenin görebileceği bir note-edit yedeğiyle), `already_at_target` ya da sebepli `skip` verir. Aday, oturumun notun saklanan satırlarının sonundaki, karmalarla zincirli kendi `cli` yazımlarıdır; araya giren yabancı satır `chain_break` ile işaretlenir. Her adayda `ownership: unverified` vardır: satırı düşmüş bir yazar ya da aynı baytları kaydeden insan aynı izi bırakır.

`receipt` ve `checkpoint` receipt adımı JSON sonucuna `evidence` ekler (#967): `verified` (her ref için receipt'in oturumu ve istemcisinden bir `cli` satırı), `partial`, `claim_only` (hiçbir ref için satır yok) ya da her ret için aynı cevapla `unknown`. Kanıt yalnız gönderen CLI'ın yerel olarak kaydettiği bağlamdan okunur: kabul edilen yükün parmak izi, projenin yazım kaydı oturum anahtarı ve gönderim zamanı. Markdown'dan benimsenen ya da eski sürümün kabul ettiği receipt'in bağlamı yoktur ve `unknown` döner. Projeye özgü anahtar türetilemezse (örneğin çalışma dizini silinmişse) bağlam tutulmaz ve kanıt `unknown` olur; ham receipt oturumuna geri düşülmez. Terminal çıktısı `Kayıt kanıtı: <durum>` satırını ekler, `verified` dışındaki her durumu `Uyarı:` ile başlatır. `no_row`, hiçbir şeyin değişmediğinin kanıtı değildir.

`checkpoint` ayrıca `touched` ekler (#968 madde 4): oturumun ve istemcisinin şimdiye kadar satırı olan görünür notlar, satır türleriyle ve ilk satır sırasıyla, en çok 20 not ve kalanın sayısı (`more`). Liste karta yazılmaz; `--dry-run` liste vermez; anahtar türetilemezse ya da kayıt yoksa `unknown` döner. Terminal çıktısı notları `Bu oturumda değişen notlar (yazım kaydı):` satırında adlandırır.

`checkpoint`, canlı kartı bulunmayan bir oturuma yeni kart yazdığında ve aynı
sahibin farklı revizyonunu doğrulanmış bir `move` kaydında bulduğunda JSON
yanıtına `previous_card_archived: true` ekler. Alan bu koşullarda, canlı kaynak
paylaşıma uygunsa verilir. Bildirim yalnızca bu değerden ve kısa bir terminal
satırından oluşur. Mevcut arşiv taraması o ayı ve toplam 8 MiB bütçeyle en
çok 12 önceki ayı kapsar. `companion-compact` kartı oturum açılışından veya son
gerçek istemden sonraki 45 dakika boyunca canlı dosyada tutar.

Açılıştaki eksik receipt satırı, son 7 günün eksiklerinin hiçbirinde düzenleme görülmediyse çıkmaz (#1749). Kasa dışındaki düzenlemeler görülmediği için böyle bir eksik yalnız `doctor` içindeki `receipt_coverage` ve `missing_no_observed_edit` sayılarında bulunur.

### Kaydedilmemiş düzeltme sinyali

Her istemcide UserPromptSubmit, insanın yazdığı en çok 500 karakterlik bir istemde düzeltme veya tercih ipucu (`hayır` ile başlayan istem, `yanlış anladın/yaptın/oldu`, `öyle değil`, `bundan sonra`, `her zaman`, `tercih ediyorum`, `istemiyorum`, `demiştim`, `no,` ile başlayan istem, `that's wrong`, `that’s wrong` ya da `thats wrong`, `from now on`, `I prefer`, `I told you`; `feedback_hint` gibi `sensitive_fold` ile katlanmış metinde) bulursa `correction-cues/<istemci>-<oturum>.json` dosyasını yalnız iki alanla yeniden yazar: son ipucunun zamanı (`last`) ve kural dosyalarının imzası (`rules`). İmza, companion klasöründeki `Kurallar.md`, `Core.md`, `Soul.md` ile proje köklerinin (`projects/`, şablonun `🏰 300-Projects/` ve benzerleri) alt klasörlerindeki `Kurallar.md`, `.rules.md`, `rules.md` dosyalarının yol, boyut ve `mtime_ns` listesinin sha256 özetidir; durumda proje adı kalmaz, dosyalar okunmaz, kasa taranmaz. Bir klasör veya dosya okunamazsa imza yoktur: ipucu yazılmaz, açılış hiçbir oturumu adlandırmaz. İstem metni tutulmaz, eski dosya okunmaz. Sentetik tur, alt ajan veya devredilmiş istem (`agent_id`, `agent_type`, sohbet izinin insan denetimi), `no_memory` ve sohbet izinin otomatik saydığı turlar (Codex `codex_exec`, Claude Code `sdk-cli` veya `CLAUDE_CODE_SESSION_ATTENDED=0`) ipucu sayılmaz. Claude Code'un Uzaktan Kontrol'ü (Remote Control; telefondan ya da claude.ai'dan yazılan mesaj) aynı ortam değerlerini taşır; bu yüzden ipucu bulunan böyle bir istemde sohbet dökümünün son 256 KiB'ında yalnız en yeni `entrypoint` alanına bakılır ve `remote-control` ise istem insanın sayılır. Döküm yoksa (oturumun ilk mesajı) istem otomatik kalır. Codex kanca verisi kökeni taşımadığı için `codex_exec`, ipucu bulunan istemde `transcript_path` dosyasının ilk satırından (`session_meta`, en çok 65.536 bayt) okunur; satır okunamazsa veya başka bir oturumunsa istem insanın sayılır. `codex exec` ile başlayan bir oturumu sonradan terminalde sürdürürsen ilk satır değişmediyse istemlerin otomatik sayılmaya devam eder. Otomatik turlardaki `[kaydetme]` (veya İngilizce takma adı `[nosave]`, büyük/küçük harf duyarsız) yine geçerlidir. İlk istemi SessionStart ile gönderen istemcilerde (OpenCode, Hermes) o istemdeki işaret de geçerlidir; makbuz hatırlatıcısının o oturum için bıraktığı `.optout` işareti de ipucu yazımını durdurur. Bu işaret oturumun dosyasını siler ve `<istemci>-<oturum>.optout` işaretini bırakır; makbuz hatırlatıcısı kapalıyken de oturumun sonraki ipuçları yazılmaz.

SessionStart, `correction-cues` klasörünü bir kez listeler ve kural dosyalarını bir kez `stat` eder. Son 7 gündeki diğer oturumlardan (geçerli oturum istemci ve oturum çiftiyle ayrılır) imzası bugünküyle aynı olanları sayar ve tek satır ekler: `Earlier sessions with a possible user correction or preference and no change to Kurallar.md, Core.md or Soul.md since: N (latest YYYY-MM-DD, session XXXXXXXX). Read it and save what still holds.` Yani son ipucundan sonra bu dosyalardan hiçbiri, kim tarafından olursa olsun (ajan, CLI, editör, kişinin kendisi), değişmemiştir. Son oturum Claude Code'daysa ve sohbet izi açıksa satır `beyin.py chat-trace backfill --session OTURUM --show` komutunu verir. Yalnız Claude Code oturumları için `chat-trace backfill` defterine bakılır: `written` veya `skipped` olan oturum sayılmaz, defter okunamıyorsa Claude Code oturumları sayılmaz. Bozuk bir dosya yalnız kendisi atlanır. Bağlantı veya junction olan klasör ya da dosya okunmaz, yazılmaz, silinmez. SessionStart hiçbir dosyayı silmez; 7 günü geçen ipucu ve işaret dosyalarını ve yarım kalmış `.tmp` dosyalarını worker'ın saklama adımı siler. Sınırlar: herhangi bir kural dosyası değişikliği (başka bir oturumunki de) önceki bütün oturumları kapatır; `.beyin-projects.json` ile eşlenen klasörlerdeki ve proje kökünün daha derinindeki kural dosyaları imzada yoktur; ipucu kelime eşleşmesidir, anlam denetimi değildir. Yeni bir tercih ayarı yoktur.

### Not kullanımı ve geri bildirim

Otomatik bağlamda sunulan uygun notlar ve receipt'te kaynak gösterilen uygun notlar
makineye özel `state/note-usage.sqlite3` dosyasında sayılır. Yalnız `public` ve
varsayılan `internal` görünürlükteki notlar sayılır; özel, bilinmeyen görünürlükteki,
güvenilmeyen ve hassas kayıtlar kapsam dışıdır. Hassas klasördeki notlar ile yolunda `.env`,
`secret`, `password`, `credential`, `private` geçen ya da `key` veya `token` ayrı bir sözcük olarak
(ekli ve `apikey`, `accesstoken` gibi bilinen birleşik biçimleriyle) bulunan notlar da sayılmaz; `keyword` veya `keyif` gibi
sözcükler sayılmaya engel değildir. Böyle bir nota verilen geri bildirim kaydedilmez, hata nedenini
söyler. Sayaçlar not kimliği, kaynak yolu, sayılar ve ilişkilendirme için gerekli yerel zaman ve
oturum bilgilerini tutar.
Not metni ve istem metni tutulmaz. Son 20.000 hook olayından birinin veya bir receipt'in tekrarı sayacı yeniden artırmaz. Hook, kullanım veritabanı kilitliyse o kaydı atlayıp bağlamı sunar.

`doctor` özetinde son 30 günde en az 10 kez sunulan, hiç receipt atfı ve `ok`
geri bildirimi almayan notların sayısı ile toplam geri bildirim sayıları görünür.
Özet kullanım veritabanını oluşturmaz veya güncellemez.

`python3 beyin.py feedback <not-kimliği-veya-yolu> <ok|wrong|stale> --session <oturum>`
komutunda hook'un `Receipt session` değerini veya istemcinin oturum kimliğini kullanın.
Komut `--session` verilmezse geçerli istemci sürecinin oturum kimliğini kullanır.
Oturum belirsizse veya hedef o oturumda sunulan notlardan biriyle tekil olarak
eşleşmiyorsa komut hata verir. Geri bildirim notu düzenlemez, yerel sayacı artırır.

Kimliği kullanım veritabanında kayıtlı bir boş turun tekrarı, daha yeni bir turun
geri bildirim hedefini silmez. Güncelleme, önceki sürümün kaydetmediği boş tur
kimliklerini geriye dönük eklemez. Bağlam kapalıysa geri bildirim ipucu gösterilmez.
İpucu en fazla on eski yolu güncel görünürlük ve dizin dışlamalarına göre yeniden denetler.
Aynı soruda yeni metin gelirse gösterim sayılır. İpucuyla verilen oy, önceki turda okunan
sürüme gider.
Kilit veya zaman sınırı nedeniyle son tur kaydedilemezse, yerel durum dizini yazılabildiği
sürece o oturum için boş bir işaret dosyası bırakılır. Yeni bir tur kaydedilene kadar
önceki kayda geri bildirim verilmez. Dosya adı oturum kimliğinin özetini kullanır.

SessionStart, `wrong` ve `stale` sayısının toplamı `ok` sayısından büyük olan notları
sayar ve tek satır ekler: `Notes marked wrong or stale more often than ok: N. List them with beyin.py feedback --list.`
Salt okunur `python3 beyin.py feedback --list` aynı notları kimlik, yol ve sayılarla listeler.
İkisi de notun indeksteki güncel kaydını retrieval'ın görünürlük, güven ve kaynak tazeliği
kapısından (`internal` hedef kitle) ve kullanım sayaçlarının kendi filtresinden geçirir; sonradan özel
yapılan, silinen veya sayaçların reddettiği bir ada (ör. `private-plan.md`) taşınan not sayılmaz.
İndeksten yalnız işaretli kimliklerin kaydı okunur.
Açılıştaki kontrolün bütçesi vardır (öğrenme adayı taramasındaki gibi): en çok 64 işaretli not ve
indeks kaydı ile canlı dosya için ayrı ayrı en çok 512 KiB. Dosya okuması da bu bütçeyle sınırlıdır; kontrolden sonra
büyüyen bir dosya bütçeden fazla okunmaz. Bütçe aşılırsa, ya da işaretli notlardan biri
bütün indeksi okuyan bir çalışma alanı ana sayfasıysa, satır hiç gösterilmez; eksik bir sayı verilmez.
Elle çağrılan `feedback --list` bütçesizdir ve tam listeyi verir.
Bu sayılar geçmişi gösterir. Bir notu düzelttiğinizde eski oylar silinmez.

Otomatik aramada bir notun **aynı sürümü** yeniden sunulduğunda, son açık olumsuz geri bildirim
o kaydın yanında `local_feedback` alanında görünür. `wrong` yanlış, `stale` eski bilgi demektir.
Ajan bu bilgiyi kullanmadan önce kaynağı kontrol etmelidir. Aynı sürüme verilen `ok` uyarıyı kaldırır.
Not düzenlendiğinde, taşındığında veya aynı kimlikle yeniden yazıldığında eski işaret yeni sürüme
taşınmaz. Sürüm bilgisi olmayan eski turlardan uyarı üretilmez. Tekrar sunulmak bir oy sayılmaz.

Bu denetim, sıralama ve görünürlük denetimlerinden sonra, metin istemcinin bütçesine sığdırılırken
çalışır. Notun kendisini ve açıkça çağrılan `context` sonuçlarını değiştirmez. Makineye özel
`note-usage.sqlite3` içinde sunulan notun kimliği, yolu, revizyonu ve dosya özetinden bir parmak izi
üretilir. En fazla 2.000 oturumun son teslimi ve 2.000 uyarı saklanır. Yeni kayıtlar istemi veya not
metnini içermez. Dosya kilitliyse uyarı atlanır. Eski sürümle yazılan yeni bir tur önceki sürüm bağını
geçersiz kılar. Geri alınmış istemciler uyarı göstermez ve yalnız geçmiş sayaçlarını günceller.

Codex reports edits when its PostToolUse event names an editor matched by the installed hook. In code-mode hosts that report only the outer `exec` call, an inner `apply_patch` can change Markdown without opening the edit window. Receipt coverage can then undercount edits. Record a receipt explicitly after meaningful work. SessionStart context and the Stop event have separate triggers.

The Claude/Codex Stop learning reminder treats knowledge references as citations, not proof that a note was updated. Its filesystem evidence accepts either a distilled Markdown note cited in the receipt's `refs` with modification time at or after the edit window began, or a PostToolUse editor write of such a note (Claude file path, Codex apply_patch header) in the same window, since that write precedes the hook that opens the window. The editor check examines all parsed paths in the hook's bounded input payload, rather than only the first five. File symlinks are rejected, and resolved paths must remain inside the vault and within the existing distillation roots, outside generated-file exclusions; the mtime check also requires the cited path itself to name a distilled note. An unrelated recent note elsewhere in the vault no longer satisfies the receipt's learning claim, and citing an older note alone does not suppress the reminder. Candidates staged for this session in the current edit window can also satisfy the separate candidate-ledger check. Filesystem evidence remains a time heuristic, not content-hash verification, proof of authorship or a semantic check that the declared learning was saved; a sync tool can change modification times without changing content.

## Retrieval and harness parity

`retrieve(query, project=None, audience='internal', statuses=None, limit=5, budget_chars=8000)` returns records, source citations, abstention, truncation, omitted count, and a visible character budget. Retrieval uses normalized Turkish/English lexical tokens, conservative query stopwords and removal of the explicitly selected project token. It has no embeddings, natural-language reasoning, or inferred task completion.

Turkish is agglutinative, so every token is reduced to one canonical stem by a small suffix stripper before scoring, on the query side and the document side alike. It peels an ordered longest-match table of nominal suffixes to a fixpoint, refuses to touch words shorter than five characters, keeps a stem floor of three characters for plurals and four or five for the rest, and gates each suffix on the preceding sound plus a weak vowel-harmony check. That is why `farkı` finds a note about `fark` and `notlar` finds a note about `not`. Consonant softening is handled for p/b and k/ğ: a stem ending in a vowel plus `b` or `g` (soft g is folded to `g`) is written back with `p` or `k`, so `kitabı`, `örneği` and `temizliği` meet `kitap`, `örnek` and `temizlik`. Known limits: it is a heuristic with no lexicon, so it does not model t/d or nk/ng softening (`ümit`/`ümidi`, `renk`/`rengi` stay apart; d would merge past tense stems such as `denedi` into `denetim`), vowel loss or doubling (`kayıt`/`kaydı`, `hak`/`hakkı`), and it cannot strip suffixes off three-letter roots other than plurals (`ev`/`evden`), it over-peels some words into non-words that only have to be consistent (`araba` and `arabanın` both become `arab`), and it merges a small number of English words that happen to end in a Turkish suffix (`quota`/`quote`, `viola`/`violin`); measured over 198k dictionary words, 4.5 percent land in a merged group, while `table`/`tab`, `handle`/`hand`, `golden`/`gol`, `garden`/`gar` and `state`/`sta` stay apart. Verb inflection is out of scope. Stems replace tokens, they are never added alongside them, so a score still counts matched query words and `STRICT_MIN_SHARED` keeps its meaning. Nothing is stored: tokens are computed per query, so an existing vault needs no reindex after upgrading.

Filters apply before scoring. Public sees public; internal sees internal and public; private is explicit. Untrusted records never enter context. Project filtering is exact. Supersession is resolved over every trusted record, not only the eligible ones: a `supersedes` value names a note by its explicit id, by vault path (with or without `.md`) or `[[link]]`, or by its file name when exactly one note has it, never by substring. A value that resolves to nothing, to several notes or to the note itself retires nothing; sync reports it as `supersedes_issues` and doctor as `supersedes`, without degrading either. Untrusted notes cannot retire another note. Without explicit statuses every route drops notes whose status starts with a retired word (`superseded`, `retired`, `archived`, `deprecated`, `obsolete`, `replaced`, `arşiv`, `eski`, `emekli`, `geçersiz`); any other status stays deliverable. Explicit status filters select exactly the requested first words, case and Turkish letters folded; a note without a status counts as active, a task without one does not. Non-strict matches (`retrieve`, `candidates`, the `context` command) are ranked by Okapi BM25 over stem counts (`k1` 1.5, `b` 0.75) with timestamp as a tie-breaker, so a long hub note that mentions every query word once no longer outranks the note that is about them; records with no shared term keep timestamp order. Strict matches keep the calibrated weight and thresholds described below. Unknown queries abstain. Structured facts and citations are preserved; oversized text may be clipped with an explicit marker and text_truncated flag when the metadata fits, otherwise the record is omitted; the budget measures serialized record/citation characters, not tokenizer tokens or the entire response envelope.

Local explicit `context` can explain a typo match through the optional `corrected_terms` field (#976, reported by @zPfizer). For example, `context "Zorbat"` can return the Zorblat pump manual with `"corrected_terms": {"zorbat": "zorblat"}`. Both spellings are case- and accent-folded. A mapping requires one candidate in the existing typo expansion, a score contribution from that candidate to a returned record, and one visible spelling for it in the delivered text, title, fact values or aliases. A clipped passage or compact `--list` row can therefore omit the explanation. With competing candidates the search can still return records and omit the correction. The original query word remains eligible for `unmatched_terms`. Automatic context continues to use strict matching.

The explicit `context` command adds `unmatched_terms`: sorted, deduplicated query words (case/diacritic folded, matched using the engine's stemming, excluding stopwords) absent from the **delivered** records' text, titles, fact values and aliases. This additive lexical diagnostic does not change ranking, admission, budgets or `abstained`. It is not proof that a topic is missing from the vault: clipping, the result limit, scope/privacy filters and synonyms can all leave a term unmatched. Hidden, stale and unselected records are not inspected for this field; with no delivered records, all non-stopword query tokens are unmatched. It is also computed after optional Jev selection.

For a manual lookup when you know two wordings, run `python3 beyin.py context "Kombi bakımı ne zaman" --also "boiler service"`. Supply one alternate alongside a positional query. Both wordings use the same source refresh, eligibility checks, audience, statuses and project. A single Workspace named in either wording scopes both. If the wordings name multiple Workspaces, select one with `--project`. An explicit project takes precedence. Use `--no-sync` to read the existing index. The alternate is local to this invocation, works with `--strip-fillers`, and is unavailable with `--file` and `--jev`.

Açık yerel aramada `context "Xorblat" --near-name` en az beş harfli bilinmeyen bir sözcük için görünür başlık ve takma adlarda tek bir yakın ad arar. Birbirine yakın adaylar düzeltmeyi engeller. Dikte için kasada `knowledge/v3/query-aliases.json` dosyasına örneğin `{"zorbat":"zorblat"}` yazılabilir. Bu eşlemeler açık aramada, hedef ad görünür olduğunda uygulanır. Sonuca katkı yapan ve gösterilen düzeltme `query_corrections` alanında belirtilir. Otomatik kancanın eşiği korunur.

**Terim sözlüğü.** Arama kelime tabanlıdır; "auth" diye sorulduğunda notta "kimlik doğrulama" geçiyorsa not gelmez. Bunun için kasada `knowledge/Sozluk.md` adlı sıradan bir Markdown notu tutulabilir; her satır eşanlamlı terimleri `=` ile ayırır: `- auth = kimlik doğrulama = login`. Sözlük yalnızca kullanıcının çalıştırdığı açık yerel `beyin.py context` aramasında (`--jev` olmadan) kullanılır; motor bunu `term_dictionary=True` parametresiyle açar ve varsayılan kapalıdır. Otomatik kancalar, strict yol, Jev (`--jev`, otomatik bağlam, aday havuzları), `candidates()` ve düz `retrieve()` sözlüğü hiç okumaz; sözlük metni Jev'e gitmez. Sorguda bir terim (çok sözcüklü terimde tüm sözcükleri) bir satırda geçiyorsa aynı satırdaki diğer terimler aday üretir. Okuma tek ve sınırlıdır: en çok 64 KiB ve 512 satır. Eklenen sözcük sayısı sorgudaki her sözlük terimi için satırlar arasında ortak olarak en çok 8, sorgu başına toplam en çok 16'dır. Doğrudan eşleşmelerin sırası sözlük olmadan çalışan aramayla birebir aynıdır; eşanlamlıdan gelen adaylar yalnızca onların ardından kalan yerlere girer ve sözlük notunun kendisi eşanlamlı aday olarak eklenmez. `retrieval.json` içinde `unscoped_min_shared: 2` açıksa eşanlamlı adaylar da bu kurala uyar; eşanlamlı, yerine geçtiği sorgu sözcüğü için bir kez sayılır. UTF-8 BOM ile kaydedilmiş sözlük de okunur; 64 KiB sınırında yarım kalan son satır kullanılmaz. Sözlük notu diğer notlar gibi görünürlük (`private` ise kullanılmaz) ve dışlama kurallarına tabidir; arşivlenmiş (`archived`, `arşiv` vb. durum) ya da başka bir not tarafından `supersedes` ile yerine geçilmiş sözlük kullanılmaz; dosya yoksa davranış ve komut, ayar, veritabanı şeması aynı kalır. Eklenen sözcükler `query_corrections` içinde raporlanmaz.


Each wording ranks independently. Results alternate by rank, with the primary first at each rank. A repeated record ID keeps its first position. One final pack applies the requested limit and character budget. The wording that first contributes a record determines its excerpt. With `--share balanced`, the dominant-score comparison applies only to scores from the same wording. Compact `--list` retains its usual row limit and short snippets independently of the full-text budget. Its scores belong to the contributing wording. `unmatched_terms` describes the primary and `also_unmatched_terms` the alternate, both against the final delivered records. An empty delivery abstains. A partial lexical match can still be unrelated, so check the cited text. The extra wording adds up to one local ranking pass. There is no language detection, translation or automatic hook retry.

Reported-by: @zPfizer ([#973](https://github.com/avenoxai/avenoxbeyin/issues/973)). @Srcanesen supplied the reverse-language examples in the same issue.

Per-turn retrieval first checks whether the previous topic still answers a short continuation.
A verified continuation reads the saved sources (at most three) without also searching every passage.
The check still consults the index for hidden replacements, verifies project, visibility, exclusions,
revision and live source hashes, and uses only the text ranges actually delivered. It does not extend
the topic lifetime. If verification fails or new terms point elsewhere, ordinary strict retrieval runs.
Without a local advisor configuration, a short acknowledgement with no topic skips passage construction
after the same term filter used by strict retrieval. Explicit searches and their stale counts are unchanged.
Run `python3 bench/turn_context.py --notes 10000 --repeat 7` to count reads and time new hook processes
on an installed synthetic vault. Use `--repo` for another checkout. The comparison digest masks only the
receipt header clock. Background synchronization is excluded.

Automatic per-turn context (`UserPromptSubmit`) carries the same diagnostic since #909, so an agent sees that a loosely related record does not contain the prompt's main term. The hook envelope gains `unmatched_terms` only when a delivered record exists and at least one prompt term is missing; a fully covered prompt, an empty match and SessionStart are unchanged. The hook list differs from the command's in four ways: it keeps prompt order instead of sorting; it lists at most eight words; besides stopwords it skips question wrappers, pronouns and auxiliaries (`should`, `we`, `gibi`, `daha`), single letters, one- or two-digit numbers and words longer than 64 characters (a pasted hash run, hex calldata or base64 blob is not a topic word), and it counts a hyphenated name (`claude-mem`, `e-posta`) as one term, held by its joined spelling or by every part, the way retrieval matches it (#430); a Turkish possessive is also held by its short root (`boyum` by a record saying `Boy`), with the same whole-word and pronoun exceptions as `_query_roots`, and two words on one root count once; and records held back as already delivered this session (context dedupe) count as covering. A continuation answered from the previous topic (continuity) carries no field, because its vague words are not the topic. The field never costs a record: the hook renders the turn exactly as without the feature (including the client rebudget), computes the list from what that render delivered, and only then inserts the field before the envelope's closing brace, when the result still fits the context budget and the client cap (10,000 UTF-16 characters for Claude Code). The records, their clipping, the receipt suffix and the client fit therefore stay byte for byte as without the field; when the records leave too little room, the field is left out. Each coverage check tokenizes the delivered records (at most five) once: one check for the threshold when it is on, and one for the field.

An opt-in threshold, `BEYIN_V3_ABSTAIN_COVERAGE` in (0, 1] (an environment value, never a vault preference, so a rollback ignores it), withholds strict matches whose coverage is below it: matched prompt terms divided by `min(terms, COVERAGE_CAP)`, the passage admission cap of four, so a question inside a long chatty prompt is not withheld for the prompt's length. A withheld turn gets `{"records": [], "abstained": true, "unmatched_terms": [...], "note": "No reliable related record: ..."}` after the usual prefix, without the receipt suffix; an empty match stays silent, and continuity turns and SessionStart are not judged. `0`, out-of-range and non-numeric values leave the output byte for byte as with the variable unset. A withheld turn remembers no records for continuity, so a vague follow-up after it does not inherit the earlier topic, as after an empty match. Coverage stays lexical: a suffix after an apostrophe (`API'sinin`) counts as its own word, which lowers coverage on short questions. See [PREFERENCES.md](PREFERENCES.md#eşleşmeyen-terimler-ve-isteğe-bağlı-çekimserlik-909) for measured costs.

Supersession is stateless: the current trusted index determines each match, with no persisted target binding. A new same-basename note can therefore make a formerly unique name reference ambiguous and let its old target return to context; one added at the vault root matches a bare value as an exact path, so it is retired in the old target's place without any report. Prefer an explicit id or full vault-relative path to avoid this collision. Explicit `sync` and `doctor` human output shows a bounded warning for ineffective references; JSON fields, command statuses and per-turn hook behavior are unchanged. See [Supersedes references](MARKDOWN.md#supersedes-references) for the repair steps and limits.

For Codex response annotations, both `UserPromptSubmit` and the read-only `hook run prompt-context`
search the user's comments and trailing request. With neither, they search the selected text.
The editor's instructions, message IDs and offsets do not become search terms. With IDE context on,
Codex writes the active file, the selection and the open tabs before the message; only the text after
the last `## My request for Codex:` heading is searched. Unrecognized envelopes pass through unchanged.
Opt-out checks still inspect the full prompt.

The per-turn hook asks for strict context (`context_for(..., strict=True)`), which ranks Markdown passages instead of whole notes (`beyin_v3_passage.py`, #83). Each record's text is split into heading-aware blocks (oversized blocks become overlapping windows of about 900 characters), a block is admitted with the same relative-idf weight family scaled by query coverage, and the best block per source is delivered with its heading path through the same `pack_context` budget and citation contract. Admission uses block frequency, ranking among admitted sources uses source frequency, and the coverage denominator is capped at four terms so a long conversational prompt is not rejected for its length. Frontmatter is never read (records carry the Markdown body), `daily/` and `receipts/` are excluded by default. Supersession, visibility, trust, project and freshness gates are the same as on the note-level path, and explicit project words do not count as matches. One lookup is added on top (#1549): when a query of at most 160 characters spells out the selected project and every other word of it is in the name (`title` field, file name or alias) of that project's own notes, those notes are delivered first even below the floor, so `Lale Bahçe kararları` finds the project's `Kararlar.md`. A word that is only in a heading or a body does not qualify, and neither does a request or question word (`kararlarını göster`): such a query gets the ordinary search. If more than five of the project's notes match, as with `Lale Bahçe toplantı` beside many meeting notes, the words name none of them. Shared notes and other projects' notes never qualify, every eligibility gate still applies, and the floor itself is unchanged. The derived index lives in the runtime directory as SQLite (`passages.sqlite3`, 0600, plain tables, no FTS5; `beyin_v3_passage_store.py`), re-tokenised only for changed records and without a size limit. It maps each word to the passages that hold it: a prompt reads the rows of its own words, which select candidates, and the scoring above judges those exactly as it judges passages in memory. Cold builds tokenize in one-second steps, and an unfinished build reuses the same verified sources for whole-note fallback. `beyin.py sync --passages` builds the same cache without a hook budget, for vaults whose client hooks are replaced (the standalone `hook run prompt-context` job only reads it); it works in five-second steps that each save their progress, and plain `sync` never touches the index. Only a complete pool is ranked. Hook retrieval shares the absolute 3.8-second deadline measured from hook start. Expiry skips injection and records `ContextDeadlineExceeded` in the existing `hook-error.json` diagnostic when writable. SQLite waits and work loops respect the remaining budget. POSIX main-thread hooks also interrupt blocking calls when the real-time alarm is available. Other callers without a deadline retain the ordinary fallback. The steps are checked between records, so one record's work is bounded on its own: its metadata tokens (source, title, aliases, facts) are capped at 256 tokens and 2,048 characters, each heading title in a heading path at 160 characters, and only its first 1,000,000 characters are split into passages. Above 1,024 blocks, or when the heading path and the heading and metadata tokens copied into every passage would take more than 2,048 bytes plus eight times the text's UTF-8 size (measured JSON-escaped), adjacent short blocks are merged by length, a few at a time (a long paragraph stays its own passage). The allowance grows with the note, so many small notes cannot fill the index with copies of their titles. Ordinary prose, meeting logs and FAQs stay below every limit; a note of many one-line blocks under a long title, aliases and tags may have two or three neighbouring lines in one passage. A read-only store (a hook turn while a sync is pending) still saves that progress, because `passages.sqlite3` is derived data; it never touches `memory.sqlite3`, and a failed write only costs speed. Every row read is checked against checksums that one total binds together, so a damaged, half-written or foreign file is rebuilt and never answers. Writes are short transactions, and a prompt never waits for another writer. The next prompt drops the words of deleted, changed and newly private notes and overwrites them (`secure_delete`); in the unused space of a page SQLite can keep a stray copy of a word until later prompts write there. An empty passage result is an answer, not a fallback. `retrieval.json` in the runtime directory may set `strict_floor` (default 0.20), extra `strict_exclude` prefixes, and `strict_keep` paths. A strict match under a keep prefix survives strict path exclusion and Jev score elimination. `receipts/` remains excluded. See PREFERENCES.md. The same file can opt the unscoped explicit `context` command (no `--project`) into two-word admission (`unscoped_min_shared: 2`) and dominant-project demotion (`unscoped_dominant_weight`, BM25 part only); both are off by default because they cost recall on the frozen fixtures (#532). `scripts/evaluate_v3_passages.py` measures both paths on a deterministic synthetic corpus or, read-only, on your own vault.

Both clients call `shared_context(store, harness, query, **kwargs)` or `store.context_for(harness, query, **kwargs)`. Codex and Claude use exactly the same retrieval implementation and normalized output. `codex_context` and `claude_context` are convenience wrappers.

`optional_provider()` returns None by default without imports or calls. An enabled provider requires an explicitly supplied factory; integrations must call this intentionally. The local store never depends on the provider's existence or state.

### Pasaj önbelleği ve süre sınırı

Her kanca yeni bir Python süreci açar ve kasaya derlenmiş dosya yazılmaz. Modüller her istemde
yeniden derlenmesin diye kanca, derlenmiş Beyin modüllerini varsayılan `beyin-v3/` klasörünün
yanındaki `beyin-v3-modules/` içinde tutar. Klasör bilerek `beyin-v3/` dışındadır; içindeki kod
sandbox dışındaki kancada çalıştığı için onu sandbox'ın yazma izinli yollarına ekleme. Yeri state
yolundan çıkarılmaz: `--state` ile başka bir yer seçilmişse önbellek açılmaz, modüller eskisi gibi
her istemde derlenir.

Her dosya, kaynağı ve derlenmiş içeriği birlikte kapsayan tek bir SHA-256 özetiyle denetlenir; tutmayan,
eksik ya da yarım kalan dosya yok sayılır ve modül kaynaktan yeniden derlenir. Kanca yalnız kendi kurduğu,
içinde `.beyin-v3-modules` işaret dosyası olan klasörü kullanır; aynı adlı başka bir klasöre dokunmaz ve o
kurulumda önbellek açılmaz. Önbellek klasörü kasanın içindeyse, o klasör ya da runtime klasörü sembolik bağ
ya da Windows junction'ıysa ya da (POSIX'te) başka bir hesap yazabiliyorsa da önbellek kullanılmaz.
`python -B` ve `PYTHONDONTWRITEBYTECODE` önbelleği, kancanın başlattığı işçi dahil, kapatır. Klasör kasa ve
Python sürümü başına yaklaşık 2 MB tutar, eski sürümlerin dosyaları kendiliğinden silinmez; istediğin zaman
silebilirsin, sonraki istem yeniden kurar.

İstem kancası 3,8 saniyelik süreyi aşarsa o turda not getirmediğini
[oturumda bir kez bildirir](PARTS.md#receipt-kapısını-devretmek).
`beyin.py doctor` son `hook-error.json` kaydını gösterir. Başarılı bir işçi
çalışması bu kaydı kaldırabilir. Aşımların zamanı ayrıca `context-timeouts.json` içinde
kalır; doctor son yedi günün sayısını ve en sonuncusunu `context_timeouts` alanında ve
`--human` çıktısında bilgi olarak verir (#1534). İstem metni saklanmaz. Bağımsız `hook run prompt-context` durum
yazmadan `timed_out` döndürür. Önbelleği de kurmaz; kancaları devralınmış bir kasada
onu `beyin.py sync --passages` kurar ([PARTS.md](PARTS.md#pasaj-önbelleğini-ve-indeksi-güncel-tutmak)).

Önbellek yoksa ya da başka bir sürümün biçimindeyse (ilk kurulum, yeni bilgisayar, güncelleme),
yahut son ısıtmadan sonra bir istem süre sınırını aştıysa eşitleme işçisi işini bitirince
önbelleği arka planda bir kez tamamlar (#1534). En çok 100 notluk yeni kasada bunu ilk istem kendisi yapar, süreç
açılmaz. Yalnız `context_mode: turn` iken çalışır. Oturum
açılışında ya da istemde başlayan ısıtma, bekleyen kancadan işlemci almamak için üç saniye bekler.
`passage-warm.lock` aynı anda tek ısıtma çalıştırır; `passage-warm.json` yalnız zamanı ve önbellek
biçimini, not sayısını, dosyanın boyunu ve sonucu saklar. Biten bir ısıtma bir saat, yarıda kaldıysa ya da kaydedilen önbellek
sonradan silindiyse beş dakika yeniden denenmez. Kayıp önbelleğin yerine bir istem yarım bir dosya yazmışsa o da kayıp
sayılır. İndekse 500'den çok not eklenirse beklenmez. Eksik bir şey görünmese de ısıtma günde bir kez çalışır: indeksin
bütün satırlarını denetler, hiçbir istemin çıkaramadığı eski notları siler. Isıtma, imzası değişmemiş notu dosyadan yeniden okumaz. Silinen,
gizlenen ve düzenlenen notların eski kelimelerini sonraki istem dosyadan çıkarır ve üzerine yazar; `beyin.py sync --passages`
bunu hemen yapar. SQLite sayfanın boş yerinde tek tük bir kelimenin kopyasını birkaç istem daha tutabilir (sentetik denemede yaklaşık
binde biri). Hiçbiri kalmasın istersen durum klasöründeki `passages.sqlite3` ve `token-counts.json` dosyalarını sil, sonraki istemler yeniden kurar. Notların eski metni ayrıca `history` için `memory.sqlite3` içinde durur. Az notlu bir projenin istemi, kasanın öteki notlarını dosyadan atmaz. Her kayıt, notun hala okunduğu gibi durduğunu veritabanına sorar: istem çalışırken silinen ya da düzenlenen bir not indekse girmez. Güncelleme yarım kalmışken indekse yazılmaz. Python'un Unicode tabloları değişince (3.11'den 3.12'ye geçmek gibi) indeks bir kez baştan kurulur.

#### Güncelleme ve geri dönüş

3.34.0 ve öncesi aynı pasajları `passages.json` içinde tutuyordu. İndeks o dosyadan değil notlardan kurulur, güncellemeden
sonra bir kez. İlk istem eski dosyayı siler, çünkü silinmiş notların
kelimeleri de içinde kalırdı. İstemleri arama yapmayan bir kasada onu işçinin günlük bakımı siler.
O ana kadar büyük kasada birkaç istem yavaş ya da notsuz gelebilir. Eşitleme işçisi indeksi ilk istemin ardından arka
planda tamamlar, `beyin.py sync --passages` hemen kurar.

Sentetik ölçüm: 1.000 notta güncellemeden sonraki ilk istem 2,8 saniye sürdü ve notları getirdi. 8.000 notta, arka plan
işçisi kapalıyken ilk on istemden dokuzu notsuz geldi (2,8 ile 3,9 saniye arası); işçi açıkken indeks yaklaşık 20
saniyede tamamlandı. Geri dönüşten sonra eski sürüm kendi önbelleğini kurarken de istemler notsuz gelebilir. İki durumda da
beklememek için `beyin.py sync --passages` çalıştır.

`beyin.py rollback`, dönülen sürüm bu indeksi tanımıyorsa `passages.sqlite3` dosyasını siler; eski sürüm onu hiç
temizlemezdi. Silme, eski dosyalar yerine konmadan önce biter; geri dönüş yarıda kalırsa `beyin.py recover` onu da
tamamlar. Eski sürüm kendi önbelleğini baştan kurar. Windows'ta o anda bir istem dosyayı okuyorsa geri dönüş en çok beş
saniye bekler, yine silemezse dosyanın içini boşaltır. O da olmazsa çıktıda dosyanın yolunu verir
(`search_index_left`) ve durum klasörüne `arama-dizini-silinemedi.txt` notunu bırakır: açık istemcileri kapatıp dosyayı
elle silmek yeter. İki sürüm de aynı notları getirir;
`bench/passage_index_equality.py` iki sürümü aynı istemlerle karşılaştırır.

### Kanca süreleri

Claude Code bu kasada kullanıldıysa `doctor`, istem ve oturum açılışı kancalarının son yedi
gündeki ortanca, en yavaş yüzde 5 (p95) ve en uzun süresini `claude_hook_times` alanında ve
`--human` çıktısında bilgi olarak verir (#1534). Kaynak, Claude Code'un bu kasa için zaten
tuttuğu yerel oturum kayıtlarıdır; Beyin yeni bir kayıt tutmaz ve hiçbir şey yazmaz.

- Oturum açılışında kayıttaki `durationMs` kullanılır. Bağlam ekleyen istem kancası süre
  bırakmaz; istem ile eklenen bağlam arasındaki fark alınır ve `upper_bound: true` ile üst
  sınır olarak etiketlenir. Süre sınırında istemcinin durdurduğu kanca kendi süresiyle sayılır.
- Süre sınırını aşan istem, uyarı oturumda bir kez çıktığı için kayıtta iz bırakmayabilir.
  `context-timeouts.json` içindeki zaman istemle eşleşirse süre oraya kadar sayılır (`timeouts`);
  bu değer kancanın bitişinden biraz önce kaydedilir. Eşleşme, istemden
  sonraki en çok 20 saniyeye ve en geç istemi kapatan kayda (eklenen bağlam ya da yanıt) kadar bakar.
- Kayıt bırakmayan diğer istemlerin sayısı `unmeasured` alanındadır. Alt klasörde açılan
  oturumlar ve başka araçların kancaları ölçüme girmez.
- En yeni 200 dosyadan toplam en çok 32 MiB okunur; büyük dosyanın yalnız ilk 256 KiB ve son
  2 MiB'ı okunur (`partial: true`). `files` ve `files_read` kaç kaydın okunduğunu gösterir.
  Çıktıda yalnız sayılar ve zaman vardır; metin, istem ya da yol yoktur.
- `slow` yalnız istem kancasına bakar: en az 20 ölçümün en az yüzde 5'i 3,8 saniyelik bütçeye
  ulaştıysa ve son 20 ölçümün içinde böyle bir istem varsa `true` olur. Son yavaş istemin zamanıyla tek cümlelik öneri çıkar.
- Kayıt yoksa, okunamıyorsa ya da biçimi tanınmıyorsa tek bilgi satırı çıkar. Biçim belgelenmemiştir;
  2.1.107 ile 2.1.358 arasındaki sürümlerde denendi, 2.1.45'te bu alanlar yoktu.

Aşağıdaki tablo eski JSON önbelleğiyle ölçüldü.

**Sentetik ölçüm** (macOS, Python 3.11, `e07e2c13`). Her sorgu ayrı süreçte
salt okunur `MemoryStore.context_for` ile çalıştı. Soğuk sorguda yalnız pasaj
önbelleği yoktu. Tam inşa maliyetini görmek için bu sütunda adım süresi
1.000 saniyeye çıkarıldı ve kanca kesmesi kullanılmadı. RSS tüm sürecin
tepe belleğidir. Son sütun iki eşzamanlı sıcak sorgunun yavaş olanıdır.
Tek koşu değerleri makine yüküne bağlıdır.

| Disk (MiB) | Soğuk (sn) | Sıcak (sn) | RSS soğuk / sıcak (MiB) | İki sorgu (sn) |
| ---: | ---: | ---: | ---: | ---: |
| 29,50 | 1,89 | 0,30 | 340 / 309 | 1,15 |
| 63,39 | 4,21 | 0,63 | 700 / 636 | 2,39 |
| 99,28 | 6,37 | 1,25 | 1072 / 996 | 1,49 |
| 127,18 | 8,05 | 1,43 | 1367 / 1251 | 1,84 |

Tekrar için `scripts/evaluate_v3_passages.py` içindeki `synthetic_corpus(83)`
çıktısına sırasıyla 1935, 4190, 6578 ve 8435 adet `notes/{i:05}.md` ekleyin.
Her dosyada şu metni kullanıp `_ingest_notes` ile yükleyin.

```python
text = ("## Ölçüm 🌍\n" + " ".join("çığlık%04d" % i for i in range(360)) + "\n\n") * 3
```

İlk kısa soru, Claude, strict, 5000 karakter ile dört havuzda da önbellek
tamamlandı. Aynı bütçeyle `run` içinde ilk dört sorunun kısa biçiminde 4/4,
uzun biçiminde 3/4 kaynak ve cevap bulundu. İlk iki ajan kontrolünde 1/2
gereksiz eşleşme çıktı. Bu küçük örneklemin sonucu tam değerlendirmeden ayrıdır.

Önceki 64 MiB sınırı ve UTF-8 yazıcısıyla ilk iki dosya 28,94 ve 62,19 MiB,
sıcak RSS 510 ve 1067 MiB oldu. Büyük iki havuz diske sığmadı. ASCII kaçışları
bu örnekte dosyayı yaklaşık %2 büyüttü. Bellek kazancı ve büyük havuzların
tamamlanabilmesi için 128 MiB sınırı ve kodlama korundu.

Kısmi inşada `IndexPending` istisnası işlenirken bütün notlarda aramaya geçmek,
istisnanın çağrı yığını üzerinden çözülmüş önbelleği bellekte tutuyordu.
127 MiB örneğinin ilk 6900 kaydından başlayan iki turda, aramayı istisna
işleyicisinden sonraya almak tepe RSS değerlerini 1834 ve 1862 MiB'tan
1441 ve 1400 MiB'a indirdi. Bir saniyelik adımda işlenen kayıt sayısı değişebilir.

### Hatırlama sorusunda ilgili notlar

"Nerede kalmıştık", "son oturumda ne yaptık" gibi soruların yanıtı devir notlarından gelir. İlgili
notlar bunun ekidir ve onlar için yapılan arama yanıtı geciktiremez (#1534):

- Notlar indekste toplam 13,4 milyon karakterden az kelime tutuyorsa bütün olarak aranır (uzunluğuna göre yaklaşık 850 not).
- Daha büyük kasada önce istemlerin kullandığı pasaj araması, sorunun konusuyla çalışır: "son oturumda Bahçe
  Planı için ne yaptık" sorusunda "Bahçe Planı". Sonuçta adı soruda geçen bir not varsa yanıt odur. Yoksa notlar
  kalan sürede bütün olarak da aranır; o arama yetişmezse ilk sonuç kalır.
- Büyük kasada konusu olmayan soru ("nerede kalmıştık") arama yapmaz; yanıtı devir metnidir.
- Arama kancanın süresine bağlıdır. 3,3 saniyede bitmezse kesilir ve devir metni gelir. Elde hiç not yoksa
  yerinde `[Related notes: the search ran out of time]` yazar.

## Validation boundary

The frozen semantic contract and an independent test lane own acceptance. The implementation does not read holdout scenarios or hardcode fixture IDs. Small synthetic lexical gates cannot establish broad language understanding. Real lifecycle delivery, user-facing approval, installer migration, compiler execution and multi-machine reconciliation remain outside this foundation. Existing compiler staging, output allowlists, source hashes and restricted model execution must remain intact if a later migration integrates this store.

## Vault binding and source freshness

Each database is bound to the canonical vault root. Reusing a runtime for a different vault fails rather than mixing contexts. Ingest captures a source SHA256; retrieval excludes missing or changed sources and returns `stale_count` for eligible records. The per-turn prompt search does not read a source whose size, times and file id still match what sync settled in `source_signatures`. It reads every note it is about to deliver, and when one of them changed, is gone or is no longer visible it repeats the search reading every source; notes that change during that search too are not delivered. On a filesystem without a change time (FAT, exFAT) it reads every source. A tool that also puts the change time back is not seen: such a rewrite is never delivered, but it is missing from that `stale_count` and still counts in ranking until its signature changes, so another note can be left out. A source whose path has become a link into a private or skipped folder, or into one listed in `index.json` or `index-root.json`, is treated as changed; companion snapshots and homepage fields follow the same rule. Explicit revision updates refresh the source snapshot; this is not automatic external verification. This foundation's indexed records are authoritative for its state API, not a replacement for canonical Markdown task synchronization. A project-only query lists eligible records in that scope; an unscoped query without meaningful terms abstains.

## İndeks kilidini beklemeden rapor alma

`recap --no-wait`, `history KAYIT_KİMLİĞİ --no-wait` ve `journey --no-wait` yerel SQLite
indeksinin kilidi için beklemez. Kilit eşitlemeyi engellerse komut 1 koduyla çıkar ve
yeniden denemeyi önerir. Kilit kalkınca aynı komutu yeniden çalıştırın. Eski indeks,
sonradan gizli yapılan notları içerebildiğinden bu seçenek kaynak kontrolünü atlamaz.
Yalnız SQLite kilit beklemesini etkiler, komutun toplam süresini sınırlamaz.
`journey --write` ile birlikte kullanılmaz. Seçenek verilmezse bekleme süresi değişmez.

## Transactional history

Record ingestion and revision updates append an immutable snapshot event inside the same SQLite transaction as the record projection. `history(record_id, audience="internal")` returns committed `{sequence,event_type,record_id,revision,record}` entries in global monotonic sequence order; event types are `ingest` and `update`, and Markdown synchronization adds `delete` when a source is removed or no longer validates. Duplicate ingestion, rejected revisions and validation failures create no events. History is empty when the current record is outside the audience or untrusted, or its source hash is stale; a deleted record is judged by the snapshot in its final `delete` event, and stays empty while its file still stands with a header that sync cannot read but that says private. Individual events outside the audience are omitted. Snapshots past the retention described in "Event retention and state size" are gone; the newest snapshot of a current record always stays. The CLI `history` command synchronizes first. Returned JSON objects are fresh copies. Receipts retain their separate idempotency table.

Initialization adds the events table to existing foundation databases. Prior mutations remain explicitly unrecorded prehistory; the module does not invent baseline events for old rows. This is a local audit history, not a distributed log or a complete event-replay migration tool.

Supply a dedicated application runtime directory. Initialization sets that exact directory to account-private permissions; never pass a general home, cache, or shared parent directory. Its parent permissions are not modified.

## Managed paths and unmanaged user layer

V3 writes exclusively to its explicit managed vault files:
- Entry point and metadata: `beyin.py`, `.beyin-runtime.json`, `.beyin-version`.
- Scripts: `.claude/scripts/beyin_v3*.py`.
- Managed starter skills: `.agents/skills/{beyin,beyin-doktor,beyin-guncelle,beyin-kontrol,veri-cek}/`, `.claude/skills/...`, and `.kiro/skills/...`. A same-named skill the user already has is left as it is; a rollback removes the folders of a skill the update added.
- Platform launchers: `Beyni Guncelle.cmd`, `Beyni Güncelle.sh`, `Beyni Güncelle.command`, `Beyni Güncelle.desktop`.
- Adapter shims: `.claude/hermes-plugin/`, `.claude/hermes-compat/`, `.claude/scripts/beyin_v3_hermes_compat.py`, `.claude/scripts/beyin_v3_kiro.py`, `.opencode/plugins/`, `.omp/hooks/`, `.pi/extensions/beyin-v3.ts`.
- Harness hook declarations: `.claude/settings.local.json`, `.codex/hooks.json`, `.codex/config.toml`, `.agents/hooks.json`, `.kiro/hooks/beyin-v3.json`.
- Companion instruction blocks: `AGENTS.md`, `CLAUDE.md`.

All other paths belong to the user. In particular, `.brain/` and `custom/` directories are reserved as an untouched, unmanaged user layer. Installer, updater, and `doctor` checks never treat files under `.brain/` or `custom/` as conflicts or unmanaged system intrusions.

## Proje klasörü kapsamlarını yönetme

`.beyin-projects.json` içindeki bulunamayan klasörler uyarı ve doctor tanısı üretir; diğer
projelerin sorguları devam eder. Eksik klasör eşlemesi eski `--no-sync` indeks satırlarının
başka projelere ortak not gibi açılmaması için kapsam sınırı olarak korunur.

Kasa dışına çıkan, mutlak ya da `.` içeren yol, boş proje adı veya iki projeye atanmış klasör
gibi tek bir hatalı girdi artık bütün açık proje çağrılarını durdurmaz: girdi stderr uyarısıyla
atlanır, işaret edebileceği kasa klasörü hiçbir projeye açılmaz ve girdi düzeltilene kadar
`shared_unscoped` kapalı sayılır. Bozuk JSON veya bilinmeyen anahtar gibi dosya düzeyindeki
hatalar açık proje çağrısını durdurmaya devam eder. Okuma dosyayı değiştirmez.

`project-scope list` yalnız okur. `project-scope add --folder "Projeler/Deneme" --project deneme`,
`project-scope remove --folder "Projeler/Deneme"` ve `project-scope prune` açıkça kapsam
dosyasını düzenler. `prune` artık bulunamayan klasör girdilerini ve geçersiz yolları çıkarır. Bozuk
veya symlink yapılandırma üzerine yazılmaz; önce dosyayı onar.

`--shared-unscoped on|off` yalnız `add` ile kullanılabilir. Eylemsiz çağrı `list`
sayılır; bayrak eylemsiz, `list`, `remove` veya `prune` ile verilirse komut hiçbir
kapsam veya runtime dosyasını değiştirmeden açık hata ve çıkış kodu 1 döndürür.
Mevcut eşlemeyi koruyarak ayarı değiştirmek için aynı klasör ve proje adıyla yeniden
`add` kullan:

```sh
python3 beyin.py project-scope add --folder "Projeler/Deneme" --project deneme --shared-unscoped on
```

Windows'ta `python3` yerine `py -3` kullan. Kapatmak için `off` ver; bayrağı
vermezsen mevcut değer korunur, yeni dosyada varsayılan `false` olur. `add` çıktısı
kaydedilen `shared_unscoped` değerini de gösterir. `on`, hiçbir
projeye atanmamış uygun notları dış proje köprüsü dahil tüm açık proje sorgularına
dahil eder; başka projeye ait veya `private` notları açmaz. Yalnız mevcut değeri
görmek için bayraksız `project-scope list` kullan.

## Çalışma alanları, bağlantı denetimi ve MOC

`workspace`, `lint` ve `moc` yalnız açıkça çağrıldığında çalışır; SessionStart, `sync` ve
`doctor` bunları çalıştırmaz. `workspace list`, `workspace inspect`, `workspace plan`,
`workspace provision --dry-run` ve `lint` salt okunurdur ve state oluşturmaz.

- Çalışma alanı üstverisi (ad, tür, yaşam döngüsü, kural dosyası, not kökleri, provision
  durumu) vault kökündeki `.beyin-workspaces.json` dosyasındadır. Klasör bağlantıları
  `.beyin-projects.json` içindeki `folders` haritasında kalır ve o dosyanın biçimi değişmez.
  Eski sürüm kapsam dosyasını aynen okur ve kayıt dosyasını yok sayar; `rollback` sonrasında
  proje kapsamları çalışmaya devam eder. Bir çalışma alanının kaynakları her okumada `folders`
  haritasından türetilir: `project-scope add/remove` ile yapılan değişiklik hemen görünür.
  Kaydı olmayan projeler `registered: false` ile listelenir. Daha yeni bir şema sürümüyle
  yazılmış veya bozuk kayıt dosyası değiştirilmez.
- `workspace disconnect` yalnız hala o çalışma alanını gösteren bağlantıyı kaldırır; diskteki
  klasöre ve notlara dokunmaz. `archive` kapsamı değiştirmez, çalışma alanını yalnız listeden
  gizler.
- `workspace provision <id>` ilk dosyadan önce `provision.status: pending` kaydını yazar, sonra
  klasörleri ve şablonları oluşturur (var olan dosya korunur), klasörleri bağlar ve doğrular.
  Proje klasörü vault'un kendi proje klasörünün altındadır (şablonda `🏰 300-Projects/<id>`,
  yoksa `projects/<id>`). `--source` verilse de kural ve MOC şablonlarının bulunduğu bu klasör
  ve not kökü de çalışma alanına bağlanır (`plan` çıktısındaki `bindings`); doğrulama, şablon
  dosyalarının retrieval kapsamında bu çalışma alanına düştüğünü de denetler.
  Hata olursa yalnız bu denemenin kendi değişiklikleri geri alınır: oluşturduğu ve değişmemiş
  dosyalar, boş kalan klasörler, hala bu çalışma alanını gösteren bağlantılar ve kendi kaydı.
  Arada yapılmış başka değişiklikler korunur. Bir şey geri alınamazsa hata çıktısındaki
  `reconciliation` nesnesi neyin kaldığını söyler ve kayıt `provision.status: failed` olarak
  kalır; aynı `workspace provision <id>` komutu kaydı kaldığı yerden tamamlar.
- `lint [--folder <klasör>]` kırık wikilink, eksik başlık veya ek, yetim ve gelen bağlantısı
  olmayan notları raporlar. Satır içi Markdown bağlantısında `]` ile `(` bitişik olmalıdır:
  `[etiket] (açıklama)` düz metindir; içindeki ayrı wikilink yine sayılır. Kısmi yol
  (`[[klasör/not]]`) ve ekler Obsidian gibi ad ve yol
  sonuyla çözülür; kod blokları, satır içi kod ve Obsidian `%% yorum %%` içindeki bağlantılar
  sayılmaz. Hassas, arşiv (`📦 900-Archive`,
  `Arşiv` gibi), `visibility: private` ve kurulum klasörlerindeki notlar taranmaz; hedef dosya
  diskte varsa böyle bir nota giden bağlantı `broken_links` yerine
  `withheld_targets_count` içinde sayılır. Hassas veya arşiv klasöründeki ekler (PDF, resim gibi) ve
  adı nedeniyle okunmayan `AGENTS.md`, `Codex.md`, `Setup.md` gibi dosyalar için de aynısı geçerlidir.
  İstisna: kökteki `receipts/` klasörünün üst seviyesinde
  bulunan düz `.md` receipt dosyalarına tam vault yoluyla verilen bağlantı çözülür; receipt
  gövdesi okunmaz ve `#başlık` bölümü doğrulanmaz. Receipt dosyaları tarama/MOC listesine
  girmez; yalın ad veya olmayan receipt hâlâ kırık sayılır. Sayılar her zaman tam döner; listeler en fazla 100 kayıt
  taşır, kalanı `truncated` alanında sayılır (tamamı için daha dar bir `--folder` kullan).
  `folder_counts`, kırpılmadan önceki bulguları kaynak dosyanın doğrudan üst klasörüne
  göre sayar (`.` kasa kökü); kırık bağlantı sayısı hedef dosya değil bağlantı adedidir.
  En çok bulgusu olan ilk 100 klasör listelenir, eşitlikte yol sırası kullanılır; kalan
  klasör ve bulgu sayıları `folder_counts_remaining` alanında tutulur. `--folder`
  kullanıldığında bu dağılım da yalnız seçilen tarama alanını kapsar.
  Tam yol ve kaynak klasörüne göre eşleşme bulunamadığında, kısa ad veya yol sonu
  birden çok görünür nota uyuyorsa `ambiguous_links` kaynak, satır, yazılan hedef
  ve görünür aday sayısını (`candidate_count`) gösterir. Aday yolları listelenmez.
  `ambiguous_links_count` tüm bu bağlantıları sayar. Bulgu varsa klasör özetinde de
  `ambiguous_links` bulunur. Bu uyarı tek başına `status` değerini, seçilen hedefi
  veya bağlantı grafiğini değiştirmez. Başlık denetimi seçilen hedefte sürer.
  Configured `index.json` exclusions omit notes from orphan and unlinked findings,
  including counts, folder summaries and truncated lists. The CLI reads the selected
  runtime state without creating it. Bare directory names match at any depth using
  the index's case and Unicode rules; invalid settings apply no exclusions.
  Excluded notes still supply link targets and backlinks, and their broken links
  remain visible. Scan and link counts, privacy filters and MOC behavior are unchanged.
  Generated files have no separate exemption.
  Lint skips notes with unparseable frontmatter. Wikilinks and local Markdown links
  to these notes count in `withheld_targets_count` and are omitted from `broken_links`.
  Notes that are not valid UTF-8 (ANSI, UTF-16) or cannot be read are handled the same way;
  `sync` names them in its warnings unless their folder is left out of the index.
  Yerel Markdown bağlantıları `[Kılavuz](not.md#kurulum-kılavuzu)` biçiminde,
  `# Kurulum Kılavuzu` gibi bir başlıktan üretilen kısa adresi de kabul eder.
  Aynı kısa adresi üreten başlıklar `-1`, `-2` ekleriyle ayrılır.
  Başlıktaki satır içi kodun metni kısa adrese katılır. `İ` harfi için hem
  noktalı Unicode `i̇` hem düz `i` kabul edilir. Wikilinkler başlık metniyle eşleşir.
  `[[not#^kimlik]]` blok bağlantısı hedef nottaki satır sonu `^kimlik` işaretiyle eşleşir.
- `moc [--folder knowledge] [--file MOC.md]` yalnız hedef klasördeki düz bir `.md` dosyasına
  yazar; klasör başlıkları ve notlar Türk alfabesine göre sıralanır. `CLAUDE.md`, `AGENTS.md`,
  `Kurallar.md` gibi talimat, companion veya kural dosyası adları kabul edilmez. Dosya yoksa
  oluşturur. Varsa yalnız tek bir `<!-- beyin-moc:start -->` ve `<!-- beyin-moc:end -->`
  çifti taşıdığında ve yalnız bu iki işaretin arasını yeniden üretir;
  işaretsiz dosyaya dokunmaz. Dizinin görüneceği yere işaret çiftini elle ekle. MOC yalnız
  kendi okuyucularının da görebildiği notları listeler: notun proje kapsamı (`project` alanı
  veya `.beyin-projects.json` klasörü) MOC dosyasının kapsamıyla aynı olmalı, görünürlüğü
  MOC'unkinden dar olmamalı (`visibility: public` bir MOC yalnız public notları listeler) ve
  `trust: untrusted` ya da reddedilmiş çıkarım olmamalı. Jev'e gönderilmeyen notun başlığı
  (`remote_allowed: false`, `sensitivity: sensitive`, `.beyin-remote.json` ya da `daily/`) yalnız
  kendisi de yerelde tutulan bir MOC'a yazılır (`skipped.local_only`). Hepsini listelemek için MOC'un
  ön bilgisine `remote_allowed: false` ekle. Daha önce yazılmış bir MOC, `moc` yeniden çalıştırılınca
  düzelir. İç içe kapsamda her proje klasörü için ayrı `moc --folder <klasör>` çalıştır; atlanan
  notlar çıktıdaki `skipped` sayılarında görünür.
  Yolunda `[`, `]`, `|`, `#`, `^`, satır sonu veya MOC işaret metni geçen not wikilink ile
  bağlanamaz; listeye girmez ve `skipped.unlinkable` içinde sayılır.
  Bağlantı etiketi JSON veya YAML ön bilgisindeki `title` alanından alınır. Bu alan kullanılamıyorsa
  çitli kod blokları dışındaki ilk kullanılabilir H1 başlığı (`# Başlık`) seçilir.
  Böyle bir başlık da yoksa uzantısız dosya adı kullanılır.
  Kapsam dosyası değişince `moc` yeniden çalıştırılmalı. Değişiklik yoksa dosyaya yazılmaz.
  Obsidian Beyin kilidini kullanmadığı için dosya, yeni metin hazır
  olduktan sonra yeniden adlandırmadan hemen önce (içerik özeti, mtime, boyut, inode) tekrar
  karşılaştırılır; değiştiyse hiçbir şey yazılmaz ve komut yeniden çalıştırılmayı ister.
  macOS ve Linux'ta eski dosya yeniden adlandırma boyunca açık tutulur, bu arada yerinde
  kaydedilen bir düzenleme fark edilip geri konur; önce dosyayı boşaltıp sonra yazan editör
  için geri koymadan önce dosyanın değişmesi durana kadar (en fazla 0,2 sn) beklenir. Kalan
  sınır: bir editör dosyayı tam bu mikro saniyelik aralıkta yeni bir dosyayla değiştirirse
  işletim sistemi bunu kilitleyemez.

## Receipt görünümü çakışması ve kurtarma

`daily/v3/YYYY-MM-DD.md` ve `knowledge/v3/outcomes.md` değişmez receipt kaynaklarından
üretilir. Görünüm elle değişmişse veya yerel takip geçmişi yoksa mevcut baytlar korunur
ve `kind: receipt_view` uyarısı görünür kalır (`sync.status: degraded`). Sağlam kaynak
bağlamı, lifecycle kayıtları ve yeni receipt yazımı devam eder; gerçek kaynak
çakışmaları bağlamı ve geçmişi engellemeye devam eder. `receipt`, `task-update`,
`context` ve `recap` JSON çıktıları ilgili tanıyı `source_sync.warnings` altında
bildirir. `history` JSON liste biçimini korur ve uyarıyı stderr'e yazar.

Yalnız CRLF/CR/LF farkı elle düzenleme sayılmaz. Yeni receipt özetleri LF kullanır;
eski kaynak dosyalar ve indeks özetleri yeniden yazılmaz. CRLF çıkışlı bir receipt
kaynağı, 3.12.0'ın okuduğu gibi sondaki CR ile dizine alınır; böylece `rollback`
sonrasında eski sürümün bayt karşılaştırması da aynı satırı görür. Üretilen görünümler
eski özetler için de LF kullanır. Sahipliği kanıtlanan eski görünüm ilk sync'te LF'ye
geçer; takip edilen hash yazılan ham baytlara aittir ve sonraki LF kayıtları yeniden
yazılmaz. Görünüm, güncel deterministik
çıktıyla satır sonları dışında aynıysa güncellenebilir. Eski karma satır sonlu görünüm
gecikmişse, içerdiği receipt bağlantıları yalnız yeniden üretilecek alt kümeyi seçer:
yeniden üretilen **ham baytların** hash'i kayıtlı eski hash'e eşit olmalı, mevcut metin
de yalnız satır sonlarında farklı olmalıdır. Bağlantı veya başlık tek başına yazma
izni vermez. 3.10-3.12 sürümlerinin yazdığı görünüm o sürümlerin biçimiyle (hash adlı
bağlantı, gizlenmemiş özet) yalnız karşılaştırma için yeniden üretilir; kanıt tutarsa
güncel biçimle değiştirilir. Saat dilimi, başka bir üretici biçimi veya eksik geçmiş
nedeniyle bu kanıt kurulamıyorsa görünüm korunur; aşağıdaki açık kurtarma komutunu
kullanın. Aynı kontrol eski günlük düzenine ait takip edilen görünümün kaldırılmasında
da geçerlidir.

Bir not Obsidian'da yeniden adlandırılınca ya da taşınınca Obsidian, eski receipt'lerdeki
ve görünümlerdeki `[[bağlantı]]` hedefini de günceller. Receipt kaynağında yalnız not
bağlantısının hedefi değiştiyse bu bir çakışma sayılmaz: indeks kaynağı izler, bağlam ve
geçmiş açık kalır. Görünümde de yalnız aynı bağlantılar değiştiyse görünüm yenilenmeye
devam eder. Bağlantının görünen metni, web adresi veya özetin başka bir yeri değiştiyse
çakışma eskisi gibi bildirilir.

Takip edilen veya mevcut receipt'lerin üreteceği görünüm, başlığı silinse bile kaynak
not olarak dizine eklenmez. Aynı dosyanın sabit bağlantıları da dışlanır. Önceden
yanlışlıkla dizine alınmış görünüm kayıtları ve bu kayıtlara ait geçmiş olayları
otomatik bağlamdan saklanır; denetim olaylarının baytları değiştirilmez. Görünümün
yerinde sonradan oluşan gerçek bir not yeniden dizine alınabilir. Yerel state tamamen
kaybolsa bile kurtarma arşivinin yanında kaydedilmiş köken bilgisi ve arşiv özeti,
halen mevcut aynı sabit bağlantıyı tanımak için kullanılır. Bu yan kayıt silinirse,
bozulursa veya bağlantı hem yer hem içerik değiştirirse eski köken yeniden
kanıtlanamaz; bu dosyaları elle inceleyin.

Açık kurtarma komutu: `python3 beyin.py sync --recover-views` (Windows: `py -3 beyin.py sync --recover-views`).
Çakışan baytlar görünümün yanındaki `.archive/` içinde her denemeye ayrı bir dosya
olarak kalıcı yazıldıktan sonra görünüm yeniden üretilir. Kurtarma başarısızsa kaynak
ve takip kaydı korunur; symlink arşiv hedefleri kabul edilmez. Komut receipt kaynaklarını
ve runtime veritabanını silmez. Arşivdeki kullanıcı eklemelerini uygun bilgi notlarına taşı.
Doctor, yeni oturum beklemeden, görünümleri gerçekten kontrol eden son
eşitlemenin çakışma sonucunu gösterir. Yalnızca dizini güncelleyen bir tarama
önceki görünüm uyarılarını silmez. JSON'daki `sync_status` güncel tanıdır;
`hook-health.json` son hook çalışmasının ham kaydı olarak kalır.
Sabit bağlantı varsa arşivin yanında küçük bir `.provenance.json` kaydı da saklanır;
bu kaydı arşivle birlikte koruyun.
POSIX'te özgün görünüm değiştirilmeden önce arşiv dosyası, arşiv dizini ve üst dizin
`fsync` bariyerlerinden geçer; bariyer hatası kurtarmayı durdurur. Bu sıra güç kesintisi
veya uzak dosya sistemi için mutlak kalıcılık garantisi değildir. Windows'ta dizin
`fsync` desteği bulunmadığından aynı kalıcılık iddiası yapılmaz.

### Öğrenim incelemesi

`learn --review` son eşitlemenin dizinini salt okunur açar. Son 7 UTC takvim gününde en yeni 100 kaydı incelemek için `recap` ile aynı görünürlük denetimini kullanır. `doctor` bu incelemeyi zaten okuduğu haftalık görünüm üzerinden yapar. `SessionStart` yalnızca açılış için seçilmiş son kayda bakar ve en fazla 8 kaynak denetler.

- Özel, güvenilmeyen, eksik veya başka bir kayıt üzerinden dolaylı aktarılan kaynaklar, gizlenmiş özetler, elle girilmiş kayıtlar ve kasa dışı iş beyanları listeye girmez. Kayıt dosyası 16.384 karakteri geçerse veya güncel dosya ile dizindeki beyan uyuşmazsa inceleme o kaydı atlar. Dosyalar değiştiğinde önce `sync` çalıştırın.
- `missing_label` etiketsiz kayıtları, `empty_label` içi boş etiketleri, `declared` en az bir açık öğrenim beyanı olan kayıtları sayar. Gerekçeli veya gerekçesiz `Öğrenilen: yok` olumlu beyan sayılmaz.
- `with_concept_ref` bir kavram notuna atıf sayar. Bu sayı notun güncellendiğini veya dersin doğru olduğunu kanıtlamaz. Üretilmiş görünümler ve `knowledge/index.md` kavram notu sayılmaz. İnceleme, komut önerisi ve açılış hatırlatması `generated: true` alanını notun önbilgisi içinde arar. Başka bir alanda aynı ifadenin geçmesi notu üretilmiş yapmaz. Açılışta ayrıca her Markdown kaynağının güncel içeriği dizindeki parmak iziyle doğrulanır. Otomatik üretilen notlar dizine girmediği için bunlara atıf yapan kayıt açılışta gösterilmez. Bu kayıt görünürse `learn --review` komutuyla ayrıca incelenebilir.
- Aynı beyan satırları ve aynı kaynak yolları tek inceleme maddesi olur. Kaynak yollarından biri farklıysa benzer ifadeler birleştirilmez. Proje adı metinden tahmin edilmez. Aynı kaynaklarla ve aynı beyanla yazılan daha yeni bir kayıtta ayrıca bir kavram notu gösterilirse önceki madde listeden düşer.
- `pending` ayrı inceleme maddelerinin sayısıdır. `items` en çok 10 maddeyi, önce en çok farklı istemci ve oturum çiftinde görülenleri, eşitlikte en yenileri verir. Her maddede son kayıt yolu, tarih, tekrar sayısı ve bilinen oturum sayısı bulunur. `missing_sources` en yeni 10 etiketsiz kaydın yolunu verir. `truncated` inceleme veya liste sınırına takılan kayıt olduğunda doğrudur. Özetler, alıntılar, kullanıcı iletileri ve oturum kimlikleri bu çıktıya kopyalanmaz.

İnceleme model çağırmaz, aday defterini değiştirmez ve kalıcı not yazmaz. Kullanıcı hakkında bir gözlemi onaylamaz. [Doğrulama ve kavram notuna aktarma](PREFERENCES.md#yeni-oturuma-kalan-öğrenimleri-gözden-geçirme).

### Aday kaynağını doğrulama

`learn --candidate` ve `learn --list` komutları, bir kaynak belirtilmişse güncel dosyanın görünürlüğünü ve güven düzeyini son eşitlemedeki kayda ek olarak denetler. Kaynağın kasaya göre yolunu veya dizindeki yalın not kimliğini kullanabilirsiniz. Kimlik kullanırsanız dosyanın özeti de dizinle eşleşmelidir. Düzenlemeden sonra `sync` çalıştırın veya güncel dosyanın yolunu verin. Aynı kimliğe denk gelen yazımlardan biri özel ya da güvenilmezse kaynak kabul edilmez. Eşitleme yapılmamış olsa da artık özel olan, dışlanan, taşınan veya iç içe bir Git deposuna girmiş dosyaya dayanarak yeni aday eklenmez. Mevcut aday, defterdeki satırı silinmeden listeden gizlenir. Aynı denetim hem iş kaydıyla otomatik sonuçlandırmada hem `learn --resolve` işleminde uygulanır. Gizli aday açık kalır ve başka bir görünür kaynağın sonuçlandırılmasını engellemez. Açık adayların listesi, ilgili bütün kimlikleri tek dizin taramasında denetler. Kaynak belirtilmemişse dosya denetimi uygulanmaz. `checkpoint` de kaynak belirtilen adayları aynı denetimden geçirir.

Bir eşitlemede bütün dizin kayıtları Markdown dosyalarıyla birebir eşleşiyorsa Beyin bu durumu yerel veritabanında işaretler. `learn --candidate`, `learn --list` ve sonuçlandırma sırasında kimliklerle yolları tarar. Yalnızca eşleşen kayıtların içeriğini çözer. Aynı kimliğin veya yolun farklı yazımlarını da denetler. İzin kararı her seferinde canlı kaynaktan tekrar alınır.

İki tablodan birine yazmak, eski bir istemciyle yazmak dahil, bu işareti geçersiz kılar. İşaretin bağımsız nesil kaydıyla eşleşmediği, veri tablosunda değişiklik olduğu veya şemanın değiştiği durumda bütün kayıtlar yeniden incelenir. Bir sonraki başarılı eşitleme, eşleşme koşulları sağlanıyorsa hızlandırmayı yeniden açar. Açılıştaki sınırlı denetim ayrı çalışır.

Yerel ölçümü depo kökünde `python3 bench/learning_sources.py --notes 4096 --entries 20000 --repeat 16` ile tekrarlayabilirsin. Önceki güvenilir bir sürümü ölçmek için `--repo` ile o sürümün kaynak klasörünü ver. Betik geçici bir kasa kurar, sentetik Markdown dosyalarını eşitler ve yalnız son satırı eşleşen bir aday defteri oluşturur. Süreler işlemci süresidir. Kaynak denetiminin tepe Python bellek ölçümü SQLite belleğini ve sürecin toplam belleğini içermez.

Açılışta 512 KiB sınırındaki aday defterinde yalnız kaynaksız adaylar varsa sayı ve en eski tarih verilir. Kaynaklı adaylar varsa görünmeyen satırların sayısı veya tarihi açıklanmaz. Ajan en fazla sekiz ayrı yol veya kimlik için, dosya ve dizin kaydı başına 64 KiB sınırıyla, yalnızca listeyi incelemeyi önerebilir. Açılış bütün not dizinini taramaz. Kesin listeyi almak için `python3 beyin.py learn --list --all` çalıştırın.

### Öğrenim adaylarını sonuçlandırma hataları

Açık bir `learn --resolve distilled|discarded` isteğinde aday defterinin varlığını denetleme veya mevcut defteri okuma, kilitleme ya da yazma işlemi bir G/Ç hatasıyla başarısız olursa komut çıkış 1 verir. JSON hatası, özel dosya yolu veya defter içeriği yerine sabit `learning candidate resolution failed` mesajını taşır. Başarılı sonuçlandırma, hatasız tamamlanan eşleşmesiz istek ve defterin bulunmaması mevcut sonuçlarını ve çıkış 0 davranışını korur. Eşleşme bulunmasa da mevcut yeniden yazma adımı çalışır; bu adımın G/Ç hatası da çıkış 1 verir. İş kaydı sırasında otomatik aday takibi aynı oturum ve kaynakla eşleşen açık aday bulamazsa defteri yeniden yazmaz. Sonuçlandırma hatası kaydedilmiş işin durumunu değiştirmez. Defter biçimi korunur. Bir iş kaydı aynı oturumdaki bir kaynağa birden fazla kapsamda aday bulursa o kaynak için karar vermez. Aynı kayıtla anılan diğer kaynakların tek kapsamlı adaylarını sonuçlandırabilir.

Açık `learn --list` isteği de mevcut aday defterinin denetimi veya okunması G/Ç hatasıyla başarısız olduğunda çıkış 1 ve özel yol/içerik içermeyen sabit `learning candidate listing failed` mesajı verir. Bulunmayan veya normal dosya olmayan defter boş liste olarak kalır. Bozuk satırlar atlanır; hook aday kontrolleri en iyi çaba olarak kalır.

Defter geçersiz UTF-8 içeriyorsa `learn --list` ve `learn --resolve` aynı sabit hata mesajlarıyla çıkış 1 verir. Hook ve receipt işlemleri bu okuma hatasına rağmen devam eder ve defterin baytları korunur.

`learn --list --session SESSION`, `learn --resolve … --session SESSION` ile aynı oturum eşleşmesini kullanır: başka oturumların veya oturumsuz CLI adaylarının satırları bu listeye girmez. Oturumsuz adayları ayrı görmek için `learn --list --session cli`, tüm oturumları görmek için oturum filtresiz `learn --list` ya da `learn --list --all` kullanın. `learn --list --scope PROJE` o proje ve global adayları birlikte gösterir. `learn --resolve distilled --scope PROJE --session SESSION` yalnızca o projeyi sonuçlandırır. Global adaylar için `--scope global` kullanın. Kapsam vermeden sonuçlandırma, seçilmiş oturumların tüm kapsamlarına uygulanır. Oturum filtresi belirtilmeyen `--resolve` varsayılan oturumu kullanmaya devam eder; bütün oturumlarda sonuçlandırmak için açıkça `--all` gerekir. `--source YOL` verildiğinde yalnız o kaynağı taşıyan adaylar sonuçlanır. Varsayılan oturum, kabuktaki istemci kimliğinin karmasıdır: sırasıyla `CLAUDE_CODE_SESSION_ID`, `ANTIGRAVITY_CONVERSATION_ID`, `BEYIN_V3_SESSION_ID`, `PI_SESSION_ID`, bunlar yoksa Codex receipt'iyle aynı `CODEX_THREAD_ID`, o da yoksa OpenCode receipt'iyle aynı `OPENCODE_SESSION_ID`; hiçbiri yoksa `cli`.

## Memory audit read errors

An explicit `beyin.py audit` fails with exit 1 and `audit source scan failed` when a
candidate note cannot be read or directory enumeration reports an I/O error. It
does not return partial findings as a complete audit or call the memory balanced.
The error includes no raw filesystem message or source contents. Check local file
and directory access, then rerun the audit. User notes are not modified.

Healthy report fields, excluded directories, private/untrusted/generated/retired
note filtering, and the existing skip behavior for invalid frontmatter are
unchanged. The lower-level `scan_audit_candidates` helper keeps its best-effort
default; the explicit audit uses its keyword-only `strict=True` option.

`preferences --session-goal on` ile Claude Code, Codex ve Pi ilk kullanıcı mesajının en çok 240 karakterini sır süzgecinden geçirip makineye özel oturum durumunda tutar. İlk mesajda ve sıkıştırma sonrasında hedefi tekrar bağlama ekler. `goal --session ID --harness claude --set "Yeni hedef"` hedefi günceller. Aynı komut `--set` olmadan önceki hedefleri de gösterir.

Checkpoint, yazım kayıtlarında adı geçen notları hedef cümlesiyle karşılaştırır. Bir not adı hedefte varsa diğer gözlenen adları ayrıca listeler. Anlamsal kapsam kararı kullanıcıya aittir. Hedefi taşınabilir Last-Session kartına da yazmak için checkpoint kartında açıkça `"include_goal": true` verilir. `preferences --session-goal off` yeni kaydı ve hedef aktarımını kapatır.

`beyin.py preferences --receipt-notice on` Claude Code ve Codex Stop kancasında bu turda düzenlendiği gözlenen farklı kasa dosyalarının sayısını gösterir. Gerçekten gönderilen eksik kayıt hatırlatması da bildirilir. Varsayılan kapalıdır. Dosya adları, yollar ve metin kullanıcı iletisine girmez. Aynı yol birkaç kez düzenlense bile bir kez sayılır. Sayaç istemcinin bildirdiği editör olaylarını, oturuma atfedilebilen CLI yazımlarını ve Claude’un var olan sınırlı kabuk denetimini kullanır. Desteklenmeyen araçların yazımları sayıma girmeyebilir. Claude ertelenmiş kipte Stop sırasında ajana hatırlatma gönderilmediyse bildirim yalnızca gözlenen sayıyı söyler.

Ekran kontrolü için geçici kasada ayarı açın. Claude Code ve Codex’te ayrı oturumlar başlatın. Bir turda iki test notu düzenleyip birincisini tekrar düzenleyin. İş kaydını yazdıktan sonra Stop bildirimindeki sayının 2 olduğunu, dosya adlarının bulunmadığını ve sonraki değişikliksiz turda bildirim çıkmadığını kontrol edin. Ayarı `--receipt-notice off` ile kapatıp yineleyin.

Kasa dışında yapılan işler için iş kaydına `--evidence none --reason "Dış hizmette inceleme"` verilir. Bu biçim not kaynağı istemez. Eski sürümlerin kaydı okuyabilmesi için dosyada kayıt kendi yoluna işaret eder. Bu bağlantı değişen not kanıtı sayılmaz. Gerekçe özette saklanır. Açılış, haftalık denetim ve günlük özet bu kayıtları “kasa dışı iş” diye ayırır. Karşılaştırma işin doğruluğunu değil, kaynak yazımı gözlemini gösterir.

Kurallar.md içindeki yeni bir liste maddesi aynı kapsamdaki mevcut bir maddeye benziyorsa `note-edit` çıktısında `similar_rule` görünür. Yazım engellenmez. Kelime örtüşmesi tekrarı, tersine çevrilmiş bir kuralı ve birlikte geçerli bağımsız bir kuralı birbirinden ayıramaz; bu yüzden benzerlik yalnız öneridir ve hiçbir sayıyı değiştirmez. Tekrar sayısı yalnız bir maddenin birebir aynı satırla yeniden yazılmasıyla artar (bir istekteki her tekrar ayrı sayılır). Sayı yeni yazıma yalnız tek bir düzenleme (`edits` içindeki bir `old`/`new` çifti) eski maddeyi dosyadan kaldırıp yerine benzer yeni maddeyi yazdıysa taşınır; taşınan sayı artmaz. Tek bir düzenlemenin hangi kuralı kaldırıp yerine hangi kuralı yazdığı açıkça belirlenebiliyorsa çıktıda yalnız bilgi veren `rule_change` listesi de görünür; her öğe `{"old": eski satır, "new": yeni satır}` biçimindedir. Benzerlikten bağımsızdır, yönün tersine dönüp dönmediğine karar vermez, yazımı engellemez ve hiçbir sayıyı değiştirmez; yalnız ekleme yapan ya da satırı yalnız baştaki/sondaki boşlukla değiştiren yazımda görünmez. Doctor hâlâ görünür kurallar için tekrar sayısını bildirir. Açılış bütçesi daraldığında açık kullanıcı sabitlemeleri önce gelir, kalan yer içinde tekrar edilen kurallar korunur.

Tanılama, eski notta en fazla 1.000 farklı kural ve düzenlemede en fazla 20 ek kural satırı varsa çalışır. Eşleşmeleri doğrulamak için gereken Markdown bağlamının toplamı 2.097.152 karakteri aşarsa `rule_change` gösterilmez. Sır filtresi eski metinde bir sır bulursa `rule_change` ve `similar_rule` gösterilmez. `rule_change` yalnız ilk yazımın yanıtında döner ve yeniden deneme günlüğüne yazılmaz.

### Aylık yolculuk

`python3 beyin.py journey --months 3` doğrulanabilir kaynak ve tarihlerden aylık sayıları gösterir. `--details` açık arama gibi yalnız o anda okunabilen kaynaklardan kavram başlıklarını, açıkça tarihlenmiş konu açılışlarını ve bir projenin, etiketin veya receipt istemcisinin mevcut kayıtlarda ilk görüldüğü tarihi gösterir. Kural tekrarlarında yerel gözlemin son zamanı ve sayısı gösterilebilir. Silinmiş geçmişten veya doğrudan yapılan dosya düzenlemelerinden tekrar ya da aylık kural değişimi çıkarılmaz. Tamamlanan görev, `task-update` görevi `done` yaparken yazdığı `completed_at` gününün ayında sayılır. Daha eski bir sürümle ya da elle kapatılmış, tamamlanma tarihi yazmayan görev tarihi doğrulanamayan kayıtlara girer. Kapanan konular yalnız `Threads.md` içinden sayılır: `companion-compact` bir konuyu özel arşive taşıyınca geçmiş ayların sayısı azalır, metin arşivde durur. Böyle bir arşiv varsa çıktı ve sayfa bunu bir satırla söyler.

`--write` sayıları kasada kalıcı bir Obsidian sayfasına yazar. `knowledge/v3/journey.md` ile onu bağlayan `knowledge/v3/MOC.md` özel ve üretilmiş dosyalardır. Bu iki dosya senkronize bir kasanın diğer cihazlarına da gidebilir. Başlık, kural, proje, etiket ve kaynak yolları sayfaya kopyalanmaz. Elle düzenlenmiş veya başka bir programa ait sayfa varsa iki dosya da korunur. Geniş görünürlükteki bir MOC'a özel sayfa bağlantısı eklenmez.

### Onaylanan oturum geri alması

`session-undo --session-key ANAHTAR --plan` (kancanın ve makbuzların gösterdiği 24 haneli anahtar; ham istemci kimliğiyle `--session ID`, kancanın verdiği 24 haneli anahtar `--session` ile de doğrudan tanınır) çıktısındaki `apply_actions` değişecek dosyaları, `plan_id` ise o dosyaların iki sürümüne bağlanan onay kodunu gösterir. `--note notes/A.md` tek dosya seçer. Kullanıcı onayladığında aynı seçimlerle `session-undo --session-key ANAHTAR --apply PLAN_ID` (veya `--session ID`) çalıştırılır. Zinciri kesilmiş düzenlemeler ve yönetilen kaynaklar geri alınmaz. Gözlenen yazımlar dosya sahipliğini kesin olarak kanıtlamaz.

Kasa yazım kilidi altında hedefler tekrar denetlenir. Her notun mevcut baytları işlemden önce yerel yedeğe alınır. Dosyalardan biri sonradan değişmişse eski plan geçerliliğini yitirir. Oturumda oluşturulan uygun notlar silinmek yerine özel işlem klasörüne arşivlenir. Çıktı arşiv yolunu gösterir. Eski metne dönüş geçmişte yeni bir sürümdür.

Bir hata diğer yazımların geri çevrilmesini başlatır. İşlem kesilirse aynı onay koduyla tekrar çalıştırmak önce bekleyen işlemi geri çevirir. Aynı kodla bir kez daha çalıştırmak planı uygular; geri çevirmenin yazdığı yeni yedekler kodu geçersiz kılmaz. Kesilmiş işlem aynı notları kapsadığı sürece yeni plan bu işlemin onay kodunu `pending_transactions` alanında gösterir ve yeni planın `--apply` çağrısı reddedilir; önce bekleyen kodla `--apply` tekrar çalıştırılır, sonra yeni plan alınır. Ret mesajı bekleyen planın oturum anahtarını ve istemcisini de verir; tekrar çalıştırma bu değerlerle yapılır. Okunamayan ya da normal dosya olmayan bir işlem kaydı da bekleyen işlem sayılır. Başka bir cihazın ya da eski bir durum klasörünün işlem kaydı burada tekrar çalıştırılamaz; plan onu `foreign_pending_transactions` alanında gösterir ve uygulamayı engellemez. Sonradan elle değiştirilmiş bir dosyanın üzerine yazılmaz. Böyle bir durumda hata konumu ve yedekler korunur. Uygulama tek tek dosyaları atomik olarak yayınlar. Kasayı ayrı bir uygulamayla okuyan kişi işlem sürerken ara durum görebilir. Arşiv için dosya sisteminin sabit bağlantı (hard link) desteği gerekir.
