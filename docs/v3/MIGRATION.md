# V2'den V3'e geçiş

Notların, günlüklerin (`daily/`), bilgi notların (`knowledge/`) ve hafıza klasörün yerinde kalır; V3
bunları kaynak olarak okur. Eski sohbetler yeniden işlenmez. Kurulum, eski arka plan özetleyicisini
ve derleyicisini devreden çıkarır, yerine V3 kancalarını yazar. V1 kasa da aynı komutla geçer.

Var olan Markdown dosyalarından yalnız şunlar değişir: `CLAUDE.md` ve `AGENTS.md` içine yönetilen bir bölüm
eklenir (`AGENTS.md` yoksa oluşturulur), stok `beyin-doktor` skill'i V3 sürümüyle değişir. Bunlar geri
alınabilir. Ayrıca Beyin skill'leri eklenir. Hafıza klasörün yoksa başlangıç notları oluşturulur; kaldırma bu
notları silmez.

## Geçiş adımları

Komutları, indirip doğruladığın sürüm paketinin klasöründe çalıştır ([SETUP-V3.md](../../SETUP-V3.md)).
Windows'ta `python3` yerine `py -3` yaz.

1. Kasayı kullanan bütün istemcileri kapat. Kasa eşitleniyorsa öbür makinelerdekileri de kapat ve
   eşitlemenin bitmesini bekle.
2. V2 için kendin kurduğun cron, LaunchAgent veya Görev Zamanlayıcı işlerini durdur. Kurucu bunları
   görmez ve durdurmaz.
3. Planı al. Bu komut hiçbir şey değiştirmez:

   ```text
   python3 scripts/install_v3.py --vault "KASA_YOLU" --plan
   ```

   `write` yazılacak, `retire` devreden çıkarılacak, `preserve` önceki hali saklanacak dosyaları
   gösterir. Plan, çalışan bir V2 işini denetlemez; o denetim kurulumda yapılır.
4. Kur:

   ```text
   python3 scripts/install_v3.py --vault "KASA_YOLU"
   ```

   Sonuçta `"status": "installed"` görünmelidir.
5. İstemciyi kasada aç, kanca güven sorusunu incele, sonra kasada `python3 beyin.py doctor` çalıştır.

Geri dönmek için kurucuyu `--uninstall` ile çalıştır: V2 dosyaların, ayarların ve değiştirdiğin
çalıştırıcılar geri gelir. Yeni notların, makbuzların (`receipts/`) ve kasa dışındaki yerel durum
klasörü silinmez. Kasayı birden çok makinede kullanıyorsan [MULTI-MACHINE.md](MULTI-MACHINE.md)
dosyasına da bak.

## Kurulum durursa

Aşağıdaki hatalarda geçiş yapılmaz ve notların değişmez.

| Mesaj | Ne yapmalı |
| --- | --- |
| `Customized legacy runner requires review <yol>` | O dosyayı sen değiştirmişsin. [Aşağıdaki](#değiştirilmiş-eski-çalıştırıcı) iki yoldan birini seç. |
| `legacy writer lock is active` | Bir V2 özeti sürüyor. Bitmesini bekle, yeniden çalıştır. |
| `legacy writer inflight sentinel in <yol>` | V2 işi bitmemiş görünüyor. Kilidi boş bir `flush-*` kaydı 60 dakikayı geçince kendiliğinden engel olmaktan çıkar. Öbür kayıtlarda, hiçbir makinede V2 çalışmadığından emin ol, dosyadaki `status` değerini `fail` yap ve yeniden çalıştır. |
| `legacy writer lock directory in <yol> is less than 8 days old` | Yeniden çalıştır. Klasör yine duruyorsa ve V2 oturumu açık değilse o boş klasörü sil. |
| Okunamayan, bağlantı olan veya beklenmeyen bir kilit | Mesajdaki yolun iznini düzelt ya da yabancı dosyayı `.claude/scripts/.state` dışına taşı. |
| `source or legacy state changed during migration` | Geçiş sırasında bir not veya V2 kaydı değişti. Yazan uygulamayı kapat, yeniden çalıştır. |

Kurulum sonucundaki `orphaned_legacy_state`, yarım kalmış eski V2 özetlerini listeler: o oturumun özeti
büyük olasılıkla `daily/` içine hiç yazılmadı. `stale_legacy_locks`, V2'den kalan eski ve boş kilit
klasörlerini gösterir. Kurucu ikisini de silmez.

Bu denetim yalnız bu makinedeki V2 işlerini kesin olarak görür. Başka makinede süren bir işi
durdurmaz; bu yüzden 1. adımı atlama.

Katkıcılar için: kurucu, V2 çalıştırıcılarını emekli ederken `migration_guard` kilidini tutar; sürüm damgası
ancak `finalize_migration` başarılı olunca yazılır.

## Değiştirilmiş eski çalıştırıcı

Çalıştırıcılar şunlardır: `.claude/scripts/flush.py`, `.claude/scripts/compile.py` ve
`.claude/hooks/` içindeki `session-start`, `session-end`, `pre-compact`, `prompt-counter` dosyaları
(`.sh` ve `.ps1`). Değiştirmediğin sürümleri kurucu tanır ve hiçbir şey yapmayan küçük bir dosyayla
değiştirir. Senin değiştirdiğin bir dosyada durur ve adını söyler. Dosyayı oku, sonra ya emekli et ya
da yanında tut. Ajan bu seçimi kendisi yapmaz: dosyanın ne yaptığını özetler ve kullanıcıya sorar.

Seçimler dosya dosya yapılır, yollar kasaya göre yazılır ve seçenekler tekrarlanabilir. Toplu onay
yoktur. Aynı dosya bir çalıştırmada hem tutulup hem emekli edilemez.

### Emekli etmek

```text
python3 scripts/install_v3.py --vault "KASA_YOLU" --accept-customized-legacy .claude/scripts/flush.py
```

Senin sürümün kurulum kaydında saklanır; `--uninstall` onu geri getirir.

### V3'ün yanında tutmak

```text
python3 scripts/install_v3.py --vault "KASA_YOLU" --keep-customized-legacy .claude/scripts/flush.py --keep-customized-legacy .claude/hooks/session-end.sh
```

- Kurucu tutulan dosyaya ve onu çağıran kanca kaydına dokunmaz. Kaldırma ve geri alma da dokunmaz.
- Öbür V2 kancaları yine emekli edilir. `flush.py` dosyasını çağıran kanca da çalışsın istiyorsan onu
  da adıyla tut.
- Seçim kalıcıdır; sonraki `update` yeniden sormaz. `doctor` bunları `kept_legacy_runners` altında gösterir.
- Tutulan dosyanın yazdıkları senin sorumluluğundadır. Çıktısını `daily/v3/`, `knowledge/v3/` ve
  `receipts/` dışında tut.
- Tutmayı bırakmak için aynı yolu `--accept-customized-legacy` ile ver. Zaten emekli edilmiş bir
  dosyayı tutmak için önce `--uninstall` ile geri getir.

### Başka araçların kancaları

Yalnız Beyin'in kendi kancaları emekli edilir. Kendi yazdığın veya başka bir aracın eklediği kancalar
kalır. Planda ve `doctor` çıktısında `diger_hooklar`, Beyin ile aynı olayda çalışan yabancı
kancaları dosya, olay ve program adıyla listeler. İçlerinde başka bir hafıza aracı varsa bağlam iki kez
eklenir; hangisinin çalışacağına sen karar ver. Kurulum sonucundaki `retired_foreign_hooks`,
başka bir yolu gösterdiği için kaldırılan eski Beyin kancalarını listeler.

Eski çalıştırıcıların yardımcı dosyaları (`_portalock.py`, varsa `autopush.py`) diskte kalır, V3 onları
çağırmaz. Başka bir zamanlanmış işin kullanmadığından eminsen silebilirsin.

## Derleyicinin yerine ne geldi?

V3 arka planda model çağırmaz. Özet ve bilgi notlarını, oturumda çalışan ajan `beyin` skill'iyle ve
kaynak göstererek yazar. Bunun için iki yol vardır:

- **Makbuz (`receipt`):** biten işin kısa, kaynaklı özeti. Komutlar, `checkpoint` ve `recap`
  [QUICKSTART.md](QUICKSTART.md) içindedir.
- **Bilgi notu (`note-create`):** kalıcı bir ders veya karar.

```json
{
  "source": "knowledge/ornek-ders.md",
  "text": "Kaynağı ve sınırları belli bir ders.",
  "metadata": {"project": "demo"}
}
```

```text
python3 beyin.py note-create --file not.json
```

`note-create` yalnız yeni dosya açar; `notes/`, `knowledge/` ve var olan proje klasörünün altına
(`🏰 300-Projects/<proje>/`, `🚀 Projeler/<proje>/` veya `projects/<proje>/` gibi) ya da kayıtlı bir çalışma alanının
klasörüne yazar. Proje klasörünün adını
diskteki yazımıyla ver. Windows ve macOS'ta `notes/` ve `knowledge/` altında büyük küçük harfi farklı yazılan klasör
var olan klasör sayılır; cevaptaki `source` gerçek yazımı gösterir. Komut, üretilen görünümleri ve başka sistemlere
taşınamayan dosya adlarını reddeder. Böyle adlı eski notlar `note-read` ve `note-edit` ile açılmaya devam eder.

Beyin makbuzlardan iki görünüm üretir: `daily/v3/YYYY-MM-DD.md` ve en yeni 50 sonucu gösteren
`knowledge/v3/outcomes.md`. Bunlar ajanın kendi beyanlarının listesidir, doğrulanmış bilgi değildir.
Elle düzenlersen dosyan korunur ama görünüm yenilenmez. Görünümün yeri, kurtarma ve
Obsidian grafiği: [PREFERENCES.md](PREFERENCES.md#obsidian-grafiği-ve-receipt-dosyaları).

V2'den kalan `gecmis-import` skill'i veya kendi talimatların akşam derlemesinden söz edebilir. V3
kasada bu artık geçerli değildir. İçe aktarılan metin kaynak olarak kalır; damıtmayı ajandan istersin.

## Özel notlara dayanan makbuzlar

Özel (`visibility: private`) veya güvenilmeyen bir nota dayanan makbuzun özeti görünümlerde gizlenir.
Not taşınsa ya da yoluna başka bir not gelse de gizli kalır. Notun kendi `id` alanı varsa ve içeriğini
değiştirmeden `visibility: public` yaparsan eski özet yeniden görünür. Gizlilik bilgisi
`receipts/<hash>.md.private-<sıra>.json` dosyalarında durur; içlerinde not metni, özet veya yol yoktur.

- Bu dosyaları silme, makbuzlarla birlikte bütün cihazlara eşitle.
- Yedekten döndükten veya dosya aktarımı bittikten sonra `python3 beyin.py sync --full` çalıştır.
- 3.25.2 ve öncesi bu dosyaları tanımaz ve özeti yeniden gösterebilir. Aynı kasayı okuyan bütün
  cihazları güncelle.
- Herkese açık bir işin özeti yanlışlıkla gizli kaldıysa yeni bir olay kimliğiyle yeni makbuz yaz.
  Eskisi değişmez.

## doctor'daki makbuz sayıları

Bu sayılar işarettir, hata değildir: oturum önemsiz olabilir veya hafıza istenmemiş olabilir. Eksik
için Beyin kendiliğinden özet üretmez.

| Alan | Anlamı |
| --- | --- |
| `potential_missing_receipts` | Uygun makbuzu olmayan bitmiş oturumların toplamı |
| `receipt_coverage` | İstem görülen bitmiş oturumlarda makbuz oranı: tüm zaman, son 7 ve 30 gün. Ölçülecek oturum yoksa içindeki `ratio` değeri `null` olur |
| `no_observed_edit` | Dosya düzenlemesi görülmeyen oturumlar |
| `without_prompt` | İstem kaydı olmadığı için orana girmeyen oturumlar (ör. kasa dışındakiler) |
| `receipt_refs` | Makbuzların gösterdiği yollar ve artık dosyası olmayanların sayısı. Notu taşımak veya silmek bunu artırır |

Betik, arka plan işi veya alt ajanla yapılan bazı düzenlemeler görülmez. Önemli bir işten sonra makbuzu
açıkça yazdır.
