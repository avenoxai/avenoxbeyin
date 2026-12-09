# Dış parçalar: hazır skill ve paketleri içe aktarma (taslak)

Pazaryerlerinde ve açık depolarda hazır skill'ler, ajan tanımları ve eklenti paketleri var.
Bu belge, böyle bir öğenin Beyin kasasına nasıl gireceğini tarif eder. İçe aktarılan öğe de
bir parçadır ([PARTS.md](PARTS.md)): kimliği, dokunduğu yollar, kökeni ve durumu bilinir;
kapatılabilir ve kaldırılabilir.

**Durum.** Bu sürümde ilk dilim var: içe aktarmadan önce çalışan, hiçbir şey yazmayan inceleme
adımı (`beyin.py skill-import --source <klasör> --plan`). İçe aktarmanın kendisi bu dilimde
değişmez. "Hedef" diye işaretlenen maddeler sonraki dilimlerde gelir.

## Güven modeli

Dış içerik güvenilmezdir. Bir pazaryerinin "doğrulanmış" etiketi, yıldız sayısı ya da indirme
sayısı güven kanıtı değildir. Beyin bu yüzden şu kurallarla çalışır:

1. **İçe aktarma kod çalıştırmaz ve ağ kullanmaz.** Paketin içindeki kurulum betiği, "önce şunu
   çalıştır" yönergesi ya da bağımlılık listesi içe aktarma sırasında işletilmez. Paketi indirmek
   kullanıcının ya da isteğe bağlı bir ek paketin işidir; çekirdek yalnız diskteki klasörü okur.
2. **Önce inceleme, sonra yazma.** İnceleme adımı ne yazılacağını, paketin ne taşıdığını ve
   hangi bulguların çıktığını gösterir; kasaya ve durum klasörüne dokunmaz.
3. **İnceleme "güvenli" demez.** Bulgular listelenir, karar kullanıcınındır. Bulgu çıkmaması
   paketin zararsız olduğu anlamına gelmez: bir skill'in metni de ajanı yönlendirebilir.
4. **İnceleme çıktısı paketin metnini taşımaz.** Çıktıda yalnız yapı vardır: yollar, boyutlar,
   özetler (hash), bileşen türleri ve bulgu kodları. Paketin açıklaması ya da gövdesi çıktıya
   girmez; çıktıyı bir ajan okuduğunda paketin içindeki yönergeler ona ulaşmaz.
5. **Sabitlenmiş içerik (hedef).** İçe aktarılan öğe, incelenen klasörün özetiyle kaydedilir.
   İncelenen ile içe aktarılan aynı değilse içe aktarma durur. Dal, etiket ya da "en son sürüm"
   bir sabitleme değildir.
6. **Güncelleme yeni bir içe aktarmadır (hedef).** Otomatik güncelleme yoktur. Yeni sürüm yeniden
   incelenir; eklenen dosyalar ve yeni kod taşıyan bileşenler ayrıca gösterilir.
7. **Kod taşıyan bileşen varsayılan kapalıdır (hedef).** Kanca, MCP sunucusu ve betik içeren
   paketlerde bu bileşenler kendiliğinden etkinleşmez; her biri tam komutu gösterilerek ayrı ayrı
   açılır.
8. **Geri alınabilir (hedef).** İçe aktarılan öğe kaldırılabilir; kaldırma yalnız o öğenin
   değişmemiş dosyalarını siler, kullanıcının değiştirdiği dosyayı bırakır.

Bu kurallar bir yalıtım katmanı değildir. İçe aktarılmış bir skill, onu çalıştıran istemcinin
izinleriyle çalışır; istemci tarafındaki izin ve korumalı alan ayarları için
[DIS-ICERIK-GUVENLIGI.md](DIS-ICERIK-GUVENLIGI.md) belgesine bakın.

## İnceleme adımı

```sh
python3 beyin.py skill-import --source "/tam/yol/indirilen-klasor" --plan
```

Windows'ta `python3` yerine `py -3`. `--name` verilirse inceleme o adla yapılır. Komut terminalde kısa
bir özet, `--json` ile tam raporu yazar; kasaya, durum klasörüne ve kaynak klasöre hiçbir şey yazmaz.

| Alan | İçerik |
| --- | --- |
| `id` | İçe aktarılırsa alacağı ad ve bu adın kasada dolu olup olmadığı |
| `layout` | Tanınan düzen: tek skill klasörü (`single_skill`) ya da tanınmayan (`unknown`) |
| `tree_sha256` | Klasörün tamamının özeti; içe aktarma kaydında kullanılacak değer. Tarama kesildiyse ya da klasör bugünkü içe aktarmanın özetleyemeyeceği bir öğe taşıyorsa (sembolik bağ, okunamayan dosya) `null` |
| `files` | Her dosyanın göreli yolu, boyutu, özeti ve çalıştırılabilir olup olmadığı |
| `components` | Paketin taşıdıkları: skill, betik, kanca tanımı, MCP tanımı, ajan tanımı; her birinde kod çalıştırıp çalıştırmadığı |
| `writes` | İçe aktarma olursa kasada yazılacak yollar (üç skill kökündeki klasör ve geçici kopya alanı) |
| `part` | İçe aktarılırsa oluşacak parça: kimliği (`external/<ad>`), türü (`external`) ve yolları ([PARTS.md](PARTS.md)) |
| `findings` | Bulgu kodları ve ilgili yollar |
| `totals` | Okunan dosya sayısı, toplam bayt ve taramanın sınıra takılmadan bitip bitmediği |
| `importable` | Bugünkü içe aktarmanın bu klasörü kabul edip etmeyeceği; tarama kesildiyse ve başka bir ret nedeni yoksa `null` |

Bulgu kodları:

| Kod | Anlamı |
| --- | --- |
| `symlink` | Klasörde sembolik bağ var; içe aktarma reddeder |
| `missing_skill_md` | Kökte `SKILL.md` yok; içe aktarma reddeder |
| `invalid_name` | Ad içe aktarmanın kabul etmediği biçimde; içe aktarma reddeder |
| `name_taken` | Aynı adla bir skill kasada var |
| `frontmatter` | `SKILL.md` başlığı yok ya da `name` ve `description` alanları eksik |
| `executable` | Çalıştırılabilir dosya ya da betik uzantılı dosya |
| `hook_definition` | Kanca tanımı taşıyan dosya |
| `mcp_definition` | MCP sunucusu tanımı taşıyan dosya |
| `agent_definition` | Ajan tanımı taşıyan dosya |
| `vcs_directory` | Sürüm denetimi klasörü (`.git` gibi) pakete dahil |
| `env_file` | Ortam dosyası (`.env` gibi) pakete dahil; içeriği yorumlanmaz, yalnız özeti alınır |
| `large_file` | Tek dosya boyut eşiğini (1 MiB) aşıyor |
| `large_tree` | Öğe sayısı (2000), toplam boyut (64 MiB) ya da klasör derinliği (24) eşiği aşıyor; tarama orada kesilir |
| `odd_path` | Yolda ya da adda denetim karakteri ya da alışılmadık uzunluk var; çıktıda kaçışlanır ve kısaltılır |
| `unreadable` | Okunamayan dosya ya da klasör, ya da normal dosya olmayan öğe (adlandırılmış boru gibi); içe aktarma başarısız olur |

Kanca, MCP ve ajan tanımları dosyanın yerinden, adından ya da JSON ve YAML dosyalarının üst düzey
anahtarlarından tanınır; bu tanıma eksik kalabilir.

`importable` yalnız bugünkü içe aktarmanın davranışını söyler; bir öneri değildir.

## Hangi öğe nasıl girer

| Öğe | Bugün | Hedef |
| --- | --- | --- |
| Tek skill klasörü (`SKILL.md` ve yanındaki dosyalar) | `skill-import` ile kopyalanır | İnceleme, sabitleme, köken kaydı, kaldırma |
| Birden çok skill taşıyan paket | Her skill klasörü ayrı ayrı | Paket düzenini tanıyıp skill'leri tek tek sunma |
| Ajan tanımı (Markdown) | Yol yok | Yalnız metin dosyası olarak, kapalı başlayarak |
| Kanca ya da MCP taşıyan paket | Yol yok | Kod taşıyan bileşenler içe aktarılmaz; listelenir. Etkinleştirme ayrı ve açık bir adımdır |
| Ağdan indirme | Çekirdekte yok | İsteğe bağlı ek pakette; indirilen klasör yine bu incelemeden geçer |

## Yol haritası

1. İnceleme adımı (`--plan`) ve bu belge (bu dilim).
2. Sabitleme ve köken kaydı: `--expect-sha256`, içe aktarılanın kaynağı ve özetiyle kaydı.
3. Dış parçaların listelenmesi, kapatılması ve kaldırılması.
4. Yaygın paket düzenlerinin tanınması (çok skill'li paketler); kod taşıyan bileşenler listelenir, içe aktarılmaz.
5. Ajan tanımları.
6. Kanca taşıyan paketler: varsayılan kapalı, bileşen başına açık onay.
7. İsteğe bağlı indirme paketi (`extras/`): sabit commit ya da özetle indirir, incelemeye verir.
