# Avenox Ikinci Beyin V3: ajan kurulum rehberi

Bu dosya, kullanicinin su istegini yerine getirmek icin kanonik kurulum tarifidir:

> Bu klasore ikinci beynimi kur. Mevcut kurulum varsa notlarimi koruyarak guncelle.
> Gerekli indirme ve kurulum adimlarini sen yap. Sonunda uydurma bir ornek notu kaydet,
> ayni sohbette Beyin'de ara ve cevabi notun dosya adiyla goster.

Kullanici ZIP indirmek, arsiv acmak veya kurulum komutu aramak zorunda degildir. Bunlari
ajan yapar. Yalnizca istemcinin gosterdigi normal klasor, workspace veya hook guven
incelemesi kullaniciya aittir.

## Degismez kurallar

1. Kurulum hedefi, kullanicinin bu istegi verdigi mevcut vault/workspace klasorudur.
2. Kullanici notlarini silme, tasima, yeniden adlandirma veya `git reset` ile ezme.
3. Var olan V1, V2 veya V3 kurulumunu once tespit et. Resmi installer ve resmi updater
   yedekleme, cakisma ve geri alma kurallarini uygular; bu kontrolleri elle atlama.
4. Yalniz `avenoxai/avenoxbeyin` deposunun en son kararli GitHub release paketini kullan.
   Source code arsivlerini veya ucuncu taraf paketleri kullanma.
5. Ham notlari, kimlik bilgilerini, ozel yollari veya gizli degerleri terminal ciktisina,
   sohbete ya da dis servislere dokme.
6. Kurulum tamamlanmadan basarili deme. Installer ya da updater cikis kodunu, surum
   damgasini ve `beyin.py doctor` sonucunu kontrol et. Installer ciktisindaki `companion`
   ve `skills.conflicts` alanlarini da oku; `needs_attention` gorursen ilgili adimi
   kullaniciya sormadan tamamlama.
7. Hedef klasordeki Python kodunu (`beyin.py`, `.claude/scripts` altindaki dosyalar)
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

Obsidian notlari acmak icindir; kurulum sirasinda Obsidian eklentisi gerekmez. Git, pip,
Node, Mem0, API anahtari veya surekli calisan sunucu gerekmez.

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

Kurulum da guncelleme de 2. adimda indirip dogruladigin paketin installer'iyla yapilir.
Hedef klasordeki `beyin.py` ve `.claude/scripts` dosyalari bu adimda calistirilmaz (kural 7).

### Once plan ve soru

Klasorde not varsa kurulumdan once her zaman plani al. Bu komut hicbir sey degistirmez:

```text
<python> <gecici-paket>/scripts/install_v3.py --vault <mutlak-vault-yolu> --plan
```

Vault kokunde `.beyin-runtime.json` varsa onu yalniz veri olarak oku: `state` alani bu makinede
var olan ve icinde `v3-install.json` bulunan mutlak bir klasorse bu adimdaki her komutun
sonuna `--state <o-klasor>` ekle; degilse `--state` verme.

Plan ciktisindaki `index_scope` alanini kullaniciya kisaca anlat ve kurmadan once sor. Alan
yoksa `skipped` ve `review` bostur; ucuncu maddeye yine bak:

- `skipped`: "bu klasorler aranmaz". Adlarini say; oradaki notlari Beyin hic bulmaz.
- `review`: adi ozel veya finansal gibi duran ama aranacak klasorler.
- Bu listelere girmeyen kisisel ust klasorler de olabilir (`Aile`, `Gunluk` gibi). Klasor adlarina bak, varsa onlari da sor; notlari acma.

Kullanicinin aranmasini istemedigi her klasor icin kurulum komutuna
`--index-exclude-dir "<klasor-adi>"` ekle. Istemezse secenek verme. Klasorlere ve notlara
dokunulmaz.

Sonra vault kokundeki `.beyin-version` dosyasina bak; bu dosya yalniz hangi yolu
izleyecegini soyler.

### 3a. `.beyin-version` yoksa, V1 veya V2 varsa

Plan hata vermediyse ve soru yanitlandiysa ayni komutu `--plan` olmadan calistir:

```text
<python> <gecici-paket>/scripts/install_v3.py --vault <mutlak-vault-yolu>
```

V1/V2 kurulumunda plan nelerin emekli edilecegini de gosterir. Kullanici eski bir runner'i
elle degistirmisse installer `Customized legacy runner requires review <yol>` mesajiyla 1
cikis kodu dondurur. O dosyayi silme veya ezme; icerigini kisaca ozetle, kullanicinin acik
onayini al ve ancak o zaman tek dosya icin `--accept-customized-legacy <vault-goreli-yol>`
kullan. Toplu gecis yoktur. Ayrintilar:
`https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MIGRATION.md`

### 3b. `.beyin-version` zaten `3.` ile basliyorsa: ayni installer, once plan

```text
<python> <gecici-paket>/scripts/install_v3.py --vault <mutlak-vault-yolu> --plan
```

`.beyin-version` paketteki surumden yeniyse dur ve kullaniciya bildir; eski paketle uzerine
kurma. Plan hata vermezse:

```text
<python> <gecici-paket>/scripts/install_v3.py --vault <mutlak-vault-yolu>
```

Sonuc `installed` ise vault paket surumune gecmistir; degismeyen dosyalar ayni kalir.

- `State is bound to another vault path` ya da kasanin tasindigini soyleyen baska bir hata:
  klasorun adi degismis ya da tasinmistir. En kolayi klasore eski adini geri vermektir;
  kullaniciya bunu oner. Yeni ad kalacaksa iki komutun sonuna, `--state <o-klasor>`
  yaninda, `--rebind-state` de ekle.
- `Unmanaged file conflict`: bu vault'un V3 dosyalari bu makinede kurulmamistir (baska bir
  cihazdan, paylasilan bir kasadan veya klondan gelmistir) ya da kurulumdan sonra
  degistirilmistir. Dosyalari ezme veya silme ve vault'taki `beyin.py`'yi de deneme; listeyi
  kullaniciya kisaca bildir ve nasil devam edecegini sor. Kullanicinin baska makineden
  esitledigi kendi vault'u icin yol
  `https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/MULTI-MACHINE.md` icindedir.

### Her iki yol icin gecerli

Yeni kurulumda state macOS, Linux veya Windows icin uygun yerel uygulama verisi dizinine,
vault disina yazilir. State'i iCloud, OneDrive, Dropbox veya vault icine tasima.

Yonetilen bir dosya elle degistirilmisse installer
`Reinstall conflict: managed file changed <yol>` hatasi verip 1 cikis kodu dondurur.
Kullanici dosyasini ezme; cakisan dosyayi ve nedenini kisaca bildir. Kullanici kurulu metne
donmeyi kabul ederse komuta `--restore-changed` ekle: onun halinin kopyasi state klasorunde
kalir. Yarim kalan resmi V3
islemini paketin installer'i tamamlar: komut `install_resumed` alaniyla donerse ayni komutu
bir kez daha calistir. Kendi curl, kopyalama veya `git pull` zincirinle kurulu bir vault'u
guncelleme.

## 4. Kurulumu dogrula

Vault kokunde su kontrolleri yap:

```text
<python> beyin.py doctor --human
<python> beyin.py preferences --human
```

Ek olarak `.beyin-version`, `.agents/skills/beyin/SKILL.md`,
`.agents/skills/beyin-doktor/SKILL.md`, `.agents/skills/beyin-guncelle/SKILL.md`,
`.agents/skills/beyin-kontrol/SKILL.md` ve `.agents/skills/veri-cek/SKILL.md` dosyalarinin
varligini kontrol et. Kurulumdan sonra gecici ZIP ve acma klasorunu sil; kullanici notlarina dokunma. Kurulum vault kokundeki `AGENTS.md` dosyasina
`<!-- beyin-v3:start -->` isaretli yonetilen bir bolum ekler; mevcut icerik korunur.
`CLAUDE.md` yoksa yalniz `@AGENTS.md` import satiriyla olusturulur. `AGENTS.md`'yi zaten
import eden `CLAUDE.md`'ye bolum ikinci kez eklenmez; import etmeyen `CLAUDE.md`'ye ayni
bolum eklenir. Kullaniciya verdigin ozette neyin eklendigini yaz.
Kiro destegi iceren bir paket kullaniyorsan `.kiro/hooks/beyin-v3.json` ve
`.kiro/skills/beyin/SKILL.md` dosyalarini da kontrol et; eski paketlerde bu
dosyalar bulunmayabilir.

Kurulum vault kokune yalniz ilgili platformun guncelleme kisayolunu birakir: macOS'ta
`Beyni Güncelle.command`, Windows'ta `Beyni Guncelle.cmd`, Linux'ta `Beyni Güncelle.sh`
ve onu cagiran `Beyni Güncelle.desktop`. Hepsi kurulu `beyin.py update` komutunu
cagirir, ayri bir guncelleme mantigi icermez. Kullanici ileride ajana "beynimi guncelle"
diyerek ya da bu kisayolla guncelleyebilir.

Codex'te `/hooks` incelemesini, Claude Code ve Antigravity'de normal workspace/klasor
guvenini kullaniciya goster. Guven hash'i uydurma veya onayi atlatma. OpenCode icin ek
guven adimi yoktur; vault klasorunde OpenCode acilinca eklenti yuklenir. OMP icin de ek
guven adimi yoktur; vault klasorunde OMP acilinca `.omp/hooks/pre/beyin-v3.ts` hook'u
yuklenir. Hermes Agent kullaniliyorsa installer eklenti dosyalarini vault icine yazar,
ancak baglanti icin `hermes plugins enable beyin-v3` ve yeniden baslatma adimlari
kullaniciya aittir; adimlar
`https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/HERMES.md` icindedir.
Kiro IDE 1.x veya CLI V3 kullaniliyorsa vault'u ac, Agent Hooks panelinde veya
CLI `/hooks` ekraninda Beyin tanimlarini incele ve yeni oturum baslat.
Pi kullaniliyorsa vault klasorunde Pi'yi ac, `.pi/extensions/beyin-v3.ts` dosyasini
kullaniciya gosterip Pi'nin proje guveni sorusunu kullaniciya biraktir ve yeni oturum
baslat; `~/.pi/agent/trust.json` dosyasina elle yazma. Vault disindaki projelerde Pi
yalniz acik `--beyin-project-root` kapsamiyla baglanir (`docs/v3/PI.md`).
Yeni oturumu simdi isteme, once 5. bolumu bu sohbette tamamla. Codex Desktop otomatik hook baglami
gorunmezse bu bir kurulum basarisi iddiasi degildir; kurulu `beyin.py context` ve `sync`
komutlariyla dogrudan tazeleme kullanilabilir.

## 5. Ayni sohbette ornek notu kaydet, ara ve goster

Kurulumdan sonra `.agents/skills/beyin/SKILL.md` dosyasini oku. Kullaniciya soru sormadan
once sonucu goster: kisisel bilgi tasimayan, uydurma oldugu basliginda yazan kisa bir notu
(ornegin bir piknik yeri ve secilme nedeni) UTF-8 bir JSON dosyasiyla kaydet, sonra ara:

```text
<python> beyin.py note-create --file NOTE_JSON
<python> beyin.py context "Piknik icin nereyi sectik, neden?"
```

NOTE_JSON iki alan tasir: `{"source": "notes/ornek-piknik.md", "text": "# Ornek not (uydurma)..."}`.
`note-create` notu dizine de ekler, ayrica `sync` gerekmez. O adda dosya varsa ezme, dogrudan ara.
Cevabi yalniz ikinci komutun dondurdugu `text` alanindan ver ve `source` yolunu altina yaz.
Dosyayi dogrudan acip okumak geri okuma yerine gecmez. Komut notu dondurmezse bunu soyle ve
`<python> beyin.py doctor --human` ile nedenine bak. Kullaniciya ornek dosyayi silebilecegini soyle.

Sonra tanismayi oner. Isterse en fazla uc kisa soru sor. Cevaplarini kaynak Markdown
notuna kaydet: kimlik ve hitap bilgisi vault kokundeki companion klasorunde,
`🔮 850-Companion/Core.md` dosyasina yazilir.
Bu klasoru yalniz resmi installer acar; ciktida `companion.directory` varsa o yolu kullan.
`companion` alani `existing` donerse klasor onceki bir kurulumdan kalmistir, adi farkli
olabilir; `needs_attention` donerse klasor olusmaz. Iki durumda da yeni bir kimlik klasoru acma: vault'ta mevcut
`Core.md` veya `Soul.md` ara, birden fazla aday varsa hangisinin kullanilacagini sor. Yeni semantik notlar ise yalniz
`notes/` veya `knowledge/` altina `<python> beyin.py note-create --file NOTE_JSON` ile
olusturulur; klasor yoksa olusur. Uydurma profil bilgisi yazma.

Son olarak kullaniciya ayni klasorde yeni bir oturum acip ayni soruyu sorabilecegini soyle.
Bu yeni oturum geri okumasi yapilmadan "oturumlar arasi hafiza dogrulandi" deme.

Kullaniciya sonradan gerekecekleri tek mesajda soyle: vault klasorunde `beyin.py update`
gunceller, `beyin.py rollback` son guncellemeyi geri alir, `beyin.py recover` yarida kalan
guncellemeyi tamamlar. "Beynimi guncelle" ve "ekonomik moda gec" gibi istekleri sana da
soyleyebilir. Gunluk komutlar:
`https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/KOMUTLAR.md`

## Istege bagli: terminalden `beyin` ile acma

Bunu ancak ilk geri okuma basarili olduktan sonra, bir kez sor: kullanici kasasini terminalde
`beyin` yazarak acmak ister mi, hangi istemciyle (or. `claude`, `codex`, `agy`)? Isterse vault
kokunde calistir:

```text
<python> beyin.py launcher install --default codex --add-path
```

Komut yalniz bu kullanici icin kurulur ve gerekirse kullanici PATH ayarina eklenir; yeni
terminal acmak gerekir. Istemezse hicbir sey yapma. Izin tercihleri, onarim ve kaldirma:
`https://github.com/avenoxai/avenoxbeyin/blob/main/SETUP-V3.md`

## Opsiyonel Jev danismani

Jev kurulumun parcasi degildir ve varsayilan kapalidir. Kurulumdan sonra
`<python> beyin.py jev status --human` ciktisi "kapali" ve "Anahtar: yok" gostermelidir;
baska bir sey yapma. Kullanici acikca istemedikce acma, API anahtari isteme veya konuyu
gundeme getirme.

Kullanici isterse `<python> beyin.py rehber jev` ciktisini ve
`https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/JEV.md` adimlarini uygula. Acmadan
once kullaniciya ne gonderildigini soyle:

- `jev on` iken `context --jev`, `jev-answer` ve `jev-review` saglayiciya veri gonderir:
  `context --jev` sorguyu, izin verilen adaylarin basligini ve metinlerinden bir kesiti yollar.
- `auto_context` ayri bir izindir (`jev on --enable auto_context`): her turda istem metni ve en
  fazla 8 aday notun basligi ile sorguya gore notun herhangi bir bolumunden secilen en fazla
  600 karakterlik pasaj gider.
- `visibility: private`, `remote_allowed: false` ve `sensitivity: sensitive` kayitlar gonderilmez.

Anahtar `TYPESAFE_API_KEY` ortam degiskeninde durur; Markdown'a, surum kontrolune veya komut
argumanina yazilmaz. Kural 5 geregi anahtari sohbetten isteme ve sohbete yazdirma; kullanici
onu kendi kabuk ortamina kendisi koyar. OpenRouter ve yalniz olcum yapan yerel Laya secenegi
de ancak kullanici acikca isterse kullanilir. Once `jev shadow` ile olc, sonra `jev on` yap.
Kapatma: `<python> beyin.py jev off`; acil durumda `BEYIN_JEV_DISABLE=1` ortam degiskeni.

## Manuel kacis yolu

Ajanin ag veya dosya yetkisi gercekten yetersizse, kullaniciyi su sayfaya yonlendir:

`https://avenox.lol/ikincibeyin`

Sayfadaki V3 ZIP dugmesi GitHub'daki en son kararli resmi release paketine ve SHA-256
dosyasina goturur; ayni paketler dogrudan
`https://github.com/avenoxai/avenoxbeyin/releases/latest` sayfasinda da durur. Manuel
kurulumdan sonra vault kokunde `<python> beyin.py update --check` ile surumun guncel
oldugunu dogrula. Bu yol otomatik kurulumun yerine gecen son care yoludur; ilk tercih
degildir.
