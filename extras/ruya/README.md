# Rüya 0.6.0

**“Rüya’yı kur”** dediğinizde ajan bu dizindeki tek paketi kurar. Yerel inceleme, anlamsal araştırma, dönem raporları, öneriler ve Rüya Merkezi birlikte gelir. Kurulum hiçbir modeli çağırmaz, görev oluşturmaz veya konuşma paylaşmaz. Yerel inceleme için ek model gerekmez.

## Ajanla kurulum

> Rüya’yı bu kaynak kopyasındaki extras/ruya/README.md üzerinden kur. Önce kurulu Beyin’i ve varsa Rüya geçmişini denetle. Tam kurulum için yerel E5, Codex, Jev, sürekli 48 saatlik araştırma, haftalık ve aylık raporlar, merkez ve sohbet bağlantısını planla. Veri paylaşımı, indirme, maliyet ve zamanlayıcılar için seçimlerimi al. Seçtiklerimi kur ve doğrula. Açık kalanları söyle.

### 1. Tek paket

Python 3.11+ ve eşitlenmiş Beyin V3 gerekir. Kaynak deponun tamamını kasa dışında açın. Windows PowerShell’de depo kökünden çalışın. KASA yerine kurulu kasanın tam yolunu girin. Diğer sistemlerde yerel inceleme için `py -3` yerine `python3` kullanın.

~~~powershell
$kasa = "KASA"
py -3 -I -B -X utf8 extras/ruya/kur.py install --vault "$kasa"
py -3 -I -B -X utf8 extras/ruya/kur.py install --vault "$kasa" --apply
Set-Location -LiteralPath "$kasa/.agents/skills/ruya"
~~~

İlk komut planı gösterir. Kurucu V3 skill-import kullanır. Kasada daha eski bir Rüya varsa önce görevleri ve istemcileri durdurun. Kurucu, Beyin 3.28.2 ve sonraki sürümlerle gelen Rüya paketini değiştirilmemişse yedekleyip yükseltir. Düzenlenmiş kopyaya dokunmaz, hangi klasör olduğunu ve ne yapacağınızı yazar. Daha eski dört dosyalı paketler, özel dosyalar ve birbirinden farklı istemci kopyaları elle inceleme gerektirir. Eski otomasyon ayarını, zamanlayıcıyı veya deneyi taşımadan önce [geçiş notlarını](OTOMASYON.md) okuyun. Mevcut ayarın yalnız sürüm numarasını değiştirmeyin.

Elle kullanacaksanız yeni oturumda “Rüya haftalık inceleme” diyebilirsiniz.

### 2. Windows otomasyonu

Bundan sonraki komutları **kurulu** `.agents/skills/ruya` içinde çalıştırın. Görevler bu kopyayı kullanır. Kullanıcı dizininizdeki `.ruya` yalnız sizin eriştiğiniz, eşitlenmeyen bir konum olmalı. Bir hesapta tek varsayılan kasa desteklenir. Yerel ayarları ve geçmişi depoya koymayın.

~~~powershell
py -3 -I -B -X utf8 kur.py prepare --apply
~~~

Bu komut `~/.ruya/settings.json`, `trial` ve `reviews` dizinlerini hazırlar. İzinler kapalıdır. Mevcut ayarı ezmez. [Ayar örneği](settings.example.json) yalnız biçimi gösterir. Hazırlanan dosyayı kullanın.

- **Yerel E5 önerilir.** Araştırmada anlamca yakın bölümleri bilgisayarda bulur. Araştırma için gereklidir. İndirmeye onay verdiyseniz `py -3 -I -B -X utf8 e5.py --apply` çalıştırın; önce `--apply` olmadan sabitlenen sürümleri ve model adresini görebilirsiniz. Ayrı Python ortamına sürümleri sabitlenmiş dört ikili PyPI paketini (`numpy==2.3.5`, `onnxruntime==1.32.0`, `tokenizers==0.23.3`, `pywin32==312`) kurar; geçişli bağımlılıklar ve PyPI paket özetleri ayrıca kilitlenmez. [Çok dilli E5-base](https://huggingface.co/intfloat/multilingual-e5-base/tree/d128750597153bb5987e10b1c3493a34e5a4502a/onnx) ve tokenizer yaklaşık 296 MB. Dosyaların SHA-256 değerleri denetlenir. Yerel aşamadan sonra seçilmiş içerikler aşağıdaki izinlere göre dışarı gidebilir.
- **Astra** için oturum açılmış Codex CLI, model erişimi ve kota gerekir. `cli` için gerçek çalıştırılabilir dosyanın tam yolunu, `model` için erişebildiğiniz modeli seçin. Windows'ta `Get-Command codex.exe -All` ile yolu bulun. `Get-AuthenticodeSignature -LiteralPath "YOL"` ile yayıncıyı ve güvenilir dağıtımı doğrulayın. `(Get-FileHash -LiteralPath "YOL" -Algorithm SHA256).Hash.ToLower()` sonucunu `cli_sha256` alanına yazın. Güncellemede yeniden doğrulayın. `astra` seçilen metni OpenAI'a gönderir ve kota kullanır.
- **Jev önerilir, isteğe bağlıdır.** Araştırma sıralaması için `research_jev`, haftalık ikinci görüş için `weekly_jev` ayrı seçimlerdir. İkincisi seçili, ayıklanmış kullanıcı mesajlarını TypeSafe’e gönderir. Maliyet doğabilir. [Jev kurulumunu](https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/JEV.md) izleyin. Kasada `py -3 beyin.py jev status` ile TypeSafe, anahtar ve context iznini doğrulayın. Gerekirse kullanıcının onayıyla `py -3 beyin.py jev shadow` kullanın. Anahtarı sohbete veya Rüya ayarına yazmayın. Her istemi gönderebilen auto_context gerekli değildir. Jev olmadan iki bayrağı da kapalı tutun.
- `~/.ruya/trial/remote-identities.json` oluşturun. Örneğin `{"hard":["KurguSoyadı"],"aliases":["KurguAdı"]}` içindeki örnekleri kendi filtrelerinizle değiştirin. Maskeleme anonimlik garantisi vermez. Genişletilmiş not kapsamı için `expanded_astra` ayrıca onay gerektirir.
- **Tam çalışma** için onaylanan `astra`, `research`, `continuous`, `weekly`, `monthly`, `center` alanlarını true yapın. `project` haftalık tarama için kullanıcının seçtiği tek `~/.claude/projects` alt dizininin tam yolu olmalı. Claude geçmişiniz yoksa weekly ve weekly_jev kapalı kalır. Ham Codex sohbetleri okunmaz. Saat farkını ve ilk tarihleri kontrol edin. Sürekli mod seçilmezse araştırma yedi günle sınırlıdır.

### 3. Sınama ve çalıştırma

~~~powershell
py -3 -I -B -X utf8 kur.py check
py -3 -I -B -X utf8 auto/runner.py probe weekly
py -3 -I -B -X utf8 auto/runner.py probe monthly
~~~

Yalnız seçili dönemleri sınayın. check yerel E5 ile 768 boyutlu deneme yapar. probe özel yerel indeks oluşturabilir. Bunlar uzak modelin yanıt vereceğini kanıtlamaz.

~~~powershell
py -3 -I -B -X utf8 kur.py start --apply
py -3 -E -s -B -X utf8 research/trial.py status
py -3 -I -B -X utf8 auto/runner.py view
.\schedule.ps1
.\schedule.ps1 -Apply
~~~

PowerShell `schedule.ps1` için betik çalıştırmanın kapalı olduğunu söylerse (“running scripts is disabled on this system”) aynı pencerede `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned -Force` çalıştırıp komutu yineleyin. Windows'un varsayılan ayarı yerel betikleri de durdurur. Bu izin yalnız o pencerede geçerlidir. Dosyalar indirilen bir ZIP'ten geldiyse ve betiğin imzalı olmadığı söylenirse (“is not digitally signed”) `Unblock-File .\schedule.ps1` çalıştırıp yineleyin. Kullanıcı adınızda Türkçe harf varsa ve Python yolu bulunamazsa komuta `-Python "PYTHON.EXE YOLU"` ekleyin.

**start yalnız yeni araştırmada, bir kez** çalıştırılır. İlk ücretli döngüyü hemen başlatır. Başarısızsa veritabanını sıfırlamayın. status ile sonuca bakın. Merkez için view, sürekli kullanım için zamanlama adımını uygulayın. İlk yedi gün rapor aralığıdır. Sürekli modda sonraki aralıklar 48 saatte bir devam eder. Görevler oturum açıkken çalışır. Haftalık pazar 12.00, aylık kontrol her gün 12.30. Aylık rapor ilk günden itibaren başarılı olduğu ayda tekrarlanmaz. Başarısız deneme bir kez yinelenebilir. `Get-ScheduledTask -TaskName 'Beyin-Ruya-*' | Get-ScheduledTaskInfo` ile doğrulayın.

### 4. Sohbette öneri ve durdurma

İsteğe bağlı `chat` izniyle yeni oturumda güncel kartlar istemcinin bağlamına girebilir. `py -3 -I -B -X utf8 chat_setup.py codex` veya `claude` çıktısını inceleyin. Kullanıcının onayıyla Codex için kasadaki `.codex/hooks.json`, Claude Code için `.claude/settings.local.json` dosyasını yedekleyip yalnız üretilen nesneyi `hooks.SessionStart` dizisine bir kez **ekleyin**. Mevcut kancaları koruyun, istemcinin güven onayını tamamlayın. Kasa kökünde yeni oturum açın. Teklif 48 saatlik hakkı kullanabilir. Kartlar kullanıcı adına uygulanmaz.

Sürekli araştırmayı açmadan da haftalık veya aylık görev kurabilirsiniz. Kurulum denetimi sırasında kapattığınız izinler plandan düşer. Yeni açtığınız izinler için planı yeniden çalıştırın.

Görevleri durdurmak için `.\schedule.ps1 -Disable -Apply` kullanın. Bu işlem ayarlar veya Python kaldırılmış olsa da çalışır. Yeniden açmak için `-Disable -Apply` yerine önce `-Enable` ile planı görün, ardından `-Enable -Apply` verin. Yalnız izinli, bu kuruluma ve aynı Python yoluna ait devre dışı görevler mevcut saatlerinde yeniden açılır. Araştırma için trial, dönemler için reviews altına DUR adlı boş dosya koyun. chat iznini kapatın ve yalnız eklediğiniz kancayı kaldırın. Devam eden çağrı tamamlanabilir. [Otomasyon, denetim ve geri dönüş](OTOMASYON.md) · [Değişiklikler](CHANGELOG.md)

## Elle kullanım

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

Yerel okuyucu veya kullanıcı, SKILL.md'deki göreve göre ayıklanmış kanıtları ve önerileri oluşturur. Komut satırı bunları denetler. `preview --show-local` çıktısından parti kimliği, tarama anı (`at`) ve ilgili mesajların kimlikleri alınır. Notlara kısa takma kimlik verin. Aynı yerel notta birden fazla konu varsa satırlara ayırın. Örneğin aşağıda yer alan kurgusal notun satır kimliğini önce `inventory` ile alın. Her aday satır için bir denetim şarttır. “Açık” sözcüğü yanlış eşleşebilir. Aday satır sayısı ile görev sayısı farklı olabilir. Envanter, seçilmemiş notların tamlığına ilişkin bir garanti vermez.

~~~json
{
  "batch":"ÖNİZLEME_KİMLİĞİ",
  "at":"ÖNİZLEMENİN_AT_DEĞERİ",
  "notes":{"k1":"- [ ] Sera vanasının teslimini doğrula."},
  "candidates":[{"topic":"Vana teslimi","kind":"open","reason":"İzleme kaydı bulunamadı.","action":"Teslimi sor.","confidence":"medium","source_ids":["k1"]}],
  "audit":[{"id":"SATIR_KİMLİĞİ","disposition":"missing","source_ids":["k1"],"topic":"Vana teslimi"}]
}
~~~

Kullanılabilen türler ve denetim durumları SKILL.md'de. Not anahtarı en çok 160, ayıklanmış metin en çok 4000 karakter. `at` değerini önizlemeden aynen alın: `review` ve `close` sohbeti yalnız o ana kadar okur. İnceleme aynı projede yapılırken yazılanlar, sizin kararınız da, partiyi değiştirmez ve sonraki incelemeye kalır. `at` yoksa her yeni mesaj partiyi değiştirir ve kapanış reddedilir. Aktif 0.3 araştırmasından ayrıca kullanıcıca seçilmiş en çok 100 kısa kartı isteğe bağlı `research` listesiyle verin. Her kart yalnız `target`, `reason`, `action` içerir. Tam veri tabanı veya kart dökümü vermeyin. `possible_overlap` araştırma içi ve araştırma ile haftalık arasında olası eşleşmeleri sıfır tabanlı indislerle verir. Haftalık sıra proposals, open, uncertain. Ortak terimler çelişkiyi de gösterebilir. Otomatik birleştirme yapılmaz, araştırma yanıtları kendi kuyruğundan verilir.

`review` sonucunda hariç kalanları düzeltin veya çıkarın, yeniden inceleyin. Sonuçtaki `review_id` ve `decision_order` sırasını kullanın. Partideki mesaj, öneri ya da sağlanan not değiştiğinde eski onay kullanılamaz. Otomasyon kaydında notu sonradan özel olan ertelenmiş konu `Gizli konu` ile başlayan bir adla gelir, yanıtta aynı adı yazın. Notların gerçek dosyada güncelliğini uygulamadan önce ayrıca doğrulayın. Kaynak seçimi ve anlamsal doğruluk okuyucunun sorumluluğundadır.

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
  araç çıktısı, hook metni ve alt ajan dökümü atlanır. `[kaydetme]` ya da `[nosave]` yazdığın mesaj ve ona
  verilen cevap özete de haftalık incelemeye de girmez. Gizli değerler kasanın çekirdek sır filtresiyle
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
