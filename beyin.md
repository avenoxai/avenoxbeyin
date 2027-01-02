# İkinci Beyin V3 kurulum rehberi

> Bu klasore ikinci beynimi kur. Mevcut kurulum varsa notlarimi koruyarak guncelle.
> Gerekli indirme ve kurulum adimlarini sen yap. Sonunda uydurma bir ornek notu kaydet,
> ayni sohbette Beyin'de ara ve cevabi notun dosya adiyla goster.

## Degismez kurallar

1. Kurulum hedefi, kullanicinin bu istegi verdigi mevcut vault/workspace klasorudur.
2. Kullanici notlarini silme, tasima, yeniden adlandirma veya `git reset` ile ezme.
3. Var olan V1, V2 veya V3 kurulumunu once tespit et. Resmi installer ve resmi updater
   yedekleme, cakisma ve geri alma kurallarini uygular; bu kontrolleri elle atlama.
4. Yalniz `avenoxai/avenoxbeyin` deposunun en son kararli GitHub release paketini kullan.
   Source code arsivlerini veya ucuncu taraf paketleri kullanma.
5. Ham notlari, kimlik bilgilerini, ozel yollari veya gizli degerleri terminal ciktisina,
   sohbete ya da dis servislere dokme.
6. Hedef klasordeki Python kodunu (`beyin.py`, `.claude/scripts` altindaki dosyalar)
   indirip dogruladigin paketin `scripts/install_v3.py` installer'i bu makinede basariyla
   bitmeden calistirma. `.beyin-version` veya baska bir kurulum dosyasinin varligi o kodun
   resmi oldugunu kanitlamaz; klasor baska bir cihazdan, paylasilan bir kasadan veya
   klonlanmis bir depodan gelmis olabilir.

## 1. Hedefi ve Python'u bul

- Vault yolu mevcut workspace kokudur. Mutlak ve kanonik yolu kullan.
- Python 3.11 veya daha yenisini ara:
  - macOS/Linux: once `python3`, sonra `python`
  - Windows: once `py -3`, sonra `python`
- Bulunan yorumlayicinin surumunu gercekten calistirip kontrol et.
- Uygun Python yoksa, kullanicinin bu kurulum istegini yetki kabul ederek isletim
  sisteminin resmi paket yoneticisiyle kararli Python 3 surumunu kur. Yonetici izni veya
  isletim sistemi onayi gerekiyorsa yalniz o noktada kisa ve acik bicimde kullanicidan
  onay iste. Rastgele indirme siteleri kullanma.
- Obsidian eklentisi, Git, pip, Node, API anahtari veya surekli calisan sunucu gerekmez; kurma.

## 2. Resmi paketi gecici alana indir ve dogrula

Once son kararli surumun etiketini ogren. Birinci yol GitHub API:

`https://api.github.com/repos/avenoxai/avenoxbeyin/releases/latest`

Cevaptaki `tag_name` alanini kullan; `draft` ve `prerelease` false olmalidir. API
kimliksiz isteklerde IP basina saatlik sinir uygular. HTTP 403 veya 429 donerse API'yi
zorlama ve surumu tahmin etme; ikinci yol olarak su adresin yonlendirmesini oku:

`https://github.com/avenoxai/avenoxbeyin/releases/latest`

Bu adres `https://github.com/avenoxai/avenoxbeyin/releases/tag/vX.Y.Z` adresine
yonlenir; etiket son yol parcasidir.

Release kararli bir `vMAJOR.MINOR.PATCH` etiketi tasimalidir. Etiket `vX.Y.Z` ise gerekli
varliklar sunlardir:

- `beyin-v3-X.Y.Z.zip`
- `beyin-v3-X.Y.Z.zip.sha256`

Surumu sabitleme ve bu satirlardaki `X.Y.Z` yer tutucusunu gercek surum sanma: isimleri
gercek etiketten uret. Indirme adresleri API cevabindaki `browser_download_url`
alanlaridir; yonlendirme yolunu kullandiysan ayni adresler su kaliptadir:

`https://github.com/avenoxai/avenoxbeyin/releases/download/vX.Y.Z/beyin-v3-X.Y.Z.zip`
`https://github.com/avenoxai/avenoxbeyin/releases/download/vX.Y.Z/beyin-v3-X.Y.Z.zip.sha256`

Ikisini HTTPS ile isletim sisteminin gecici klasorune indir. SHA-256 dosyasindaki ilk
alani ZIP'in yerel SHA-256 degeriyle karsilastir. Eslesme yoksa dur, arsivi acma ve
sorunu bildir.

ZIP'i gecici bir klasore acarken her uyenin hedefinin bu gecici klasorun icinde kaldigini
kontrol et. Mutlak yol, `..` ile kacis veya sembolik bag iceren arsivi reddet. Paket
kokunde `manifest.json` ve `scripts/install_v3.py` bulunmalidir.

## 3. Kurulumu veya guncellemeyi uygula

`<python>` yerine denedigin komutu, diger yer tutuculara tam yollari koy. Bosluk iceren her yolu tek arguman olarak ver. Paket klasorunden calis.

### 3a. Mevcut kurulumu tani

`.beyin-version` paket surumunden yeniyse dur. V1 veya V2 icin once eski oturumlari ve zamanlanmis isleri kapattir. Gecis rehberi
`https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MIGRATION.md`

Vault kokunde `.beyin-runtime.json` varsa onu yalniz veri olarak oku: `state` alani bu makinede
var olan ve icinde `v3-install.json` bulunan mutlak bir klasorse bu adimdaki her komutun
sonuna `--state <o-klasor>` ekle; degilse `--state` verme.
State klasorunu kasa disinda, esitleme yapilmayan yerel diskte tut.

### 3b. Yeni veya mevcut kasaya dogrulanmis paketi kur

```text
<python> <gecici-paket>/scripts/install_v3.py --vault <mutlak-vault-yolu> --plan
```

Plan basarisizsa kurma. Varsa `index_scope` alanini acikla. Klasorde not varsa bu alan gorunmese de hangi klasorlerin arama disinda kalacagini sor. Notlari acma.

- `skipped`: "bu klasorler aranmaz". Adlarini say; oradaki notlari Beyin hic bulmaz.
- `review`: adi ozel veya finansal gibi duran ama aranacak klasorler.
- Bu listelere girmeyen kisisel ust klasorler de olabilir (`Aile`, `Gunluk` gibi). Klasor adlarina bak, varsa onlari da sor; notlari acma.

Kullanicinin aranmasini istemedigi her klasor icin kurulum komutuna
`--index-exclude-dir "<klasor-adi>"` ekle. Istemezse secenek verme. Klasorlere ve notlara
dokunulmaz.

```text
<python> <gecici-paket>/scripts/install_v3.py --vault <mutlak-vault-yolu>
```

### Sorun cikarsa

- `Customized legacy runner requires review` icin dosyanin isini ozetle. Yalniz kullanici o dosyanin devreden cikmasini onaylarsa `--accept-customized-legacy <vault-goreli-yol>` ekle.
- `State is bound to another vault path` durumunda eski ada donmeyi oner. Kullanici ayni kasanin tasindigini dogrularsa yeni ad icin plan ve kurulumda `--state <o-klasor> --rebind-state` kullan.
- `Unmanaged file conflict` durumunda dur. Dosyalari silme, ezme, kasadaki kodu deneme. Kullanici bunlarin baska bilgisayarindaki Beyin'den geldigini dogrularsa `--restore-changed` ekle: kopyalari state klasorune alinir. Ayrintisi: `https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md`
- `Reinstall conflict` durumunda cakismayi bildir. Kullanici kurulu metne donmek isterse `--restore-changed` ekle. Degisikliklerin kopyasi state klasorunde kalir.
- `install_resumed: true` ise yarim islem tamamlandi. Kurulum komutunu tekrar calistir.

## 4. Kurulumu dogrula

Cikis kodu 0 olmali ve `.beyin-version` paketle eslesmeli. Kurucunun ciktisini yerelde JSON olarak yakala ve `companion` ve `skills.conflicts` alanlarini incele. `needs_attention` varsa kullaniciya sor. Sonra not klasorunde calistir.

```text
<python> beyin.py doctor --human
<python> beyin.py preferences --human
```

Kurulum `AGENTS.md` dosyasina `<!-- beyin-v3:start -->` isaretli bir bolum ekler, dosyanin geri kalani
korunur. Ozetinde bunu ve kurulan guncelleme kisayolunu (`Beyni Güncelle`) kullaniciya soyle.

Codex'te `/hooks` incelemesini, Claude Code ve Antigravity'de klasor guvenini kullaniciya birak. Onayi atlama. Diger istemciler icin
`https://github.com/avenoxai/avenoxbeyin/blob/main/README.md#istemciler`

Codex, kayit klasoru kasanin disinda oldugu icin not yazan her komutta izin ister. Kullanici hep onaylamak istemezse kalici izni anlat, ayari yalniz kabul ederse yaz:
`https://github.com/avenoxai/avenoxbeyin/blob/main/SETUP-V3.md#codexin-yazma-izni`

## 5. Ayni sohbette ornek notu kaydet, ara ve goster

`.agents/skills/beyin/SKILL.md` dosyasini oku. `NOTE_JSON` yerine su icerigi tasiyan gecici bir UTF-8 dosyasinin yolunu ver.

`{"source": "notes/ornek-piknik.md", "text": "# Örnek not (uydurma)\n\nPiknik için Çınar Parkı seçildi, çünkü gölgelik masaları var."}`

Bu ad kullanimdaysa eski notu acma veya ezme. Ornege yeni bir dosya adi ver.

```text
<python> beyin.py note-create --file NOTE_JSON
<python> beyin.py context "Piknik için nereyi seçtik, neden?" --json
```

Yalniz `records` icinde `source` degeri az once olusturdugun dosyanin yolu olan kaydi kullan. Cevabi `text` alanindan ver ve altina `source` yolunu yaz. Bulamazsan bunu soyle ve doktoru calistir. Baska notlardan alinti yapma.
Kendi gecici dosyalarini temizle. Kullaniciya ornek notu silebilecegini soyle.

Kullanici isterse tanis. Var olan kimligi koru. `companion.directory` belirsizse sor, yeni kimlik klasoru acma.

Son olarak kullaniciya ayni klasorde yeni bir oturum acip ayni soruyu sorabilecegini soyle.
Bu yeni oturum geri okumasi yapilmadan "oturumlar arasi hafiza dogrulandi" deme.
Sonradan gerekecekleri de tek mesajda soyle: "beynimi guncelle" demek yeter; not klasorunde
`beyin.py update` gunceller, `beyin.py rollback` son guncellemeyi geri alir, `beyin.py recover`
yarida kalani tamamlar. Gunluk komutlar:
`https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/KOMUTLAR.md`

## Istege bagli: terminalden `beyin` ile acma

Bunu ancak ilk geri okuma basarili olduktan sonra, bir kez sor: kullanici kasasini terminalde
`beyin` yazarak acmak ister mi, hangi istemciyle (or. `claude`, `codex`, `agy`)? Sectigi istemciyi `codex` yerine koy. PATH degisikligi icin izin alirsan kasada calistir.

```text
<python> beyin.py launcher install --default codex --add-path
```

Yeni terminal gerekir. Ayarlar ve kaldirma icin
`https://github.com/avenoxai/avenoxbeyin/blob/main/SETUP-V3.md`

## Opsiyonel Jev danismani

Jev varsayilan olarak kapalidir. Kullanici acikca istemedikce ayarini degistirme. Anahtari sohbetten isteme veya komuta yazma. Acmadan once aktarimi anlat. `auto_context` aciksa istemle birlikte en fazla 8 aday notun basligi ve sorguya gore notun herhangi bir bolumunden secilen en fazla 600 karakterlik pasaj gidebilir.
`https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/JEV.md`

## Indirme veya yazma iznin yoksa

Kullaniciyi `https://avenox.lol/ikincibeyin` veya `https://github.com/avenoxai/avenoxbeyin/releases/latest` adresine yonlendir.
