# Web AI köprüsü (isteğe bağlı paket)

Yerel Obsidian Beyin kasanı, tarayıcıda çalışan web AI uygulamalarıyla (Gemini Web / Gem, ChatGPT, Claude Web) iki yönlü ve kontrollü biçimde bağlayan isteğe bağlı paket.

Yerel ajanlar (Claude Code, Codex, Antigravity) kasaya hook'larla doğrudan erişir; tarayıcıdaki web AI'ların ise yerel diske erişimi yoktur. Bu paket aradaki boşluğu iki komutla kapatır:

1. **Yerel Beyin → Web AI (`ozet`):** `Core.md`, `Kurallar.md`, aktif `Threads.md`, son `Last-Session.md`, son değişen 20 açık görev (dışarıda kalan açık görev varsa sayısıyla), `knowledge/index.md` ve `kopru-config.json` içinde belirttiğin ek referans notlarını tek bir `BEYIN-OZET.md` dosyasında birleştirir.
2. **Web AI → Yerel Beyin (`ayristir`):** Web AI'ın standart `[BEYIN-NOTU]` biçiminde ürettiği kayıtları (Google Docs Markdown dışa aktarımındaki kaçış karakterleri, kalın yazılmış `**tarih:**` ve Türkçe harfli `özet:` gibi alan adları dahil) `trust: untrusted` etiketiyle yapılandırılmış JSON'a ayrıştırır; ajan bunları senin onayınla `beyin.py` üzerinden kasana işler.

Paketin içinde yalnız `web_kopru.py` (tek dosya, Python 3.11+ standart kütüphanesi, sıfır dış bağımlılık), `SKILL.md`, `WEB-AI-TALIMATI.md` ve `kopru-config.example.json` vardır.

## Gizlilik, güvenlik ve veri sınırı

> **Üçüncü parti bulut uyarısı:** Üretilen `BEYIN-OZET.md` dosyasını Google Drive'a ya da bir web AI uygulamasına (Gemini, ChatGPT, Claude Web) yüklediğinde o metin ilgili sağlayıcının koşul ve gizlilik politikalarına tabi olur. İlk gönderimde üretilen dosyanın kendisini yerelde açıp gözden geçir.

- **Çekirdek kurallarla tam uyum:** `web_kopru.py`, kurulu kasadaki çekirdek modülleri (`beyin_v3`, `beyin_v3_sync`, `beyin_v3_jev`, `beyin_v3_secrets`) doğrudan kullanır; gizlilik/güven/sır mantığını ayrı kopyalamaz.
- **Dışarıda bırakılanlar:** `visibility: private`, `remote_allowed: false`, güvenilmeyen (`trust: untrusted` / `false` / `no`, `trusted: false`, Web Clipper kartları), bozuk/kapanmamış frontmatter, NUL baytı, sembolik bağ/junction (Windows OneDrive/Google Drive bulut dosyaları korunur) ve kasa kökündeki `.beyin-remote.json` (`local_only_folders`, `local_only_files`) kurallarına takılan kaynaklar dışa aktarılmaz. Arşivlenmiş ya da yerine başka not geçmiş (`supersedes`) not da çıkmaz (`retired`). Dayandığı notlardan biri bu kurallara takılan makbuz ve onun özetini gösteren sayfa (`daily/v3/`, `knowledge/v3/outcomes.md`) da çıkmaz (`receipt_source_blocked`). `.beyin-remote.json` bozuksa komut fail-closed durur.
- **Çalışma alanı ana sayfaları:** Ana sayfa başka notların değerlerini gösterir. Bu notlardan biri yukarıdaki kurallara takılırsa, bulunamazsa ya da gösterilen değeri artık taşımıyorsa sayfanın tamamı dışarıda bırakılır (`homepage_source_blocked`). Kararı çekirdek, bu makinedeki dizine bakarak verir: sayfa ya da kaynağı son eşitlemeden sonra değiştiyse önce `python3 beyin.py sync` çalıştır.
- **Bilgi dizini:** `knowledge/index.md` içindeki satır, anlattığı not (ilk bağlantısı) yukarıdaki kurallara takılırsa çıkmaz (`index_row_blocked`).
- **Sır eşiği (`v3.25.1`):** Çekirdek sır taramasında herhangi bir gizli değer örüntüsü yakalanan kaynak kısmen maskelenip yollanmak yerine **bütünüyle dışarıda bırakılır** (`contains_secret`).
- **Ağ çağrısı ve dosya izinleri:** `web_kopru.py` ağa hiç çıkmaz ve `__pycache__` yazmaz. Çıktı dosyası aynı dizinde geçici dosyaya (macOS/Linux'ta `0600` izinle; Windows'ta kullanıcı klasörünün mevcut ACL'siyle) yazılıp atomik olarak taşınır. `--dry-run` dosya yazmadan yalnızca hangi kaynakların dahil edilip atlandığını gösterir.

## Kurulum

Bu paket çekirdek kurulumun parçası değildir; kurucu onu kendiliğinden getirmez. Kurulu kasada:

```text
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/web-kopru
```

Windows'ta aynı komutu `py -3` ile çalıştır. İçe aktarmadan önce paketi incelemek için `--plan` kullanabilirsin.

Sonra ajanına **"web köprü kur"** de ya da elle dene:

```text
python3 -I -B .agents/skills/web-kopru/web_kopru.py kontrol --vault . --json
python3 -I -B .agents/skills/web-kopru/web_kopru.py ozet --vault . --dry-run --json
```

`ozet` ve `ayristir`, `secret-patterns.txt` özel sır listesini `beyin.py` ile aynı state klasöründen okur: kasadaki `.beyin-runtime.json` kaydını izler, başka cihazın varsayılan yolunu bu makinenin kendi state klasörüne çevirir. Kayıt bu makinede çözülemeyen bir özel state klasörünü gösteriyorsa (diğer cihazın ya da başka işletim sisteminin özel yolu, göreli yol, erişilemeyen ya da döngülü yol) araç dosya yazmadan durur (`runtime_state_not_found_use_state`); bu makinenin state klasörünü `--state <yol>` ile ver. Yalnız başka cihazın standart varsayılan yolu bu makinenin varsayılanına çevrilir. Özel sır listesi her çalıştırmada önce bir kez okunup doğrulanır: dosya okunamıyor, klasör aranamıyor ya da liste geçersizse araç yine hiçbir şey yazmadan durur. State klasöründe `secret-patterns.txt` hiç yoksa özel liste kullanılmıyor demektir. Kayıt bu makinede var olan bir klasörü gösteriyorsa başka bir `--state` kabul edilmez, bozuk kayıtta da araç durur.

Web AI tarafında (ör. Gemini Gem veya ChatGPT/Claude Project) `WEB-AI-TALIMATI.md` içindeki talimatı yapıştır ve üretilen `BEYIN-OZET.md` dosyasını bilgi kaynağı olarak bağla.

## Nerede denendi ve sınırlar

- **Canlı deneme:** Windows 11 üzerinde Antigravity + Google Drive eklentisi + Gemini Web Gem ile uçtan uca denendi (`BEYIN-OZET.md` Drive'a yerinde güncelleme ve Gemini Web'in Drive `Gelen/` klasörüne yazdığı 5 Google Doc `[BEYIN-NOTU]` kaydının çekilip `Islendi/` klasörüne taşınması).
- **Diğer platformlar:** Linux ve macOS'ta yalnız otomatik birim testleri koşar; canlı denenmedi.
- **Sınırlar:** Otomatik arka plan servisi değildir; yalnız sen "web'e gönder" / "web'den çek" dediğinde çalışır. Bulut taşıma adımı (Antigravity `gdrive` eklentisi, standart `gdrive files update`, `rclone` ya da elle yükleme) kullanıcının seçimine bırakılır.
