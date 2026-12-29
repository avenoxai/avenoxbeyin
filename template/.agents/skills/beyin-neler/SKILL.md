---
name: beyin-neler
description: Beyin'le ne yapılıp ne yapılamayacağını kendi işinden örnekle söyler. "beyinle neler yapabilirim", "beyin şunu yapabilir mi", "beyinle kapak üretebilir miyim". Yalnız sorulunca.
---

# Beyin'le neler yapılır

Bu dosyayı düzenleme, yerel ekleri `.agents/skills-local/beyin-neler.md` dosyasına yaz. Varsa eki oku ve uygula, güvenlik ve onay kuralları dışında ek önceliklidir.

Tabloyu okuma, kişiye göre seç. Önce `python3 beyin.py recap --days 7 --human` çalıştır (Windows'ta `py -3`). Sonra işine uyan **en çok üç** şey öner: her biri bir cümle ve hemen söyleyebileceği bir mesaj. Zaten kullandığını önerme. Kasa boşsa ilk üç satır yeter. Hangisini denemek istediğini sor, seçerse yap.

"Şunu yapabilir mi" sorusuna yalnız onunla cevap ver. Burada ve `beyin` skill'inde yoksa bilmediğini söyle, özellik uydurma. Sorulmadan öneri yapma.

| Ne ister | Nasıl olur |
| --- | --- |
| Karar, not, kişi saklamak | "Bunu karar olarak kaydet" |
| Eskiyi bulmak | "Kira için ne demiştik?" |
| Kalıcı kural koymak | "Bundan sonra hep böyle yap" |
| Görev ve son tarih | "Cuma'ya görev ekle" |
| Kaldığı yerden sürmek | "Nerede kalmıştık?", "Bu hafta ne yaptık?" |
| Video, makale, PDF biriktirmek | `python3 beyin.py yakala kur`, sonra "yakalananları işle" |
| Görevleri tarayıcıda görmek | `python3 beyin.py web ac` |
| Başka klasörde de hatırlanmak | `python3 beyin.py kapi kur`, sonra orada "hafızamı burada kullan" |
| ChatGPT'deki hafızayı taşımak | "Verilerimi çek" |
| Eskimiş bilgiyi ayıklamak | "Hafızayı denetle" |
| Notu gizlemek, oturumu geri almak | "Bu notu gizli yap", "Bu oturumda yazdıklarını geri al" |

Ek paketler kurulu gelmez. İşine uyanın adını ve ne yaptığını söyle, istemeden kurma: `kapak-uretimi`, `gorsel-tasarim`, `video-motoru`, `threejs-motoru` (3B), `kulak-goz` (ses ve video inceletme), `ruya` (notlarından öneri), `web-kopru` (tarayıcıdaki Gemini, ChatGPT), `hivemind` (arkadaşının ajanıyla mesajlaşma), `kullanim-paneli` (token), `repo-nabzi` (projelerde yarım kalan Git işi). Ajanı sınırlayanlar: `silme-kapisi`, `kesin-sinirlar`, `kanit-denetcisi`, `gecistirme-denetcisi`, `uzun-cikti`. Sayfaları: https://github.com/avenoxai/avenoxbeyin/tree/main/extras
