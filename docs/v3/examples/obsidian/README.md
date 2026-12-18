# Hedeften bir sonraki işe

Örnekte bir mahalle bahçesi için bitki rehberi hazırlanıyor. Adlar kurgusal.
Bu düzen isteğe bağlı. Kurulum, eklenti veya yeni bir V3 kayıt türü gerektirmez.

| Kullanıcının söylediği | Nerede yaşar? | Neyi güncelle? |
| --- | --- | --- |
| “Çocuklar buradaki bitkileri tanısın.” | Hedef notu | Amaç, bugünkü durum ve dayanak |
| “Önce üç türü seçelim.” | Proje notu | Seçimin gerekçesi ve hedef bağlantısı |
| “İlk etiketi ben kontrol edeceğim.” | V3 görevi | Yapılabilir tek iş, sahibi ve yalnızca kararlaştırıldıysa tarih |
| “Etiketin okunaklı olup olmadığına döneceğiz.” | Mevcut Threads | Konunun içindeki devam ipucu ve ilgili nota bağlantı |

### Bir ajanla dene

> Önce mevcut hedef dizinini ve proje notunu bul. Aşağıdaki örneği kişisel kararım sayma.
> Yalnızca onayladığım hedefi, kaynağını ve hangi proje ile ilişkili olduğunu kaydet.
> Yakın bir hedef varsa onu güncelle. Yeni not gerekiyorsa elle tutulan dizinden nota,
> nottan dizine ve mevcut projeye bağlan. Projeden de hedefe dönülebilsin.
> Otomatik üretilen dizine elle yazma. İstekten kendiliğinden görev, takvim veya bildirim çıkarma.

Örneğin hedef dizinine `[[Bitkileri tanımak]]`, ilgili proje sayfasına da
`[[Bitkileri tanımak|Bu projeyi neden yapıyoruz?]]` eklenebilir.
Aynı adlı notlar varsa klasörlü yolu kullan. Yeni hedef notunun örnek gövdesi aşağıda.

```markdown
# Bitkileri tanımak

[[Hedefler|Genel bakış]] · [[Bahçe rehberi|İlgili proje]]

Çocuklar bahçedeki bitkileri kendi başlarına ayırt edebilsin.
İlk üç tür seçiliyor. Bir sonraki dönüm noktası ilk etiketin okunabilirlik denemesi.

Kaynak: [[Bahçe toplantısı#Etiketler|6 Mayıs toplantısı]]
```

Kendi kasa düzenini kullan. Eski kurulumdaki isteğe bağlı `⚔️ 200-Goals`
klasörü şart değil. [Oturum hedefi](../../RUNTIME.md) farklı bir amaç taşır.
`beyin.py goal` makineye özel kısa oturum hedefini izler. Varsayılanı kapalıdır.
Bu örnek için açma.

### Yazma ve geri okuma

- Mevcut insan notunu `note-read` ile oku. `note-edit` isteğinde güncel
  `expected_sha256` ve tekil metne yönelik `edits` kullan. Yeni not için
  yolun boş olduğunu doğrula, `expected_sha256: null` ve `content` gönder.
  Çakışmada yeniden oku. Otomatik üretilen dizine elle satır ekleme.
- Önce mevcut görevi ara. Yoksa ve iş kararlaştırıldıysa `task-create` kullan.
  Güncellemeden önce görev notunu ve kimliğini oku. Obsidian’da elle düzenleme
  yaptıysan notun başındaki revision eski kalabilir. Örnekte
  `python3 beyin.py history etiket-kontrol` eşitleme yapar. Son kaydın görev
  kimliğini ve kaynağını doğrula, o kaydın üst düzey `revision` değerini
  `expected_revision` olarak kullan. Geçmiş boşsa, son olay silmeyse veya
  eşitleme uyarı verdiyse işlemi durdur ve kaynağı kontrol et.
  Aşağıdaki iki örnek yalnızca boş bir deneme kasası içindir. İlk girdi
  `python3 beyin.py task-create --file is.json` içindir.

  ```json
  {
    "source": "tasks/Bahçe/etiket-kontrol.md",
    "text": "İlk etiketi okunabilirlik açısından kontrol et.",
    "metadata": {
      "id": "etiket-kontrol",
      "kind": "task",
      "title": "İlk etiketi kontrol et",
      "status": "active",
      "owner": "Bahçe ekibi"
    }
  }
  ```

  Örneğin **yalnız okunan revision gerçekten 1 ise** bekleme değişikliği için
  `python3 beyin.py task-update --file degisiklik.json` girdisi aşağıda.

  ```json
  {"id":"etiket-kontrol","expected_revision":1,"changes":{"status":"waiting"}}
  ```

- Çakışmada numarayı artırıp deneme. Kaynağı tekrar oku, niyet hâlâ geçerliyse
  güncel sürümle yeniden hazırla. Başarılı işlemden sonra kaydı geri oku.
  İptal edilen işi tamamlandı yapma. [Sıkı tamamlama sözleşmesi](../../MARKDOWN.md)
  varsa bitişte gerçek sonuç ve görev kimliğini taşıyan kaynağı göster.
- Threads içinde mevcut açık konuyu yerinde güncelle. Listeyi kopyalama.
  Bir işin kapanması hedefin veya diğer işlerin de bittiğini göstermez.

### Obsidian'da iki canlı liste

1. [Çalışma masası](Calisma-masasi.md) içeriğini **yeni ve boş** bir Markdown
   notuna kopyala. Aynı adda not varsa başka ad seç. Görev ve bilgi klasörlerinin
   dışında tut. Kendi ana sayfandan bağlantı verebilirsin.
2. Önce [Bases](https://obsidian.md/help/bases/syntax) çekirdek eklentisi açıkken
   Okuma görünümünde dene. Kapalıysa sorgular kod olarak kalır. Kurucuda ve
   mevcut eklenti ayarlarında değişiklik yapılmaz.
3. Örnek yalnızca `tasks` altındaki `kind: task` Markdown kayıtlarını ve
   `knowledge/concepts`, `knowledge/connections` notlarını gösterir. Kendi
   klasörlerin farklıysa kopyadaki [file.inFolder](https://obsidian.md/help/bases/functions)
   yollarını kasa köküne göre, büyük harf ve Unicode karakterleri koruyarak değiştir.
   Başka yerdeki görevleri taşıma. Birden çok görev kökü gerekiyorsa bilgi
   listesindeki gibi `or` kullan. Yalnız görmek istediğin dizinleri seç.
4. Görev tablosunda kaynağı açan bağlantı ve hesaplanan sütunlar var. Bases
   kullanıcının yerel dosyalarını okur. Motorun gizlilik, geçersiz kılma ve
   erişim kurallarını uygulamaz. Tabloları paylaşmadan önce özel verileri kontrol et.
   Eski durum adları yalnız Tümü'nde görünebilir. Kaynak alanlarını tabloya
   ekleyip değiştirmek revision ve kanıt denetimini atlar.

### Farklı bir kasa düzeni

Örneğin hem `tasks` hem `İşler/Etiket` dizinini kullanıyorsan ilk sorgudaki
`file.inFolder("tasks")` satırını aşağıdaki grupla değiştir. `file.ext` ve
`note.kind` koşullarını aynı `and` altında tut. Alanı tüm kasaya genişletmek
şablonları ve arşivdeki eski kayıtları da listeye getirebilir.

```yaml
    - or:
        - 'file.inFolder("tasks")'
        - 'file.inFolder("İşler/Etiket")'
```

Deneme kasasında kendi sürümünü kontrol et. Bir görevin başlık ve durumunun
okunduğunu, kaynak bağlantısının doğru alt dizine gittiğini, kapalı işin
Sırada görünmediğini ve yalnız listeyi açmanın görev dosyasını değiştirmediğini
doğrula. Alanlar boşsa V3'ün JSON ön bilgisini elle dönüştürme. Eski kayıtta
`kind` eksikse veya Obsidian alanları okuyamıyorsa dosyayı doğrudan aç ve V3
ile kontrol et. Bu görünüm bütün görevlerin bulunduğunu garanti etmez.

### İsteğe bağlı sol panel

Masaüstünde yalnız sol taraftaki Dosya gezgininin kök `receipts` satırını
gizlemek için [CSS parçasını](sol-panel.css) Görünüm ayarlarındaki
[CSS parçaları klasörüne](https://obsidian.md/help/snippets) **yeni bir adla**
kaydet. Listeyi yenile ve yalnız bu parçayı aç. Aramada bir makbuzu bulup
açabildiğini kontrol et. Dosya gezginini sağda kullanıyorsan veya uygulama
yapısı değişirse kural etkisiz kalabilir. Gizleme güvenlik sağlamaz.
Görev, şablon, günlük ve kişisel klasörler yerinde kalır.

**Geri dönüş.** Parçayı kapat ve satırı doğrula. İstersen yalnızca eklediğin
parçayı, deneme notunu ve verdiğin bağlantıyı kaldır. Mevcut görünüm,
tema ve çalışma alanı dosyalarının üzerine yazma.
