---
name: gunluk-akis
description: Deterministik yerel operasyon özetini (`gunluk_akis.py`), Beyin V3 hafıza katmanını (`Threads.md`, `tasks/`, `Last-Session.md`, `Ops-Findings.md`) ve isteğe bağlı Git repo taramasını birleştirerek sabah brifingi (today), gün sonu kapanışı (close-day) ve haftalık özet (weekly-review) yürütür. Tetik - "günü başlat", "güne başla", "sabah özeti", "today", "günü kapat", "gün sonu", "close-day", "haftayı kapat", "haftalık özet", "weekly-review". Kullanma - tekil not arama/yazma (beyin), kurulum sağlık denetimi (beyin-doktor), güncelleme (beyin-guncelle).
---

# Günlük Akış (`today` · `close-day` · `weekly-review`)

Bu skill, sıfır token harcayan yerel veri toplayıcısı `gunluk_akis.py` ile Beyin V3 hafıza katmanını birleştirir. Ajan klasörleri tek tek taramaz; veriyi betik toplar, ajan yalnızca kanıtları yorumlar ve önceliklendirir.

Komutlarda betik yolu kurulu skill klasöründeki `.agents/skills/gunluk-akis/gunluk_akis.py` dosyasıdır. Windows'ta `python3` yerine `py -3` kullan.

## Mimari ve Dosya Haritası

| Bileşen | Yol | Rol |
| --- | --- | --- |
| Deterministik toplayıcı | `.agents/skills/gunluk-akis/gunluk_akis.py` | Git commit'leri (varsayılan olarak yalnız kendi yazarın), aktif günde kirli repolar, `receipts/`, `tasks/`, `Threads.md`, `stale` adayları, isteğe bağlı `beyin.py doctor --json` / `recap` gizleme ve Linux'ta başarısız `systemd --user` birimleri |
| Günlük ve haftalık özet | `daily/ops/YYYY-MM-DD.md`, `daily/ops/weekly-YYYY-Www.md` | Makine üretimi görünüm (`generated: true`); elle düzenlenmez, Git dışında tutulması önerilir |
| Operasyonel bulgu defteri | `<companion>/Ops-Findings.md` | Tekrarlayan pürüzler ve iş akışı düzeltmeleri (`note-read` / `note-edit` ile güncellenir) |
| İsteğe bağlı yerel uzantı | `.agents/skills-local/gunluk-akis.md` | Kullanıcıya özel ek kurallar (ör. ayrı günlük not şablonu veya özel `--projects-dir` / `--cutoff-hour` bayrakları) |

## İlk Kontrol ve Yerel Uzantı

1. Oturumda ilk kez kullanıyorsan salt okunur ortam denetimi çalıştır:
   ```text
   python3 .agents/skills/gunluk-akis/gunluk_akis.py kontrol
   ```
2. `.agents/skills-local/gunluk-akis.md` varsa oku ve içindeki kullanıcıya özel bayrakları veya ek kapanış adımlarını uygula.

## Erişim ve Davranış Kuralları

1. **Manuel tetikleme:** `today`, `close-day` ve `weekly-review` yalnızca kullanıcı açıkça istediğinde çalıştırılır. Arka plan zamanlayıcısı kurulmaz.
2. **Beyin V3 yazma disiplini:** `Threads.md`, `Last-Session.md` ve `Ops-Findings.md` dosyalarını doğrudan dosya araçlarıyla ezme; `python3 beyin.py note-read` ve `note-edit` kullan. Görev durumlarını `task-update` ile değiştir.
3. **Gizlilik:** `.env` dosyalarını asla okuma. `visibility: private` veya `remote_allowed: false` kayıtların içeriğini özete taşıma (`gunluk_akis.py` bunların gövdesini okumaz; `beyin.py recap` tarafından `summary_withheld` olarak işaretlenen receipt özetlerini de maskeler).
4. **Kanıta dayalı önceliklendirme:** Olmayan görev, tarih veya ilerleme uydurma. Önerdiğin her önceliğin dayandığı somut kaynağı (`Threads.md` başlığı, `tasks/<id>.md`, kirli repo veya `doctor`/servis bulgusu) belirt.
5. **Kasa dışı güvenli sınır:** `gunluk_akis.py` yalnız kasa altındaki `daily/ops/` dizinine yazar; Git repolarında yalnız okuma (`git log`, `git config`, `git status`) yapar, otomatik commit/push yapmaz.

## `Ops-Findings.md` Okuma ve Budama Protokolü

Companion klasöründe `Ops-Findings.md` varsa:

- **Başlarken oku:** `[kalıcı]` etiketli tüm maddeleri ve `## Bulgular` altındaki en yeni en çok **25 maddeyi** oku. `## Arşiv` başlığında dur.
- **Ne zaman yazılır:** Yalnız tekrar eden operasyonel bir pürüz veya kullanıcının açık iş akışı düzeltmesi varsa `## Bulgular` listesinin en üstüne ekle:
  `- YYYY-MM-DD [today|close-day|weekly] Gözlem veya düzeltme. Neden/Çözüm: somut karşılığı.`
- **Zorla ders üretme:** Sorunsuz geçen rutin bir günde dosyaya dokunma.
- **Boyut sınırı:** `## Bulgular` altındaki `[kalıcı]` olmayan madde sayısı **30'u** veya bölüm **80 satırı** aşarsa, en eski maddeleri silmeden dosyanın sonundaki `## Arşiv` başlığına taşı.

## İş Akışları

### 1. `today` (Günü Başlat / Sabah Özeti)

1. Taze snapshot üret (kullanıcının yerel uzantısında `--projects-dir`, `--cutoff-hour` veya `--lang` varsa ekle):
   ```text
   python3 .agents/skills/gunluk-akis/gunluk_akis.py collect --catch-up-yesterday
   ```
2. Şu kaynakları oku:
   - Bugünün ve dünün `daily/ops/YYYY-MM-DD.md` dosyaları
   - `<companion>/Threads.md` (`## Active Threads`)
   - `<companion>/Last-Session.md` (yalnız en üstteki son 2–3 kart)
   - `<companion>/Ops-Findings.md` (varsa `## Arşiv` öncesi)
3. Çıktıyı 4 net başlıkta sun:
   - **Sistem ve Yarım Kalanlar:** Beyin `doctor` uyarıları, varsa Linux `failed` systemd birimleri ve açık değişiklik bekleyen (`dirty`) Git repoları. Sorun yoksa tek satırda temiz olduğunu belirt.
   - **Dünden Devir:** Dünün commit/receipt trafiğinden bugüne kalan en kritik açık uç.
   - **Bugünün 3 Önceliği (Öneri):** Gerekçesi ve somut ilk adımıyla en fazla 3 iş (1 blokaj/servis/hijyen, 1 ana geliştirme, 1 hızlı kapanabilecek açık iş).
   - **Karar Sorusu:** Hangi maddeden başlanacağını tek cümleyle sor; onay gelmeden kod veya görev durumu değiştirme.

### 2. `close-day` (Günü Kapat / Gün Sonu Özeti)

1. Günün son durumunu topla:
   ```text
   python3 .agents/skills/gunluk-akis/gunluk_akis.py collect
   ```
2. Bugünün `daily/ops/YYYY-MM-DD.md` dosyasını, `Threads.md` ve varsa `Ops-Findings.md` dosyalarını oku.
3. Çıktıyı 4 net başlıkta sun:
   - **Tamamlananlar (Kanıtlı):** Bugün commit alan repolar ve kaydedilen `receipts` özetleri.
   - **Açık / Kirli Kalanlar:** Uncommitted değişikliği olan repolar veya yarım kalan adımlar.
   - **Hafıza Senkronizasyon Önerisi:** `Threads.md` içinde güncellenecek/kapatılacak başlıklar ve `tasks/` güncellemeleri.
   - **Yarına Devir:** Yarın ilk ele alınacak tek net adım.
4. Kullanıcı onay verdiğinde `Threads.md` / `Ops-Findings.md` / `tasks/` güncellemelerini uygula. Paralel başka aktif oturum yoksa `python3 beyin.py companion-compact --dry-run` kontrolü yap; sınır aşımı varsa kullanıcı onayıyla `companion-compact` uygula ve `python3 beyin.py sync` çalıştır.

### 3. `weekly-review` (Haftayı Kapat / Haftalık Özet)

1. Haftalık özeti üret (varsayılan `--mode iso-week`: Pazartesi..bugün; son 7 kayan gün için `--mode rolling`):
   ```text
   python3 .agents/skills/gunluk-akis/gunluk_akis.py collect --catch-up-yesterday
   python3 .agents/skills/gunluk-akis/gunluk_akis.py weekly
   ```
2. Üretilen `daily/ops/weekly-YYYY-Www.md` dosyasını, `Threads.md` ve varsa `Ops-Findings.md` dosyalarını oku.
3. Çıktıyı 4 net başlıkta sun:
   - **Haftalık Üretim Özeti:** Toplam commit, dokunulan repolar, receipt yoğunluğu.
   - **Damıtılan Öğrenimler:** `Öğrenilen:` / `Learned:` satırlarından kalıcı bilgi notuna dönüşmemiş değerli maddeler.
   - **Bayatlayan / Tıkanan Konular:** Betiğin deterministik çıkardığı bayatlama adayları (`stale_tasks`, `stale_threads`) ve kapatma/arşivleme önerileri.
   - **Gelecek Haftanın Odağı:** Önümüzdeki hafta için en fazla 3 ana hedef önerisi.
4. Paralel başka aktif oturum yoksa `python3 beyin.py companion-compact --dry-run` ile hijyen kontrolü yap; sınır aşımı varsa öner ve onaylanırsa uygula.

## Gece Yarısını Aşan Çalışma

Gece yarısından sonra çalışanlar `--cutoff-hour 4` gibi bir sınır (0..12) verebilir. Örneğin `--cutoff-hour 4` ile `02:30`'da alınan commit ve receipt'ler bir önceki çalışma gününün özetine dahil edilir.
