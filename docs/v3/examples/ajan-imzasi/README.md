# Ajan imzası: bu bölümü kim yazdı?

Aynı kasada birden fazla ajan çalışıyorsa, notu açan kişi hangi bölümün hangi
ajandan geldiğini metne bakarak göremez. Bu örnek, ajanın yazdığı bölümün
sonuna kısa bir imza satırı koyduran isteğe bağlı bir kuraldır.
Kurulum, eklenti veya ayar gerektirmez ve varsayılan davranışı değiştirmez.
İsteyen kendi kurallarına kopyalar.

> **İmza kanıt değildir.** Ajanın kendi beyanıdır. Ajan imzayı unutabilir veya
> modelini yanlış yazabilir. Yazımı kontrol etmek için aşağıdaki
> [kayıtlara](#kanıt-gerekiyorsa) bak.

## Örnek

Kurgusal bir bahçe notunda iki ajan ve kullanıcı birlikte yazmış:

```markdown
# Sulama planı

Domatesler sabah sulanacak, akşam değil.

## Haftalık düzen

Pazartesi ve perşembe, 20 dakika damla sulama.

*Yazan: Claude (Opus 5.5) · 2026-05-06*

## Yağmur haftası

Yağış 10 mm'yi geçerse perşembe sulaması atlanır.

*Yazan: Antigravity · 2026-05-09*
```

İlk cümle kullanıcınındır, bu yüzden imzasızdır. İkinci ajan modelini kesin
bilmediği için yalnız kendi adını yazmıştır.

## Kuralı ekle

`Kurallar.md` her oturumda sınırlı bütçeyle yüklenir. Oraya yalnız kısa kuralı
koy:

```markdown
- **kural:** Yazdığın yeni notun veya eklediğin bölümün sonuna `*Yazan: <ajan> (<model>) · YYYY-MM-DD*` koy; kullanıcının metnine, frontmatter'a ve üretilen dosyalara koyma (ayrıntı: `Kurallar-Detay.md`). **neden:** hangi bölümün hangi ajandan geldiği notta görünsün.
```

Ayrıntıyı aynı klasördeki `Kurallar-Detay.md` notuna ekle:

```markdown
## Ajan imzası

- **Yeni not:** İmza gövdenin son satırıdır.
- **Mevcut nota yeni bölüm:** İmza eklenen bölümün sonuna konur. Tek satırlık
  ekte satır sonuna `(Yazan: <ajan>)` yeter.
- **Ajan metnini düzeltme:** Eski imza kalır. Anlam değiştiyse altına
  `*Düzenleyen: <ajan> (<model>) · YYYY-MM-DD*` eklenir. Yazım düzeltmesinde
  gerekmez.
- **Model:** Kesin bilinmiyorsa parantez yazılmaz, tahmin edilmez.
- **Eski notlar:** Geriye dönük imza eklenmez.
- **İmza konmayan yerler:**
  - Kullanıcının kendi metni. Yalnız ajanın eklediği bölüm imzalanır.
  - Frontmatter. İmza her zaman gövdededir.
  - Üretilen dosyalar: `receipts/`, günlük makbuz görünümleri,
    `knowledge/v3/` ve `generated` işaretli diğer dosyalar.
  - `knowledge/index.md` gibi dizinlerin satırları.
  - Kod, JSON ve yapılandırma dosyaları.
  - `AGENTS.md` ve skill'ler gibi Beyin'in yönettiği dosyalar.
```

Kural tek bir projede geçerliyse metni o projenin `Kurallar.md` dosyasına yaz,
ana dosyada yalnız `[kapsam: <proje>]` etiketli işaretçiyi bırak.

Vazgeçersen kuralı silmen yeterli. Eski imzalar düz metin olarak kalır.

## Kanıt gerekiyorsa

- `receipts/` altındaki makbuzun `harness` alanı, gönderen istemciyi gösterir
  (bazı istemcilerde `manual` yazar). Özet metni yine ajanın beyanıdır.
- `python3 beyin.py session-writes --source "notes/Sulama planı.md"` bir notu
  yazdığı kaydedilen oturumları listeler. Windows'ta `py -3` kullan.

Yazım kayıtları 30 gün saklanır, model adını tutmaz ve her istemciyi kapsamaz.
Kayıt bulunmaması notun değişmediğini göstermez.
[Yazım kaydının sınırları](../../RUNTIME.md) belgede açıklanır.
