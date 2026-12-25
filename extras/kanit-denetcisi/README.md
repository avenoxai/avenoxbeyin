# Kanıt denetçisi (isteğe bağlı paket)

`Kurallar.md`'deki bazı kurallar bir işin **yanlış yapılmasını** önler: "sistem ayarını değiştirmeden önce yedek al",
"maili göndermeden önce taslağı göster". Bunların tetiği bir araç çağrısıdır; #1551'deki PreToolUse
önerisi bu türü hedefler. Başka kurallar ise bir işin **hiç yapılmamasını** önler: "mail sorulunca üç
kutuya da bak". Unutulan iş bir araç çağrısı üretmez, bu yüzden PreToolUse onu göremez. Yazılı kural
da açılış bütçesinde kırpılabilir (#1318, #1557).

Bu paket ikinci tür için bir Stop kancasıdır. Bir kural bir istek türünü (niyet) bir kanıt kaydına
bağlar. İşi yapan araç bitince `kaydet` ile kanıt bırakır. Tur biterken kanca son kullanıcı isteğine
ve ajan çalışırken yazılan mesajlara bakar; biri bir niyete uyuyorsa ve ondan sonra yazılmış kanıt
yoksa bunu sayar. İsterseniz turu bir kez geri çevirir.

Kanca araç adlarına bakmaz, yalnız kanıt kaydına bakar. Bir işi yapmanın birden çok yolu varsa
(MCP aracı, kabuk komutu, betik) hepsi aynı kanıtı bırakır; denetçi yolu bilmek zorunda kalmaz.

## Ne yapar, ne yapmaz

- **Okur:** Stop olayının verdiği oturum dökümü (yalnız son 8 MB), kural dosyası, kanıt kayıtları.
- **Yazar:** yalnız `--durum` klasörüne iki dosya: `kanitlar.jsonl` (kanıt adı, zaman, parça durumları)
  ve `olaylar.jsonl` (kural adı, oturum kimliği, sonuç). İstek ve yanıt metni hiçbir kayda girmez.
  Klasörü kasanın dışında, makineye özel durum klasöründe tutun.
- **Ağ, model çağrısı, bağımlılık yok.** Python 3.11+ standart kütüphanesi.
- **Kendi arızası turu durdurmaz:** bozuk kural dosyası, okunamayan döküm ya da bozuk girdi `{}` döner
  ve stderr'e tek satır yazar.
- **Sınır:** kanıt kayıtları oturuma bağlanmaz, zamana bağlanır. Aynı anda iki oturum açıksa birinin
  kanıtı ötekinin isteğini karşılayabilir. Ölçüm ve hatırlatma için yeterli, güvenlik sınırı değildir.
- **Sınır:** niyet düzenli ifadeyle tanınır. Kaçan ve fazla eşleşen istekler olur; bu yüzden varsayılan
  mod `rapor`dur.

## Modlar

| Mod | Eksik kanıtta |
| --- | --- |
| `rapor` (varsayılan) | Turu durdurmaz; `olaylar.jsonl`'a `eksik` yazar. Önce bununla ölçün. |
| `engelle` | Turu bir kez geri çevirir (`decision: block`). Claude Code ikinci Stop'ta `stop_hook_active` verir; kanca o turda tekrar engellemez. |

Kanıt parçalı olabilir (`--parca Gmail=tamam --parca Outlook=hata`). Hatalı bir parça varsa ve yanıt
o parçanın adını anmıyorsa sonuç `bildirilmedi` olur: araç çalışmış ama ajan "yeni mail yok" deyip
erişilemeyen kutuyu söylememiştir.

## Kurulum (Claude Code)

1. Kural dosyası yazın; örnek: `ornek-kurallar.json`. Alanlar: `ad`, `niyet` (desen listesi), `haric`
   (niyeti iptal eden desenler), `kanit` (kanıt adı), `mod`, `mesaj` (engelde ajana gösterilen metin).
2. İşi yapan aracınız ya da skill'iniz bitince kanıt bıraksın:

   ```bash
   python3 extras/kanit-denetcisi/kanit.py kaydet --durum ~/.local/state/kanit \
     --ad posta-kontrol --parca Gmail=tamam --parca Outlook=hata
   ```

3. Kancayı `.claude/settings.local.json`'a ekleyin (Beyin'in kendi Stop kancasının yanına; onu
   değiştirmez):

   ```json
   {"hooks": {"Stop": [{"hooks": [{"type": "command", "timeout": 5,
     "command": "python3 \"/tam/yol/extras/kanit-denetcisi/kanit.py\" stop --durum \"/home/kullanici/.local/state/kanit\" --kurallar \"/tam/yol/kurallar.json\""}]}]}}
   ```

4. Bir süre `rapor` modunda kullanın, sonra sayıma bakın:

   ```bash
   python3 extras/kanit-denetcisi/kanit.py rapor --durum ~/.local/state/kanit
   ```

   `istek` niyete uyan tur sayısı, `tamam` kanıtlı, `eksik` kanıtsız, `bildirilmedi` hatalı parçası
   yanıtta anılmayan turlardır. Yanlış eşleşmeleri `haric` ile ayıklayın; ancak sayım iyi görünürse
   kuralı `engelle`ye alın.

## Kaldırma

Kanca satırını `settings.local.json`'dan silin, `--durum` klasörünü silin. Kasada iz kalmaz.
