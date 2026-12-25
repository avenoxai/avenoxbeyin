# SONUÇ: d-sir, d-koruma, d-jev, d-kopru → 3.35.0 adayı

Taban `origin/maint/train-20261225i` (817a9260). Dal `claude/avenoxbeyin-maint-merge-2gymyc`. Dört dal sırayla `--no-ff` ile alındı.

## sir (sır süzgeci)
- **İçinde:** yazarın altı düzeltmesi. Açık iki sızıntı kapandı: düz yazılmış `\n` ya da dış etiket (`Token (panel): **Şifre:** X`) arkasındaki sır artık okunuyor. Kök neden tekti: metin sayılan değer, sonraki etiketi de yutuyordu. Açık iki yanlış maske de kapandı: `[[not]]`, yol, IP, sayı ve model adı metin kalıyor.
- **Son kırma denemesi** bir sızıntı buldu: `Kullanıcı adı / şifre: admin, newPassword: X` satırında yalnız etiket maskeleniyordu. Düzeltildi; `GitHub/Google: kapalı`, `AES-256-GCM`, `eski olan daha uzun` gibi yanlış maskeler de.
- **Çakışma:** tabandaki `_authToken` kuralı ile tırnaklı Windows yolu korundu, yeni okuma onlara da uygulanıyor.
- **Bırakılan:** `Şifre: gerekli` notun ilk satırıysa ve `Wi-Fi şifresi: Bitwarden'da` hâlâ reddedilir (taban da böyle). `env('DB_PASSWORD', 'X')`, `<strong>Şifre:</strong>` ve virgülden kesilen parola eskisi gibi. `kasa2026` gibi sözcük ve yıl, girişte parola sayılır. `ahmet@ornek.com, GizliParola` satırında adres maskelenir, parola kalır (taban da böyle).

## koruma (ekler)
- **İçinde:** altı düzeltme. İnceleme, dalın getirdiği gerilemeleri buldu ve düzeltti: `env $(cat .env | xargs) git push -f` duvardan geçiyordu, sözcüğe bitişik anahtar hivemind'dan sızıyordu, TRUNCATE tetikleyicisi boşuna duruyordu, uzun komut 5 saniyelik sınıra yaklaşıyordu.
- **Çakışma:** duvar.py, kapi.py ve testlerinde iki taraf da yaşıyor. PowerShell'in `git push origin (git branch --show-current) --force` yazımı ancak birleşimde kapandı. Tabandaki VS Code düzeltmesi (#2010) araya yazılan mesajlara da uygulandı.
- **Bırakılan:** etiketin alt satırındaki parola ve `**Şifre (Wi-Fi):**` hivemind'da geçer. `/* */` ya da `DO $$` arkasındaki TRUNCATE geçer; `psql` sorgusunda tırnak içindeki `; TRUNCATE` boşuna durur.

## jev
- **İçinde:** üç düzeltme. Notu düşüren gerileme gerçekti, düzeltildi: kart önce pencerenin tamamına, sonra bölümün kendi sözcüklerine bakıyor. 9000 üretilmiş notta yanıtsız kart: taban 1239, dal 1934, şimdi 247. Triage'ın iki sayacı artık aynı başlığı aynı okuyor.
- **Düşen:** BOM işi (jev-3); PR 2030 ve 1993 tabanda zaten var.
- **Bırakılan:** oturum açılışı ve `companion-compact` süslü başlıkları hâlâ tanımıyor. `auto_context` değişmedi.

## kopru
- **İçinde:** altı düzeltme. İnceleme üç şey ekledi: dosya kimliği vermeyen ağ diskinde `Proje` kökü artık `proje` klasörünü sunmuyor (dalın getirdiği gerileme), uzun eşitleme sırasında değişen not "çakışma" sayılmıyor, ev klasörünü başka yazımla tutan çok eski kurulum onu sunmaya başlamıyor.
- **Bırakılan:** kancaya `test -x PYTHON` konmadı (yazarın gerekçesi geçerli). Yanıt vermeyen uzak depo `--sync-once` komutunu 10 dakika bekletebilir.

## Sürüm notu cümleleri
- Şifre, `(misafir)` gibi bir ek, ikinci bir iki nokta ya da `\n` arkasında yazılsa da tanınır.
- `Kullanıcı adı / şifre: ad / parola` satırında artık parola maskelenir, ad kalır.
- Google uygulama şifresi, `wp-config.php` ve SQL kullanıcı parolası da maskelenir.
- `Toplam token: 12.500.000` gibi kullanım sayıları ve maskelenmiş notlar artık reddedilmez.
- Kesin sınırlar, içinde başka komut geçen zorla göndermeyi de durdurur.
- Silme kapısı `TRUNCATE tablo` komutunu durdurur; Windows'ta `py -3 beyin.py search "DROP TABLE kararı"` aramasını durdurmaz.
- Hivemind `**Şifre:** ...` yazımını yakalar; `task-management-dashboard` gibi adları anahtar sanmaz.
- Kanıt denetçisi, ajan çalışırken yazdığınız istekleri de denetler.
- `context --jev`, uzun notun başını değil soruyu yanıtlayan bölümünü getirir.
- `## 🟢 Aktif Konular` gibi süslü başlıkların altındaki konular triage'da sayılır.
- Köprü, klasör adını farklı harfle yazsanız da çalışır ve projeyi kasadaki adıyla söyler.
- Köprünün kullandığı Python silinmişse `doctor` ve `durum` bunu ve onarım komutunu söyler.
- Finder'da açılan `Ödeme Çizgisi` klasörü adını korur (önceden bağlananı ayırıp yeniden bağlayın).
- `devices --sync-once` yavaş bağlantıda 10 dakikaya kadar bekler, süresi dolana "reddedildi" demez.

## Yayından önce karar
- Rüya: `extras/ruya/upgrade.py` içindeki `PUBLISHED` listesinde 3.34.0 yok. 3.34.0 tabandaki Rüya dosyalarıyla çıkarsa şu satır eklenmeli, yoksa o kopyalar yükseltmede tanınmaz:
  `"3.34.0": "c386c3f3c10cfb94ddfc78f648c9204f18314da9bf13fe96963f799e57a308bc",`

## Sınama
- Tam takım, 3.13, son kodla (22b8da4b): 535 modülün 533'ü geçti, 8936 sınama. Kalan iki sınama **değişmemiş tabanda da** 3.11 ve 3.13'te her denemede kalıyor; dokunulmadı:
  - `v3_uninstall_user_text_test.py` (`..._plans_under_the_lock_...`): sınamanın sahte `sqlite3` nesnesinde `DatabaseError` yok, oysa `beyin_v3_update.py` artık onu yakalıyor (eaefc5a7). 366. satıra `DatabaseError=sqlite3.DatabaseError` eklemek yetmeli; denenmedi. CI'da da kalması beklenir.
  - `v3_extras_kapak_codex_sandbox_test.py` (`test_a_signal_while_...`): `uret.py` kapalı stdout ile erken bitiyor. Nedeni aranmadı, bu ortama özgü olabilir.
- Her parçanın ilgili modülleri birleştirilince 3.11 ve 3.13'te geçti. Son sır, köprü ve hivemind düzeltmelerinden sonra 18 ilgili modül 3.11'de yeniden geçti.
- Bağımsız kırma denemesi iki tur yapıldı; ikinci turdan sonraki son sır düzeltmesine (22b8da4b) ayrıca bağımsız bakılmadı.

## Bakılmayan
- Gerçek macOS ve Windows; NFD, harf büyüklüğü ve ağ diski Linux'ta benzetildi. Python 3.12 ve 3.14. Tam takım 3.11'de koşmadı.
- Silinmiş Python ile kurulu kancanın gerçekten çalıştırılması (komut izin istedi, atlandı; yazarın testleri geçiyor).
- `beyin.py rollback` ile gerçek geri dönüş, yayın paketi, `scripts/evaluate_v3.py`, gerçek Jev servisi.
