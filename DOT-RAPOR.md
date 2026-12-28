# Dot: Ekler turu 2

28 Aralık 2026, 23:00 UTC. Taban: c7c3830be845133dc5e045a31cb926c312e11607.
İlk turun 12 kabulü main'e birleşti; önceki 26 kararın raporu: [dot/ekler](https://github.com/avenoxai/avenoxbeyin/blob/dot/ekler/DOT-RAPOR.md).

## Kararlar

- #3513 | bırak | 4de5448801d370372ff12d334ba9de091fcfde0e | Silme onayı sınırını değiştiren platforma bağlı davranış; düşük riskli sıradan hata olarak alınamaz.
- #3512 | bırak | 2ef642f81a765a3eaea68af0ef60dce2c39bdba3 | Koruyucu komut filtresi değişiyor; bağımsız güvenlik ve platform doğrulaması olmadan kabul edilmedi.
- #3511 | bırak | 2e95aeef2e8955f778f75475c2b7789029e9ddfe | Yazma sınırının geniş kapsamlı değişimi ve ek dokümantasyon; bağımsız güvenlik incelemesi gerektiriyor.

## Test ve belirsizlik

Üç PR'ın dosya kapsamı, başlığı, head ve değişiklik boyutu kontrol edildi. Güvenlik sınırı davranışlarını değiştirdikleri için düşük riskli bakım turunda kodları birleştirilmedi ve güvenlik açığı yeniden üretilmedi. Test çalıştırılmadı; doğruluk iddiası yok. Bu turda sadece bu rapor değişti.
#3515 Web Köprü ve #3508, #3509, #3514, #3516 çekirdek alanı Echo kapsamında.

## Katkıcı yanıt taslakları

**#3513:** Bu ayrıntı için teşekkürler, emek vermişsin. Silme onayı davranışını etkilediği için daha kapsamlı incelemeye ayırıyoruz.

**#3512:** Koruma tarafındaki katkın için teşekkürler. Bu değişikliği aceleye getirmeden bağımsız değerlendirmek istiyoruz.

**#3511:** Eline sağlık, bu konuyu gündeme taşıman değerli. Yazma sınırına dokunduğu için ayrı güvenlik değerlendirmesinde ele alacağız.
