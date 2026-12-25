# V3 kurulumu: ajan için kısa rehber

Kullanıcı tek mesajlık kurulumu istediyse kanonik, checksum doğrulamalı akış
[beyin.md](beyin.md) dosyasındadır. Bu dosya açılmış release paketi veya repo
checkout'u içinden kurulum için kısa başvurudur.

Kullanıcı bu dosyayı takip etmeni istediğinde mevcut desteklenen istemci oturumunda çalış. Yeni hesap, API anahtarı, Mem0, sunucu veya paket yöneticisi kurma. Ortak motor yalnız Python standart kütüphanesini kullanır.

1. Kullanıcının seçtiği vault yolunu kullan. Belirsizse yalnız hangi klasörü kullanacağını sor. Yeni vault isteniyorsa klasörü oluştur; mevcut notları taşıma veya silme.
2. İşletim sistemini ve çalışan Python'u doğrula: macOS/Linux `python3`, Windows `py -3` veya çalışan `python`. Python 3.11+ gerekir. Yorumlayıcı yoksa tek mesajlık akışta [beyin.md](beyin.md) içindeki resmi işletim sistemi yolunu uygula; kuruluymuş gibi devam etme.
3. Resmi sürüm ZIP dosyasını açtığın paket klasöründen (veya kaynak repo kökünden) önce planı al. Windows'ta başa `py -3` yaz:

   ```sh
   python3 scripts/install_v3.py --vault "VAULT_YOLU" --plan
   ```

   Vault'ta not varsa plandaki `index_scope` listelerini göster ve hangi klasörlerin aranmayacağını sor ([beyin.md, 3. adım](beyin.md)). Sonra kur:

   ```sh
   python3 scripts/install_v3.py --vault "VAULT_YOLU"
   ```

   `.beyin-version` olsa da (mevcut V3) aynı paket komutunu kullan; `.beyin-runtime.json` dosyasının `state` klasörü bu makinede varsa ve içinde `v3-install.json` duruyorsa `--state` ile onu ver. Kurulumdan önce vault'taki `beyin.py` veya `.claude/scripts` dosyalarını çalıştırma; klasör başka bir cihazdan, paylaşılan bir kasadan veya klondan gelmiş olabilir. Kurucu `Unmanaged file conflict` derse dosyaları ezme, kullanıcıya bildir. Installer yerel yedek alır ve sistem servisi yüklemez.
4. Kurulan CLI ile kontrol et: `python3 "VAULT_YOLU/beyin.py" doctor`. Hataları ve skill çakışmalarını açıkça bildir. Çalışan servis veya gerçek istemci testi olmadan 'her şey sağlıklı' deme.
5. Codex kullanılıyorsa vault klasöründe yeni oturum açıp `/hooks` üzerinden yeni hook tanımlarını incele ve güven. Trust hashlerini elle yazma; kurulumda trust bypass kullanma. Komutlar "Operation not permitted" derse [Codex'in yazma izni](#codexin-yazma-izni) bölümüne bak. Claude için yeni oturum aç. Antigravity içinde vault klasörünü workspace olarak açıp klasöre güven; headless çalıştırırken `--add-dir "VAULT_YOLU"` kullan. Kiro IDE veya CLI V3 için vault klasörünü aç, Agent Hooks panelinde veya `/hooks` ile Beyin hook'larını incele ve yeni oturum başlat ([Kiro kurulumu](docs/v3/KIRO.md)). Modelden, sentetik bir nottaki bilgiyi yalnız hook context üzerinden döndürmesini isteyerek bağlantıyı doğrula. Gerçek özel veriyi test çıktısına alma. Hermes Agent için profil eklentisini bağla ve `hermes plugins enable beyin-v3` ile etkinleştir. Normal CLI/TUI kullanılıyorsa kasadan `beyin_v3_hermes_compat.py` ile kullanılan Hermes kaynak kopyasına uyarlamayı uygula, sonra Hermes’i yeniden başlat. [Hermes kurulum komutları](docs/v3/HERMES.md#enable-automatic-context-in-the-local-cli-and-tui). OpenCode için güven adımı yok; vault klasöründe OpenCode açmak eklentiyi yükler (`docs/v3/OPENCODE.md`). OMP için de güven adımı yok; vault klasöründe OMP açmak `.omp/hooks/pre/beyin-v3.ts` hook'unu yükler (`docs/v3/OMP.md`). Pi için vault klasöründe `.pi/extensions/beyin-v3.ts` extension'ını incele, proje güvenini onayla ve yeni oturum başlat; vault dışı kullanım açık `--beyin-project-root` kapsamı gerektirir (`docs/v3/PI.md`). OpenBot için kasa kökünde `context --harness openbot` veya `receipt --harness openbot` kullan. İsteğe bağlı yerel çalışma alanı köprüsü ve geri alma adımları [OpenBot rehberinde](docs/v3/OPENBOT.md).
6. Kurucu `beyin`, `beyin-doktor`, `beyin-guncelle`, `beyin-kontrol` ve `veri-cek` başlangıç skill'lerini kurar. Skill'lerin ortak erişim noktası `.agents/skills/`; Claude karşılığı `.claude/skills/`, Kiro karşılığı `.kiro/skills/`. Mevcut skill'ler korunur. Ek skill için yalnız kullanıcının seçtiği dizini `skill-import --source "SKILL_DIZINI"` ile al. Farklı değişiklik varsa kullanıcı metnini koruyup conflict bildir.
7. Mevcut companion kimliğini koru. Yeni kurulumdaki Core boşsa kısa konuşmayla hitap, çalışma alanı ve düşünme ortağından beklentileri öğren; beyin skill'inin kimlik/süreklilik protokolüyle notlara işle. Mevcut kullanıcıya yeniden onboarding yapma. Kurucu başlangıç notlarını yalnız bir kez oluşturur; bunlar kullanıcıya aittir ve güncellemede ezilmez.
8. İş bitince kullanıcıya yalnız vault yolu, çalışan istemci bağlantıları ve varsa tek sonraki adımı söyle. JSON/debug dökümü, global ayarlar veya kişisel bilgileri sohbet çıktısına taşıma.

### Codex'in yazma izni

Beyin'in state klasörü vault dışındadır. Codex'in olağan `workspace-write` ortamı vault dışına yazamaz, bu yüzden `sync`, `recap` ve `receipt` durur, `context` yalnız son okunan notlarla yanıt verir. İki yol var: Codex sorunca komutu onayla ya da klasörü kalıcı olarak yazılabilir yap. İkincisi için kullanıcının onayıyla `~/.codex/config.toml` dosyasına, vault'taki `.beyin-runtime.json` dosyasının `state` yolunu yaz:

```toml
sandbox_mode = "workspace-write"

[sandbox_workspace_write]
writable_roots = ["/state/klasörünün/tam/yolu"]
```

`sandbox_mode` satırı dosyadaki ilk `[...]` başlığından önce durmalı; Windows yolunu tek tırnakla yaz. Yalnız `state` klasörünü ekle, yanındaki `beyin-v3-modules` klasörünü ekleme: oradaki kod kancalarda çalışır. Dosyada `default_permissions` varsa bu ayarları onunla birleştirme. Kaynak: [Codex ayar başvurusu](https://developers.openai.com/codex/config-reference). Windows'ta yetmezse: [state klasörü listelenemiyorsa](docs/v3/UPDATE.md#sandbox-içindeki-istemci-state-klasörünü-listeleyemiyorsa-1680).

### Terminalden `beyin` ile açma

İlk geri okuma başarılı olduktan sonra, isteğe bağlı bir ek olarak kullanıcıya hangi CLI ile açmak istediğini sor (ör. `agy`, `codex`, `claude`). Seçerse kurulu kasada `python3 beyin.py launcher install --default codex --add-path` çalıştır; seçtiği adı kullan. Windows'ta `py -3` kullan. Bu işlem komutu yalnız bu kullanıcı için kurar ve gerekirse kullanıcı PATH ayarına ekler. Yeni terminal aç; Windows'ta gerekirse oturumu kapatıp aç. Seçim yapılmazsa PATH ayarına dokunulmaz. `needs_attention` görülürse kasa kuruludur; launcher mesajını bildir. Windows'ta konsol komutu standart CPython kurulumundaki pip/ensurepip başlatıcısını kullanır. Komut çakışması varsa mevcut komutu koru. Etkin kabukta önceden tanımlanmış bir alias veya fonksiyon varsa önceliğini kullanıcı yönetir (PowerShell: `Get-Command beyin -All`, bash/zsh: `type -a beyin`).

`beyin` seçilen istemciyi kendi hesabı ve ayarlarıyla kasada açar. `beyin agy` veya `beyin claude` tek seferlik seçimdir. İstemci adından sonraki argümanlar CLI'ya iletilir. Windows'ta .exe ve standart global npm komutları boşluk, tırnak ve shell karakterlerini ayrı argüman olarak alır. Özel yazılmış .cmd/.bat dosyalarında shell karakterli argümanlar reddedilir. `beyin doctor` kasa komutunu çalıştırır. `beyin launcher configure --default claude` varsayılanı değiştirir. Örnek izin tercihi: `beyin launcher configure --client claude --permission plan`. Codex için `read-only` ve `workspace-write`, Claude için `plan` ve `default` desteklenir. Her istemcide ilk tercih `inherit` olup kendi ayarlarını kullanır. `beyin launcher status` tercihleri gösterir. Eksik komutu `python3 beyin.py launcher repair` ile geri getir. Kasayı silmeden önce `python3 beyin.py launcher uninstall` ile kullanıcı komutunu ve eklenen PATH kaydını kaldır. Kasayı launcher içermeyen eski bir sürüme geri almadan ya da eski bir kurucuyla kaldırmadan önce de `python3 beyin.py launcher uninstall` çalıştır; eski sürüm bu komutu tanımadığı için kullanıcı düzeyindeki `beyin` komutu ve profil bloğu yerinde kalır ve elle silinmesi gerekir.

## Kullanıcıya açıklanacak sınır

Not kaydedildiğinde dosya kalıcıdır. İndeks oturum başı, mesaj gönderimi ve tur sonu gibi hook noktalarında tazelenir; istemciler kapalıyken sürekli arka plan hizmeti çalışmaz. Gerektiğinde kurulan CLI `sync` komutu anında tazeler. Çalışma sonuçları yapılandırılmış receipt ile kaydedilir; bütün özel sohbet geçmişi kendiliğinden içeri alınmaz.

Basit scalar YAML ve JSON frontmatter desteklenir. Karmaşık YAML görünür uyarı üretir; sessizce yanlış metadata çıkarılmaz. Önce kaynak not okunarak ihtiyaç duyulan alanlar anlaşılır. Yeni görev `task-create --file TASK_JSON` ile oluşturulur; JSON şeması kurulu beyin skill'indedir. Kaynak task güncellemesi `task-update` ile expected revision kullanır; conflict durumunda güncel kaydı oku.

İsteğe bağlı Jev danışmanı kurulumun parçası değildir, kapalı gelir ve kurucu onu sormaz. Kullanıcı açıkça istemedikçe gündeme getirme; ortamda bir API anahtarı bulunmasını onay sayma. Laya'yı veya PyTorch'u Beyin'in ortamına kurma, anahtarı komuta yazma. Adımlar ve sınırlar: [docs/v3/JEV.md](docs/v3/JEV.md).

Güncelleme: bu makinede kurulmuş vault içinde `python3 beyin.py update`; yalnız kontrol için `update --check`. Başka yerden gelen bir vault'ta yukarıdaki 3. adımı uygula. Geri alma: `python3 beyin.py rollback`. Kesilen güncellemeyi sürdürmek için `python3 beyin.py recover`. Windows'ta `py -3` kullan. Değiştirilmiş yönetilen dosyada conflict varsa kullanıcı değişikliğini koru; `git reset` veya elle dosya kopyalayarak geçme. İlk temiz kurulum geri alınınca giriş komutu da kaldırılır; tekrar kurmak için resmi ZIP installer'ını kullan. Ayrıntılar: [güncelleme rehberi](docs/v3/UPDATE.md).

Platform kanıtı ve kalan doğrulamalar: [docs/v3/PLATFORM-TESTS.md](docs/v3/PLATFORM-TESTS.md).

## Kullanıcının tüketim tercihi

Kurulumdan sonra kullanıcı isterse beyin skill'i ile Normal/Ekonomik/Manuel tercihini uygula. Varsayılanı sormadan değiştirme. “15 dakikada kontrol” yerel olay kontrolleri arasındaki minimum aralıktır; model çağıran periyodik iş kurma. `beyin.py preferences` mevcut ayarı gösterir. [Tercihler](docs/v3/PREFERENCES.md).

Sürüm bildirimi varsayılan açıktır: günde en fazla bir kez GitHub sürüm bilgisi okunur, not gönderilmez, otomatik kurulum yapılmaz. Kapatma: `python3 beyin.py preferences --update-notifications off`.
