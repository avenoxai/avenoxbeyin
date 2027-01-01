# Bir dış belgeden proje notu oluşturma ve yeniden doğrulama

Örnek bir sergi rehberinden yalnız son başvuru saatini alacağız. Klasör taraması yok. Diğer satırlar notun dışında kalıyor. Rehber değişince arama eski saati getirmeye devam edebilir. Notu kullanmadan önce kaynağı karşılaştırmak bu yüzden önemli.

## Önce önizle

Boş bir deneme kasasının yanında `rehber.txt` oluştur. İlk satıra `Mavi salon başvuruları 16.30'da kapanır.` yaz. İkinci satıra `Salon kodu K17` yaz. Kasa kökünde aşağıdaki komutu çalıştır. Windows'ta `python3` yerine `py -3` kullan.

```bash
python3 -c "from pathlib import Path; import hashlib; print(hashlib.sha256(Path('../rehber.txt').read_bytes()).hexdigest())"
```

Önizlemede yalnız ilk satır, hedef `notes/mavi-salon.md`, proje `sergi`, görünürlük `internal` ve uzaktaki danışmana gönderim izni `false` var. Tek belgenin bu bilgi için yetkili kaynak olduğunu ve bu alanları aktarmaya iznin olduğunu doğrula. Özel bir bilgiyi bu örneğin görünürlüğüyle kaydetme.

## Onaydan sonra oluştur

Aşağıdaki istekte `BELGE_OZETI` yerine yukarıdaki 64 karakterlik değeri koy. İsteği kasa dışında `../ekle.json` olarak kaydet. Belgeyi tekrar kontrol et. İçeriği değiştiyse önce yeni satırı incele.

```json
{
  "source": "notes/mavi-salon.md",
  "metadata": {
    "id": "sergi-mavi-salon",
    "project": "sergi",
    "visibility": "internal",
    "remote_allowed": false
  },
  "text": "# Mavi salon\n\nMavi salon başvuruları 16.30'da kapanır.\n\nKaynak rehber.txt, satır 1. Dosya SHA256 BELGE_OZETI"
}
```

```bash
python3 beyin.py note-create --file ../ekle.json
python3 beyin.py note-read notes/mavi-salon.md
```

Metni ve erişim alanlarını geri oku. Salon kodu notta yer almamalı. Aynı dosya zaten varsa başka adla bir kopya oluşturma. Var olan notun kaynağını ve içeriğini karşılaştır.

## Kullanırken yeniden doğrula

Dış rehberdeki saati 17.00 yap. İlk komutu tekrar çalıştır. Yeni sonuç, notun gövdesindeki belge özetinden farklı olmalı.

| Sonuç | Nasıl ilerlersin? |
| --- | --- |
| Aynı | Belgenin baytları aynı. Notun gerçekten seçilen satırı yansıttığını ayrıca kontrol et. |
| Farklı | Özeti güncel kabul etme. Satırı tekrar oku. Sadece satır sonlarının değişmesi bile özeti değiştirir. |
| Bulunamadı veya okunamadı | Bilgiyi doğrulayamadığını belirt. Mevcut notu koru. |

**İki ayrı özet var.** Gövdeye yazılan değer dış belgeyi karşılaştırmak içindir. `note-read` yanıtındaki `sha256` ise kasadaki notun sürümünü korur. Onaydan sonra aşağıdaki istekte notun son okunan değerini, eski ve yeni belge özetlerini ayrı ayrı doldur. İsteği `../duzelt.json` olarak kaydet.

```json
{
  "source": "notes/mavi-salon.md",
  "expected_sha256": "NOT_OZETI",
  "edits": [
    {"old": "16.30'da", "new": "17.00'de"},
    {"old": "ESKI_BELGE_OZETI", "new": "YENI_BELGE_OZETI"}
  ]
}
```

```bash
python3 beyin.py note-edit --file ../duzelt.json
python3 beyin.py note-read notes/mavi-salon.md
```

Çakışmada son notu ve belgeyi yeniden incele. Saati ve kaynak satırını birlikte doğrula. [Not yazma komutları](../../MARKDOWN.md) dış belgeyi izlemez. Bu işlem otomatik eskime uyarısı oluşturmaz.
