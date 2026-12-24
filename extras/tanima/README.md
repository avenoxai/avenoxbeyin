# Tanıma karnesi (isteğe bağlı paket)

Beyin, senin onayladığın gözlemleri (`beyin.py observation approve` ile `notes/gozlemler/` altına
yazılan notlar) işte gerçekten uyguluyor mu? Bu paket bunu bir sayıyla gösterir: "4 / 9 uygulandı".
Kalan beşi için de nedenini söyler: gözlem ajana ulaştı ama uyulmadı ya da ajana hiç ulaşmadı.

Neden: bir kuralın ya da gözlemin notta durması, ajanın ona uyduğunu göstermez. Saha ölçümünde tek
bir kasada düzenli bir kural sınavı, cevap modeli değişince uyumun 100 üzerinden 92'den 80'e
düştüğünü gösterdi; beyin içindeki hiçbir sinyal bunu yakalamadı.

## Nasıl çalışır

1. `tanima.py cases` onaylı gözlem notlarını okur ve her biri için bir vaka yazar. Onayın yeter, ayrıca
   işaret gerekmez. Reddedilen notlar ve onay bekleyen gözlemler vaka olmaz. `remote_allowed: false`
   ya da `.beyin-remote.json` ile yerelde tuttuğun, gizli, hassas ya da güvenilmeyen not, onaydan
   sonra sözü değişmiş not ve gizli anahtar içeren söz de vaka olmaz. Dışarıda kalan ve okunamayan
   notların yalnız sayısı söylenir, adları söylenmez.
2. Ana ajan her vaka için gözlemi söylemeyen bir iş durumu yazar. `tanima.py check`, gözlemin metnini
   ya da senin alıntını içeren durumu reddeder.
3. `tanima.py context` her durum için kasanın kendi aramasını çalıştırır, aynı gizlilik kurallarını
   uygular ve kalan notları bir dosyaya yazar.
4. Taze bir alt ajan her durumu yalnız bu dosyayla cevaplar. Gözlemin sınandığını bilmez.
5. Ana ajan her cevabı gözlemle karşılaştırır, `tanima.py score` sonucu sayar. Bir gözlem, onayladığın
   söz ajana ulaştıysa **ve** cevap ona uyuyorsa uygulanmış sayılır. Not ulaşmadan uyan cevap ayrı yazılır:
   model onu zaten öyle yapıyordur. Eksik, fazla ya da yinelenen kararı reddeder.

## Ne okunur, nereye yazılır

- **Okunan:** `cases` yalnız `notes/gozlemler/` altındaki notları okur; bağlantı olan klasör ve not
  okunmaz. `context`, `beyin.py context --no-sync` aramasının bulduğu notları okur.
- **Alt ajana giden:** iş durumu ve süzülmüş notlar. `remote_allowed: false` işaretli, yerelde
  tutulan, hassas ya da gizli anahtar içeren not ve `daily/` oturum notları gitmez; aramanın bulup
  paketin tuttuğu notların yalnız sayısı söylenir. İşaretlemediğin bir not, içeriği kişisel olsa da
  gidebilir. Giden bir not, gitmeyen bir nota bağlantı veriyorsa o notun adı görünür.
- **Yazılan:** kasanın dışında, bu koşu için açılan geçici klasörde vaka, durum, bağlam ve
  karar dosyaları. Paketin yazdığı dosya her zaman yeni bir dosyadır: var olan bir dosyanın üzerine yazmaz. İşletim sistemi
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
- Alt ajana kasayı açmaması söylenir; bu bir talimattır, teknik bir kilit değildir. Alt ajanın istemcisi
  kendi kural dosyalarını (ör. `CLAUDE.md`) ona ayrıca verebilir.
- Paket yalnız onayladığın sözün onay notuyla ulaşıp ulaşmadığına bakar. Aynı bilgi başka bir nottan geldiyse gözlem yine
  "ulaşmadı" sayılır.
- Arama `beyin.py context` komutudur. Oturum açılışı ve her mesajdaki otomatik bağlam ayrıca ölçülmez.
- Maliyet vaka sayısıyla büyür: her vaka bir durum, bir alt ajan ve bir karşılaştırma demektir.
- Kendi gizli anahtar listen (`secret-patterns.txt`) her bilgisayarın state klasöründedir. Kasa başka bir
  bilgisayardan geldiyse yalnız bu bilgisayardaki liste uygulanır.
- Kararı ajan verir; bir kararı yanlış bulursan söyle, düzeltip yeniden say.
- Paket içe aktarıldıktan sonra senindir. Güncelleme onu ezmez.
