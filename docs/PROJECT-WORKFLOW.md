# Kod ve içerik projelerini kasadan ayrı tutma

`🏰 300-Projects/` projenin **hafızasıdır**; kod deposu veya medya arşivi değildir. Projenin amacını,
kararlarını, bağlantılarını, durumunu ve sıradaki işini burada tut. Git deposu, `node_modules`, ham
video ve render çıktıları kasanın dışında, kendi klasörlerinde kalsın.

```text
~/Documents/AylinOS/🏰 300-Projects/youtube-serisi.md   # bağlam ve kararlar
~/Developer/youtube-site/                              # Git deposu
~/Movies/youtube-serisi/                               # ham medya ve renderlar
```

Klasör sende yoksa kendin aç; V3 kurucusu proje klasörü oluşturmaz.

## Ajanı hangi klasörde açmalı?

- **Planlama, araştırma, içerik takibi:** kasa kökünde.
- **Kod değişikliği:** kod deposunda. O deponun `AGENTS.md`/`CLAUDE.md` kuralları ve testleri geçerlidir.
- **Kod deposunda çalışırken kasanın hafızası da gelsin istersen:** V3'te proje klasörünü
  [Kapı](v3/KAPI.md) ile bağla. Proje yerinde kalır, içine dosya yazılmaz. İstemciyi ve kökleri
  kendin seçmek istersen [global köprü](v3/GLOBAL-BRIDGE.md) var.
- **İkisini aynı oturumda düzenleyeceksen:** istemcinin ek çalışma klasörü özelliğini kullan, kod
  deposunun talimat dosyasını ayrıca okut ve hangi klasörde neye dokunabileceğini açıkça söyle.

İş bitince proje notuna yalnız kalıcı sonucu yaz: commit veya PR bağlantısı, alınan karar, doğrulanan
durum, sıradaki adım. Kaynak kodu kasaya kopyalama.

Bu ayrım bir sandbox değildir. Ajanın hangi dosyaları okuyup yazabileceğini kullandığın istemcinin
kendi izin ve sandbox ayarları belirler.

## Video ve diğer içerik projeleri

Proje notunda brief, kaynaklar, başlık ve kapak kararları, yayın durumu ve dosya konumları dursun.
Ham video, ses, proje dosyası ve son render dışarıda kalsın; böylece iCloud eşitlemesi ve Obsidian
büyük dosyalarla şişmez.

## OpenCode durumu

V3 kurucusu kasaya bir OpenCode eklentisi yerleştirir; OpenCode'u kasa klasöründe açman yeter. Kasa
dışındaki projeler için global köprü isteğe bağlıdır. Eklenti sohbetin tamamını `daily/` günlüğüne
yazmaz. Desteklenen sürümler ve ayrıntılar: [OpenCode rehberi](v3/OPENCODE.md).
