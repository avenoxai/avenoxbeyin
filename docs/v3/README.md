# İkinci Beyin V3

Bu sayfa belgelerin dizinidir. Kurulum için [ana sayfadaki adımları](../../README.md#kurulum) izle; kurduysan önce [Günlük komutlar](KOMUTLAR.md) yeter.

Beyin, bilgisayarındaki Markdown notlarını kullandığın yapay zeka istemcisine hatırlatır. Notların asıl kaynaktır; SQLite indeksi yalnız aramayı hızlandırır. Python 3.11+ yeterlidir: ek Python paketi, API anahtarı, sunucu veya sürekli çalışan servis kurulmaz.

Belgelerde ve Beyin'in mesajlarında geçen sözcükler:

| Sözcük | Anlamı |
| --- | --- |
| kasa, vault | Beyin'i kurduğun not klasörü |
| istemci | Kullandığın AI uygulaması: Claude Code, Codex ve öbürleri |
| receipt, makbuz, iş kaydı | Biten işin kısa, kaynaklı özeti. `receipts/` klasöründe durur |
| hook, kanca | İstemcinin oturum açılınca veya mesaj gönderince Beyin'i çalıştıran bağlantısı |
| state klasörü | Arama indeksinin ve yedeklerin durduğu, kasanın dışındaki klasör |
| companion | Açılışta okunan hafıza dosyaların (`Core.md`, `Last-Session.md` ve öbürleri) |

## Konuya göre

Aradığın konunun yanındaki belgeyi aç.

- **Kurulum, güncelleme ve yedek**
  - İlk kurulum: [ana sayfa](../../README.md#kurulum) · [Windows'ta kurulum](../../SETUP-WINDOWS.md) · ajan için [kısa kurulum rehberi](../../SETUP-V3.md)
  - Git kullanmadan güncelleme ve geri alma: [Güncelleme rehberi](UPDATE.md)
  - Yarım kalan işlemi tamamlama (`recover`) veya son işlemi geri alma (`rollback`): [Kesinti veya sorun](UPDATE.md#kesinti-veya-sorun) · Beyin'i kaldırma: [Tam kaldırma](UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et)
  - Kasayı ZIP veya özel Git deposuyla yedekleme: [Kasa yedeği](BACKUP.md)
  - V2'den geçiş: [Migration rehberi](MIGRATION.md) · sürümlerde ne değişti: [Sürüm notları](releases)
- **Günlük kullanım ve komutlar**
  - En çok gereken komutlar tek sayfada: [Günlük komutlar](KOMUTLAR.md)
  - Komutların ayrıntısı (`context`, `receipt`, `checkpoint`, `recap`, `audit`, `triage`): [Komut rehberi](QUICKSTART.md)
  - Normal, ekonomik ve manuel kullanım, oturum başı bağlamı, skill kapatma: [Tercihler](PREFERENCES.md) · [Zamanlanmış sağlık denetimi](PREFERENCES.md#zamanlanmış-sağlık-denetimi-ve-bildirim)
  - Kişilik ve süreklilik notları: [Companion](COMPANION-PARITY.md) · büyüyen `Last-Session.md` ve `Threads.md`: [Boyut sınırı ve arşivleme](COMPANION-PARITY.md#boyut-sınırı-ve-arşivleme-96)
  - Dosya düzenlenmeyen bir sohbetten kısa iz bırakma: [Sohbet izi](CHAT-TRACE.md) (prototip, varsayılan kapalı)
  - Bekleyen işlerin, eskiyen konuların ve yeniden bakılacak notların özeti (`triage`): [Haftalık özet](#haftalık-özet-triage)
  - Aramanın doğru notu getirip getirmediğini sınama (`selftest`): [Kasanın verdiği cevabı sınama](#kasanın-verdiği-cevabı-sınama)
  - Hazır bir skill'i içe aktarmadan önce inceleme: [Dış parçalar](DIS-PARCALAR.md) · üçüncü taraf uygulamalar: [Topluluk araçları](../COMMUNITY-TOOLS.md) (desteklenmez, denetlenmez)
- **Not biçimi ve düzeni**
  - Frontmatter alanları, görünürlük, görev güncelleme: [Kaynak şeması](MARKDOWN.md)
  - Hedef, proje notu ve görev örneği, Obsidian listeleri: [Obsidian örneği](examples/obsidian/README.md) · bir bölümü hangi ajanın yazdığını belirtme: [Ajan imzası](examples/ajan-imzasi/README.md) (isteğe bağlı kural örneği)
  - `workspace`, `lint` ve `moc` komutları: [Çalışma alanları ve bağlantı denetimi](RUNTIME.md#çalışma-alanları-bağlantı-denetimi-ve-moc)
  - Seçilmiş not alanlarını tek sayfadan düzenleme: [Workspace ana sayfaları](WORKSPACE-HOMEPAGES.md) · [kurmaca örnekler](examples/workspace-homepages/README.md)
- **Yakalama ve web görünümü**
  - Link, dosya veya metni kısayolla kaydetme: [Yakala](YAKALA.md) · kaydettiğini arayıp kopyalama: [Hatırla](YAKALA.md#hatırla-kaydettiğini-geri-getir)
  - Telefondan veya başka cihazdan gelen kutusuna gönderme: [Yakalama sunucusu](INGEST-SERVER.md)
  - Görevleri, receipt'leri ve doktor özetini tarayıcıda görme: [Yerel web görünümü](WEB.md)
- **Gizlilik ve güvenlik**
  - Hafıza taramasına alınmayan klasörler: [Hassas klasörler](PREFERENCES.md#hassas-klasörlerin-korunması) · receipt, not ve görev yazarken bilinen anahtar biçimlerini maskeleme: [Sır süzgeci](PREFERENCES.md#opt-in-sır-süzgeci) (varsayılan kapalı, Yakala'yı kapsamaz)
  - Ajana link verirken prompt injection riski: [Dış içerik güvenliği](DIS-ICERIK-GUVENLIGI.md) · eski Yakala kurulumunu yenileme: [Yakala güvenlik güncellemesi](YAKALA-GUVENLIK-299.md)
- **İstemciler**
  - Codex, Claude Code ve Antigravity bağlantısı: [İstemci bağlantılarını kurma](QUICKSTART.md#install-lifecycle-adapters) · canlı denemeler: [Gerçek istemci oturumları](LIVE-CLIENTS.md)
  - Diğerleri: [Hermes](HERMES.md) · [OpenCode](OPENCODE.md) · [OMP](OMP.md) · [Kiro](KIRO.md) · [Pi](PI.md) · yalnız açık CLI: [OpenBot](OPENBOT.md) (isteğe bağlı köprüyle), [DeepSeek Harness](DSH.md)
- **Birden çok cihaz, proje ve ajan**
  - Aynı kasayı Git ile eşitleme, kasayı taşıma, aynı makinede birden çok ajan: [Birden çok makine](MULTI-MACHINE.md) · telefon ve tablet: [Çoklu cihaz düzeni](DEVICES.md)
  - Kasa dışındaki proje klasörünü bağlama: [Kapı](KAPI.md) · köprüyü istemci ve klasör seçerek kurma: [Genel köprü](GLOBAL-BRIDGE.md)
- **Jev (isteğe bağlı danışman)**
  - Açma, kapatma, sağlayıcı seçimi, ne gönderildiği: [Jev danışmanı](JEV.md)
  - Sağlayıcı karar notları: [OpenRouter](decisions/jev-openrouter.md) · [Google](decisions/jev-google.md) · [OpenAI](decisions/jev-openai.md)
- **Geliştirici**
  - İç yapı: [Runtime](RUNTIME.md) · [Kaynak ve dağıtım sınırları](MODULE-BOUNDARIES.md) · [Kurucunun güvenceleri](INSTALLER-GUARANTEES.md) · [Parça sözleşmesi](PARTS.md) · [Kanıtın taşınması](EVIDENCE.md)
  - Ölçüm ve test: [Sorgu karşılaştırma](QUERY-EXPERIMENTS.md) · [Kullanım raporu](USAGE-REPORT.md) · [Platform testleri](PLATFORM-TESTS.md) · [Semantik sözleşme](SEMANTIC-TEST-CONTRACT.md)
  - Yakala'nın iç ayrıntıları: [Codex `apply_patch` okuma sınırı](CODEX-APPLY-PATCH.md) · [Windows yakalama ABI haritası](WINDOWS-CAPTURE-ABI.md)
- **Tarihsel kayıt**
  - [Temel karşılaştırma](BASELINE.md) · [sorun incelemeleri](issue-validation.md) · [ilk yerel mimari incelemesi](local-runtime-architecture.md) · Jev ve bağlam seçimi değişikliğinin (PR 69) [ölçüm planı](decision-quality/PLAN.md) ve [incelemesi](decision-quality/REVIEW.md)

## Nasıl davranır

- Notlardaki ekleme, düzenleme, silme ve yeniden adlandırmalar oturum başı, mesaj ve tur sonu gibi noktalarda indekse işlenir. Hemen tazelemek için `python3 beyin.py sync` çalıştır.
- Çalışma sonuçları receipt olarak saklanır ve `daily/v3/` ile `knowledge/v3/outcomes.md` altında görünür. Sohbetin tamamı kaydedilmez. Günlükleri tek listede görmek için [günlük receipt düzeni](PREFERENCES.md#günlük-receipt-düzeni), hash adlı dosyaları grafikte gizlemek için [Obsidian grafiği](PREFERENCES.md#obsidian-grafiği-ve-receipt-dosyaları).
- Arama kelime tabanlıdır, embedding kullanmaz. Notta hiç geçmeyen bir ifadeyle sorarsan notu bulamayabilir.
- Paket ZIP olarak dağıtılır, Git gerekmez: [son kararlı sürüm](https://github.com/avenoxai/avenoxbeyin/releases/latest). Kurulu kasa, paketi açtığın klasörden bağımsız çalışır.

macOS ve Linux'ta komutlar `python3 beyin.py ...`, Windows'ta `py -3 beyin.py ...` ile çalışır.

## Haftalık özet (triage)

```bash
python3 beyin.py triage --human
```

Gelen kutusunu, uzun süredir hareket görmeyen görevleri ve konuları (varsayılan 14 gün, `--stale-days`), son günlerin bilgi ve karar notlarını (varsayılan 7 gün, `--digest-days`; Beyin'in ürettiği listeler sayılmaz) listeler. Hiçbir notu değiştirmez, görev oluşturmaz.

<a id="yeniden-bakılacak-notlar"></a>
**Yeniden bakılacak notlar:** Frontmatter'ındaki `review_at` tarihi gelen notlar en eskisinden başlayarak gösterilir. `--human` ilk 5 notu, JSON çıktısı en çok 20 notu ve toplam sayıyı verir. Özel, emekli, reddedilmiş veya yerine yenisi geçmiş notlar sayılmaz. Triage indeksi kendisi tazelemez; notları yeni değiştirdiysen önce `sync` çalıştır.

Okunamayan gelen kutusu, görev ve companion kaynakları çıktıda `Taranamadi` veya `eksik` diye belirtilir (JSON'da ilgili bölümün `status` alanı). Bilgi ve karar notları bölümü de okuyamadığı dosya varsa sayının eksik olduğunu yazar.

## Kasanın verdiği cevabı sınama

Cevabını bildiğin bir soru ekle, sonra aramanın doğru notu getirip getirmediğine bak:

```bash
python3 beyin.py selftest --add-question "Köprü ne renk boyanacak?" --source notes/Kopru.md --sentence "mavi seçildi"
python3 beyin.py selftest --human
```

Sorular `knowledge/v3/selftest.json` dosyasında durur. Birden fazla not doğru cevap sayılıyorsa soruya `source` yerine `sources` listesi yaz.

`selftest --mode context --limit 3 --budget 8000` ajana gidecek metni sınar: not gelip beklenen cümle kırpılan bölümde kaldıysa `truncated` sayılır; not bütçeye hiç sığmadıysa yalnız kaçan soru olarak görünür. İki kip de mevcut indeksi kullanır; notları yeni değiştirdiysen önce `sync` çalıştır.
