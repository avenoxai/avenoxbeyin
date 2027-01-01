# İkinci Beyin V3

İlk kez kuruyorsan [kurulum adımlarını](../../README.md#kurulum) izle. Kurduysan [Günlük komutlar](KOMUTLAR.md) ile başla.

**Bir not gelmiyor mu?** [Önce aramayı dene](KOMUTLAR.md#bir-not-bulunamıyorsa). [Klasörün aramaya açık mı?](PREFERENCES.md#hassas-klasörlerin-korunması) [Mesaj yazınca ne zaman not gelir?](PREFERENCES.md#tur-başı-bağlam-pasaj-düzeyinde-strict-arama)

Belgelerde ve Beyin'in mesajlarında geçen sözcükler:

| Sözcük | Anlamı |
| --- | --- |
| kasa, vault | Beyin'i kurduğun not klasörü |
| istemci | Kullandığın AI uygulaması: Claude Code, Codex ve öbürleri |
| receipt, makbuz, iş kaydı | Biten işin kısa, kaynaklı özeti. `receipts/` klasöründe durur |
| hook, kanca | İstemcinin oturum açılınca veya mesaj gönderince Beyin'i çalıştıran bağlantısı |
| state klasörü | Arama indeksinin ve yedeklerin durduğu, kasanın dışındaki klasör |
| companion | Açılışta okunan hafıza dosyaların (`Core.md`, `Last-Session.md` ve öbürleri) |

Komutları not klasöründe çalıştır. Windows'ta `python3` yerine `py -3` yaz.

- **Kurulum, güncelleme ve yedek**
  - İlk kurulum: [ana sayfa](../../README.md#kurulum) · [Windows'ta kurulum](../../SETUP-WINDOWS.md) · ajan için [kısa kurulum rehberi](../../SETUP-V3.md)
  - Git kullanmadan güncelleme ve geri alma: [Güncelleme rehberi](UPDATE.md)
  - Yarım kalan işlemi tamamlama (`recover`) veya son işlemi geri alma (`rollback`): [Kesinti veya sorun](UPDATE.md#kesinti-veya-sorun) · Beyin'i kaldırma: [Tam kaldırma](UPDATE.md#tam-kaldırma-kalan-bileşenleri-kontrol-et)
  - Şifreli Git yedeği, ZIP ve geri yükleme: [Kasa yedeği](BACKUP.md)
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
  - [Bir dış belgeden yalnız seçilen bilgiyi alıp yeniden doğrulama](examples/dis-belge/README.md)
  - Seçilmiş not alanlarını tek sayfadan düzenleme: [Workspace ana sayfaları](WORKSPACE-HOMEPAGES.md) · [kurmaca örnekler](examples/workspace-homepages/README.md)
- **Yakalama ve web görünümü**
  - Link, dosya veya metni kısayolla kaydetme: [Yakala](YAKALA.md) · kaydettiğini arayıp kopyalama: [Hatırla](YAKALA.md#hatırla-kaydettiğini-geri-getir)
  - Telefondan veya başka cihazdan gelen kutusuna gönderme: [Yakalama sunucusu](INGEST-SERVER.md)
  - Görevleri, receipt'leri ve doktor özetini tarayıcıda görme: [Yerel web görünümü](WEB.md)
- **Gizlilik ve güvenlik**
  - Hafıza taramasına alınmayan klasörler: [Hassas klasörler](PREFERENCES.md#hassas-klasörlerin-korunması) · receipt, not ve görev yazarken bilinen anahtar biçimlerini maskeleme: [Sır süzgeci](PREFERENCES.md#opt-in-sır-süzgeci) (varsayılan kapalı, Yakala'yı kapsamaz)
  - Ajana link verirken prompt injection riski: [Dış içerik güvenliği](DIS-ICERIK-GUVENLIGI.md)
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

## Haftalık özet (triage)

```bash
python3 beyin.py triage --human
```

Gelen kutusunu, uzun süredir hareket görmeyen görevleri ve konuları (varsayılan 14 gün, `--stale-days`), son günlerin bilgi ve karar notlarını (varsayılan 7 gün, `--digest-days`; Beyin'in ürettiği listeler sayılmaz) listeler. Hiçbir notu değiştirmez, görev oluşturmaz.

<a id="yeniden-bakılacak-notlar"></a>
**Yeniden bakılacak notlar:** Frontmatter'ındaki `review_at` tarihi gelen notlar en eskisinden başlayarak gösterilir. `--human` ilk 5 notu, JSON çıktısı en çok 20 notu ve toplam sayıyı verir. Özel, emekli, reddedilmiş veya yerine yenisi geçmiş notlar sayılmaz. Triage indeksi kendisi tazelemez; notları yeni değiştirdiysen önce `sync` çalıştır.

Okunamayan gelen kutusu, görev ve companion kaynakları çıktıda `Taranamadi` veya `eksik` diye belirtilir (JSON'da ilgili bölümün `status` alanı). Bilgi ve karar notları bölümü de okuyamadığı dosya varsa sayının eksik olduğunu yazar.

## Kasanın verdiği cevabı sınama

Kasa içinde `notes` klasörü yoksa oluştur. Burada `Kopru.md` adında yeni bir not aç ve içine `Köprü için mavi seçildi.` yaz. Bu adla bir notun varsa üzerine yazma. Aşağıdaki örnekte kendi notunun yolunu ve içindeki bir cümleyi kullanabilirsin.

```bash
python3 beyin.py sync
python3 beyin.py selftest --add-question "Köprü ne renk boyanacak?" --source notes/Kopru.md --sentence "mavi seçildi"
python3 beyin.py selftest --human
```

Sorular `knowledge/v3/selftest.json` dosyasında durur. Birden fazla not doğru cevap sayılıyorsa soruya `source` yerine `sources` listesi yaz.

`selftest --mode context --limit 3 --budget 8000` ajana gidecek metni sınar: not gelip beklenen cümle kırpılan bölümde kaldıysa `truncated` sayılır; not bütçeye hiç sığmadıysa yalnız kaçan soru olarak görünür. İki kip de mevcut indeksi kullanır; notları yeni değiştirdiysen önce `sync` çalıştır.
