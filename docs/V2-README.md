# V2 rehberi (eski sürüm)

> **Güncel sürüm V3'tür.** Yeni kurulum ve V2'den geçiş için [README](../README.md) ve
> [SETUP-V3.md](../SETUP-V3.md) kullanılır; V3'e geçişte neyin korunduğu
> [geçiş rehberinde](v3/MIGRATION.md) yazar. Bu sayfa, elinde V1 ya da V2 kasası olanlar için V2'nin
> (son sürümü 2.3.0) nasıl çalıştığını anlatır.

V2, [Obsidian](https://obsidian.md) ile Claude Code, Codex veya Google Antigravity üstünde çalışan
yerel bir Markdown kasasıdır. Hafıza modelin hatırlamasına bırakılmaz: oturum kapanınca bir kanca
konuşmayı özetleyip `daily/` altına yazar, akşam bir derleyici bu günlükleri `knowledge/` altında
makalelere çevirir. İndeks sonraki oturumda bağlama girer.

V3'ten en önemli farkı budur: V3'te arka planda model çağıran özetleyici ve derleyici yoktur.

## Kurulum yolları

Ajanın izleyeceği V2 tarifi [`docs/beyin-v2.md`](beyin-v2.md) dosyasındadır. Ajanına şunu yapıştır:

```text
Read docs/beyin-v2.md in https://github.com/avenoxai/avenoxbeyin and follow it exactly.
```

Bu tek satırlık giriş önce platformu ayırır:
macOS/Linux `SETUP.md` yolunda kalır, yerel
Windows `docs/SETUP-WINDOWS-V2.md` ve PowerShell kurucusuna geçer, WSL ise tamamen aynı Linux dağıtımı
içindeki POSIX yolunu kullanır. Yerel Windows'ta Bash komutları çalıştırılmaz.

Tarifi macOS, Linux veya WSL'de repoyu doğrudan klonlayarak da başlatabilirsin:

```bash
git clone https://github.com/avenoxai/avenoxbeyin.git
cd avenoxbeyin
claude "Read SETUP.md and follow it exactly to set up my second brain from this template."
```

- **Codex:** Aynı klasörde `codex` açıp `SETUP.md` dosyasını uygulat. İlk açılışta proje kancalarını
  `/hooks` ekranından senin onaylaman gerekir.
- **Google Antigravity:** `agy -p "Read SETUP-ANTIGRAVITY.md and follow it exactly to set up my second brain."`
- **Yerel Windows:** `claude "Read docs/SETUP-WINDOWS-V2.md and follow it exactly to set up my second brain."`
  Kurucu PowerShell 7, Python 3, Git ve model CLI'ını çalıştırarak denetler; biri eksikse diske
  hiçbir şey yazmaz. V1 veya V2 kasası yükseltmez, WSL'den taşımaz. Ayrıntı:
  [`docs/WINDOWS-PORT.md`](WINDOWS-PORT.md).

Üç istemci de aynı motoru (`.claude/scripts`) ve kancaları kullanır.

## V1, 2.0, 2.1 veya 2.2 kasasını 2.3'e yükseltme

Yalnız macOS, Linux ve WSL'de. `SETUP.md` mevcut kasayı bulur ve işi `scripts/upgrade.sh` betiğine
bırakır. V3 damgalı kasayı bu betik reddeder.

| Komut | Ne yapar |
| --- | --- |
| `bash scripts/upgrade.sh --vault /tam/yol/kasa --stage check` | Yalnız plan, hiçbir şey değişmez |
| `bash scripts/upgrade.sh --vault /tam/yol/kasa --stage apply` | `check` adımının istediği onay seçenekleriyle uygular |
| `bash scripts/upgrade.sh --vault /tam/yol/kasa --stage finalize` | Denetler, commit atar, sürümü yazar |

- **Korunanlar:** hafıza dosyaların, Dashboard, `CLAUDE.md` ve notların.
- **Üzerine yazılanlar:** `.claude/hooks` altındaki beyin kancaları, `.claude/scripts` altındaki
  motor dosyaları ve `beyin-doktor` ile `gecmis-import` skill'leri. Bunları değiştirdiysen eski
  halleri ilk anlık görüntüdedir.
- **Anlık görüntü:** Betik önce git commit'i alır, git yoksa `~/.avenoxbeyin-yedek` altına doğrulanmış
  kopya koyar. Alamazsa durur.
- **Klasör adı onayı:** Hafıza klasörü `🔮 850-Companion` olmak zorundadır. Adı farklıysa
  (`🔮 850-Echo` gibi) `--confirm-rename` ister; içerik değişmez.
- **Kanca onayı:** `.claude/settings.local.json` içinde V1 kancaları varsa olaylar iki kez
  tetiklenmesin diye silmek için `--confirm-local-hooks` ister. Dosyanın 0600 izinli yedeği kasa
  dışına yazılır, diğer ayarların kalır.
- **Yer tutucular:** `apply` sonunda `{{...}}` kalan dosyaları listeler. `finalize` bunlar doldurulmadan geçmez.
- Onay vermezsen yükseltme başlamaz. Bir denetim geçilmezse `.beyin-version` yazılmaz.
- **Git'e girmiş sırlar:** `settings.local.json` veya `.env` daha önce commit edildiyse betik izlemeyi
  bırakır, dosya diskte kalır. Ama sır git geçmişinde durur: anahtarı sağlayıcıda iptal edip yenile.

## Nasıl çalışır

```
oturum biter (SessionEnd) / konuşma sıkışacak (PreCompact)
        v
flush.py       konuşmanın son bölümünü modele özetletir  ->  daily/YYYY-MM-DD.md
        v
compile.py     değişen günlükleri modele derletir        ->  knowledge/
        v
session-start.sh   hafıza, kurallar, indeks ve son günlüğü sonraki oturuma verir
```

- **Derleme zamanı:** Saat 18'den sonra, günlüğe yeni özet yazan her oturum kapanışında başlar.
  Oturum açılışında da başlar: 18'den önce yalnız derlenmemiş önceki günler, 18'den sonra bugünün
  değişen günlüğü için de. Tek çalışmada en çok üç günlük işler.
- **Gizlilik:** Özet ve derleme metni kullandığın modele gider (`claude -p` veya `agy -p`). Notların
  kendi diskindedir.
- **Maliyet:** Ek API anahtarı veya faturası yoktur; çağrılar mevcut Claude Code veya Antigravity
  hesabının kotasından düşer.
- **Senin tarafın:** `Last-Session.md` ve `Threads.md` dosyalarını yine ajanın kendisi günceller.
- **Eski geçmiş:** `geçmiş import` skill'i ChatGPT, Claude ve Gemini dışa aktarımlarını `daily/`
  altına çevirir.

Kasanın klasörleri `beyin-v2.md` içindeki [PHASE 2](beyin-v2.md#phase-2-create-the-vault-skeleton)
bölümünde listelenir. Kod reposu ve medya dosyalarını kasadan ayrı tutma:
[`docs/PROJECT-WORKFLOW.md`](PROJECT-WORKFLOW.md).

## Gereksinimler ve platformlar

Claude Code veya Antigravity CLI, Obsidian ve Python 3. Python olmadan günlük ve derleme çalışmaz.

| Platform | Durum |
| --- | --- |
| macOS | Kurulum ve masaüstü kısayolu denendi |
| Linux | Motor ve kancalar CI'da test edilir. `.desktop` kısayolu gerçek bir masaüstünde doğrulanmadı |
| WSL | Kasa ve motor aynı dağıtımın Linux dosya sisteminde kalmalı. Windows'taki Obsidian ile karma kullanım doğrulanmadı |
| Yerel Windows | Ayrı PowerShell kurucusu, CI'da test edilir. Canlı bir Codex oturumu doğrulanmadı |

## Bir şey ters giderse

Kasa klasöründe ajanını açıp `beyin doktor` yaz. Kancaları, betikleri, model CLI'ını, günlüklerin
tazeliğini, son derlemeyi, iCloud çakışmalarını ve git durumunu tek tabloda gösterir; kırmızı
satırlar için düzeltme yazar.

## Kaynak ve lisans

Bilgi derleme düzeni Andrej Karpathy'nin
[LLM bilgi tabanı desenine](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
dayanır. Lisans: MIT, [LICENSE](../LICENSE).

## In English (short version)

This page describes the legacy V2. For a new install or an upgrade to the current V3, start at the
[README](../README.md). V2 hooks summarize each session into `daily/` through your existing Claude
Code or Antigravity login, and an evening pass compiles those logs into `knowledge/`. On macOS,
Linux or WSL the agent follows `SETUP.md`; `scripts/upgrade.sh` takes a V1, 2.0, 2.1 or 2.2 vault to
2.3.0. On native Windows it follows `docs/SETUP-WINDOWS-V2.md` instead (clean install only); do not run the
Bash installer or `upgrade.sh` there.
