# OpenCode

OpenCode'u vault klasöründe aç. Kurucu `.opencode/plugins/beyin-v3.js` dosyasını yazmıştır ve
OpenCode bu klasörde onu kendisi yükler; ayrıca bağlama veya etkinleştirme adımı yoktur.

OpenCode 1.3.4 ve sonrası ile 2.x aynı dosyayı kullanır. Daha eski bir sürüm eklentiyi yüklerken
hata verir: OpenCode'u güncelle, yönetilen dosyayı düzenleme (`beyin.py update` değiştirilmiş
yönetilen dosyada durur).

[Bağlantıyı dene](LIVE-CLIENTS.md#denemeyi-yinelemek)

## Başka projelerden kullanma (isteğe bağlı)

```sh
python3 "/tam/yol/Beynim/beyin.py" bridge --harness opencode --project-root "/tam/yol/Projelerim" --install
```

Köprü yalnız `SessionStart`, `Stop`, `PreCompact` ve `SessionEnd` olaylarını iletir. Vault içinde,
seçilen köklerin dışında ve klasörü okunamayan oturumda sessiz kalır; bu yüzden vault eklentisiyle
birlikte kurulu olması olayları iki kez kaydetmez. Verdiği metnin kapsamı ve eski sürüme dönüş:
[genel köprü](GLOBAL-BRIDGE.md).

## Sınırlar

- Eksik receipt hatırlatması OpenCode'a iletilmez; receipt'i ajan kendisi yazmalıdır.
- Alt ajan oturumları (`parentID` taşıyanlar) yok sayılır.
