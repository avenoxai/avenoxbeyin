# Sonuç: #1178 (Hermes yerel oturumlarına bağlam)

Taban: `maint/train-20261225-3350` (`ecb400ac`). Ürün kodu değişmedi, yama yok.

## Karar

- **#1178: şimdi değil.** `turn_client()` ve `turn_origin()` "bu turun istemcisi yerel mi" sorusunu yanıtlamıyor.
- **#1180: kapalı kalsın.** Kapanış yorumunda önerdiğimiz koşul (`desktop`/`tui`, boş origin, kasa klasörü) da sızdırıyor.
- Yanıt: `replies/issue-1178.md`. Kısa belge notu: `docs/v3/HERMES.md`.

## Gerçek Hermes'te kancanın gördüğü

Hermes 1.1.1 (`4f198968`) ve 1.0.0 (`2e0157dd`), geçici HOME, sahte yerel model. Klasör, webhook dışında her satırda kasa.

| Tur | platform | turn_client | turn_origin | Bugün (3.35.0) | Deneme ayarı açık |
| --- | --- | --- | --- | --- | --- |
| Yerel Desktop | desktop | desktop | boş | yok | var |
| **Aynı sohbet, uzak Desktop** | desktop | **desktop** | boş | yok | **var (sızıntı)** |
| Uzak istemci, `tui` diyor | desktop | tui | boş | yok | **var (sızıntı)** |
| Uzak webapp / telefon | desktop | webapp / mobile | boş | yok | yok |
| Uzak, etiketsiz | desktop | boş | boş | yok | yok |
| Yerel CLI | cli | boş | boş | yok | yok |
| Yerel TUI | tui | boş | boş | yok | yok |
| Webhook kanalı | webhook | boş | boş | var | var |

- Yerel ve uzak Desktop turunda `session_cwd`, `sender_id` (`uid:0`) ve diğer alanlar da eşit. `session_viewers` yalnız rastgele bağlantı numarası ve boşta kalma ölçüsünde ayrılıyor.
- Hermes'in kendi belgesi `turn_client` için "never grant anything on it" diyor. Desktop, etiketini bağlantı türüne bakmadan yazıyor.
- Ayar istenen üç istemciden ikisinde (CLI, TUI) işe yaramazdı.

## Deneme ayarına saldırılar

Eklentide 39 satır; komut ve doctor ile tahminen 80 altında. Engel boyut değil, kanıt.

- Klasör: uzak istemci, dışarıda başlamış sohbeti `session.mutate` ile kasaya taşıyıp notu aldı. Kasadan çıkan sohbet almadı.
- Sembolik bağ: kasaya giden bağ alır, kasadan dışarı giden almaz. İkinci profil: tek ayar, eklentinin açık olduğu bütün profilleri açar.
- Bozuk ayar: gerçek Hermes'te 4 biçim kapalı sayıldı. Sahte ctx ile 23 durum 3.11 ve 3.13'te geçti (origin dolu, hata, sembolik bağ, büyük dosya vb.).
- 3.34.0'a dönüş: ayar dosyası yok sayıldı, doctor ve preferences çalıştı. 3.35.0'a geçince ayar sessizce yeniden açıldı.

## Kararı ne değiştirir

1. Hermes'in "bağlantı bu makineden" bilgisini her tur için eklentiye vermesi. Gateway bunu biliyor (`native_bootstrap`, `relayed_login`), eklentiye iletmiyor. Geliştirme dalında da (`5436459f`, bugün) ilgili üç dosya 1.1.1 ile aynı.
2. Ya da sizin kuralı değiştirmeniz: "Hermes'e parolayla giren herkes sahibidir". Hermes böyle davranıyor; uzak turda da ajanın 20 aracı açıktı. O zaman ayar ve kasa klasörü yeter, `turn_client` gerekmez. Bu kuralı kendim değiştirmedim.

## Kullanıcıya bugün kalan yol

Hermes, kasada açılan oturumda `AGENTS.md` dosyasını kendisi okuyor (istekte görüldü). Dosya, kanca çalışmazsa hafızayı okumayı söylüyor. Gerçek modelin buna uyup uymadığı denenmedi.

## Testler

`v3_hermes_test` (39) ve `v3_hermes_compat_test` (8): 3.11 ve 3.13'te geçti. Tam takım istendiği gibi çalıştırılmadı.

## Bakılmayan ve dışarıda bırakılan

- Uzak istemci aynı kapsayıcıdaydı: parolayla ağ adresinden giren betik ve uzak kipte ikinci gerçek Desktop (adres 127.0.0.1, belirteçle). Ayrı bilgisayar, SSH, Hermes Cloud denenmedi.
- Gerçek Desktop, CLI ve TUI 1.1.1'de çalıştı; 1.0.0'da betikle bakıldı. Gerçek Desktop sohbetinin klasörü kasa değildi (ev klasörü); sızıntı betikle ölçüldü. `node-pty` elde derlendi.
- Süreç bildirimi turu yalnız sahte ctx ile denendi. macOS ve Windows'ta Hermes denenmedi.
- Hermes'e istek veya yorum yazılmadı. Deneme kodu depoya konmadı.
