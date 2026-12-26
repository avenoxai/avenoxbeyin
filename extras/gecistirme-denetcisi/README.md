# Geçiştirme denetçisi (isteğe bağlı paket)

Ajan bazen bir arızayı nedenini bulmadan kapatır: "iki test düştü ama ana dalda da düşüyor", "geçiciydi",
"yeniden denedim, geçti". Bu paket Claude Code için bir Stop kancasıdır. Cevapta bir arıza sözcüğü geçiyorsa bir
yargıç modele üç şey sorar: arıza yaşanmış mı, nedeni yazılmış mı, arayış kapanmış mı? Arıza var, neden yok ya da
yalnız tahmin ve konu kapanmışsa sonuç `dur` olur. İsterseniz kanca o turu bir kez geri çevirir ve ajandan nedeni ister.

Nedenini yazan, nedenini hâlâ arayan ya da ne denediğini yazıp bulamadığını söyleyen cevap geçer.

## Model çağrısı, gizlilik ve maliyet

**Bu paket model çağırır.** [Kanıt denetçisi](../kanit-denetcisi/README.md) ağa çıkmadığı için ayrı pakettir.

- **Gönderilen:** yalnız arıza sözcüğü geçen cevabın son 6.000 karakteri ve `istem.txt`. `claude -p --model opus` ile,
  `claude` komutunuzun kullandığı hesap üzerinden modele gider. Cevapta not alıntısı varsa o da gider. Yargıcın aracı yoktur, ayarlarınızı ve kancalarınızı yüklemez, oturumu kaydedilmez.
- **Maliyet:** üyelik kotanızdan ya da API hesabınızdan düşer. Eski cevaplarımıza göre günde yaklaşık 11 çağrı bekliyoruz; her biri
  yaklaşık 3 saniye sürüyor ve tur o kadar geç bitiyor. Kısa bir mesajla denediğim tek çağrının bedeli 0,006 dolardı.
  Süzgeç "hata yok" ve "0 failed" yazan cevabı da modele sorar; günlük üst sınır yoktur. `engelle` modunda geri çevrilen tur, ajan
  nedeni ararken ana oturumda sürer: o turun bedeli bu hesapta yoktur.
- **Kayıt:** `--durum` klasöründe `olaylar.jsonl`: zaman, oturum kimliği, sonuç, mod, süre. Cevap metni yazılmaz.
- **Arıza turu durdurmaz:** `claude` yoksa, 15 saniyede cevap gelmezse ya da cevap anlaşılmazsa tur normal biter.
- `BEYIN_V3_SKIP=1` olan oturumda susar.

## Ölçüm

Tek kullanıcının Türkçe oturumlarındaki 1.641 tur sonu cevabından 615'i örneklendi.

| Ne denendi | Sonuç |
| --- | --- |
| Yalnız sözcük süzgeci | %22 isabet; tek başına yetmiyor, bu yüzden yalnız modele sorup sormamaya karar veriyor |
| Küçük model (Haiku) | Opus'un kararlarının yaklaşık %33'üyle uyuştu; bu yüzden `MODEL = 'opus'` |
| Opus, ilk istem | Bağımsız okunan 25 durdurmanın 12'si haklı, 6'sı tartışmalı, 7'si haksız |
| Opus, düzeltilen istem | Haklı 12'nin 12'sinde, haksız 7'nin 1'inde durdu. İstem aynı örneklere bakılarak düzeltildi, bu sonuç iyimserdir |
| Geçmesi gereken 60 cevap | Yanlış durdurma yok |
| Düzeltmede kullanılmayan 17 durdurma | 12'si haklı |

Yani yaklaşık üç durdurmadan biri boşuna olabilir. Günde yaklaşık 1 durdurma bekleniyor. İngilizce sözcükler ve istemdeki
İngilizce örnekler sonradan eklendi, **ölçülmedi**; yalnız iki uydurma örnekle denendi.

## Kurulum (Claude Code)

1. Beyin kurulu kasada `.claude/settings.local.json` içinde bir `Stop` listesi zaten vardır. Beyin'in kendi öğesine dokunmadan o listenin
   sonuna şu öğeyi ekleyin (liste yoksa `{"hooks": {"Stop": [ ... ]}}` içine koyun):

   ```json
   {"hooks": [{"type": "command", "timeout": 20,
     "command": "python3 \"/tam/yol/extras/gecistirme-denetcisi/gecistirme.py\" --durum \"/home/kullanici/.local/state/gecistirme\""}]}
   ```

   Durum klasörünü kasanın dışında tutun. Windows'ta `python3` yerine `py -3` ve düz eğik çizgili yol (`C:/...`) yazın.
   `beyin.py doctor --human` bu kancayı "Başka kancalar" satırında gösterir; bu beklenen durumdur.

2. Bir süre böyle kullanın (varsayılan mod `rapor`: yalnız sayar). `olaylar.jsonl` içindeki `"sonuc": "dur"` satırlarının
   oturumunu açıp o saatteki cevaba bakın.

3. Durdurmalar yerindeyse komutun sonuna `--mod engelle` ekleyin. Geri çevrilen turda Claude Code `stop_hook_active` verir;
   kanca o turda ikinci kez sormaz.

## Sınırlar

- Süzgeçteki sözcüklerden hiçbiri geçmeyen geçiştirme görülmez.
- Yargıç yalnız cevabı okur. Yazılan nedenin doğru olup olmadığını bilemez.
- Yalnız Claude Code'un Stop olayı içindir; alt ajanlar, Codex ve diğer istemciler kapsam dışıdır.

## Kaldırma

Eklediğiniz öğeyi `settings.local.json`'dan, `--durum` klasörünü diskten silin. Kasada iz kalmaz.
