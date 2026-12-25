# OpenBot ile açık CLI kullanımı

OpenBot ajanından Beyin'e erişmek için kasa yolunu o oturumda belirt. Aşağıdaki komutlar kasa kökünde çalışır. Windows'ta `python3` yerine `py -3` kullan.

```sh
python3 beyin.py context "<soru>" --harness openbot --json
python3 beyin.py receipt --harness openbot --event-id "<tekil>" --summary "<özet>" --ref "<not-yolu>" --json
```

Bu iki komut tek başına kullanılabilir. Makbuzun Markdown kaynağı `harness: manual` ve `client: openbot` içerir. OpenBot'u tanıyan sürüm makbuzu `openbot` olarak indeksler. Önceki sürüm aynı kaynaktan temiz indeks oluşturduğunda makbuzu `manual` olarak okur.

## İsteğe bağlı yerel çalışma alanı köprüsü

Köprüyü yalnız kendin yönettiğin, başka bir işlem tarafından eşzamanlı düzenlenmeyen yerel ajan klasöründe kullan. Önce hangi dosyaların değişeceğini gör, sonra kurulumu çalıştır. Her ajan için `--project-root` tekrarlanabilir.

```sh
python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --print-config
python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --install
```

Plan dosya yollarını ve yapılacak işlemi gösterir. Mevcut talimatlar değişecekse `backup_files` tam yedeğin beklenen yolunu listeler. Kurulum ve kaldırma sonuçları oluşturulan yedeklerin gerçek yollarını gösterir. Kurucu `AGENTS.md` içine işaretli bir blok ve iki dosya yazar.

- `.agents/skills/beyin-v3/SKILL.md`
- `.claude/skills/beyin-v3/SKILL.md`

Kurucu, satır sonları bütünüyle LF veya CRLF olan yönetilen `AGENTS.md` bloğunu ve `SKILL.md` dosyalarını tanır. `--install --replace` mevcut satır sonlarını korur.

3.33.0 ve önceki sürümler bu dosyalara komutları `python` ile yazıyordu. macOS'ta ve çoğu Linux'ta bu ad yoktur ve komut `command not found` ile biter. Güncellemeden sonra aynı `--install` komutunu her ajan klasörü için bir kez daha çalıştır: blok ve beceriler `python3` (Windows için `py -3`) yazan metinle yenilenir. Kaldırma ve devir eski metni de tanır.

Blok ve beceriler mutlak kasa veya çalışma alanı yolu içermez. Ajan, oturumda verilen kasa yolunu kullanır. Sahiplik işareti kasa yolunun özetidir. İkinci bir kasaya devir veya kasa taşındıktan sonra yeniden bağlama için yeni kasadan önce `--print-config --replace`, ardından `--install --replace` çalıştır. Devir yalnız tanınan kurucu şablonlarına uygulanır. Düzenlenmiş beceriler korunur. Önceki deneme sürümünün sahiplik bilgisi içermeyen bloğunu aşağıdaki elle temizleme adımlarıyla incele.

Kurulum, plan ve kaldırma tüm hedefleri önceden denetler. Kasanın içini, kasayı kapsayan dizinleri, geniş kapsamlı kökleri, sembolik bağlantı ve junction içeren yolları reddeder. `AGENTS.md` değişecekse önce mevcut baytlar aynı klasörde `AGENTS.md.bak` veya numaralı bir yedeğe yazılır. Yedekler kişisel ajan talimatları içerebilir. Paylaşıma açmadan önce bunları ve varsa eski deneme sürümünün kaydettiği mutlak yolları gözden geçir.

## Çevrimdışı veritabanı incelemesi

İnceleme için tutarlı, bağımsız bir SQLite anlık görüntüsünü açıkça ver. Canlı veritabanının ana dosyasını tek başına kopyalamak WAL içindeki işlemleri kaybettirebilir. Bağımsız yedeğin yoksa bu adımı atla.

```sh
python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --print-config --openbot-db "<çevrimdışı-yedek.db>"
```

Varsayılan sonuç `db_status: skipped` olur. Verilen yolda dosya yoksa sonuç `absent` olur. Verilen dosya normal yoldan salt okunur açılır. SQLite sorgusu yalnız bellekteki kopyada çalışır. WAL biçimi, yanında günlük veya paylaşımlı bellek dosyası, okuma sırasında saptanan değişiklik, 64 MiB üstü dosya, desteklenmeyen SQLite veya şema için sonuç `unavailable` olur. Köprü DB incelemesi olmadan da kullanılabilir.

Çıktı, seçilen klasöre uyan kaydın sağlayıcı, erişim ve yerleşik hafıza durumunu ve kasanın ek klasörler arasında bulunup bulunmadığını gösterir. Claude için `Workspace only` modundaki `allowManagedHooksOnly` kullanıcı hook'larını sınırlar. Claude kullanıcı hook'ları için `Full access` ve `Use my Claude Code setup` ayarlarının ikisi de gerekir. Açık CLI akışı kendi başına bu izin genişletmesini gerektirmez. Bir sağlayıcı köprüsü ayrıca kurulacaksa kapsamını [global köprü rehberinden](GLOBAL-BRIDGE.md) kontrol et.

## Güncelleme, kaldırma ve geri alma

1. Güncelleme sonrası kasa kökünden `context --harness openbot` komutunu dene. Dış ajan klasörlerine köprü kurmak ayrı bir işlemdir.
2. OpenBot desteği olmayan bir sürüme ya da 3.33.0 veya öncesine dönmeden önce, köprüyü kuran kasanın güncel CLI'ı ile **her** dış ajan klasöründen kaldır. 3.33.0 ve öncesi yenilenmiş bloğu tanımaz, hiçbir dosyaya dokunmadan durur.

   ```sh
   python3 beyin.py bridge --harness openbot --project-root "<ajan-klasörü>" --uninstall
   python3 beyin.py rollback
   ```

3. Geri alma daha önce yapıldıysa eski CLI dış köprüyü ya da yenilenmiş bloğunu tanımaz. Aynı kasayı destekli sürüme yeniden güncelleyip kaldırma komutunu çalıştırabilir ve sonra geri dönebilirsin. Elle temizlemek için önce `AGENTS.md` ile `.bak` dosyasını karşılaştır. Yalnız `<!-- beyin-v3-openbot:start -->` ile `<!-- beyin-v3-openbot:end -->` arasındaki bloğu ve kurulumun eklediği satır ayraçlarını kaldır. İlk kurulum sonrasında eklenen kullanıcı metnini koru. Yukarıdaki iki `SKILL.md` dosyasını ayrı ayrı incele. Yalnız tamamı kurucuya ait, `beyin-v3-openbot-skill` işaretli kopyaları kaldır. Boş dizinler ve yedekler kalabilir. Ayrı kurulan sağlayıcı köprüsünün kendi kaldırma komutu vardır.
4. Eski CLI ile `sync` çalıştır. Kullanıcı notları ve makbuz kaynakları yerinde kalır.

Olağan yazma hatasında kurucu bu işlemde değiştirdiği dosyaları geri yükler. İşlem veya makine aniden kapanırsa açık bir kurulum kalabilir. Çalışan başka bir köprü işlemi olmadığını doğrula, hedeflerle yedekleri karşılaştır ve yalnız yarım kalan işleme ait `.beyin-openbot.lock` dosyasını kaldır. Ardından aynı kasayla planı kontrol edip kurulumu veya kaldırmayı yeniden çalıştır.

Çevrimdışı doğrulama yerel CLI, paket ve çalışma alanı dosyalarını kapsar. OpenBot masaüstü, barındırılan sunucu ve sağlayıcı hook teslimi için canlı istemci doğrulaması ayrıdır. [Gerçek istemci kontrolleri](LIVE-CLIENTS.md).
