# Video motoru kurulumu

İlk kurulumda ve komut bulunamadığında bu adımları izle. Sürüm farkında
`npx hyperframes <komut> --help` çıktısını esas al.

## Araçları denetle

HyperFrames için Node.js 22+ ve FFmpeg gerekir. Paket klasöründe `python3 on-kontrol.py`
çalıştır (Windows'ta `py -3 on-kontrol.py`). Ajan için `--json` ekle.
Betik kurulum veya indirme yapmaz. `npx --offline --no-install` ile yalnız kurulu
olanı dener. Sürümü ve kurulum ipucunu gösterir. Uyarıda devam eder, zorunlu eksikte
çıkış kodu 1'dir. `--vault "<kasa>"` var olan kasa köküne tek bir geçici dosya
yazıp siler. Klasör açmaz.

Eksikleri bildir, kurulumdan önce onay al. Betiğin önerdiği komutları kullan.
Linux'ta dağıtımın paket yöneticisi veya Node için nvm de olur. Yeni terminalde
`node --version` ve `ffmpeg -version` ile doğrula.

## HyperFrames

İlk çağrıda `npx` paketi indirir. Komutları kasanın dışında, tercihen iş klasörlerinin
kökünde çalıştır. `npx` bulunduğun klasördeki ve üst klasörlerdeki `node_modules/.bin`
kopyalarını çalıştırabilir.

1. `npx hyperframes doctor --json` her zaman 0 döndürür. `ok` alanını ve `checks`
   hatalarını oku. Tarayıcı eksikse `npx hyperframes browser ensure` kullan.
2. `npx hyperframes skills check` ile skill paketine bak. Eksikse **kullanıcıya**
   `npx hyperframes skills` komutunu ver. Kendin çalıştırma. CLI çalışmıyorsa
   `npx skills add heygen-com/hyperframes --all` da olur. Yeni oturum gerekebilir.
3. İlk kurulumda kullanım sayaçlarını anlat. `npx hyperframes telemetry status`
   ile durumu göster. Kullanıcı isterse `npx hyperframes telemetry disable`
   veya `HYPERFRAMES_NO_TELEMETRY=1` ile kapat.
4. Kullanıcının seçtiği kökte `npx hyperframes init <is-klasoru> --skip-skills`
   çalıştır. Skill kurulumunu atlamak için bu seçeneği her zaman ver.

## Her projede

```text
npx hyperframes lint
npx hyperframes check --json
npx hyperframes snapshot
npx hyperframes preview --background
npx hyperframes render --quality draft -o taslak.mp4
npx hyperframes render --quality delivery -o final.mp4
```

- Hata varken render alma. Lint hatası yerleşim ve kontrast denetimini engeller.
  "0 samples" hiçbir şeyin denetlenmediğini gösterir.
- `snapshot` PNG'lerini açıp incele. Son render için kullanıcı onayını bekle.
  Çıktının boş olmadığını ve süreyi `ffprobe` ile doğrula.
- [Araclar.md](sablonlar/Araclar.md) kurulum alanlarına tarihi, üç aracın sürümünü,
  işletim sistemini, iş kökünü ve telemetri kararını yaz. Makineye veya sürüme özgü
  farkları "Bu makineye özel" bölümüne ekle. Sonraki oturumda önce bu kayda bak.
