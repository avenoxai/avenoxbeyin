# Rüya 0.5.6 · Yerel kullanım

Kullanıcı açıkça isteyince bir Claude Code projesinin yeni konuşmalarını seçili notlarla karşılaştırma ve ay sonunda kanıtlarla değerlendirme. Araştırma motoru ayrıca kuruluysa onun geçerli kartlarını ve sonuç ölçümlerini de kullanır. Bu paket zamanlayıcı, günlük araştırma motoru, model veya bağımlılık kurmaz. Ağ çağrısı ve otomatik not yazımı yoktur. Python 3.11+ standart kütüphane. Kaynak ve kapsam için [SOURCE](SOURCE.md).

İsteğe bağlı otomasyon için kaynak deposundaki [araştırma ve yönetim rehberine](https://github.com/avenoxai/avenoxbeyin/blob/aa3e2c2634ff14b2182a3b47da2bcb105a41e2f4/extras/ruya-lab/README.md) bakın. Bu dizindeki elle inceleme yolu otomasyondan bağımsız çalışır. Eski özet aracı ve Jev ön elemesi kendi açık izinleriyle kullanılabilir.

## Başlangıç

Beyin'in üç yerel skill kökünde de `ruya` yoksa `python beyin.py skill-import --source PAKET --plan` ile inceleyin. Kurulum aynı komutun `--plan` kaldırılmış biçimidir. Önceden kurulu bir Rüya'yı ezmeyin. Bu sürümün izi ayrıdır, eski haftalık durumu değiştirmez. Yeni oturumda “Rüya haftalık inceleme” veya “stratejik Rüya” diyebilirsiniz. Kapalı bırakmak için çağırmayın. Bırakmak dosya silmez ve ayrıca kurulmuş bir görevi etkilemez.

Aşağıdaki komutlar paketin içinden, açık kullanıcı isteğiyle çalıştırılır. P seçilen tek projenin mutlak klasörü, S yalnız kullanıcının erişebildiği ayrı yerel kayıt klasörüdür. İkisini de kabukta tam yollarla değiştirin. S'yi kasa, git deposu, sohbet arşivi veya eşitlenen alanda tutmayın. Komutlar aynı kullanıcı hesabında çalışır. Özetler varsayılan olarak yalnız sayı ve kimlik içerir. Metin çıktısını uzak istemciye, günlük dosyasına veya model sağlayıcısına iletmeyin.

~~~text
python -I -B -X utf8 ruya.py projects --enable
python -I -B -X utf8 ruya.py preview --enable --project P --state S
python -I -B -X utf8 ruya.py preview --enable --project P --state S --show-local
python -I -B -X utf8 ruya.py inventory --enable --input packet.json
python -I -B -X utf8 ruya.py review --enable --project P --state S --input packet.json
python -I -B -X utf8 ruya.py close --enable --project P --state S --input packet.json --answers answers.json --confirm
python -I -B -X utf8 ruya.py history --enable --project P --state S
~~~

`projects` yerel projelerin adını listeler. Seçilen ad tipik olarak kullanıcı evindeki `.claude/projects/` altındadır. İlk önizleme son yedi günü alır. Ardından aynı andaki ve gecikmeli iletileri kaybetmemek için ilk alt sınıra kadar yeniden tarar, işlenen mesaj kimliklerini eler. İlk sınırın gerisinde kalmış mesajlar kapsam dışı. Büyük önizleme için ayrıca izin aldıktan sonra `--allow-large` ekleyin. Kayıtlar tekrarlanabilir kimlikler, konu, gerekçe, karar ve sayılar içerir. Ham sohbet kopyalanmaz. Kullanıcıya özel metin gerekçeye de girmemelidir. Filtreler her kişisel bilgiyi tanıyamaz. Hiçbir gerçek dökümü sırf filtre çalıştı diye dışarı göndermeyin.

## Haftalık dosyalar

Yerel okuyucu veya kullanıcı, SKILL.md'deki göreve göre ayıklanmış kanıtları ve önerileri oluşturur. Komut satırı bunları denetler. `preview --show-local` çıktısından parti kimliği ve ilgili mesajların kimlikleri alınır. Notlara kısa takma kimlik verin. Aynı yerel notta birden fazla konu varsa satırlara ayırın. Örneğin aşağıda yer alan kurgusal notun satır kimliğini önce `inventory` ile alın. Her aday satır için bir denetim şarttır. “Açık” sözcüğü yanlış eşleşebilir. Aday satır sayısı ile görev sayısı farklı olabilir. Envanter, seçilmemiş notların tamlığına ilişkin bir garanti vermez.

~~~json
{
  "batch":"ÖNİZLEME_KİMLİĞİ",
  "notes":{"k1":"- [ ] Sera vanasının teslimini doğrula."},
  "candidates":[{"topic":"Vana teslimi","kind":"open","reason":"İzleme kaydı bulunamadı.","action":"Teslimi sor.","confidence":"medium","source_ids":["k1"]}],
  "audit":[{"id":"SATIR_KİMLİĞİ","disposition":"missing","source_ids":["k1"],"topic":"Vana teslimi"}]
}
~~~

Kullanılabilen türler ve denetim durumları SKILL.md'de. Not anahtarı en çok 160, ayıklanmış metin en çok 4000 karakter. Aktif 0.3 araştırmasından ayrıca kullanıcıca seçilmiş en çok 100 kısa kartı isteğe bağlı `research` listesiyle verin. Her kart yalnız `target`, `reason`, `action` içerir. Tam veri tabanı veya kart dökümü vermeyin. `possible_overlap` araştırma içi ve araştırma ile haftalık arasında olası eşleşmeleri sıfır tabanlı indislerle verir. Haftalık sıra proposals, open, uncertain. Ortak terimler çelişkiyi de gösterebilir. Otomatik birleştirme yapılmaz, araştırma yanıtları kendi kuyruğundan verilir.

`review` sonucunda hariç kalanları düzeltin veya çıkarın, yeniden inceleyin. Sonuçtaki `review_id` ve `decision_order` sırasını kullanın. Partideki mesaj, öneri ya da sağlanan not değiştiğinde eski onay kullanılamaz. Notların gerçek dosyada güncelliğini uygulamadan önce ayrıca doğrulayın. Kaynak seçimi ve anlamsal doğruluk okuyucunun sorumluluğundadır.

~~~json
{"review_id":"İNCELEME_KİMLİĞİ","decisions":[{"topic":"Vana teslimi","decision":"defer","reason":"Önce depo yanıtı bekleniyor."}]}
~~~

`accept`, `reject`, `defer` gerekçe ister. Düşük güveni kabul etmeyin veya ertelemeyin. Yeni kanıtla tekrar inceleyin ya da reddedin. Ertelemeyi çözerken ilk not dayanaklarını aynı şekilde yeniden sağlayın. Kabul ve ret tekrarları aynı proje içinde normalleştirilmiş başlıkla elenir. Başlığı değişmiş eş anlamlılar için insan kontrolü gerekir. Tekrar erteleme eski kararı korur. Kapanış sırasında başka bir yazıcı devreye girdiyse güncel önizlemeyle tekrarlayın. Kapatmadan vazgeçmek izi ilerletmez. Kapanış notları ve görevleri değiştirmez.

## Aylık inceleme

~~~text
python -I -B -X utf8 ruya.py monthly --enable --input monthly-example.json --as-of 2026-12-16
python -I -B -X utf8 ruya.py research --enable --trial-home T
python -I -B -X utf8 ruya.py monthly --enable --input secim.json --project P --state S --trial-home T
~~~

[Örnek](monthly-example.json) tümüyle kurgudur. Kendi değerlendirmeniz için seçilmiş hedefleri, tarihli olayları ve doğrulanmış kaynakları ayrı bir dosyaya girin. `--project P --state S` kapanış geçmişi, `--trial-home T` 0.3.0 veri dizini içindir. İkisi de aylıkta isteğe bağlıdır. İkincisi kart gövdelerini getirmeden sadece karar, sonuç ve yeni kart ölçülerini okur. Tarih verilmezse yerel takvimde bugüne kadar olan ay değerlendirilir. Hiç karar verilmediyse oran hesaplanmaz. Tekrarlanan erteleme, kabul veya fayda sayılmaz. Alıntıların doğruluğunu ve dersin bilgi tabanında bulunmadığını okuyucu denetler.

Test için üst klasörden `python -I -B -X utf8 -m unittest discover -s ruya` çalıştırın.


## Önceki özet aracının kullanımı

### İlk sürüm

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
  araç çıktısı, hook metni ve alt ajan dökümü atlanır. Gizli değerler kasanın çekirdek sır filtresiyle
  (çekirdeğin kayıtta ve gönderimde kullandığı filtre), ardından paketin ek maskesiyle gizlenir.
- `jev_onele.py`: isteğe bağlı Jev ön elemesi. Varsayılan kapalı; yalnız ölçer, rüyayı değiştirmez.

## Ne okunur, nereye yazılır, ne zaman silinir

- **Okunan:** yalnız senin seçtiğin tek proje klasörü (`~/.claude/projects/<ad>/`). Varsayılan tarama
  yoktur; `ozet.py --listele` adları gösterir, hiçbirini okumaz. Proje klasörü bir bağlantıysa
  reddedilir. Klasördeki bağlantı ya da Windows reparse noktası olan dökümler okunmaz, sayısı
  çıktıda `atlanan_baglanti` olarak görünür. Alt ajan dökümleri (alt klasörler) okunmaz.
- **Nereden başlar:** her proje için rüyaya dahil olan en son oturum ve ondan alınan son mesajın
  zamanı `📥 000-Inbox/Ruya/durum/` altında, her proje için ayrı bir dosyada tutulur; ortak
  durum dosyası yoktur, iki proje aynı anda kapansa da birbirinin izine dokunmaz. Sonraki koşu yalnız bu zamandan sonraki
  mesajları alır. İki projeyi art arda işlersen izleri birbirini etkilemez. İz yalnız koşunun son
  adımındaki `--kapat` ile ilerler; yarım kalan ya da vazgeçilen koşu izi değiştirmez.
- **Geçici özet:** sistemin geçici klasöründe yeni bir `ruya-xxxx/` klasörü. Klasör ve dosyalar
  yalnız sana açıktır (0700 ve 0600). İçinde özet, bu koşuyu tanıtan `.ruya-kosu` işaret dosyası ve
  Jev açıksa önizleme ile sonuç dosyası durur. Komut tam yolu yazdırır, skill bu yolu sana söyler.
- **Silme:** `ozet.py --kapat <yol>` (ya da vazgeçince `--temizle <yol>`) yalnız bu dört dosyayı
  siler, sonra boş klasörü kaldırır. İşaret dosyası olmayan bir klasöre dokunmaz. Klasörde başka bir
  dosya varsa ona dokunmaz, klasörü bırakır, kalan dosyaları listeler ve hata koduyla döner.
  Klasör, işaret dosyasına yazılan kimliğiyle (cihaz ve inode) doğrulanır; işaret başka bir
  klasöre kopyalanmışsa hiçbir şey silinmez. Vazgeçmede inceleme notu korunur.
  Aynı proje için kapanışlar, iz dosyasının yanındaki kalıcı `.lock` dosyası üzerinde sıraya girer.
- **Kasaya yazılan:** Ruya klasörü bir bağlantıysa reddedilir. Yalnız `📥 000-Inbox/Ruya/` altında inceleme notu (`<tarih>-<proje>.md`, yalnız
  yoksa açılır; aynı gün ikinci koşu `-2` ekli yeni not alır), `durum/` altındaki iz dosyaları ve skill'in tuttuğu
  `Durum.md` ile `Reddedilenler.md`. Kabul ettiğin öneriler ayrıca kendi notlarına işlenir. Betikler
  Python önbelleği (`__pycache__`) yazmaz.
- **Jev'e giden (yalnız açarsan):** İşaret dosyası özet oluşturulurken görünen maskeli mesajların
  önizleme satırlarını içerir ve koşu temizlenirken silinir. Önizleme dökümleri yeniden okumaz; önce `--onizle` özetle aynı kapsamdaki gidecek metni koşu
  klasörüne yazar ve ağa çıkmaz. Dosyayı okursun, istemediğin satırı silersin. `--gonder` yalnız o
  dosyadaki satırları yollar.

## Kurulum

Bu paket çekirdek kurulumun parçası değildir, kurucu onu kendiliğinden getirmez. Vault klasöründe:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/ruya
```

Sonra ajanına **"rüyaya başla"** de. Bir projenin ilk koşusu son 7 güne bakar.

## Bilmen gerekenler

- Hook ile tetiklenmez. Yalnız sen istediğinde ya da kendi kurduğun hatırlatmayla başlar.
- Maliyet özetin boyutuyla büyür. Saha ölçümünde 31 oturumluk bir hafta 268 bin karakterlik özet
  verdi ve ajan yaklaşık 270 bin token harcadı. Özet 300 bin karakteri aşarsa skill önce sorar.
- `ozet.py` şimdilik yalnız Claude Code dökümlerini okur. Diğer istemciler için girdi olarak
  `chat-trace` kayıtları düşünülebilir; henüz yazılmadı.
- Jev ön elemesi `TYPESAFE_API_KEY` ister ve onayladığın önizlemedeki mesajları Jev'e gönderir (en
  çok 1500 karakter, çekirdek sır filtresinden geçmiş). Gönderimden hemen önce her satır yeniden
  taranır; sır filtresine takılan satır gönderilmez, filtreye takılan bir cevap da önceki cevap
  olarak gitmez. Paketin eski bir sürümüyle ya da kasanın çekirdek motoru ve state klasörü
  bulunamadan alınmış özetin önizlemesi ve gönderimi yapılmaz; motor yerindeyken yeni bir özet oluştur. Çekirdek Jev istemcisinin kuralları burada da
  geçerlidir: `BEYIN_JEV_DISABLE=1` ya da state klasöründeki `jev.disabled` gönderimi durdurur,
  `TYPESAFE_BASE_URL` yalnız https ya da bu makinedeki http olabilir, yönlendirme izlenmez. Kasanın
  çekirdek motoru bulunamazsa gönderim yapılmaz. State klasörü kasanın `.beyin-runtime.json` dosyasından
  beyin.py'nin okuduğu gibi okunur (BOM'lu dosya da); dosya var ama okunamıyorsa varsayılan state
  tahmin edilmez, gönderim yapılmaz. Örüntü taraması garanti değildir; önizlemeyi oku.
  Açmadan önce [JEV.md](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/JEV.md) gizlilik bölümünü oku.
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
