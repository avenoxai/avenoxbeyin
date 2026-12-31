# Sinir Sistemi

İkinci Beyin kasasının ve ona bağlı yerel yapay zeka ajanlarının (**Antigravity**, **Claude Code**, **Codex**) tek ekranda röntgenini çeker.
İsteğe bağlıdır. **Python 3.11+ standart kütüphanesi** dışında hiçbir bağımlılığı yoktur; dış ağa çıkmaz, model çağırmaz, arka plan servisi kurmaz.

![Harita ve Özet](assets/harita-ozet.png)

## Ne işe yarar?

İkinci Beyin zamanla büyüdüğünde şu soruları yanıtlamak zorlaşır:
- Her oturum başında kurallar kaç token yiyor? Gereksiz büyüyen bir kural dosyası var mı?
- Kurulu MCP sunucularından ve becerilerden (skills) hangileri gerçekten kullanılıyor, hangileri son 30 günde hiç çağrılmadı?
- Antigravity, Claude Code ve Codex arasında token kullanımı ve önbellek (cache) isabet oranı ne durumda?
- Kasada kırık `[[wikilink]]`, başka bilgisayarda patlayacak sabit sürücü yolu (`C:\...`) veya 14+ gündür bekleyen Inbox notu var mı?

`sinir_sistemi.py` bu verilerin tamamını yerelden tarar ve iki çıktı üretir:
1. **Obsidian Pano Notu (`Sinir-Sistemi.md`)** — özet tablo, Mermaid bağlantı haritası ve sağlık raporları.
2. **Çevrimdışı İnteraktif HTML Harita (`sinir-sistemi.html`)** — tıklanabilir sistem haritası, model/cache grafiği, kullanılmayan MCP/skill filtresi, kasa sağlığı ve oturum geçmişi.

![Gerçekten Kullanıldı mı?](assets/kullanim-analizi.png)

![Kasa Sağlığı ve Çakışma](assets/kasa-sagligi.png)

*(Görsellerdeki tüm sayılar ve dosya adları sentetik örnek verilerdir.)*

## Kullanım

Depo kökünden kasanıza dokunmadan (salt okunur) denemek için:

```sh
python3 extras/sinir-sistemi/sinir_sistemi.py --vault /kasa/yolu --out-dir /gecici/cikti --open
```

Kasa içine (`🔮 850-Companion/Sinir-Sistemi.md` ve `scripts/sinir-sistemi.html`) doğrudan üretmek için:

```sh
python3 extras/sinir-sistemi/sinir_sistemi.py --vault /kasa/yolu --open
```

Windows'ta `python3` yerine `py -3` kullanabilirsiniz. İsterseniz dosyayı kasanızın `scripts/sinir_sistemi.py` yoluna kopyalayıp argümansız da çalıştırabilirsiniz:

```sh
python3 scripts/sinir_sistemi.py --days 30 --open
```

### Seçenekler

| Parametre | Varsayılan | Açıklama |
| --- | --- | --- |
| `--vault YOL` | Otomatik | Taranacak İkinci Beyin kasa klasörü |
| `--out-dir YOL` | Kasa içi | Verilirse kasaya yazmaz; iki çıktıyı da bu klasöre üretir |
| `--days N` | `30` | İstatistik penceresi (son N gün) |
| `--open` | Kapalı | Üretilen `sinir-sistemi.html` panosunu tarayıcıda açar |

## Gizlilik ve Git ayrımı

- Script yalnızca yerel ayarları (`~/.gemini/config`, `~/.claude`, `~/.codex`) ve kasa notlarını okur; hiçbir veriyi dışarı göndermez.
- Üretilen `Sinir-Sistemi.md` ve `sinir-sistemi.html` dosyaları **makineye özel** istatistik ve oturum başlıkları içerir. Çoklu bilgisayar eşitlemesinde veya açık depolarda bu iki çıktıyı kasanızın `.gitignore` dosyasına eklemeniz önerilir:

```gitignore
🔮 850-Companion/Sinir-Sistemi.md
scripts/sinir-sistemi.html
```

- Otomatik yüklenen kural listesine dahil değildir; oturumlara **0 token** arka plan yükü ekler.
