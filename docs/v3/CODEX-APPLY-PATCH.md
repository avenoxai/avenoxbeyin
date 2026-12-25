# Yakala: Codex `apply_patch` okuma sınırı

Katkıcılar içindir. [Yakala](YAKALA.md) ajanı Codex ile çalışırken model, kasa dosyalarını yalnız
Yakala'nın MCP köprüsünden okuyabilmelidir. Kod:
`template/.claude/scripts/beyin_v3_yakala.py` içinde `_agent_codex_permissions`.

## Bugünkü sınır

| Sistem | Codex'e verilen ayar | Yazma | İçerik tahmini |
| --- | --- | --- | --- |
| Linux | Okumayı da reddeden, her işte yeni adlı izin profili | Kapalı | Kapalı, gerçek Codex ile ölçüldü |
| macOS | Linux ile aynı | Kapalı olması beklenir | Gerçek macOS'ta ölçülmedi |
| Windows | `-s read-only` | Kapalı olması beklenir, gerçek Windows'ta ölçülmedi | **Açık** |

Linux ve macOS'ta verilen profil:

```text
-c permissions.beyin_yakala_<32 hex>.filesystem={":root"="deny"}
-c default_permissions="beyin_yakala_<32 hex>"
```

## Neden

`apply_patch`, yazma iznine bakmadan önce yamadaki eski satırları dosyayla karşılaştırır. Salt okuma
kipinde doğru tahmin "yazma engellendi", yanlış tahmin "beklenen satır bulunamadı" hatası verir. Model bu
farkla, okuyamaması gereken bir notun içeriğini sınayabilir. Okumayı da reddeden profilde iki durumda da
aynı okuma hatası döner.

Bu kodu değiştirirken bozma:

- **Linux ve macOS'ta `-s` ekleme.** Profili devre dışı bırakır ve farkı geri getirir.
- **Adı sabitleme.** Kullanıcının aynı adlı profilindeki bir okuma izni birleşip reddi delebilir.
- **Profile okuma izni ekleme.** Daha dar bir izin kök reddini o yol için açar.
- **`--disable apply_patch_freeform` ile yetinme.** Bu bayrak aracı kapatmaz.
- **Yalnız `--strict-config` ile yetinme.** Yönetilen bir izin listesi varsa Codex başka profile
  sessizce dönebilir. Linux ve macOS'taki ön kontrol (`_agent_codex_profile_preflight`) bu yüzden izin
  listesi, yönetilen izin ayarı, macOS yönetim (MDM) ayarı, dolu bulut yapılandırma önbelleği veya
  okunamayan yapılandırma bulunca işi başlatmaz; kart `onay-bekliyor` olur. Windows'ta bu kontrol çalışmaz.
- **Windows'ta kök reddini açma.** Codex'in `elevated` sandbox'ı kök okuma izni ister ve ajan
  `AGENTS.md` yüklenirken durur (kullanıcı ölçümü, Windows 11, Codex 0.155.1, 19.10.2026).

## Kapanmayanlar

- Windows'ta içerik tahmini açıktır; yazma engeli de gerçek Windows'ta ölçülmedi.
- macOS yolu gerçek cihazda ölçülmedi.
- Kancalar, Codex'in kendisi ve Yakala köprüsü güvenilen yerel koddur; bu profil onları sınırlamaz.
- Adlı izin profilleri ölçümde kullanılan Codex sürümlerinde beta özelliğiydi. Yeni sürümde yeniden ölç.

## Yeniden denetlemek

Komutun ve ön kontrolün testleri Codex istemez:

```bash
python3 -m unittest tests.v3_yakala_ajan_codex_review_test
```

Asıl sınırı gerçek Codex ile, Linux veya macOS'ta ölç:

```bash
BEYIN_CODEX_BINARY=/mutlak/yol/codex \
BEYIN_CODEX_EVIDENCE=/mutlak/yol/sonuc.json \
python3 -m unittest tests.v3_yakala_codex_boundary_test -v
```

Test hesap, anahtar veya model hizmeti kullanmaz; geçici kasa ve `127.0.0.1` üzerinde sahte bir model
sunucusu kurar. `BEYIN_CODEX_BINARY` verilmezse ve Windows'ta atlanır; atlanmış test başarı
değildir. Linux'ta `bwrap` gerekir: sistemde yoksa npm paketindeki Codex'i kullan, tek dosyalık sürüm
arşivinde `bwrap` yoktur.

Test şunları arar: doğru ve yanlış tahmin aynı cevabı vermeli, hiçbir dosya değişmemeli, içerik
sızmamalı, köprü normal notu okuyup özel notu reddetmeli, iş `complete` ile bitmeli.

### Son ölçüm

Linux x64, 25.12.2026, resmi Codex ikilileri:

| Codex | Sonuç |
| --- | --- |
| 0.155.1, 0.163.0 | İki test de geçti |
| 0.180.0 | İki test de **kalıyor**, ama okuma sınırı tutuyor |

0.180.0'da yeni dosya ekleme denemesi, `-a never` verilmesine rağmen `approval request failed` ile
reddediliyor ve testin beklediği hata metni bu cevabı tanımıyor. Metin kabul edilince geri kalan
denetimlerin hepsi geçti. Codex'in bu durumda onay istemesi yalnız gizli görünümde (`codex exec`)
ölçüldü; `pencere` görünümünde kullanıcıya onay sorup sormadığı bilinmiyor.

Aynı gün Linux'ta `-s read-only` ile yapılan karşılaştırmada fark 0.163.0 ve 0.180.0'da yine de vardı.
Windows'taki açığın nedeni budur; Windows'un kendisinde ölçüm yapılmadı.

En düşük desteklenen sürüm `CODEX_MIN_VERSION` ile 0.155.1'dir.

## Kaynaklar

- [Codex izin profilleri](https://learn.chatgpt.com/docs/permissions)
- [Codex Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox)
- [`apply_patch` işleyicisi, 0.163.0](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/tools/handlers/apply_patch.rs)
- [Profil ve eski sandbox önceliği, 0.163.0](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/config/mod.rs)
