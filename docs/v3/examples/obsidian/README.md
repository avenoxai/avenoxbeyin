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
> Yakın bir hedef varsa onu güncelle. Yeni not gerekiyorsa dizinden nota,
> nottan dizine ve mevcut projeye bağlan. Projeden de hedefe dönülebilsin.
> İstekten kendiliğinden görev, takvim veya bildirim çıkarma.

Örneğin hedef dizinine `[[Bitkileri tanımak]]`, ilgili proje sayfasına da
`[[Bitkileri tanımak|Bu projeyi neden yapıyoruz?]]` eklenebilir.
Aynı adlı notlar varsa klasörlü yolu kullan. Yeni hedef notunun örnek gövdesi:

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
  Güncellemede aynı görevin güncel kimliğini ve revision değerini kaynaktan oku.
  Örneğin **yalnız okunan revision gerçekten 4 ise** bekleme değişikliği için
  `python3 beyin.py task-update --file degisiklik.json` girdisi şöyle olabilir:

  ```json
  {"id":"etiket-kontrol","expected_revision":4,"changes":{"status":"waiting"}}
  ```

- Çakışmada numarayı artırıp deneme. Kaynağı tekrar oku, niyet hâlâ geçerliyse
  güncel sürümle yeniden hazırla. Başarılı işlemden sonra kaydı geri oku.
  İptal edilen işi tamamlandı yapma. [Sıkı tamamlama sözleşmesi](../../MARKDOWN.md)
  varsa bitişte gerçek sonuç ve görev kimliğini taşıyan kaynağı göster.
- Threads içinde mevcut açık konuyu yerinde güncelle. Listeyi kopyalama.
  Bir işin kapanması hedefin veya diğer işlerin de bittiğini göstermez.
