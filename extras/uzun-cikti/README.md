# Uzun çıktı (isteğe bağlı paket)

Uzun bir komut çıktısı sohbete bir kez girer, sonraki her turda yeniden okunur. Bu paket, Claude Code'un `PostToolUse`
kancasıyla 12.000 karakteri aşan `Bash` çıktısının tamamını bu bilgisayarda özel bir dosyaya yazar; ajana ilk 4.000 ve
son 2.000 karakteri, aradaki hata satırlarını ve dosyanın yolunu verir (#1351).

```text
[beyin-uzun-cikti: çıktı KISALTILDI, aslı 20304 karakter. Tamamı 3 gün şurada: /home/ben/.cache/beyin-uzun-cikti/cikti-….txt …]
(ilk 4.000 karakter)
[... 14307 karakter çıkarıldı; aradaki hata satırları:
1500
x.c:1: error: boom
1
2
...]
(son 2.000 karakter)
```

## Hangi istemcide çalışır

**Yalnız Claude Code, 2.1.121 ve sonrası.** 2.1.121 ve 2.1.358 ile Linux'ta denendi. Daha eski sürüm kancanın cevabını yok
sayar: çıktı kısalmaz, dosya yine yazılır; kurmayın. Codex, Antigravity ve diğer istemcilerde çalışmaz.

## Neye dokunmaz

- **Hatayla biten komut:** Claude Code bunu bu kancaya vermez; ajan istemcinin kendi hata metnini görür (10.000 karaktere kadar).
- **Hatayı gizleyen komut** (`make | tail`, `test; true`): ortada kalan hata satırları komşu satırlarıyla gösterilir. 4.000
  karakteri aşarlarsa çıktı hiç kısaltılmaz.
- **30.000 karakteri aşan çıktı:** Claude Code bunu zaten kendisi dosyaya yazar ve ajana yaklaşık 2.000 karakter gösterir.
  Paketin asıl işi 12.000 ile 30.000 arasıdır.
- Dosya yazılamazsa çıktı olduğu gibi geçer ve istemci uyarı alır.

## Kurulum ve kaldırma

```bash
python3 extras/uzun-cikti/kisalt.py kur
python3 extras/uzun-cikti/kisalt.py kaldir
```

Windows'ta `python3` yerine `py -3` yazın. `kur`, kullanıcı ayarlarınıza (`~/.claude/settings.json`) tek bir kanca ekler;
bütün projelerde, yeni açılan oturumlarda çalışır. `kaldir` yalnız o kancayı çıkarır ve kaydedilen çıktıları siler. Klasörü
taşımadan ya da silmeden önce `kaldir` çalıştırın; yoksa kanca her komutta "dosya bulunamadı" hatası verir.

## Dosyalar

| Sistem | Klasör |
| --- | --- |
| Linux | `~/.cache/beyin-uzun-cikti` (`XDG_CACHE_HOME` varsa onun altında) |
| macOS | `~/Library/Caches/beyin-uzun-cikti` |
| Windows | `%LOCALAPPDATA%\beyin-uzun-cikti` |

- Çıktıda parola ya da anahtar varsa dosyada da vardır; maskelenmez. Klasörü yalnız siz açabilirsiniz (0700, dosyalar 0600).
  Windows'ta bu, kullanıcı klasörünüzün kendi izinlerine dayanır.
- Kasanın dışındadır, Beyin indekslemez ve eşitlemez. Klasör bir kasanın içine düşerse ya da kendisi bir bağlantıysa (sembolik
  bağlantı, Windows'ta junction) kanca oraya yazmaz ve orada silmez; çıktı kısalmadan geçer, istemci uyarır. Kendi yedekleme
  ya da eşitleme aracınız önbellek klasörünü de alıyorsa bu klasörü dışarıda bırakın.
- Üç günden eski dosyalar bir sonraki `Bash` komutunda silinir; Claude Code'u hiç açmazsanız beklerler. Toplam 50 MB'ı
  aşarsa en eskiler daha erken silinir.

## Ölçümler

- Tasarımın sahibi @fariskaya'nın üç günlük kullanımı: 654 kısaltma, 12,2 milyon karakterden 3,9 milyona; ajan 55 kez (%8) tam
  dosyayı açtı. O kancada hata satırı kuralı yoktu.
- Bu paketle, bu depodaki 721 gerçek komut çıktısında (çoğu dosya okuma) 12,1 milyon karakter 6,2 milyona indi (%49). 61 çıktı,
  hata satırı çok olduğu için hiç kısaltılmadı. Sizin oranınız farklı olur.
- Gecikme: komut başına yaklaşık 26 ms, uzun çıktıda 36 ms (Linux). Windows ve macOS'ta ölçülmedi.

## Sınırlar

- Hata satırları sözcükle tanınır (`error`, `fail`, `not found`, `hata`, `bulunamadı` gibi). Bu sözcükleri taşımayan bir hata ortada
  kalırsa ajan onu yalnız dosyada görür.
- Ajan ortadaki bir bilgiyi kaçırabilir ya da dosyayı açmak için fazladan adım atar. Dosya proje klasörünün dışında olduğu için
  Claude Code okuma izni sorabilir.
- Oturum kaydında ve ekranınızda da kısa metin görünür.
- Aynı çıktıyı değiştiren ikinci bir `PostToolUse` kancanız varsa hangisinin geçerli olacağı belgelenmemiştir.
- Yalnız `Bash` aracı. PowerShell, MCP ve dosya okuma araçlarının çıktısına dokunmaz.

Ağ ve model çağrısı yapmaz. Python 3.11+ standart kütüphanesi yeterlidir. İlk öneri @jlceaser'dan (#1351).
