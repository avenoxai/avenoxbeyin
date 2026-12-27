# Günlük akış sınırları

## Yapar

- Kasa içindeki açık (`public`) `receipts/`, `tasks/` ve companion `Threads.md` dosyalarını okur.
- İsteğe bağlı olarak `beyin.py doctor --json` sağlık özetini ve `beyin.py recap` `summary_withheld` listesini kullanır.
- Keşfedilen Git repolarında yalnız okuma amaçlı `git config`, `git log` ve aktif günde `git status` çalıştırır.
- Linux'ta `systemctl` mevcutsa ve `--no-systemd` verilmediyse başarısız kullanıcı servislerini listeler.
- Yalnız `<vault>/daily/ops/` (veya açık `--output-dir`) altına atomik olarak snapshot Markdown dosyaları yazar.

## Yapmaz

- Arka plan zamanlayıcısı (`cron`, `systemd timer`, Windows Görev Zamanlayıcı) kurmaz.
- Git repolarında otomatik `commit`, `push`, `fetch` veya `checkout` yapmaz.
- Kasa dışındaki başka not klasörlerine veya kişisel günlük kasalarına yazmaz (bunu isteyen kullanıcı kendi `.agents/skills-local/gunluk-akis.md` uzantısını tanımlar).
- `.env` dosyalarını, gizli anahtarları veya `visibility: private` / `remote_allowed: false` kayıtların gövdesini okumaz.
- İnternet bağlantısı, API anahtarı veya üçüncü parti Python paketi gerektirmez.

## Bilinen sınırlar

- **Git yazar eşleşmesi:** `git config user.email` veya `user.name` boş olan repolarda otomatik yazar filtresi uygulanamaz; bu durum raporda belirtilir ve tüm yazarların commit'leri dahil edilir. Kesin filtre için `--author` verilebilir.
- **Bayatlama (stale) tespiti sezgiseldir:** `Threads.md` konularında tarih bulunmuyorsa veya başlık son receipt özetlerinde birebir geçmiyorsa aday olarak listelenir. Son karar kullanıcıya ve ajana aittir.
- **Platform farkları:** `systemctl --user` denetimi yalnız Linux'ta çalışır; macOS ve Windows'ta bu bölüm rapordan sessizce çıkarılır. Windows'ta IANA saat dilimi adı (`--tz`) verilmediğinde sistemin yerel sabit/geçerli ofseti kullanılır.
- **Çapraz platform doğrulama:** Geliştirme Linux üzerinde yapılmıştır; Windows ve macOS uyumu CI matrisindeki otomatik testlerle doğrulanmalıdır.
- **`beyin.py update`:** `extras/` altındaki paketler çekirdek güncelleyici tarafından yenilenmez; güncellemek için paketi depodan yeniden `skill-import` etmek gerekir.
