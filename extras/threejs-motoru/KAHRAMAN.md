# Kahraman önce: döner tabla

Sahnede bir karakter, bir araç ya da tek bir kahraman nesne varsa onu sahneden önce, boş bir döner
tablada kur. Sahnenin ışığı, sisi ve post'u kusurları saklar; tablada saklayamaz.

Neden: denemelerimizde karakterli sahnede eller ve kollar ilk turda yanlış çıktı. Uzak kol hedefine
gövdenin içinden geçerek uzanıyordu, el tuttuğu nesneye değmiyordu, tutulan nesne yüzü kapatıyordu.
Hepsi sahne bittikten sonra ayrı bir düzeltme turunda bulundu ve kollar baştan kuruldu. Kahramanı
önce sabit açılardan görmek bu turu öne alır.

## Döner tabla kipi

Şablonun `motor.js`'i `motorKur({ ..., kahraman })` ile verilen nesneyi tek başına gösterir:

| Adres | Ne gösterir |
|---|---|
| `?masa=1` | Nötr gri fon, yumuşak gök dolgusu ve tek anahtar ışık; tabla yavaş döner |
| `?masa=1&aci=on` | Önden |
| `?masa=1&aci=yan` | Yandan |
| `?masa=1&aci=arka` | Arkadan |
| `?masa=1&aci=ust` | Üstten |
| `?masa=1&aci=ceyrek` | Çeyrek açı, hafif yukarıdan |
| `?masa=1&aci=on&yakin=1` | Yakın plan; `motorKur({ ..., yakinHedef })` ile verilen noktaya (el, bilek) |

`?t=` burada da geçerli: pozu donmuş anda gör. Beş açıyı tek seferde almak için her açı için bir
`bak.mjs` çağrısı:

```text
node <skill>/arac/bak.mjs . --sorgu "?masa=1&aci=on" --t 0,2,4 --cikti ekran/masa-on
node <skill>/arac/bak.mjs . --sorgu "?masa=1&aci=yan" --t 0,2,4 --cikti ekran/masa-yan
```

Kahraman tablada geçmeden sahneye koyma. Sahneye koyduktan sonra da hero kadrajda yakın plan bak.

## Karakter kontrol listesi

Her pozda ve poz geçişlerinde, önden ve yandan:

- Kollar omuzdan ele kesintisiz okunuyor mu? Omuz gövdenin doğru yerinde mi, dirsek doğru yöne mi bükülüyor?
- El tuttuğu nesneyi gerçekten tutuyor mu? Parmaklar nesneye değiyor mu, nesne elden kopuk mu süzülüyor?
- Hiçbir uzuv gövdenin ya da tutulan nesnenin içinden geçmiyor mu? Bunu yalnız bir açıdan bakarak
  söyleme; içinden geçen uzuv önden görünmez, yandan görünür.
- Poz yüzü kapatıyor mu? Ağız, burun ve gözler hero kadrajda açık mı?
- İki el ayrı siluet veriyor mu, yoksa tek bir topak gibi mi okunuyor?
- Poz geçişlerinde zıplama var mı? Geçişi 0,1 sn adımlı `?t=` dizisiyle tara (`--t 6,6.1,6.2,...`).
- Uzuv boyu her anda yetiyor mu, yoksa el hedefe ulaşmak için uzuyor mu?

Elleri ve kolları hedeften hesaplamak (önce elin tutacağı nokta, sonra bilek, dirsek, omuz) poz poz
açı yazmaktan daha az hata verir. İstersen bir tarama kipi ekle (ör. `?kol=1`): bütün döngüyü küçük
adımlarla gezip uzvun gövdeye ya da nesneye girip girmediğini sayısal ölçsün. Ölçüm gözü tamamlar,
yerini almaz.

## Araç kontrol listesi

- Siluetten tanınıyor mu? Yalnız siyah siluet olarak bakınca hangi araç olduğu anlaşılıyor mu?
- Tekerlek yuvaları gövdeye oyulmuş mu, tekerlekler gövdenin içinde ya da havada mı?
- Camlar ve farlar var mı, yerinde mi? Gece sahnesinde farlar ışık kaynağı gibi davranıyor mu?
- Tekerlekler gidilen yola göre dönüyor mu? Dönüş hızı aracın hızıyla uyumlu mu?
- Virajda ön tekerlekler direksiyonla dönüyor mu?
- Gövde virajda dışa, frende öne yatıyor mu? Hiç yatmayan araç oyuncak gibi durur.
- Araç zemine değiyor mu, altında temas gölgesi var mı?

## Kaynak notu

Aynı dersi bağımsız olarak söyleyen bir tarif var: önce karakter, kemik koy, birkaç kez test et, sonra
sahne (André Felipe Souza, X, 5 Aralık 2026):
https://x.com/AndrFelipe45548/status/2129240613082030090
