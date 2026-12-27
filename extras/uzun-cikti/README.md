# Uzun çıktı (isteğe bağlı)

**Yalnız Claude Code 2.1.121 ve sonrasında, Bash için.** Daha eski sürümler dosyayı
yazdırır ama kısa metni kullanmaz. Python 3.11+ yeterlidir. Ağ ve model çağrısı yoktur.

`PostToolUse` kancası 12.000 karakteri aşan çıktıyı bu bilgisayarda saklar. Ajan ve siz
oturumda baştan yaklaşık 4.000, sondan 2.000 karakteri, ortadaki hata satırlarını ve
dosyanın yolunu görürsünüz. İstemci 30.000 karakterin üstünü genellikle kendisi kaydeder.
Kanca önceden kaydedilmiş çıktıyı ve hata ile biten komutun sonucunu değiştirmez.

`error`, `fail` veya `hata` gibi sözcükleri içeren satırlar bir önceki ve iki sonraki satırla
gösterilir. Bunlar 4.000 karakteri aşarsa ya da dosya yazılamazsa çıktı kısalmaz.
Ajan başka bir hatayı kaçırabilir. Tam dosyayı okumak için izin isteyebilir.
Aynı çıktıyı değiştiren iki kancadan hangisinin geçerli olacağı bilinmiyor.

## Kurulum ve kaldırma

```bash
python3 extras/uzun-cikti/kisalt.py kur
python3 extras/uzun-cikti/kisalt.py kaldir
```

Windows'ta `python3` yerine `py -3` yazın. `kur` kullanıcı ayarlarınıza (`~/.claude/settings.json`)
kanca ekler. Yeni oturumlarda bütün projelerde çalışır. Klasörü taşımadan veya silmeden önce
`kaldir` çalıştırın. Bu komut kancayı çıkarır ve kaydettiği çıktıları siler.

## Dosyaların yeri ve gizlilik

- Linux'ta `~/.cache/beyin-uzun-cikti`, `XDG_CACHE_HOME` tanımlıysa onun altında
- macOS'ta `~/Library/Caches/beyin-uzun-cikti`
- Windows'ta `%LOCALAPPDATA%\beyin-uzun-cikti`

**Parola ve anahtarlar maskelenmez.** Klasörün izni 0700, dosyaların izni 0600'dür.
Windows'ta kullanıcı klasörünüzün izinleri geçerlidir. Klasörü eşitleme ve yedekleme dışında tutun.

Kayıt klasörü bağlantıysa (Windows'ta junction dahil) kanca oraya yazmaz, orada silmez.
Kasa içine de yazmaz. Temizlik kasa içinde de çalışabildiği için önbelleği kasa dışında tutun.
Üç günü geçen kayıtlar sonraki Bash komutunda silinir. Toplam 50 MB aşılırsa en eskiler
daha önce silinebilir. Claude Code'u açmazsanız dosyalar kalır.

İlk öneri @jlceaser'dan (#1351), tasarım @fariskaya'dan.
