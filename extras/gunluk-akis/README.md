# Günlük akış (isteğe bağlı paket)

**Günü başlat**, **günü kapat** ve **haftayı kapat** ritüellerini sıfır ek bağımlılıkla yürütmek için deterministik bir toplayıcı (`gunluk_akis.py`) ve ajan yönergesi (`SKILL.md`).

## `beyin.py bugün` (`recap`) ile farkı nedir?

Çekirdekteki `beyin.py bugün` (`recap`) **yalnız kasa içindeki** oturum kayıtlarını, açık görevleri ve gelen kutusunu özetler. Bu paket onu değiştirmez; tamamlayıcı olarak şunları ekler:

- **Kasa dışı Git üretimi:** `beyin.py kapi` (`kapi.json`) ile bağlı proje klasörlerini, `--projects-dir` dizinlerini ve `--repo` yollarını tarar; varsayılan olarak yalnız kendi `git config user.email` / `user.name` commit'lerini ve aktif gündeki kirli repoları listeler.
- **Deterministik bayatlama (stale) adayları:** Varsayılan 14 gündür güncellenmeyen aktif/bloklu/bekleyen görevleri ve son tarih/receipt izi olmayan aktif konuları haftalık özet için otomatik çıkarır.
- **Akıllı çalışma günü sınırı:** `--cutoff-hour` (ör. `4`) ile gece yarısını aşan çalışma oturumlarını tek çalışma günü olarak toplar.
- **Sabah → gün sonu → hafta sonu akışı:** `beyin.py doctor --json` özeti, tekrarlayan pürüzler için `Ops-Findings.md` protokolü ve Linux'ta başarısız `systemd --user` birimleri tek Markdown görünümünde birleşir.

## Ne ister

- Python 3.11+ (yalnız standart kütüphane; ek paket, hesap veya API anahtarı gerekmez)
- Git (isteğe bağlı; kurulu değilse repo taraması atlanır, kasa içi özet çalışmaya devam eder)

## Kurulum

Kurulu kasada, indirdiğin ya da klonladığın deponun yoluyla:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/gunluk-akis
```

Windows'ta `python3` yerine `py -3` kullan. Kurulumdan sonra ortamı salt okunur denetlemek için:

```text
python3 .agents/skills/gunluk-akis/gunluk_akis.py kontrol
```

## Doğrudan CLI kullanımı

```text
python3 .agents/skills/gunluk-akis/gunluk_akis.py collect --catch-up-yesterday
python3 .agents/skills/gunluk-akis/gunluk_akis.py collect --projects-dir /yol/projeler --cutoff-hour 4
python3 .agents/skills/gunluk-akis/gunluk_akis.py weekly --mode iso-week
python3 .agents/skills/gunluk-akis/gunluk_akis.py weekly --mode rolling --lang en
```

Öne çıkan seçenekler:

- `--projects-dir <yol>` (tekrarlanabilir): Doğrudan alt klasörlerdeki ve bir seviye derindeki Git repolarını tarar.
- `--repo <yol>` (tekrarlanabilir): Tekil Git reposu ekler.
- `--author <metin>` / `--all-authors`: Varsayılan yazar filtresini değiştirir veya kapatır.
- `--cutoff-hour <0..12>`: Çalışma günü başlangıç saatini kaydırır (varsayılan `0`).
- `--mode iso-week|rolling`: Haftalık özette Pazartesi..hedef gün (`iso-week`, varsayılan) veya son 7 gün (`rolling`) aralığını seçer.
- `--stale-days <gün>`: Bayatlama eşiği (varsayılan `14`, `0` ile kapatılır).
- `--lang tr|en`: Snapshot dilini seçer (varsayılan `tr`).
- `--dry-run` / `--json`: Dosya yazmadan Markdown veya JSON çıktısı üretir.
- `--no-systemd` / `--no-beyin-cli`: İlgili dış kontrolleri atlar.

## Ajana söyleyebileceklerin

- "Günü başlat" / "Sabah özeti" (`today`)
- "Günü kapat" / "Gün sonu" (`close-day`)
- "Haftayı kapat" / "Haftalık özet" (`weekly-review`)

## Kişiselleştirme ve Git dışı tutma

- `daily/ops/` altındaki dosyalar makine üretimi görünümdür (`generated: true`); kasanın `.gitignore` dosyasına `daily/ops/` satırını ekleyerek Git dışında tutman önerilir.
- Kendi kasana özel ek kuralları (ör. sabit proje klasörleri veya kişisel günlük not entegrasyonu) `.agents/skills-local/gunluk-akis.md` dosyasına yazabilirsin; paket güncellenince bu dosya ezilmez.

## Gizlilik ve sınırlar

- `visibility: private` ve `remote_allowed: false` kayıtların gövdesi hiç okunmaz.
- `beyin.py recap` tarafından özel/güvenilmeyen kaynak nedeniyle `summary_withheld` olarak işaretlenen receipt özetleri de maskelenir.
- `.env` dosyalarına dokunulmaz, kasa dışına yazılmaz, arka plan zamanlayıcısı kurulmaz.

Ayrıntılı sınırlar için [SINIRLAR.md](SINIRLAR.md) sayfasına bak.
