# V2'den V3'e geçiş

Notların, günlüklerin (`daily/`), bilgi notların (`knowledge/`) ve hafıza klasörün yerinde kalır; V3
bunları kaynak olarak okur. Eski sohbetler yeniden işlenmez. Kurulum, eski arka plan özetleyicisini
ve derleyicisini devreden çıkarır, yerine V3 kancalarını yazar. V1 kasa da aynı komutla geçer.

## Geçiş adımları

Önce [yedek al](BACKUP.md). Windows'ta `python3` yerine `py -3` yaz.

1. Kasayı kullanan bütün istemcileri kapat. Kasa eşitleniyorsa öbür makinelerdekileri de kapat ve
   eşitlemenin bitmesini bekle.
2. V2 için kendin kurduğun cron, LaunchAgent veya Görev Zamanlayıcı işlerini durdur. Kurucu bunları
   görmez ve durdurmaz.
3. [Doğrulanmış paketin](../../SETUP-V3.md) klasöründe `KASA_YOLU` yerine mevcut not klasörünün tam yolunu yaz.

   ```text
   python3 scripts/install_v3.py --vault "KASA_YOLU" --plan
   ```

   `write` yazılacak, `retire` devreden çıkarılacak, `preserve` önceki hali saklanacak dosyaları
   gösterir. Plan, çalışan bir V2 işini denetlemez; o denetim kurulumda yapılır.
   `index_scope` altındaki `review` klasörleri aranır. Özel klasörleri kendin de kontrol et.
4. Hata yoksa kur. Aranmasını istemediğin her klasör adı için komuta `--index-exclude-dir "Danışanlar"` gibi bir seçenek ekle.

   ```text
   python3 scripts/install_v3.py --vault "KASA_YOLU"
   ```

5. Başarılı çıkıştan sonra not klasöründe `python3 beyin.py doctor` çalıştır. [İstemci izinlerini incele](../../README.md#istemciler).

Geri dönmek için kurucuyu `--uninstall` ile çalıştır: V2 dosyaların, ayarların ve değiştirdiğin
çalıştırıcılar geri gelir. Yeni notların, makbuzların (`receipts/`) ve kasa dışındaki yerel durum
klasörü silinmez. Kasayı birden çok makinede kullanıyorsan [MULTI-MACHINE.md](MULTI-MACHINE.md)
dosyasına da bak.

## Kurulum durursa

| Mesaj | Ne yapmalı |
| --- | --- |
| `Customized legacy runner requires review <yol>` | Kurucu dosyanın bu halini tanımıyor. [Aşağıdaki](#değiştirilmiş-eski-çalıştırıcı) iki yoldan birini seç. |
| `legacy writer lock is active` | Bir V2 özeti sürüyor. Bitmesini bekle, yeniden çalıştır. |
| `legacy writer inflight sentinel` veya `legacy writer lock directory` | Bütün cihazlarda V2 işlerinin bittiğini kontrol et. Etkin kilidi silme. Bekleyip tekrar dene. |
| Okunamayan, bağlantı olan veya beklenmeyen bir kilit | Mesajdaki yolun iznini düzelt ya da yabancı dosyayı `.claude/scripts/.state` dışına taşı. |
| `source or legacy state changed during migration` | Kurulum bitmeden bir not veya V2 kaydı değişti. Yazan uygulamayı kapat, not klasöründe `python3 beyin.py rollback` çalıştır, sonra kurucuyu yinele. `rollback` yalnız yarım kurulumu geri alır, notların kalır. |

Kurulum sonucundaki `orphaned_legacy_state`, yarım kalmış eski V2 özetlerini listeler: o oturumun özeti
büyük olasılıkla `daily/` içine hiç yazılmadı. `stale_legacy_locks`, V2'den kalan eski ve boş kilit
klasörlerini gösterir. Kurucu ikisini de silmez.

## Değiştirilmiş eski çalıştırıcı

Kurucu `.claude/scripts/flush.py` gibi bir dosyayı tanıyamazsa durur. Dosyanın işini incele. Yollar kasaya göredir. Kullanıcı her dosya için bir yol seçsin. Seçimi ve klasör istisnalarını önce `--plan` ile dene. Plan temizse yalnız `--plan` seçeneğini çıkar.

### Emekli etmek

```text
python3 scripts/install_v3.py --vault "KASA_YOLU" --accept-customized-legacy .claude/scripts/flush.py
```

Senin sürümün kurulum kaydında saklanır; `--uninstall` onu geri getirir.

### V3'ün yanında tutmak

```text
python3 scripts/install_v3.py --vault "KASA_YOLU" --keep-customized-legacy .claude/scripts/flush.py --keep-customized-legacy .claude/hooks/session-end.sh
```

- Kurucu tutulan dosyaya ve onu çağıran kanca kaydına dokunmaz. Kaldırma ve geri alma da dokunmaz.
- Öbür V2 kancaları yine emekli edilir. `flush.py` dosyasını çağıran kanca da çalışsın istiyorsan onu
  da adıyla tut.
- Seçim kalıcıdır; sonraki `update` yeniden sormaz. `doctor` bunları `kept_legacy_runners` altında gösterir.
- Tutulan dosyanın yazdıkları senin sorumluluğundadır. Çıktısını `daily/v3/`, `knowledge/v3/` ve
  `receipts/` dışında tut.
- Tutmayı bırakmak için aynı yolu `--accept-customized-legacy` ile ver. Zaten emekli edilmiş bir
  dosyayı tutmak için önce `--uninstall` ile geri getir.

### Başka araçların kancaları

Planda ve `doctor` çıktısında `diger_hooklar` aynı olayda çalışan diğer araçları gösterir. İki hafıza aracı aynı notu iki kez getirebilir.

## Özel notlara dayanan makbuzlar

Özel (`visibility: private`) veya güvenilmeyen bir nota dayanan makbuzun özeti görünümlerde gizlenir.
Not taşınsa ya da yoluna başka bir not gelse de gizli kalır. Notun kendi `id` alanı varsa ve içeriğini
değiştirmeden `visibility: public` yaparsan eski özet yeniden görünür. Gizlilik bilgisi
`receipts/<hash>.md.private-<sıra>.json` dosyalarında durur; içlerinde not metni, özet veya yol yoktur.

- Bu dosyaları silme, makbuzlarla birlikte bütün cihazlara eşitle.
- Yedekten döndükten veya dosya aktarımı bittikten sonra `python3 beyin.py sync --full` çalıştır.
- 3.25.2 ve öncesi bu dosyaları tanımaz ve özeti yeniden gösterebilir. Aynı kasayı okuyan bütün
  cihazları güncelle.
- Herkese açık bir işin özeti yanlışlıkla gizli kaldıysa yeni bir olay kimliğiyle yeni makbuz yaz.
  Eskisi değişmez.
