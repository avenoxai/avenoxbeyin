# Sonuç: cevap bekleyen açık kayıtlar

Taban: `origin/maint/taban-20261225c`. Cevap taslakları `replies/` klasöründe. GitHub'a hiçbir şey yazılmadı, PR açılmadı.

## Ne değişti

- **#1534 (kod):** Son eşitlemeden sonra tek not değiştiyse, eşitleme her not için bütün üst klasörleri yeniden kontrol ediyordu. Artık klasör başına bir kez. Okunan her not eskisi gibi tam kontrolden geçiyor. Tek commit, düzeltme olmadan kalan testi var (41 kontrol, sınır 10).
- **Diğer dördü:** kod değişmedi, yalnız cevap var.

| Kayıt | Karar |
| --- | --- |
| #2053 | `args` biçimine bu sürümde geçilmesin |
| #1534 | Neden bulundu, düzeltildi. Windows ölçümü bekleniyor, kayıt açık kalsın |
| #1672 | Neden büyük olasılıkla Tk'nin ekran dışı resme çizmesi. Windows ekranı olmadan değiştirilmedi |
| #1680 | Eksik uyarı tabanda zaten var (#1868). Kapanış için tek komut soruldu |
| #1973 | Ölçüldü, sonuçlar aşağıda |

## Sayılar

**#1534** (3.900 uydurma not, dosya sorgusu başına 100 mikrosaniye gecikmeli Linux taklidi):
- Bir not değiştikten sonraki eşitleme 5,0 saniyeden 0,62 saniyeye indi.
- Tek çekirdekte süreye takılan mesaj 20'de 16'dan 20'de 2'ye, ortanca 4,0 saniyeden 2,3 saniyeye indi. Bağımsız denetçinin çok yüklü makinesinde 8'de 8'den 8'de 6'ya.
- Dört çekirdek boştayken iki sürüm de takılmadı, ortanca 2,7 saniyeden 2,5 saniyeye indi. Kazanç en çok bilgisayar meşgulken.

**#2053** (gerçek `claude -p`, Linux):
- `args` 2.1.139 ile geldi. 2.1.138 onu yok sayıyor, hafıza hatasız biçimde susuyor.
- Kabuğun payı Linux'ta yaklaşık 1 ms (PostToolUse 177,0 ve 176,4 ms).

**#1973** (60 ders, 240 `claude -p` oturumu; dersin gerçekten bulunup kullanıldığı iş):
- Beyin ve ayrı not 38/60, yalnız iş kaydı 21/60, aynı notlar Beyin olmadan 40/60. Toplamda Beyin'in üstünlüğü yok.
- Beyin benzer sözcüklerde önde (37/40, Beyin'siz 30/40), bambaşka sözcüklerde geride (1/20, Beyin'siz 10/20).
- "Önce notlarımda bununla ilgili bir ders var mı, bak." cümlesiyle en zor 20 iş 1'den 19'a, yalnız iş kaydındayken 5'ten 20'ye çıktı (40 ek oturum). Dersi neredeyse hep Claude'un kendi araması buldu, Beyin'siz klasörde denenmedi.

**Testler:** Tam takım, 531 modül, Python 3.13: 529 geçti. Kalan ikisi değişmemiş tabanda da kalıyor: `v3_extras_kapak_codex_sandbox_test` ve `v3_uninstall_user_text_test`. `evaluate_v3.py` geçti. Üç eşitleme testi 3.11 ve 3.12'de de geçti. Eski ve yeni kod binlerce rastgele eşitlemede karşılaştırıldı.

## Bilinen fark

Tarama sürerken bir klasör taşınıp yerine aynı kopyaya giden bir bağlantı konursa, eski kod o notları hemen reddediyordu, yeni kod bir sonraki eşitlemede reddediyor. Dizine yeni metin girmiyor. Hızlı tarama bunu önceden de böyle yapıyordu.

## Bilerek dışarıda bırakılanlar

- **#2053 geçişi:** Kurucu kasayı hangi Claude Code'un açacağını bilemiyor. Geçiş kurucuyu, köprüyü ve `doctor`'ı birlikte değiştirmeli, silinmiş betik mesajları durdurmamalı.
- **#1973 için ürün değişikliği:** Beyin not getirmediğinde Claude az arıyor. Bunu düzeltmek kancaya dokunur, ayrı bir karar.
- **Güncellemeden sonraki ilk eşitlemeler** hala bütün notları okuyor.

## Denetlenmeyenler

- Gerçek Windows ve macOS: Defender, OneDrive, Codex sandbox'ı, Tk ölçekleri, Microsoft Store Python'u.
- Python 3.14 (makinede yok).
- #1973'te her iş bir kez, tek modelle soruldu. `learn --review`, Rüya ve kontrol listesi denenmedi.
