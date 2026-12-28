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

Özetler ve `geçmiş import` ile gelen günlükler seçtiğin modele gidebilir ve kotandan düşer.

## Kurulum yolları

Ajanın izleyeceği V2 tarifi [`docs/beyin-v2.md`](beyin-v2.md) dosyasındadır. Ajanına şunu yapıştır:

```text
Read docs/beyin-v2.md in https://github.com/avenoxai/avenoxbeyin and follow it exactly.
```

Bu tek satırlık giriş önce platformu ayırır.
macOS/Linux `SETUP.md` yolunda kalır, yerel
Windows `docs/SETUP-WINDOWS-V2.md` ve PowerShell kurucusuna geçer, WSL ise tamamen aynı Linux dağıtımı
içindeki POSIX yolunu kullanır. Yerel Windows'ta Bash komutları çalıştırılmaz.

Tarifi macOS, Linux veya WSL'de repoyu doğrudan klonlayarak da uygulayabilirsin. [Kurulum adımlarını izle](../SETUP.md).

Yerel Windows'ta yalnız yeni bir V2 kasası için [PowerShell rehberini](SETUP-WINDOWS-V2.md) kullan.

## Bir şey ters giderse

Kasa klasöründe ajanını açıp `beyin doktor` yaz. Kancaları, betikleri, model CLI'ını, günlüklerin
tazeliğini, son derlemeyi, iCloud çakışmalarını ve git durumunu tek tabloda gösterir; kırmızı
satırlar için düzeltme yazar.
