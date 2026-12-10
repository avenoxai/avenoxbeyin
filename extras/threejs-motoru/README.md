# three.js motoru (isteğe bağlı paket)

Ajanına (Claude Code, Codex, Antigravity `agy`) three.js ile 3B sahne yaptırmak için çalışan bir
başlangıç düzeni. "Motor" burada oyun motoru değil, çalışma düzeni demek: proje iskeleti, ajanın kendi
karesine bakmasını sağlayan araç, sahne kuralları ve görünüm taktikleri. Ajan sahneyi başlıksız bir
tarayıcıda açar, kare alır, kareye bakar ve düzeltir; her hareket tek bir saate bağlı olduğu için aynı
an her seferinde aynı kareyi verir. Karakter ya da araç varsa önce boş bir döner tablada kurulur.

Paketin içinde: ajan yönergesi (`SKILL.md`), görünüm taktikleri ([TAKTIKLER.md](TAKTIKLER.md)),
kahraman rehberi ([KAHRAMAN.md](KAHRAMAN.md)), topluluk skill'leri notu ([TOPLULUK.md](TOPLULUK.md)),
üç araç (`arac/`) ve proje şablonu (`sablon/`).

## Ne ister

- Python 3.11+ (ön kontrol için)
- Node 18+ ve npm
- Chrome ya da Edge (Chromium tabanlı; kurulu olan kullanılır, tarayıcı indirilmez)
- Proje klasöründe `npm install three playwright-core`. Bu bir indirmedir; ajan çalıştırmadan önce sorar.
- İsteğe bağlı: kayıt (`--kayit`) için Playwright'in ffmpeg'i. Yoksa kareler yine alınır.

## Kurulum

Kurulu kasada, indirdiğin ya da klonladığın deponun yoluyla:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/threejs-motoru
```

Windows'ta aynı komutu `py -3` ile çalıştır. Sonra ajanına **"three.js motorunu kur"** de. Ajan kasanın
dışında bir proje klasörü açar, şablonu oraya kopyalar ve ön kontrolü çalıştırır. Elle de bakabilirsin:

```text
python3 .agents/skills/threejs-motoru/arac/kontrol.py --proje <proje klasörü>
```

## Ajana söyleyebileceklerin

- "Şu referans görselden bir three.js sahnesi yap; her turda render'ı referansın yanına koy."
- "Kendi kendine oynayan 20 saniyelik bir döngü yap, başı ve sonu dikişsiz birleşsin."
- "Parkta bisiklet süren bir karakter sahnesi yap; karakteri önce döner tablada kur."
- "Şu sahnenin neden oyun gibi durduğuna bak; ışık, malzeme ve kamera açısından eleştir."

## Neye güvenebilirsin

10 Aralık 2026'da dört modelle (Opus 5.5, Sonnet 5.5, Fable 5.2, Gemini 4 Neon) 17 sahne yaptırdık:

- 17 sahnenin hepsi kendi denetimimizde konsol hatasız ve bir M5 Max'te 60 fps verdi (60 tarayıcının
  kare tavanı; zayıf donanım ölçülmedi).
- Aynı prompt, Opus 5.5: taktikler ve referans görsel olmadan 23 dakika, onlarla 51 dakika sürdü ve
  sonuç görünür biçimde daha iyiydi. Sonnet 5.5'te sonuç karışıktı. Tek koşu; ölçüm değil gözlem.
- Karakterli sahnede (Fable 5.2, 128 dakika) eller ve kollar ilk turda yanlıştı; 57 dakikalık ayrı bir
  düzeltme turu gerekti. Döner tabla adımı bu yüzden var.
- Topluluk sinematik skill'i üç sahnede denendi: post zinciri r187'de değişiklik istemeden çalıştı ve
  görünümü belirgin iyileştirdi; varsayılan sayıları üç sahnenin üçünde de yeniden ayarlamak gerekti;
  su, kaya, kumaş ve ağaç modellemesinde yol göstermedi.
- **Kötü:** ses. Hiçbir ajan sesi dinleyemedi. Hareket yalnız kare dizilerinden görüldü.

Bu sayılar o tarihte o modellerde gözlendi, kesin hüküm değil.

## Gizlilik

Paket hiçbir şeyi dışarı göndermez; tarayıcı yereldeki dosyaları açar, araçlar yalnız 127.0.0.1'de
dinler ve yalnız proje klasöründeki dosyaları verir (kasa ya da ev klasörü sunulmaz). Referans görseli bir görsel modeline ürettirmek senin aracın ve kararındır. Topluluk skill'i ya
da npm paketi kurmak dışarıdan kod indirmektir; ajan kurmadan önce sorar.

## Sınırlar

- Windows ve Linux'ta canlı denenmedi; yalnız birim testleri çalıştı.
- three r187 ile yazıldı. Sürüm ilerledikçe API değişebilir; şüphede ajan `node_modules/three`
  kaynağına bakar.
- Ses ve akıcılık insan kulağı ve gözü ister. Kulak ve göz paketi (`extras/kulak-goz`) kuruluysa
  ajan kaydı ona izletebilir; zorunlu değil.
- Paket içe aktarıldıktan sonra senindir. Taktikleri ve kuralları kendi sahnelerine göre değiştirebilirsin.
