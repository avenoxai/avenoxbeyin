# Yöntemi ve uygulama geçmişini elle ayırma

Bir atölyede her prova öncesi yapılan ses kontrolüyle son üç provada yaşananlar aynı notta. Bugün kontrolü yapacak kişinin üç adımı da bulabilmesi, arızayı araştıran kişinin ise ne zaman ne olduğunu görebilmesi gerekiyor.

## Önce

Önce iki soruyu yaz. Prova başlamadan hangi adımları, hangi koşulda uygulayacaksın? Kanal sorunu hangi tarihte başlayıp ne zaman giderildi?

Kurmaca `notes/ses-kontrolu.md` dosyası şöyle başlıyor.

```markdown
# Ses kontrolü

## Prova öncesi
- Konuşma kaydında giriş seviyesini konuşmacı mikrofondayken ölç.
- Kulaklıktan iki kanalı ayrı dinle. 8 Nisan'da sağ kanalda parazit duyuldu.
- Yedek kaydı başlat.

7 Nisan’da iki kanal da temizdi.
9 Nisan'da kablo değişince parazit kesildi.
```

İlk maddedeki ölçüm koşulu talimatla birlikte kalmalı. İkinci maddeyi tümüyle taşırsan sonraki provanın kanal kontrolünü kaybedersin. Cümleleri ayrı değerlendir. Aynı talimat yarın da geçerliyse yöntemde bırak. Hangi denemede ne olduğunu anlatan gözlemi tarihiyle taşı. Örnekte bir kez kablo değiştirilmiş olması her provada kablo değiştirme kuralı koymaya yetmez.

## Sonra

Mevcut dosya yolunu ve `Prova öncesi` başlığını koru. Böylece eski başlığa gelen bağlantılar çalışmaya devam eder. Gerçek notta üst bilgi varsa mevcut kimliği ve erişim ayarlarını koru.

`notes/ses-kontrolu.md`

```markdown
# Ses kontrolü

## Prova öncesi
- Konuşma kaydında giriş seviyesini konuşmacı mikrofondayken ölç.
- Kulaklıktan iki kanalı ayrı dinle.
- Yedek kaydı başlat.

[Prova kayıtları](prova-kayitlari.md)
```

`notes/prova-kayitlari.md`

```markdown
# Prova kayıtları

- 7 Nisan’da iki kanal da temizdi.
- 8 Nisan'da sağ kanalda parazit duyuldu.
- 9 Nisan'da kablo değişince parazit kesildi.

[Ses kontrolü](ses-kontrolu.md#prova-öncesi)
```

[Notları değiştirirken](../../MARKDOWN.md) düzenleme öncesi okuduğun sürümü kullan. Yeni yolu önce denetle. Doluysa başka bir yol seçip bağlantıları uyarla. Önce yeni kaydı oluştur ve geri oku. Dayanak dosyaları varsa her gözlemin bağlantısını koru. Paylaşımdan önce yeni notun proje ve gizlilik ayarlarını doğrula. Örneğin eski notta `visibility: internal` ve `remote_allowed: false` varsa bunları yeni notta da koru. Eski kayıt bu sırada değiştiyse düzenlemeyi durdur ve yeniden oku. İki not aynı kimliği paylaşmamalı. Bir gözlemin hangi adıma ait olduğu anlaşılmıyorsa ilgili adımı işaretle veya ayrımı ertele. Ayrı aramaya gerek yoksa aynı notta iki başlık da yeterli olabilir.

## Sonucu denetle

1. İlk notun kopyasıyla karşılaştır. Üç talimat ve üç gözlem toplamda birer kez durmalı. Her iki bağlantıyı da aç.
2. İki dosyada da değişiklik tamamlanınca kasa kökünde aşağıdaki komutları çalıştır.

```bash
python3 beyin.py sync
python3 beyin.py lint --folder notes
```

Windows'ta `python3` yerine `py -3` kullan. Bağlantı denetimi eksilen bir cümleyi bulamaz. Son olarak ilk notu okuyarak provayı nasıl yapacağını, ikincisini okuyarak parazitin hangi gün kesildiğini yanıtlayabildiğini kontrol et.
