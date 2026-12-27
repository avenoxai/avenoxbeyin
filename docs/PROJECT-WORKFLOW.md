# Kod ve içerik projelerini kasadan ayrı tutma

Kod deposu ve ham medya kendi klasörlerinde kalsın. Kasada bir proje notu aç. Örneğin `🏰 300-Projects/youtube-serisi.md` içine amacını, kararlarını ve dosyaların konumlarını yaz. Klasör yoksa kendin oluştur.

## Ajanı hangi klasörde açmalı?

- **Planlama, araştırma, içerik takibi:** kasa kökünde.
- **Kod değişikliği:** kod deposunda. O deponun `AGENTS.md`/`CLAUDE.md` kuralları ve testleri geçerlidir.
- **Kod deposunda çalışırken kasanın hafızası da gelsin istersen:** V3'te proje klasörünü
  [Kapı](v3/KAPI.md) ile bağla. Proje yerinde kalır. İstemciyi ve kökleri
  kendin seçmek istersen [global köprü](v3/GLOBAL-BRIDGE.md) var.
- **İkisini aynı oturumda düzenleyeceksen:** istemcinin ek çalışma klasörü özelliğini kullan, kod
  deposunun talimat dosyasını ayrıca okut ve hangi klasörde neye dokunabileceğini açıkça söyle.

İş bitince proje notuna yalnız kalıcı sonucu yaz: commit veya PR bağlantısı, alınan karar, doğrulanan
durum, sıradaki adım. Kaynak kodu kasaya kopyalama.

Bu ayrım bir sandbox değildir. Ajanın hangi dosyaları okuyup yazabileceğini kullandığın istemcinin
kendi izin ve sandbox ayarları belirler.
