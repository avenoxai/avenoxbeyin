# SONUC: 3.35.0 için #2056 ile #2066 arası

Dal: `claude/pr-review-2056-2066-93c7e2`, taban `maint/taban-20261225d` (c9896e4f). Önce `claude/release-3-36-0-review-3qehqn` birleştirildi (#2031 #2044 #2049 #2050 #2051 #2052 #2054 #2055); onun sonuç dosyası `a1128fb7` içinde.
Katkıcı commit'leri olduğu gibi. **#2059 `patches/2059.patch` olmadan yayımlanmamalı:** 18000 yazan bilgiye 18.500 yazılınca kayıt sessizce 18.5 oluyor.

| PR | Karar | Bizim eklediğimiz |
| --- | --- | --- |
| #2056 adres/adresi | düzeltmeyle al | "olması", "elması", "kurusu", "başkası" ilgisiz not getirmiyor (commit c46467a0); kapsam sayımı (yama) |
| #2057 18500 / 18.500 | düzeltmeyle al | "2000 yılı", "2000 model" fiyat sayılmıyor (yama) |
| #2058 açılışta görev satırı | düzeltmeyle al | sır maskesi, yinelenen başlık, tarih olmayan son tarih (yama) |
| #2059 ana sayfada yanlış sayı | düzeltmeyle al | binlik yazım 18.5 olmuyor (yama, zorunlu) |
| #2060 25.12.2026 | düzeltmeyle al | öndeki noktalı tarih arkadakini gizlemiyor; ileri günlü başlık en yeni girdi değil (yama) |
| #2061 Uzaktan Kontrol düzeltmesi | al | yok |
| #2062 blok bağlantısı | kapalı | aynısı #1877 ile 3.34.0'da; katkıcı da aynı sonuca varıp kendisi kapattı |
| #2063 Jev süresi | al | yok |
| #2064 "Mustafa'nın" | al | yok |
| #2066 kod içindeki kapsam etiketi | düzeltmeyle al | `- ` ile aynı satırda açılan kod bloğu (yama) |

Birleştirmede iki çakışma elle çözüldü: `second_stems` içinde #2049 ile #2057, `COMPANION-PARITY.md` içinde #2060. PR'lar bir issue'ya bağlı değil, bu yüzden `replies/issue-*.md` yok.

## Sayılar
Arama: uydurma 222 not, 4.279 farklı Türkçe istem, kancanın kullandığı sıkı arama. Yamalı ağaç da dal ile aynı sonucu verdi.

| İstem | Önce | Sonra |
| --- | --- | --- |
| s/ş ile biten sözcüğün öbür çekimi (900): doğru / sessiz | 528 / 372 | 864 / 36 |
| noktasız sorulan sayı (100): doğru / sessiz | 20 / 80 | 100 / 0 |
| "Ad'ın ..." o konuda notu olmayan kişi (592): başkasının notu | 136 | 56 |
| "Ad'ın ..." notu olan kişi (192): doğru / fazladan not | 192 / 344 | 192 / 96 |
| benzeyen başka sözcük tuzağı (480): yanlış not | 18 | 42 |
| cevabı kasada olmayan (400) ve sıradan soru (800) | aynı | aynı |

Doğru notunu kaybeden istem yok. Tuzaktaki artış "garaj sırası" sorusuna "sıras" yazan not gibi, bizim uydurduğumuz sözcüklerden; bilinen gerçek örnekler düzeltildi.
İstem başına süre: ortanca 18,1 ms yerine 17,6 ms, yani fark yok. 97.000 karakterlik sayı yapıştırmasında kapsam sayımı 0,03 yerine 0,8 saniye sürüyordu, `2056.patch` ile 0,08.
#2058, on sıradan gün, yedi görev: günde ortalama 110 karakter (0 ile 213 arası), yamayla 102. Günü gelmiş görev yoksa 0.
#2060: 20.000 rastgele dosyada kaybolan ya da çiftlenen satır yok.

## Left for the maintainer
`template/.claude/scripts` altındaki düzeltmeler bu oturumda onay penceresi açtı, bu yüzden yama metni olarak duruyor. Hepsi dalın ucuna birlikte ya da tek tek `git apply patches/*.patch` ile uygulanıyor.
Yamalar dalda uygulanmadı; geçici bir kopyada denendi: her yamanın testi yamasız düşüyor, yamayla geçiyor. Bağımsız deneme ilk hallerinde üç kusur buldu, üçü de giderildi ve testlendi.
- `patches/2056.patch`, `2057.patch`, `2058.patch`, `2059.patch`, `2060.patch`, `2066.patch`: neden ve denenmeyen, her dosyanın ilk üç satırında.
- `replies/` metinleri yamaların alındığını varsayıyor. Alınmayan yama varsa o cümle çıkmalı.

## Bilerek bırakılanlar
- #2066: etiketini maddenin başında ters tırnakla yazmış kullanıcının kuralı artık her projede görünür. `Kurallar.md` şablonu etiketi ters tırnak içinde gösterdiği için olabilir; karar sahibinin.
- #2060: `- 15.01.2027: son ödeme günü` satırı, ISO tarihte olduğu gibi en yeni kayıt sayılır ve güncel satırı arşive itebilir.
- #2061: Uzaktan Kontrol oturumunu `claude -p` sürdürürse ilk mesaj yanlışlıkla sayılabilir (en fazla bir hatırlatma).
- #2064: "doğum günü" gibi iki ortak sözcüklü konularda başkasının notu yine gelebilir. #2059: ondalık duran bilgiye yazılan 4.500, tabandaki gibi 4.5 olur.

## Sürüm notu cümleleri
- "Depo adresi" diye sorunca "depo adres" yazan not da bulunuyor; sipariş, servis, maaş gibi sözcüklerde de öyle.
- 18500 diye sorduğunuz tutar notta 18.500 yazıyorsa bulunuyor.
- "Mustafa'nın randevusu" sorusu artık çoğu zaman başka birinin notunu getirmiyor.
- Oturum açılışı günü gelen görevin adını, son tarihini ve sonraki adımını söylüyor.
- 25.12.2026 biçimindeki tarihler açılışta, sıkıştırmada ve `triage` içinde okunuyor.
- Ana sayfada yanlış yazılan bir sayı öteki bilgileri bekletmiyor, hangi bilginin yanlış olduğu söyleniyor.
- Telefondan yazdığınız düzeltmeler de hatırlanıyor. Kural içinde örnek verilen kapsam etiketi kuralı gizlemiyor.

## Bakılmayanlar
Bütün takım koşturulmadı (bakımcı birleşik ağaçta koşacak); yalnız ilgili test dosyaları, Linux ve Python 3.13. Windows, macOS, gerçek kasa ve gerçek Uzaktan Kontrol oturumu denenmedi.
#2069 ile #2109 arasında sonradan açılan 21 PR'a (@bakiabaci) bakılmadı.
