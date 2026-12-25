# Beyin dosya düzenleyen ajana yardım ediyor mu?

Depo kökünde Python 3.11 veya üstüyle çalıştır. Windows'ta `python3` yerine `py -3` kullanılabilir.

```sh
python3 bench/agent_tasks.py --task baski kilit sayim kutu
python3 bench/agent_tasks.py --repeat 2
python3 -m unittest discover -s tests -p v3_agent_tasks_test.py
```

Varsayılan `fake` çevrimdışıdır. Ayrı bir Python süreci sadece istemi ve çalışma klasörünü görür.
Başlık eşleşmesine, sonra ortak kelime başlangıçlarına bakar, eşitlikte seçim yapmaz.
Notta işaretli değeri dönüştürüp dosyayı yazar. Bu, deney düzeneğini sınar.
Gerçek bir modelin ne kadar yarar gördüğünü ölçmek için aynı görevleri gerçek istemciyle çalıştır.

## Canlı deneme

Güncel bir CLI ve oturum açılmış, kişisel not veya talimat içermeyen ayrı bir deneme profili kullan.
Model adını hesabında bulunan sürümle değiştir. İstemci sağlayıcıya veri gönderir ve kotanı kullanabilir.
Önce tek görevi dene. Tüm küme her tekrarda 120 çağrı yapar.

```sh
python3 bench/agent_tasks.py --agent codex --model gpt-5.5 --task baski
python3 bench/agent_tasks.py --agent claude --model sonnet --task baski
```

İstemci varsayılan oturumuyla veya `CODEX_HOME` / `CLAUDE_CONFIG_DIR` ile çalışır.
API anahtarı aktarılmaz. Codex için `exec --ignore-user-config --ignore-rules --ephemeral`,
Claude için `--restricted` desteği gerekir. Geçici klasör ve kapatılan kancalar, işletim
sistemi düzeyinde okuma yalıtımı sağlamaz. Deneme profiline gerçek kasa bağlama.

## Üç koşul

Her görevde aynı yardım metni ve dört JSON dosyası sıfırdan kurulur. Her çağrı yeni süreçte,
yeni klasörde başlar. Sıra görev ve tekrarla döner. İki kasa da 40 yapay notun tamamını içerir.

* `none` yalnız proje ve görev.
* `hooks` proje, kasa ve gerçek `UserPromptSubmit` kancasının verdiği `additionalContext`.
  Betik geçici SQLite dizinini kurar ve görev metnini olduğu gibi kancaya yollar.
  Yanıtı istemin sonuna ekler. Boş dönüşte kendisi arama yapmaz. Sahte ajan Codex biçimini kullanır.
* `search` proje, kasa ve tek ek cümle. “Önce kasa/notes/ altındaki Markdown notlarında konuyu ara.”
  Ajan aramayı kendisi yapar.

Bu deney kancanın getirdiği metni sınar. İstemcinin kancaya güven vermesini, açılış olayını
veya makbuzları sınamaz. Canlı ajan iki kasalı koşulda da dosyaları kendisi okuyabilir.

## Sonucu okuma

Standart çıktıda satır başına bir JSON nesnesi bulunur. İlk satırda ayarlar ve deney verisinin özeti,
ardından her deneme için bir satır, sonda karşılaştırma vardır. Karşılaştırırken Git sürümünü,
istemci sürümünü ve tam model adını da kaydet. Ham istemci çıktısı rapora yazılmaz.

* `pass` için hedef dosyanın tüm JSON içeriği beklenen düzenlemeyle eşleşmeli. Anahtar sırası
  ve boşluklar serbest. Başka dosyaya dokunmak, not değiştirmek veya ek dosya bırakmak başarısızlık.
* `delivered` ilgili not gövdesinin kanca metninde yer aldığını gösterir. `named` isteklerinde
  not başlığı geçer, `described` isteklerinde geçmez. Her grupta 20 görev var.
* `ms` istemci süresine varsa `hook_ms` ekler. Klasör hazırlığı, ilk dizinleme ve puanlama hariçtir.
* `--timeout` istemci başına saniye sınırıdır. Süre aşımı veya çalıştırma hatasında deney durur
  ve kod 1 döner. Yanlış düzenleme deneyi durdurmaz. `complete` üç koşulu da biten görev ve tekrar
  çiftlerini sayar. `hooks_vs_search` içindeki `wins` yalnız kancayla, `losses` yalnız arama cümlesiyle
  doğru düzenlenen çiftleri sayar.

Görevler özellikle kasaya ihtiyaç duyacak şekilde seçildi. `none` tahminle ne kadar ilerlenebildiğini
gösterir. Asıl karşılaştırma aynı notlara erişen `hooks` ve `search` arasındadır.
Genel kodlama başarısı veya gereksiz bağlamın zararı bu görevlerden çıkarılamaz.
