Teşekkürler @fariskaya, güzel soru. Biz de merak ettik ve ölçtük.

60 uydurma ders ve her birine sonradan gelen benzer bir iş yazdık. Araya 240 ilgisiz not koyduk. Her işi yeni bir Claude Code oturumunda (`claude -p`) bir kez sorduk. Tablo, dersin gerçekten bulunup cevapta kullanıldığı iş sayısını gösteriyor:

| İş nasıl soruldu | Beyin var, ders ayrı bir not | Beyin var, ders yalnız iş kaydındaki `Öğrenilen:` satırında | Aynı notlar, Beyin yok |
| --- | --- | --- | --- |
| Dersle aynı sözcüklerle (20) | 19 | 9 | 16 |
| Yakın sözcüklerle (20) | 18 | 7 | 14 |
| Bambaşka sözcüklerle (20) | 1 | 5 | 10 |
| Toplam (60) | 38 | 21 | 40 |

**Ders sonraki işte karşınıza çıkıyor mu?** Ayrı bir notsa ve işi benzer sözcüklerle anlatıyorsanız evet. Bu 40 işin 36'sında Beyin dersi kendiliğinden getirdi.

İki yerde çıkmıyor:

- **İş bambaşka sözcüklerle anlatılınca.** "Kediye hapı ton balığıyla ver" dersi, "Pamuk tabletini yutmuyor" deyince gelmedi. Üstelik Claude, Beyin'li klasörde kendisi de az aradı. Beyin'siz klasör burada daha iyi çıktı, bu bizim eksiğimiz.
- **Ders yalnız iş kaydındaysa.** Beyin açılışta en son kaydı gösteriyor, öncekileri kendiliğinden getirmiyor.

**Bugün işe yarayan tek cümle:** İşi söylerken sonuna şunu ekleyin:

```text
Önce notlarımda bununla ilgili bir ders var mı, bak.
```

En zor 20 işi bu cümleyle yeniden sorduk. Ders ayrı bir notken bulunan sayı 1'den 19'a, yalnız iş kaydındayken 5'ten 20'ye çıktı. Dersi burada Beyin değil, neredeyse hep Claude'un kendi araması buldu. Cümleyi Beyin'siz klasörde denemedik.

Yani işten önce durup sorma fikriniz doğru yere bakıyor. Dersi soruya çevirmeyi, kontrol listesini, `learn --review` ile Rüya'yı ve eski dersin ne zaman silineceğini ise ölçmedik.

Dersler uydurma ve her iş bir kez soruldu, birkaç işlik farklar rastlantı olabilir. Dersler ayrı bir klasördeydi, bu da aramayı kolaylaştırmış olabilir.

Bir merakımız var: "yine" yazan 53 kayıtta ders ayrı bir not muydu, yoksa yalnız iş kaydının içinde mi duruyordu? Kabaca bir sayı bile yeter.
