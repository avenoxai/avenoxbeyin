# Sonuç: kısa belgeler 3.37.0 ağacında (3.38.0 için)

Taban `49e663c2` (3370 hattı, 3.37.0). Dal `claude/docs-merge-3380-8cyjps`. VERSION ve sürüm notu değişmedi.

## İçinde ne var
- İki belge dalı birleşti (`aa83e04e` A-M, `de30aecb` N-Z). `docs/` (sürüm notları hariç): 83 sayfa, 1.293 KB iken 74 sayfa, 642 KB.
- Silinen 9 geçmiş belgesi N-Z dalındandır. Onlara giden bağlantı kalmadı.
- 3.34.0 ile 3.37.0 arasında `docs/` içinde değişen 30 dosyanın bilgisi kısa sayfalara işlendi.
- Dört bağımsız alt ajan, sayfaları dörde bölüp yanlış cümle aradı. Buldukları düzeltildi (`0b7cd6a5`).
- Yeni: `docs/v3/README.md` başında sözcük tablosu (kasa, receipt, kanca, state klasörü); SEMANTIC-TEST-CONTRACT ve PREFERENCES ne işe yaradığını ilk satırda söyler.
- Kabuk bloklarında komutun yanındaki `# açıklama` Mac'in terminalinde komutu bozuyordu. `docs/v3` ve V2-README'de hepsi tabloya ya da metne taşındı.
- README: terminalde klasöre nasıl geçilir, `X.Y.Z` yerine ne yazılır, uzun planın neresine bakılır. Sürüm kutusu aynı.
- SETUP-ANTIGRAVITY: Windows'ta mevcut vault doğrudan V3'e geçer.

## Hangi taraf kazandı
- Her çakışmada kısa yeni metin çerçeve oldu, 3370'in yeni bilgisi içine yazıldı. Eski uzun metin dönmedi.
- 3370'in davranışı kısa metnin şu uyarılarını geçersiz kıldı, çıkarıldı: onarımdan sonra `rollback` dosyaları siler; state taşındıktan sonra `rollback` eski klasöre döner (şimdi reddeder); `restored: 0` hiçbir şey kaldırılmadı demektir (şimdi hata verir).
- PREFERENCES: "bir notu saklamanın üç yolu" tablosu 3370'in evet/hayır biçiminde kaldı, test onu ölçüyor.
- WEB: 3370'teki "`id` ya da `revision` yoksa panodan değiştirilemez" cümlesi alınmadı. Denendi, değişiyor.

## Testler
- Tam koşu 3.13 (Linux, root): 646 modül, 645 geçti. Kalan `v3_extras_kapak_codex_sandbox_test` (`test_a_signal_while_the_run_winds_down...`) değişmemiş `49e663c2` kopyasında da kalıyor.
- Tam koşu `0b7cd6a5` üstündedir. Ondan sonra yalnız üç belge ve SETUP-ANTIGRAVITY'de birer cümle değişti; bağlantı denetimi ve `v3_user_docs_test` yeniden geçti.
- Eski cümleyi tutan tek test değişti: `v3_ingest_server_test`, örnek adres ve anahtar adı.
- Bağlantı ve çapa denetimi (docs, README, SETUP, template, extras, tests, ürün mesajları): kırık yok. Kalan sonuçlar testlerdeki uydurma yollar, `X.Y.Z` örneği ve bir dış depo adresi.
- README'den üç adımda ulaşılmayan sayfa: yalnız örnek kasanın üç notu ve görsel klasörünün README'si.

## Yalnız yama olan
Yok. İzin penceresi açılmadı.

## Görülen ürün hataları (düzeltilmedi)
1. Engellenen güncelleme `update --restore-changed .` yazar; nokta da kopyalanırsa komut hata verir (`beyin_entry.py:1582`).
2. `audit`, 8.000 notluk sentetik kasada iki dakikada bitmedi, 1,4 GB bellek kullandı.
3. Kurulu sürüm yayımlanandan yeniyse `update --rebind-state` `downgrade requires rollback` der. Kurucunun `--rebind-state` seçeneği çalışır.
4. Sır süzgeci açıkken aylık sohbet izi dosyasındaki eski bir sır, o ayın bütün yeni izlerini engeller; mesaj nedeni söylemez.
5. BOM ile kaydedilen `retrieval.json` sessizce yok sayılır.
6. Web Clipper ile alınan mail `internal` kalır, Yakala ile alınan `private` olur.
7. Yakala ajanı `sensitivity: low`, `none`, `yok`, `ordinary` ve `düşük` notları açar, Jev aynılarını yerelde tutar.
8. `state-compact` meşgul indekste hiçbir şey yapmadan 0 ile çıkar.
9. `preferences --hermes-attended-platform cli` kabul edilir ama etkisizdir.
10. Ana sayfa hücresinin gizli yorumu bozulursa `sync --human` ham ayrıştırıcı hatası gösterir.
11. İlk kurulumu geri alan `rollback` boş istemci klasörleri bırakır.

## Dışarıda bırakılan
- Örnek ana sayfalardaki ders ve etkinlik adlarındaki uzun tireler (testler tutuyor), V2 İngilizce rehberindeki tireler ve V2 sayfalarının uzun kabuk betikleri.
- `beyin.md` `avenox.lol`, README `avenox.io` adresini kullanır. Birini test tutuyor, ikisi de bırakıldı.
- Tarihli ölçümler ve canlı istemci kayıtları yeniden ölçülmedi.

## Denenmeyen
- Gerçek Windows, macOS, telefon, iCloud; gerçek istemciler, modeller, ücretli servisler; tarayıcı, Yakala ve Hatırla pencereleri.
- GitHub'dan indirerek güncelleme, eski bir yayına gerçek `rollback`, dış bağlantılar.
- İki alt ajanın denemesinde ürünün kendi güncelleme denetimi GitHub'a bağlandı (`update --rebind-state`); not gönderilmez.
