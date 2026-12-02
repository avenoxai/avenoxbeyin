# Tanıma karnesi (isteğe bağlı paket)

Beyin, senin onayladığın gözlemleri (`beyin.py observation approve` ile `notes/gozlemler/` altına
yazılan notlar) işte gerçekten uyguluyor mu? Bu paket bunu bir sayıyla gösterir: "7 / 9 uygulandı"
ve kaçan iki gözlem, hangi durumda ne yapıldığıyla.

Neden: bir kuralın ya da gözlemin notta durması, ajanın ona uyduğunu göstermez. Saha ölçümünde tek
bir kasada düzenli bir kural sınavı, cevap modeli değişince uyumun 100 üzerinden 92'den 80'e
düştüğünü gösterdi; beyin içindeki hiçbir sinyal bunu yakalamadı.

## Nasıl çalışır

1. `tanima.py cases` yalnız onaylı gözlem notlarını okur ve her biri için bir vaka yazar. Reddedilen
   notlar ve onay bekleyen gözlemler vaka olmaz. Onaylı bir not yalnız sen onu açıkça dışa açtıysan
   vaka olur: notun başlığına `remote_allowed: true` eklenmiş olmalı (`beyin.py note-edit`). Gizli,
   hassas ya da güvenilmeyen not, onaydan sonra sözü değişmiş not ya da gizli anahtar içeren söz yine
   vaka olmaz. Dışarıda kalan ve okunamayan notların yalnız sayısı söylenir, adları söylenmez.
2. Ana ajan her vaka için gözlemi söylemeyen bir iş durumu yazar. `tanima.py check`, gözlemin metnini
   ya da senin alıntını içeren durumu reddeder.
3. Taze bir alt ajan her durumu gerçek bir oturumdaki gibi, kasanın kendi arama bağlamıyla cevaplar.
   Gözlemi görmez.
4. Ana ajan her cevabı gözlemle karşılaştırır, `tanima.py score` sonucu sayar. Eksik, fazla ya da
   yinelenen kararı reddeder; sayı şişmez.

## Ne okunur, nereye yazılır

- **Okunan:** yalnız `notes/gozlemler/` altındaki notlar. Bağlantı olan klasör ve not okunmaz.
- **Yazılan:** kasanın dışında, bu koşu için açılan geçici klasörde vaka, durum ve karar dosyaları.
  Vaka dosyası her zaman yeni bir dosyadır: var olan bir dosyanın üzerine yazmaz. İşletim sistemi
  dosyanın yalnız sana açık olduğunu gösteremezse (ör. erişim listesi olmayan bir USB bellek) hiç
  yazmaz. Kasanın içine yazmayı reddeder. Koşu sonunda klasör silinir.
- Gizlilik kurallarını ve dosya yazıcısını kasanın kurulu beyin dosyalarından alır; bu dosyalar
  eskiyse çalışmaz ve `beyin.py update` der.
- Model çağrısı betikte yoktur, ağa çıkmaz. Ölçümü ajanın kendisi ve bir alt ajan yapar.

## Kurulum

Bu paket çekirdek kurulumun parçası değildir. Vault klasöründe:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/tanima
```

Sonra ajanına **"tanıma karnesi"** de.

## Bilmen gerekenler

- Alt ajan desteklemeyen istemcide çalışmaz; ana oturum gözlemleri bildiği için ölçüm anlamsız olur.
- Maliyet vaka sayısıyla büyür: her vaka bir durum, bir cevap ve bir karşılaştırma demektir.
- Kararı ajan verir; bir kararı yanlış bulursan söyle, düzeltip yeniden say.
- Paket içe aktarıldıktan sonra senindir. Güncelleme onu ezmez.
