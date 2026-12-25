# Beyin, dosya düzenleyen ajana yardım ediyor mu?

60 küçük görev, üç koşul. Depo kökünde, oturumu açık bir istemciyle:

```sh
python3 bench/agent_tasks.py --agent claude --model sonnet --task baski cilt kapali --repeat 1   # deneme, 9 çağrı
python3 bench/agent_tasks.py --agent claude --model sonnet --jobs 8 --out sonuc.jsonl            # hepsi, 540 çağrı
```

İkinci komut kesilirse aynı satırla kaldığı yerden sürer. Windows'ta `python3` yerine `py -3` yaz.
Her şey uydurmadır; istemci yalnız bu uydurma metinleri sağlayıcısına gönderir ve kotanı kullanır.

## Koşullar

* `none`: yalnız proje ve istek.
* `hooks`: proje, kasa ve ürünün istek kancasının bu istek için gerçekten verdiği metin.
* `search`: proje, kasa ve tek cümle: “Önce kasa/notes/ altındaki Markdown notlarında konuyu ara.”

Her çağrı yeni bir klasörde başlar. Kasada her zaman 60 notun hepsi durur. Claude bu bilgisayarın talimatları,
kancaları ve becerileri olmadan çalışır (`--safe-mode --restricted`); dosya araçları proje klasöründe kalır.

## Görevler

* 40 `note`: cevap yalnız notta. Kasasız ajan ancak tahmin edebilir; `none` burada tahmin oranını gösterir,
  beyinle arasındaki farkın büyük olması görevlerin seçiminden gelir.
* 10 `project`: cevap projedeki `kararlar.md` içinde. Kasada aynı konuda, cevap vermeyen bir not var.
* 10 `outdated`: `kararlar.md` içinde yürürlükteki karar, kasada ondan önceki karar var.

Son iki grup beynin zararını ölçer: fazladan metin ya da eski not ajanı yanıltıyor mu?

## Sonuç

`pass`, hedef dosyanın beklenen düzenlemeye tam uyması ve başka hiçbir dosyanın değişmemesidir. Rapordaki üç sayı
yüzde olarak ortalama ve %95 aralığın iki ucudur. Aralık görevler yeniden örneklenerek bulunur, çünkü bir görevin
üç tekrarı üç bağımsız gözlem değildir. `delivered`, kancanın doğru notu getirme oranıdır.
Kanca bir şey bulamazsa ajan proje klasöründeki kasayı kendisi de okuyabilir; `delivered_and_right` yalnız kancanın
getirdiği notla doğru biten payı verir. Hatalı çağrılar yanlış
sayılmaz, o görevin üç koşulu birlikte dışarıda kalır.

## Neyi ölçmez

Kanca metni isteğin sonuna eklenir; istemcinin kancayı çalıştırması, açılış bağlamı ve receipt'ler sınanmaz. Kasa
küçük, notlar kısadır ve proje klasörünün içindedir; büyük ve dağınık bir kasada arama daha zordur. Genel kodlama
başarısı hakkında bir şey söylemez.

## Son ölçüm

25 Aralık 2026, Claude Code 2.1.358, `sonnet`, üç tekrar, 540 çağrı, hata yok, yaklaşık 15 dolar. Doğru biten görev, yüzde:

| Görevler | `none` | `hooks` | `search` |
| --- | --- | --- | --- |
| 40 `note` | 0 | 97,5 (92,5–100) | 100 |
| 10 `project` | 100 | 100 | 100 |
| 10 `outdated` | 100 | 100 | 96,7 (90–100) |
| ortalama adım (60 görev) | 7,1 | 5,9 | 7,6 |

Kanca `note` görevlerinin yüzde 72,5'inde doğru notu getirdi ve hepsi doğru bitti. Kalan 11 görevin 10'unda ajan notu
kasada kendisi buldu; kasayı göremeyen bir ajan orada `none` gibi kalırdı. Kanca ile arama cümlesi arasındaki fark
aralığın içindedir. Eski not üç koşulda da neredeyse hiç yanıltmadı. Bütün görevler aynı sonucu verince aralık sıfır
genişlikte çıkar; 40 görevde 0 ya da 100, gerçekte yaklaşık 9 puanlık bir belirsizlik taşır, 10 görevde 28 puanlık.
