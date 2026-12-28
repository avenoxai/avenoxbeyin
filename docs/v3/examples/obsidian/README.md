# Bahçe rehberi için ilk etiketi hazırla

**Hedef** çocukların bahçedeki bitkileri tanıması. **Proje** bir bahçe rehberi
hazırlamak. **Görev** ise ilk etiketin okunabilirliğini kontrol etmek.

Hedef notuna “Çocuklar bitkileri kendi başlarına ayırt edebilsin” yazıp proje
notuna bağlantı ver. Projeden de hedefe dön. Etiketi kontrol ettiğinde görevi
kapatabilirsin. Bu, rehberin tamamlandığı anlamına gelmez.

## Obsidian'da işleri ve notları listele

1. [Çalışma masası](Calisma-masasi.md) dosyasını aç. GitHub'daysan **Raw** düğmesine
   bas. Metnin tamamını kasada yeni ve boş bir nota kopyala. Notu görev ve bilgi
   klasörlerinin dışında tut.
2. Obsidian'da Bases çekirdek eklentisini aç. Notu Okuma görünümünde açtığında
   iki tablo görmelisin. Kod görüyorsan eklentinin açık olduğunu kontrol et.
3. İşler tablosu `tasks` altındaki `kind: task` kayıtlarını gösterir. Bilgi tablosu
   `knowledge/concepts` ve `knowledge/connections` klasörlerini okur. Klasörlerin
   farklıysa kopyadaki `file.inFolder` yollarını değiştir. Dosyalarını taşıma.
4. Bir işi bulamazsan **Tümü** görünümüne bak. Yine yoksa dosyayı açıp klasörünü
   ve `kind` alanını kontrol et. Görevleri [Beyin üzerinden güncelle](../../MARKDOWN.md#görevler).
   Tablodan doğrudan yazarsan sürüm ve kanıt denetimlerini atlayabilirsin.

**Paylaşmadan önce tabloları kontrol et.** Obsidian dosyaları doğrudan okur.
Beyin'in aramaya almadığı özel veya eski notlar da görünebilir.

## Boş bir deneme kasasında görev oluştur

Aşağıdaki komutları Beyin'in kurulu olduğu deneme kasasının ana klasöründe
sırayla çalıştır. Windows'ta `python3` yerine `py -3` yaz.

Aşağıdaki metni kasa klasöründe `is.json` adıyla kaydet.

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

1. `python3 beyin.py task-create --file is.json` ile görevi oluştur.
   **Sırada** tablosundan açıp doğru dosyaya gittiğini kontrol et.
2. `python3 beyin.py history etiket-kontrol` ile geçmişi oku.
   Son kaydın görev kimliğini, kaynağını ve en dıştaki `revision` değerini kontrol et.
   Elle düzenlediysen dosyadaki sayı geride kalabilir. Geçmiş boşsa, son işlem
   silmeyse veya eşitleme uyarı verdiyse durup kaynağı incele.
3. Yalnızca `revision` değeri **1** ise aşağıdaki metni `degisiklik.json` adıyla kaydet.

```json
{"id":"etiket-kontrol","expected_revision":1,"changes":{"status":"waiting"}}
```

`python3 beyin.py task-update --file degisiklik.json` ile işi beklemeye al.
**Bekleyen** tablosundan açıp sonucu kontrol et. Çakışma olursa numarayı
tahmin etme. Notu ve geçmişini yeniden oku.

## Sol panelde makbuzları gizle

Masaüstünde [CSS dosyasını](sol-panel.css) Görünüm ayarlarındaki CSS parçaları
klasörüne yeni bir adla kaydet. Listeyi yenileyip parçayı aç. Soldaki Dosya
gezgininde kasa kökündeki `receipts` satırının gizlendiğini kontrol et.
Makbuzlar aramada görünür. Satırı tekrar göstermek için parçayı kapat.
