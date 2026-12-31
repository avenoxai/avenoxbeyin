# Companion: açılış hafızası, kişilik ve arşivleme

Companion, ajanın seni tanımasını ve kaldığın yerden sürmesini sağlayan birkaç Markdown dosyasıdır. Yeni kurulumda
`🔮 850-Companion/` klasöründedir. Dosyalar senindir: Beyin eksik olanları bir kez oluşturur, güncellemede ezmez, sildiğini
yeniden yaratmaz, kaldırmada silmez.

| Dosya | İçinde ne durur |
| --- | --- |
| `Core.md` (veya `Soul.md`) | Kim olduğun, sana nasıl hitap edileceği, çalışma biçimi |
| `Kurallar.md` | Açık düzeltmelerin; her kural bir iki satır |
| `Kurallar-Detay.md` | Kuralların uzun hali. Açılışa girmez |
| `Last-Session.md` | Oturum başına bir devir kartı: ne bitti, ne açık kaldı |
| `Threads.md` | Açık konular, durumları ve sonraki adımları |
| `Journal.md` | Ortak gözlemler ve sorular |

Dosyaları genellikle ajan yazar; sen de düzenleyebilirsin. Klasörün adı sende farklıysa var olan kullanılır.
Kasada iki companion klasörü olursa Beyin seçim yapmaz: açılışta bu dosyalar gelmez, arşivleme de durur. Birini kasanın
dışına taşı.

## Açılışta ne gelir

Oturum başında ve "nerede kalmıştık?" gibi sorularda ajan kimliği, kuralları, en yeni devir kartını, açık konuları, son
`Journal.md` kaydını ve bilgi haritasını alır. Claude Code ve Codex'te varsayılan toplam 8.000 karakterdir;
[boyutu değiştirmek](PREFERENCES.md#oturum-başı-hafıza-bağlamı) için:

```sh
python3 beyin.py preferences --companion-context-chars 9000
```

Yer yetmezse önce kurallar, en üstteki devir kartı ve konuların durumu ile sonraki adımı korunur; kimlik, eski kartlar ve
öbür kaynaklar kısalır. Kısalan yerde `[truncated: read source]` gibi bir işaret kalır ve ajan dosyayı açabilir. Gizli,
güvenilmeyen veya son `sync` sonrası değişmiş dosya açılışa girmez.

Nelerin kısaldığını `python3 beyin.py doctor --human` söyler. Bu bir bilgidir, arıza değildir.

Açılışın iyi çalışması için:

- `Threads.md` içinde her konu bir `###` başlığı olsun, altında ayrı paragraf olarak `**Durum:**` ve `**Sonraki adım:**`
  yaz. Yer darken yalnız bu iki alan gösterilir.
- Uzun ayrıntıyı proje notunda tut, konuya kısa bir durum ve o notun bağlantısını yaz:
  `**Durum:** Taslak hazır. [[Projeler/Ev/Durum|durum]]`. Yer daralınca satırın sözcükleri kısalır, bağlantı çoğunlukla bütün kalır.
- Devir kartını en üste `## YYYY-MM-DD HH:MM · etiket · oturum kimliğinin ilk 8 karakteri` başlığıyla aç. Her oturum yalnız
  kendi kartını günceller. Kart sonraki `##` başlığında biter; `checkpoint` gövdedeki `#` ve `##` başlıklarını `###` yazar.
  Karta elle bir şey eklediysen o kart silinmez, etiketinde `(önceki)` ile yeni kartın altında kalır.

## Kurallar kırpılıyorsa

1. Uzun maddeyi `Kurallar-Detay.md` dosyasına **aynen** kopyala, `Kurallar.md` içinde kısa halini bırak. Koşulu ve
   istisnayı koru. `Kurallar.md` gizliyse (`visibility: private`) ayrıntı dosyasını da gizli yap:

   ```markdown
   - 2026-11-12: Atlas sürüm notlarını müşteriye göndermeden onay al. Yalnız yazım düzeltmesinde tekrar onay isteme. [[Kurallar-Detay#Sürüm notları|Ayrıntı]]
   ```

2. Tek projeye ait kuralı o projenin klasörüne taşı (aşağıda).
3. Hiç kırpılmaması gereken birkaç maddenin satırına `<!-- beyin:pin -->` ekle. Sabitlenenler kural payının en çok
   yarısını kullanır; sığmayanları `doctor` bildirir. Aynı işaret `Core.md` içinde de çalışır, orada pay açılışın en
   çok %10'udur.

Kırpınca normalde dosyanın başı ve sonu kalır. En yeni kuralları sona ekliyorsan dosyanın ilk satırına (varsa frontmatter'dan sonra)
`<!-- beyin:rules-order=latest -->` yaz; o zaman sondaki kurallar kalır. `**neden:**` ile yazılan gerekçeler kurallardan
önce atılır.

### Projeye özel kurallar

Kuralı proje klasöründeki `Kurallar.md` dosyasına yaz (şablonda `🏰 300-Projects/<proje>/Kurallar.md`, eski düzende
`projects/<proje>/Kurallar.md`). O klasörde açılan oturuma kendiliğinden gelir. Ana `Kurallar.md` içinde etiketli kısa bir
işaret bırakabilirsin:

```markdown
- [kapsam: Atlas] Atlas işinde önce projenin Kurallar.md dosyasını oku.
```

Başka bir projede çalışırken bu satır gösterilmez; proje belli değilse gösterilir. Virgülle birden çok ad yazılabilir,
`[scope: Atlas]` ve `kapsam: Atlas` da olur; adında boşluk olan proje için köşeli parantez gerekir. Cümle içinde ters
tırnakla ya da kod bloğunda yazılan etiket örnek sayılır, kuralı projeye bağlamaz.

Kural, proje klasörünün dışında da bir ifade geçince gelsin istersen projenin `Kurallar.md` frontmatter'ına
`tetikler: [sürüm notu, Atlas teslimi]` yaz. İfade aynen geçmelidir ("teslimini" eşleşmez) ve en az 3 karakter olmalıdır.
Başka bir projenin klasöründe çalışırken gelmez. Bir soruda hangi proje kuralının geleceğini görmek için oturumu açtığın
klasörde şunu çalıştır:

```sh
python3 "KASA_YOLU/beyin.py" doctor --human --query "örnek soru"
```

<a id="boyut-sınırı-ve-arşivleme-96"></a>
## Boyut sınırı ve arşivleme

`Last-Session.md` 3.000, `Threads.md` 8.000 karakteri aşınca oturum başında `Memory hygiene:` uyarısı gelir. Kasada çalıştır
(Windows'ta `python3` yerine `py -3`):

| Komut | Ne yapar |
| --- | --- |
| `python3 beyin.py companion-compact --dry-run` | Ne taşınacağını gösterir, yazmaz |
| `python3 beyin.py companion-compact` | Eski kayıtları arşive taşır |
| `python3 beyin.py companion-compact --repair-links` | 3.13.0 ve öncesinin yazdığı, Obsidian grafiğinde sahte düğüm açan arşiv satırlarını yeniden aralıklandırır; metin değişmez. `--dry-run` ile yalnız sayar |

Hiçbir metin silinmez ve model çağrılmaz. Arka planda kendiliğinden çalışmaz, ama uyarıyı gören ajan
çalıştırabilir. Süren oturumların ve son iki saatin kartları yerinde kalır. Komut yalnız ana companion klasöründe
çalışır; uyarı bir proje klasöründeki dosyayı gösteriyorsa eski kayıtları silmeden ayrı bir arşiv notuna taşı.

- Eski kayıtlar olduğu gibi companion klasöründeki `Arşiv/<Dosya>-YYYY-AA.md` dosyasına gider (yalnız `../` ve `./` ile
  başlayan bağlantılar yeni yere göre düzeltilir). Klasörün adı `Arsiv` veya `Archive` ise o kullanılır.
- `Last-Session.md`, yeni kartlara yer kalsın diye sınırın %70'ine indirilir. En yeni kart, her konunun en yeni kaydı ve
  `**Durum:**` / `**Sonraki adım:**` / `**Açık:**` alanları yerinde kalır. Kart bölünmez.
- Yalnız tarihli kayıtlar (`2026-10-12`, `12 Ekim 2026` veya `12.10.2026` ile başlayan başlık, paragraf, madde) ile
  `## Önceki` ve `## Kapalı` gibi bölümler (`## Tamamlananlar`, `## Biten konular`, `## Done` da olur) taşınır. Konunun
  içindeki ileri tarihli kayıt (son tarih, planlanan adım) kalır.
- Arşiv `visibility: private` işaretlidir: aramaya girmez, gerekince dosyayı açarsın. Bu işareti kaldırırsan komut
  taşımayı durdurur (`needs_attention`).
- `**Karar:**` satırları (yanı boşsa altındaki maddeler) ayrıca `Kararlar.md` dosyasına yazılır ve aramada bulunur, ama
  uzak danışmana ([Jev](JEV.md)) gönderilmez.
- Son 14 günün kartlarındaki `**Açık:**` satırları (yanı boşsa hemen altındaki paragraf ya da maddeler) `Threads.md` içine
  `### Last-Session'dan taşınan açık işler` başlığıyla taşınır. `**Açık:**` altındaki `- [ ]` işleri de taşınır, `- [x]`
  ile işaretlenen bitmiş sayılır. `**Açık:**` yazmadan bırakılan `- [ ]` yalnız arşivde kalır. Gizli veya güvenilmeyen
  kaynaktan karar ve açık iş kopyalanmaz.

Komutun sonucu:

| `status` | Ne yapmalı |
| --- | --- |
| `within_limit`, `compacted`, `off` (sınır kapalı) | Bir şey yapma |
| `dry_run`, `planned` | Yalnız önizleme, hiçbir şey yazılmadı |
| `needs_rewrite` | Taşınacak eski kayıt yok ya da yetmedi. Çıktıda `"backup": "written"` veya `"exists"` varsa tam metin arşivdedir, dosyayı sınır içinde yeniden yaz. `"planned"` ise yedek henüz yoktur; önce komutu `--dry-run` olmadan çalıştır |
| `deferred_active_sessions` | Kartlar süren oturumlara ait ya da son iki saatte yazılmış; taşınmadı ve yedeklenmedi. Sonra yeniden çalıştır |
| `conflict` | Dosya o sırada değişti. Yeniden çalıştır |
| `needs_attention` | Yazılamayan ya da okunamayan bir şey var, kart yerinde kaldı; öbür dosya yine işlenir. Dosya başka bir programda açık olabilir ya da çözülmemiş Git çakışması taşıyabilir. Çıktıdaki nedeni düzelt, yeniden çalıştır |

Sınırları `preferences --last-session-chars` ve `--threads-chars` ile
[değiştirebilirsin](PREFERENCES.md#hafıza-dosyası-sınırları). Öbür companion dosyalarının sınırı yoktur.

`needs_rewrite` yedeğinden eski metni geri almak için kaynak depodaki aracı kullan. İlk komut sürümleri listeler, ikincisi
birini kasanın dışına yazar:

```sh
python3 scripts/restore_v3_compact_backup.py --vault "KASA_YOLU" --name Threads.md
python3 scripts/restore_v3_compact_backup.py --vault "KASA_YOLU" --name Threads.md --sha256 HASH --output "/kasa/dışı/Threads-eski.md"
```

<a id="bekleyen-konular-1284"></a>
## Bekleyen konular

Yakında ele almayacağın konuyu `Threads.md` içinde `## Beklemede` başlığının altına taşı (`## Parked` ve `## On hold` da olur).
Açılışta yalnız sayısı görünür, sınıra sayılmaz ve arşive taşınmaz. Aramada bulunmaya devam eder.

Konuya `Son tarih: 2026-12-26` (veya `Teslim`, `Vade`, `Due`, `Deadline`) yazarsan, tarih yedi gün içindeyse veya geçmişse
konunun adı ve tarihi açılışta görünür. Tarihi `2026-12-26`, `26 Aralık 2026` ya da `26.12.2026` biçiminde yaz; yılsız
`26.12` tanınmaz.

`## Bekleyen işler` ve `## Waiting` bu bölüm sayılmaz. Bölümü yeniden açılışa almak için başlığın adını değiştir.

## Bilgi haritası: `INDEKS.md` (isteğe bağlı)

Açılıştaki bilgi haritası `knowledge/index.md` listesidir ve büyüdükçe kesilir. Yerine kendi kısa kartını koymak için
`knowledge/INDEKS.md` oluştur:

```markdown
# Bilgi tabanı: ne zaman aç

| Konu | Ne zaman aç |
| --- | --- |
| [[concepts/musteri-notlari\|Müşteri notları]] | Sözleşme maddesi ya da teslim tarihi konuşulursa |
| [[concepts/arac-listesi\|Araç listesi]] | Yeni bir araç seçilirken |
```

Kart en çok 1.500 karakter yer alır, yer darken 600; kısa tut. Kartı Beyin yazmaz ve değiştirmez. Gizli, güvenilmeyen
veya `sync` sonrası değişmiş kart gösterilmez, yerine `knowledge/index.md` gelir. Yalnız `knowledge/` klasörünün kökündeki kart
sayılır.

## Katkıcılar için

- Açılış `beyin_v3_companion.py`, arşivleme `beyin_v3_compact.py` içindedir. Testler: `tests/v3_companion_*test.py`,
  `tests/v3_compact_*test.py`.
- `CLAUDE.md` içindeki bir `@yol`, istemcinin o dosyayı yüklediğinin kanıtı değildir. Bu yüzden companion metni böyle bir
  başvuru var diye açılıştan çıkarılmaz.
- Boyut ve sınır ayarları `.beyin-preferences.json` içinde değil, state klasöründeki ayrı dosyalardadır; eski sürümler
  bilmedikleri tercih alanını reddeder.
- `doctor` alanları: `companion_hygiene` (boyutlar), `companion_opening` ve `companion_rules_opening` (standart bir Claude Code
  açılışındaki paylar). Gerçek oturumun ek bildirimleri payı azaltabilir.
