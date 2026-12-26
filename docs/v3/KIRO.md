# Kiro (IDE 1.x ve CLI V3)

Beyin kurucusu Kiro bağlantısını kasanın içine kendiliğinden yazar. Ayrı bir kurulum komutu yoktur; [normal kurulum](QUICKSTART.md) yeterlidir. Kiro'nun kendisini sen kurarsın.

## Açmak için

1. Kasa klasörünü Kiro'da aç.
2. Klasöre güven ver, sonra Beyin hook'larını incele ve izin ver: IDE'de Agent Hooks paneli, CLI V3'te `/hooks`. Kurucu senin yerine onay vermez. Güven verilmeyen klasörde Kiro CLI bütün proje hook'larını kapalı tutar (`untrusted-workspace`).
3. Yeni oturum başlat.

Denemek için özel veri içermeyen bir not yaz, kasada `python3 beyin.py sync` çalıştır (Windows'ta `py -3`) ve yeni oturumda o bilgiyi dosya okutmadan sor. Yanıt gelmezse:

```sh
python3 beyin.py doctor --human
python3 beyin.py context "konu" --harness kiro
```

## Kurulan dosyalar

- `.kiro/hooks/beyin-v3.json`: dört hook. Başka `.kiro/hooks/*.json` dosyalarına dokunulmaz.
- `.kiro/skills/`: `.agents/skills` altındaki beş Beyin skill'inin kopyası.
- `AGENTS.md` içindeki Beyin bölümü. Kiro bu dosyayı doğrudan okur.

Kurulumdan önce aynı adla sana ait bir hook dosyası veya skill varsa kurucu onu ezmez, `Unmanaged file conflict` hatasıyla durur.

Beyin skill'lerinin kopyalarını düzenleme: değişiklik öbür kopyalara da geçer ve sonraki güncellemeyi durdurur. Kendi kurallarını `.agents/skills-local/<skill adı>.md` dosyasına yaz ([ayrıntı](UPDATE.md)). İki kopya farklı düzenlendiyse ikisi de korunur ve sonraki oturumdan sonra çakışma `doctor` içinde görünür.

## Hook'lar ne yapar?

| Hook | İş |
| --- | --- |
| `SessionStart` | Açılış bağlamını getirir |
| `UserPromptSubmit` | Mesajla ilgili notları getirir |
| `PostToolUse` (`write` araçları) | Düzenleme yapıldığını kaydeder |
| `Stop` | Tur sonunu kaydeder |

Hook model çağırmaz ve sohbeti arşivlemez. Hata olursa Kiro bağlamsız devam eder.

## Sınırlar

- Kabuk komutuyla değişen dosyada `PostToolUse` çalışmaz. Değişikliği sonraki mesaj veya `beyin.py sync` alır.
- `SessionEnd` bağlı değildir: Kiro belgelerine göre yalnız CLI V3'te vardır. Kiro CLI 3.14.0 `PreCompact`, `PostCompact`, `SubagentStop` ve `PermissionRequest` olaylarını da tanır (25 Aralık 2026'da kurulu programda görüldü); IDE'nin bunları kabul edip etmediği bilinmediği için kurulum kullanmaz.
- [Kiro CLI 3.6 ve sonrası](https://kiro.dev/changelog/cli/3-6/) 3.000 karakteri aşan hook çıktısını dosyaya taşır ve ajana yalnız başını gösterir; açılış tek parça gelsin istersen `python3 beyin.py preferences --companion-context-chars 2500` çalıştır (kasadaki bütün istemcilerin açılışı kısalır).
- Eski IDE 0.x (`.kiro.hook`) ve CLI 2.x profil hook'ları desteklenmez.
- Özel Kiro agent profili skill'leri kendiliğinden yüklemeyebilir. Profilin `resources` ayarına `skill://.kiro/skills/*/SKILL.md` ve gerekirse `file://AGENTS.md` ekle.
- Testler kurulan dosyaları ve hook yanıtlarını denetler. Gerçek Kiro CLI 3.14.0 dört hook'u da yükledi, ama giriş yapılmadığı için hiçbiri çalışırken görülmedi: [canlı denemeler](LIVE-CLIENTS.md).

Kiro belgeleri: [Hooks](https://kiro.dev/docs/hooks/), [olaylar](https://kiro.dev/docs/hooks/types/), [çıktı](https://kiro.dev/docs/hooks/actions/), [AGENTS.md](https://kiro.dev/docs/steering/), [skills](https://kiro.dev/docs/skills/).
