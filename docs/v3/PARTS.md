# Parça sözleşmesi (taslak)

Beyin tek parça bir kurulum olmak zorunda değil. Bu belge, Beyin'in kasaya dokunan her
işini adı, sınırı ve anahtarı olan bir **parça** olarak tarif eder. Amaç şu üç şeyi
desteklenen bir yol haline getirmek:

- **Kapat:** İstemediğin parçayı kurma, güncelleme de onu geri getirmesin.
- **Devral:** Bir parçanın işini kendi dosyanla ya da kendi betiğinle yap; Beyin o yere
  dokunmasın ve bunu hata saymasın.
- **Yalnız bağlan:** Kasanın klasör düzenine, kural dosyalarına ve kancalarına dokunmadan
  indeks, arama ve bağlam al.

Hiçbir ayar yapmayan kullanıcı için bir şey değişmez: ayarsız kurulum bugünkü tam kurulumdur.

**Durum.** Bu sürümde sözleşmenin ilk dilimi var: parça kaydı (`beyin_v3_parts.py`), salt
okunur `beyin.py parts` komutu ve kaydı gerçek kurulumla karşılaştıran sözleşme testleri.
Kurulum, güncelleme, rollback ve kanca davranışı bu dilimde değişmez. Aşağıda "hedef" diye
işaretlenen maddeler sonraki dilimlerde gelir; sırası [Yol haritası](#yol-haritası) bölümünde.

## Kavramlar

**Parça.** Beyin'in kasaya ya da oturuma yaptığı tek bir iş. Bu dilimde her parçanın kayıtta
şu alanları vardır: kimlik (`id`), tür (`kind`), kasada dokunduğu yollar (`paths`), anahtarı
(`switch`) ve varsa grubu (`group`). Bağlandığı kanca olayları, tuttuğu durum dosyaları,
getirdiği komutlar ve bağımlı olduğu parçalar sonraki dilimlerde eklenir (hedef).

Bir yol, kayıttaki yol girdisiyle başlıyorsa o parçanındır (`/` ile biten girdi bir klasördür).
Birden çok girdi uyarsa en uzunu kazanır: `.claude/scripts/beyin_v3_hermes_compat.py` çekirdeğin
değil, Hermes adaptörünündür. Hiçbir girdiye uymayan yol kullanıcınındır.

**Tür.**

| Tür | Anlamı | Örnek |
| --- | --- | --- |
| `core` | Çekirdek. Kapatılamaz; diğer bütün parçalar buna bağlıdır. | `core/runtime` |
| `files` | Kasada kendi dosyaları olan parça. | `launchers`, `skills/beyin` |
| `region` | Kullanıcının dosyası içinde Beyin'e ait bir bölge. | `agents_block`, `hooks/claude` |
| `seed` | Kasaya bir kez yazılan başlangıç içeriği; sonrası kullanıcınındır. | `seed/companion` |
| `job` | Kanca ya da arka plan işçisinin koştuğu, kasaya yazan iş. | `jobs/skill-mirror` |

Sonraki dilimlerde iki tür daha eklenir: kasaya yazmayan kanca işleri (bağlam, hatırlatma,
bildirim) ve dışarıdan içe aktarılan parçalar (bkz. [Dış parçalar](#dış-parçalar)).

**Durum.**

| Durum | Kurucu ve güncelleme | Doctor |
| --- | --- | --- |
| açık (`on`) | Parçayı kurar ve günceller. | Eksik ya da bozuksa uyarır. |
| kapalı (`off`) | Yazmaz. Önceden kurduğu ve değişmemiş dosyayı kaldırır; kullanıcının değiştirdiği dosyayı yerinde bırakır. | Hata saymaz, bilgi satırı yazar. |
| devralındı (`replaced`, hedef) | Yazmaz, kaldırmaz, karşılaştırmaz. O yol ya da iş kullanıcınındır. | Hata saymaz; kullanıcının uygulamasını denetlemez. |

"Devralındı" yeni bir davranış değil, bugün dağınık duran sonuçların parça düzeyindeki adıdır:
kapalı bir parçanın kullanıcı tarafından değiştirilmiş dosyası yerinde kalır, kullanıcının aynı
adlı skill'i korunur, yönetilen skill'e yerel ek ayrı dosyada tutulur. Çekirdek devralınamaz:
indeks, kapsam ve yazma kuralları tek uygulamada kalır.

**İki eksen.** Bu sözleşme kurulum kapsamını tarif eder: hangi parça bu kasaya kurulur. Karar
kasaya aittir ve kasayla birlikte eşitlenir. İsteğe bağlı özelliklerin çalışıp çalışmadığı
(örnek: Yakala, zamanlanmış denetim) ayrı bir eksendir; bilgisayara özeldir ve bugünkü gibi
durum klasöründeki kendi ayar dosyalarıyla açılıp kapanır.

Bir parçayı kapatmak kullanıcının kararıdır ve geri alınır. Ürünün bir parçayı emekli etmesi
ayrı bir iştir: kurulu kopyaların kaldırılması kendi planını ve rollback yolunu ister.

**Anahtar.** Bir parçanın durumunun nerede tutulduğu. Bugün üç anahtar var; hepsi olduğu
gibi kalır:

- `.beyin-exclusions.json` içindeki on iki ad (`beyin.py preferences --exclude-component`,
  `--include-component`; [PREFERENCES.md](PREFERENCES.md)).
- Kendi ayar dosyası olan parçalar (örnek: `beyin.py preferences --person-template off`).
- Anahtarı olmayan parçalar. Bunlar bugün kapatılamaz; kayıtta `switch: none` olarak görünür
  ve hangi dilimde anahtar alacakları yol haritasında yazar.

## Değişmezler

Sözleşmenin her dilimi bu kurallara uyar. İkinci ve üçüncüsü bugün testle sabittir; birincisini
bu dilim kurucuya, kancalara ve güncelleyiciye dokunmayarak korur.

1. **Ayarsız kurulum aynıdır.** Parça ayarı olmayan kasada kurulumun yazdığı dosyalar, kanca
   girdileri ve çıktılar bir önceki sürümle aynıdır.
2. **Sahipsiz dosya yoktur.** Kurucunun ve ilk kanca işçisinin kasaya yazdığı her dosya tam
   bir parçaya aittir. Kasaya yeni bir dosya yazan değişiklik, o dosyayı bir parçaya
   bağlamadan giremez (`tests/v3_parts_contract_test.py`).
3. **Kayıt mevcut mekanizmayı kopyalamaz.** Hariç tutulabilen adlar ve yolları
   `beyin_v3_exclusions.EXCLUDABLE_COMPONENTS` ve `beyin_v3_managed.COMPONENT_PATHS`
   üzerinden okunur; kayıt bunlarla çelişirse test düşer.
4. **Kapalı parçaya dokunulmaz (hedef: bütün parçalar için).** Kurulum, güncelleme ve rollback
   kapalı parçanın dosyasını yazmaz. Bugün bu kurulum ve güncelleme için `.beyin-exclusions.json`
   adları ve kişi şablonu ayarı için doğrudur. Rollback ise önceki sürümün dosyalarını geri
   getirir; güncellemenin kaldırdığı hariç tutulmuş dosyalar da buna dahildir.
5. **Kapalı ya da devralınmış parça hata değildir (hedef).** Doctor bunları ayrı bir bilgi
   bölümünde gösterir; sağlık durumu bozulmaz.
6. **Eski sürümün okuduğu dosyaya yeni ad yazılmaz.** `.beyin-exclusions.json` ve
   `.beyin-preferences.json` bilinmeyen adı ve anahtarı reddeder; rollback sonrası eski sürüm
   bu dosyaları okur. Yeni parça adları ayrı bir dosyada tutulur (aşağıda).
7. **Yeni dosya ileri uyumludur (hedef).** Yeni parça dosyasını okuyan kod bilmediği parça
   adını reddetmez: korur ve yok sayar. Böylece aynı tuzak bir daha kurulmaz.
8. **Bağımlılık açıktır, zincirleme sessiz değildir (hedef).** Başka bir açık parçanın bağlı
   olduğu parça kapatılmak istenirse komut durur ve hangi parçaların da kapatılması gerektiğini
   yazar. Çekirdek kapatılamaz.
9. **Kullanıcı verisi korunur.** Bir parçayı kapatmak kullanıcının yazdığı ya da değiştirdiği
   hiçbir dosyayı silmez; yalnız Beyin'in kurduğu ve değişmemiş dosyalar kaldırılır.
10. **Önce plan (hedef).** Parça durumunu değiştiren her komut önce hiçbir şey yazmayan bir
    plan gösterir; uygulama ya tamamlanır ya da hiç başlamamış gibi geri alınır. Sembolik bağ
    üzerinden yazılmaz.
11. **Kancaya ölçülmemiş iş eklenmez (hedef).** Parça durumunu kancada okumak, gecikme bütçesi
    ölçülmeden girmez; okunamayan ayar dosyası kancayı durdurmaz.

## Parçalar

Bu dilimin kapsamı kasaya dokunan parçalardır. Güncel liste her zaman `beyin.py parts`
çıktısıdır; aşağıdaki tablo onunla aynı kimlikleri taşır (test bunu karşılaştırır).

<!-- parts-table:start -->
| Kimlik | Tür | Kasada dokunduğu yer | Anahtar |
| --- | --- | --- | --- |
| `core/runtime` | core | `.claude/scripts/beyin_v3*.py`, `beyin.py`, `.beyin-runtime.json`, `.beyin-version`, `.beyin-exclusions.json` | yok (çekirdek) |
| `core/note-lock` | core | `.beyin-note-write/` | yok (çekirdek) |
| `hooks/claude` | region | `.claude/settings.local.json`, `.claude/settings.json` (yalnız varsa) | henüz yok |
| `hooks/codex` | region | `.codex/hooks.json`, `.codex/config.toml` | henüz yok |
| `harnesses/antigravity` | region | `.agents/hooks.json` | hariç tutma |
| `adapters/hermes` | files | `.claude/hermes-plugin/`, `.claude/hermes-compat/`, `.claude/scripts/beyin_v3_hermes_compat.py` | hariç tutma |
| `adapters/kiro` | files | `.kiro/hooks/beyin-v3.json` | hariç tutma |
| `adapters/omp` | files | `.omp/hooks/` | hariç tutma |
| `adapters/opencode` | files | `.opencode/plugins/` | hariç tutma |
| `adapters/pi` | files | `.pi/extensions/beyin-v3.ts` | hariç tutma (yalnız `adapters` grubuyla) |
| `launchers` | files | `Beyni Güncelle` başlatıcıları (Windows'ta `Beyni Guncelle.cmd`) | hariç tutma |
| `agents_block` | region | `AGENTS.md`, `CLAUDE.md` | hariç tutma |
| `skills/beyin` | files | üç skill kökünde `beyin/` | hariç tutma |
| `skills/beyin-doktor` | files | üç skill kökünde `beyin-doktor/` | hariç tutma |
| `skills/beyin-guncelle` | files | üç skill kökünde `beyin-guncelle/` | hariç tutma |
| `skills/beyin-kontrol` | files | üç skill kökünde `beyin-kontrol/` | hariç tutma (yalnız `skills` grubuyla) |
| `skills/veri-cek` | files | üç skill kökünde `veri-cek/` | hariç tutma (yalnız `skills` grubuyla) |
| `seed/person-template` | seed | `📋 Templates/Kisi.md` | `preferences --person-template` |
| `seed/companion` | seed | `🔮 850-Companion/` altında altı başlangıç notu | henüz yok |
| `jobs/skill-mirror` | job | üç skill kökü (`.agents/skills/`, `.claude/skills/`, `.kiro/skills/`), `.agents/.skill-backups/` | henüz yok |
<!-- parts-table:end -->

`adapters` ve `skills` grup adlarıdır: altlarındaki bütün parçaları birlikte kapatırlar.

Üç skill kökü `.agents/skills/`, `.claude/skills/` ve `.kiro/skills/` klasörleridir. Başlangıç
skill'lerinin klasörleri kendi parçalarınındır; köklerdeki diğer her şey, kullanıcının kendi
skill'i de, `jobs/skill-mirror` parçasının alanındadır: işçi bu skill'leri üç kök arasında
eşitler. `skills` grubunu kapatmak bugün bu eşitlemeyi durdurmaz.

`seed/companion` başlangıç notlarını varsayılan klasöre yazar. Kasada adı ya da içeriğiyle
tanınan başka bir companion klasörü varsa notlar oraya yazılır; kayıt bugün yalnız varsayılan
yeri bilir.

"Henüz yok" yazan dört parça, bugün her kurulumda koşulsuz gelen ve kendi düzenini kullanan
bir kasada en çok sürtünme çıkaran işlerdir: Claude Code ve Codex kanca girdileri, companion
başlangıç notları ve skill eşitleme.

## Ayarın yeri

| Dosya | Ne tutar | Kim okur |
| --- | --- | --- |
| `.beyin-exclusions.json` (kasa) | Bugünkü on iki ad. Biçimi ve ad listesi değişmez. | Kurulu her sürüm |
| `.beyin-parts.json` (kasa, hedef) | Yeni parça adlarının durumu (`off`, `replaced`). Bilinmeyen ad korunur ve yok sayılır. | Bu dosyayı tanıyan sürümler; eski sürüm dosyayı hiç okumaz |

Yeni dosyanın kasada durmasının nedeni: parça kararı kasanın özelliğidir. Aynı kasayı açan
ikinci bir bilgisayarda kurucu, o bilgisayarın durum klasörü henüz yokken çalışır; karar durum
klasöründe olsaydı kurucu ilk çalıştığında kapalı parçayı kasaya yazardı. Ayarı farklı iki
bilgisayar da aynı kasadaki dosyaları birbirine karşı kaldırıp yeniden kurardı.

Bilinen sınır: bu dosyayı tanımayan bir sürüme rollback yapılırsa o sürüm yeni adlarla
kapatılan parçaları açık sayar ve yeniden kurar. `.beyin-exclusions.json` adları rollback'te
bugünkü gibi çalışır. Dosya rollback'te silinmez; yeniden güncelleyince karar geri uygulanır.

## Birlikte yaşama kuralları

Kendi düzeni olan bir kasada Beyin şu kurallarla çalışır. "Bugün" yazanlar bu sürümde
geçerlidir.

- **Klasör düzeni.** Arama, indeks ve bağlam kasadaki her Markdown notunu klasör adına
  bakmadan okur (bugün). Beyin'in kendi klasör açan parçaları (`seed/*`, sonraki dilimlerde
  kayıt, görev ve görünüm depoları) ayrı parçalardır; kapatılabilir ya da yeri gösterilebilir
  olmalıdır (hedef).
- **Kullanıcının kancaları.** Aynı olaya bağlı kullanıcı kancaları korunur; Beyin kendi
  grubunu sona ekler ve kaldırırken yalnız kendi grubunu çıkarır (bugün). Kendi kanca
  dağıtıcısını kullanan kasa `hooks/*` parçasını devralır ve Beyin'in kanca betiğini kendi
  dağıtıcısından çağırır (hedef).
- **Kural dosyaları.** `agents_block` kapalıyken Beyin `AGENTS.md` ve `CLAUDE.md` dosyalarına
  yazmaz (bugün). Kapalıyken oturum bağlamı da bu bloğa atıf yapmamalıdır (hedef).
- **Skill'ler.** Kullanıcının aynı adlı skill'i korunur, üstüne yazılmaz (bugün). Kullanıcı
  skill'lerinin kökler arasında eşitlenmesi ayrı bir parçadır (`jobs/skill-mirror`) ve
  kapatılabilir olmalıdır (hedef).
- **Gizli alanlar.** Parça kapatmak gizlilik kapsamını değiştirmez; indeks dışı klasörler
  ayrı ayardır ([PREFERENCES.md](PREFERENCES.md), `index.json`).

## Yalnız bağlan

Hedef tanım: kasaya hiçbir dosya yazmadan, kural dosyalarına ve kancalara dokunmadan indeks,
arama ve bağlam. Bu ayrı bir çalışma kipi değildir: `core` dışındaki bütün parçaların kapalı
olduğu ve çekirdeğin kasa dışında durduğu bir profildir. Aynı çekirdek, aynı kapsam ve gizlilik
kuralları çalışır; değişen yalnız kasaya ne kurulduğudur.

Bugün buna en yakın yol kurulumsuz kaynak komutudur:

```sh
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" init
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" sync
python3 scripts/beyin_v3.py --vault "/tam/yol/kasa" --state "/tam/yol/durum" context --query "..."
```

Bu yol kasaya yazmaz, ama kanca, güncelleme ve rollback sunmaz. Kurulu bir "yalnız bağlan"
profili için çekirdeğin kasa dışında durabilmesi gerekir; bu ayrı bir tasarımdır ve Workspace,
Köprü ve Kapı'nın tek modelde birleşmesi tartışmasıyla birlikte ele alınır.

## Dış parçalar

Dışarıdan gelen bir skill ya da paket de bir parçadır: kimliği, dokunduğu yollar, kökeni ve
durumu kaydedilir; kapatılabilir ve kaldırılabilir. Dış içerik güvenilmezdir; içe aktarma kod
çalıştırmaz ve ağ kullanmaz. Ayrıntı: [DIS-PARCALAR.md](DIS-PARCALAR.md).

## Yol haritası

Her dilim ayrı ve küçük bir PR'dır; sıra bağımlılığa göredir.

1. Parça kaydı, `beyin.py parts`, sözleşme testleri (bu dilim).
2. `.beyin-parts.json` ve ilk yeni anahtarlar: `seed/companion`, `jobs/skill-mirror`.
3. Aynı sürümde uygulama: parça durumu değişince bir sonraki sürümü beklemeden uygulanması.
4. `hooks/claude` ve `hooks/codex` için kapalı ve devralındı durumları.
5. Kasaya yazmayan kanca işlerinin kaydı ve iş başına anahtar.
6. Doctor'da parça bölümü: kapalı ve devralınmış parçalar bilgi olarak.
7. Kayıt, görev ve görünüm depoları için parça ve yer ayarı.
8. Yalnız bağlan profili.
