# SONUC: bir kullanıcının bir ayı, gerçek istemciyle

Dal `claude/monthly-user-simulation-r8rvao`, taban `maint/taban-20261225c` (fda80860).

## Left for the maintainer

**`6b1c3ff7` tek başına alınmasın.** Bağımsız inceleme bir hata buldu: `task-update` ile verilen yeni `text` satır başında
tam Git çakışma işaretleri içerirse dosyanın üzerine yazılıyor, görev indeksten düşüyor, sonraki `task-update` `KeyError` veriyor.
Eski metin yalnız çalışma zamanı veritabanının geçmişinde kalıyor. Aşağıdaki fark bunu kapatır; o olmadan commit'i alma.

Son düzenleme `template/.claude/` altında onay istediği için yarım kaldı; yeniden denenmedi. Fark bu yüzden dalda değil:

| Dosya | Neden |
| --- | --- |
| `beyin_v3_sync.py` | Çakışma işaretli metin yazılmadan reddedilir (yukarıdaki hata). |
| `beyin_v3_mutation.py` | Yalnız CRLF'e dönmüş dosyada kuyruk tekrarı yanlış çakışma bildirmez (veri kaybı yoktu). |
| `beyin_v3_companion.py` | `8c03bd34` yalnız bugünkü kurulum metnini tanıyor; eski kasalardaki "Henüz kaydedilmiş bir düzeltme yok" metni de tanınır. |

Testler farkın içinde; ilk ikisi fark olmadan başarısız. Fark ayrı bir kopyada denendi, ilgili testler geçti,
ikinci bağımsız inceleme hata bulmadı. Depo kökünde `git apply` ile uygulanır:

```diff
diff --git a/template/.claude/scripts/beyin_v3_companion.py b/template/.claude/scripts/beyin_v3_companion.py
index 38a9e5ee..f8ca7fa9 100644
--- a/template/.claude/scripts/beyin_v3_companion.py
+++ b/template/.claude/scripts/beyin_v3_companion.py
@@ -1476,5 +1476,8 @@ def _level(paragraph):
 # The paragraph the installer puts in Kurallar.md: how to keep the file, not one of the user's rules.
 # Only the untouched line: a rule someone typed after it on the same line stays in view.
-RULES_GUIDE = re.compile(r'(?m)^' + re.escape(STARTERS['Kurallar.md'].split('\n')[2]) + r'[ \t]*(?:\n|\Z)')
+_GUIDE = STARTERS['Kurallar.md'].split('\n')[2]
+_GUIDE_OLD = re.sub(r'(?<=iki satırda kaydet; ).*?(?= Tek bir projeye)',  # vaults from before 3.25
+                    'uzun gerekçe ve olayın anlatımı ayrı bir nota gider.', _GUIDE)
+RULES_GUIDE = re.compile(rf'(?m)^(?:{re.escape(_GUIDE)}|{re.escape(_GUIDE_OLD)})[ \t]*(?:\n|\Z)')
 
 
diff --git a/template/.claude/scripts/beyin_v3_mutation.py b/template/.claude/scripts/beyin_v3_mutation.py
index 7ff31069..ca85403e 100644
--- a/template/.claude/scripts/beyin_v3_mutation.py
+++ b/template/.claude/scripts/beyin_v3_mutation.py
@@ -638,5 +638,6 @@ def _task_reflects(engine, payload):
     changes = _stored_task_fields(engine, payload.get('changes'))
     if changes and isinstance(changes.get('text'), str):  # stored with a closing newline
-        changes['text'] = engine._protect(changes['text'])[0] + '\n'
+        changes['text'] = (engine._protect(changes['text'])[0] + '\n').replace('\r\n', '\n')
+        record['text'] = str(record.get('text', '')).replace('\r\n', '\n')
     return (changes is not None and record.get('kind') == 'task' and type(record.get('revision')) is int and
             record['revision'] > payload['expected_revision'] and
diff --git a/template/.claude/scripts/beyin_v3_sync.py b/template/.claude/scripts/beyin_v3_sync.py
index 3eb1c71d..a324bac4 100644
--- a/template/.claude/scripts/beyin_v3_sync.py
+++ b/template/.claude/scripts/beyin_v3_sync.py
@@ -2244,4 +2244,6 @@ class SyncEngine:
         if has_text and (not isinstance(text, str) or not text.strip() or text.lstrip().startswith('---')):
             raise ValueError('text must be the new task body only, without frontmatter')
+        if has_text and _has_conflict_markers(text):  # sync would refuse the file and drop the task
+            raise ValueError('text holds unresolved Git conflict markers')
         if 'status' in changes and changes['status'] not in TASK_STATUSES:
             raise ValueError('valid explicit task status required')
diff --git a/tests/v3_rules_guide_test.py b/tests/v3_rules_guide_test.py
index 68437b25..89da0128 100644
--- a/tests/v3_rules_guide_test.py
+++ b/tests/v3_rules_guide_test.py
@@ -21,4 +21,13 @@ class RulesGuideTest(unittest.TestCase):
                 self.assertNotIn('Henüz kaydedilmiş bir düzeltme yok', shown)
 
+    def test_the_wording_of_older_vaults_goes_too(self):
+        old = ('Henüz kaydedilmiş bir düzeltme yok. Açık kullanıcı düzeltmelerini tarihiyle, her kuralı bir iki satırda '
+               'kaydet; uzun gerekçe ve olayın anlatımı ayrı bir nota gider. Tek bir projeye ya da alana ait kural '
+               '`projects/<proje>/Kurallar.md` (şablonda `🏰 300-Projects/<proje>/Kurallar.md`) dosyasına gider, burada '
+               'yalnız `[kapsam: <proje>]` etiketli tek satırlık işaretçi kalır. Geçici istekleri kalıcı kurala dönüştürme.')
+        shown = excerpt('Kurallar.md', f'# Kullanıcının düzeltmeleri\n\n{old}\n\n{RULE}')
+        self.assertNotIn('Henüz kaydedilmiş', shown)
+        self.assertIn(RULE.strip(), shown)
+
     def test_the_paragraph_stays_while_there_is_no_rule(self):
         self.assertEqual(excerpt('Kurallar.md', STARTER), STARTER)
diff --git a/tests/v3_task_edges_test.py b/tests/v3_task_edges_test.py
index 48c11933..f0c36150 100644
--- a/tests/v3_task_edges_test.py
+++ b/tests/v3_task_edges_test.py
@@ -49,4 +49,12 @@ class TaskEdgesTest(unittest.TestCase):
                 self.engine.update_task('edge-task', 3, {'text': wrong})
 
+    def test_conflict_markers_in_a_description_change_nothing(self):
+        self.engine.task_create('tasks/edge.md', 'Eski.', self.metadata)
+        before = (self.vault / 'tasks/edge.md').read_bytes()
+        with self.assertRaisesRegex(ValueError, 'conflict markers'):
+            self.engine.update_task('edge-task', 1, {'text': '<<<<<<< a\n=======\n>>>>>>> b'})
+        self.assertEqual((self.vault / 'tasks/edge.md').read_bytes(), before)
+        self.assertEqual(self.engine.update_task('edge-task', 1, {'priority': 'high'})['revision'], 2)
+
     def test_a_replayed_description_change_is_recognized(self):
         self.engine.task_create('tasks/edge.md', 'Eski.', self.metadata)
@@ -55,4 +63,7 @@ class TaskEdgesTest(unittest.TestCase):
         self.assertTrue(_task_reflects(self.engine, payload))
         self.assertFalse(_task_reflects(self.engine, dict(payload, changes={'text': 'Eski.'})))
+        path = self.vault / 'tasks/edge.md'
+        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
+        self.assertTrue(_task_reflects(self.engine, payload))
 
     def test_duplicate_task_id(self):
```

## Dalda ne var

- `a1f55942` boş kişi şablonu açılışta not gibi gönderilmiyor.
- `259bfd91`, `5c316944` "4 kişilik çorba" kişilik sorusu sayılmıyor; "2 kişiliğin var mı" sayılıyor.
- `8c03bd34` kural varken açılışta "Henüz kaydedilmiş bir düzeltme yok" görünmüyor.
- `6b1c3ff7` görevin açıklaması `task-update` içindeki `text` ile düzeltilebiliyor (yukarıdaki farkla birlikte).
- `docs/v3/evidence/bir-ay-simulasyonu.md` ölçümler ve altı öneri; yanındaki `.csv` bütün ham kayıt (156 satır).

## Sayılar

- 30 yapay gün, 152 gerçek oturum, 173 istem, 3 sıkıştırma, 10. günde 3.33.0'dan 3.34.0 adayına güncelleme. Kanca hatası 0.
- Aranan 42 yanıtın 41'i doğru; eski bilgi hiç güncel diye sunulmadı. Kaçan tek soru bağlanamamış proje klasöründeydi.
- Kancalar hafıza sorusunu 7,3 sn'den 5,5 sn'ye indiriyor. Genel soruda süre eklemiyor, yaklaşık 5.000 yeni token ekliyor.
- Pencerede zaten olanı yeniden gönderme: istem bağlamının %56'sı. `--context-dedupe on` bunu azaltmadı.
- **Sınır:** bilerek bozulan ayar dosyası düzeltilmediği için 18-30. günler kancasız geçti. Kancalı/kancasız fark ay sonunda
  kasanın kopyalarında, 10'ar oturumla, birer kez ölçüldü.

## Dışarıda bırakılanlar

- Altı davranış konusu (sessizce kapanan hafıza, tekrar eden açılış, birikmiş açık işler, `Kararlar.md`, penceresiz `bagla`, boş Journal):
  karar bakım sahibinin; kanıt ve birer öneri kanıt dosyasında.
- `task-create` de çakışma işaretli metni kabul edip indekslenmeyen bir dosya bırakıyor. Eski davranış, var olan notu ezmiyor; dokunulmadı.
- "iki kişilik mi var sende" ve "uc kişilik" (ASCII) eskisi gibi yanlış tarafta.

## Testler

Bütün V3 takımı dalda koştu (Linux, Python 3.13): 532 modül, 8.817 test, iki modülde birer başarısız test.
İkisi de dokunulmamış tabanda (`fda80860`) aynı biçimde başarısız, yani bu daldan gelmiyor:
`v3_extras_kapak_codex_sandbox_test` (sinyal zamanlaması) ve `v3_uninstall_user_text_test` (`database is locked`).
Bu makineye özgü olup olmadıkları araştırılmadı. `evaluate_v3.py`: 19 durumda başarısız yok.
Değişen alanların modülleri 3.11'de de geçti.

## Bakılmayanlar

Windows, macOS, Python 3.14, Codex ve öteki istemciler, Kapı'ya bağlı proje klasörü (onay penceresi açılamadı),
düzeltmeler içindeyken ikinci bir ay. Bütün takım yalnız dalın kendisinde koştu, yukarıdaki fark uygulanmışken koşmadı.
