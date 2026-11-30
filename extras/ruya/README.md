# Rüya (isteğe bağlı başlangıç paketi)

Onaylı hafıza bakımı. Ajan, son koşudan bu yana açılan oturumların dökümlerini kasayla
karşılaştırır ve tek bir inceleme notunda öneriler yazar:

- aynı düzeltmenin iki ayrı oturumda tekrarı (kural adayı),
- sonraki bir oturumla çelişen eski bilgi,
- birleştirilecek ya da kullanıcının kelimeleriyle zenginleştirilecek notlar,
- dökümde kalıp kasaya hiç girmemiş öğrenim ve kararlar,
- projeler arası bağlantılar,
- durum dosyalarında açık kalıp Threads'e hiç taşınmamış işler.

Her öneri alıntı, oturum kimliği ve mutlak zamanla gelir. Kullanıcı kabul etmeden hiçbir not
değişmez, hiçbir şey silinmez.

Fikir, Anthropic'in [The components of agent memory](https://www.anthropic.com/research/components-of-agent-memory)
yazısındaki "dreaming" bölümünden geliyor: ajan boşta kalan zamanda dökümlere bakıp notlarını sınar,
düzeltir ve yeni notlar çıkarır. Yazı iki riski de söylüyor: yanlış bir not her oturuma taşınabilir
ve bakım hesaplama ister. Bu paket ilk riske onay adımıyla, ikincisine elle başlatmayla cevap verir.

## İçindekiler

- `SKILL.md`: haftalık akış, ajan görevi ve aylık stratejik rüya.
- `ozet.py`: Claude Code dökümlerinden modelsiz özet. Yalnız kullanıcı mesajı ve asistan metni;
  araç çıktısı, hook metni ve alt ajan dökümü atlanır, sık görülen anahtar biçimleri maskelenir.
- `jev_onele.py`: isteğe bağlı Jev ön elemesi. Varsayılan kapalı; yalnız ölçer, rüyayı değiştirmez.

## Kurulum

Bu paket çekirdek kurulumun parçası değildir, kurucu onu kendiliğinden getirmez. Vault klasöründe:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/ruya
```

Sonra ajanına **"rüyaya başla"** de. İlk koşu son 7 güne bakar.

## Bilmen gerekenler

- Hook ile tetiklenmez. Yalnız sen istediğinde ya da kendi kurduğun hatırlatmayla başlar.
- Maliyet özetin boyutuyla büyür. Saha ölçümünde 31 oturumluk bir hafta 268 bin karakterlik özet
  verdi ve ajan yaklaşık 270 bin token harcadı. Özet 300 bin karakteri aşarsa skill önce sorar.
- `ozet.py` şimdilik yalnız Claude Code dökümlerini okur. Diğer istemciler için girdi olarak
  `chat-trace` kayıtları düşünülebilir; henüz yazılmadı.
- Jev ön elemesi `TYPESAFE_API_KEY` ister ve kullanıcı mesajlarını Jev'e gönderir (en çok 1500
  karakter, maskeli). Açmadan önce [JEV.md](../../docs/v3/JEV.md) gizlilik bölümünü oku.
- Paket içe aktarıldıktan sonra senindir. Güncelleme onu ezmez.

## Saha ölçümü

Tek kasa, Claude Code, 3.15.0:

| Koşu | Kapsam | Özet | Ajan token | Öneri | Kabul | Ret |
|---|---|---|---|---|---|---|
| 1 | 32 oturum | 214 bin karakter | 222 bin | 13 | 11 | 1 |
| 2 | 31 oturum | 268 bin karakter | 270 bin | 15 | 14 | 1 |

Kabul oranı tek kullanıcının değerlendirmesidir. Rüya, kasa üzerindeki geri getirme ölçümünü
(Recall@5, 22 ve 23 soruluk iki set) iyileştirmedi; iki koşudan sonra aynı bantta kaldı. Değeri
şimdilik doğruluk ve kural tarafında görünüyor, arama tarafında görünmüyor.
