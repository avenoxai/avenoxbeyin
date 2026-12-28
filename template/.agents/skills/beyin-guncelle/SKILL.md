---
name: beyin-guncelle
description: Beyin'i yeni sürüme günceller, sürümü söyler, güncellemeyi geri alır. "beynimi güncelle", "yeni sürüm var mı", "rollback".
---

# Beyni güncelle

Bu dosyayı düzenleme, yerel ekleri `.agents/skills-local/beyin-guncelle.md` dosyasına yaz. Varsa eki oku ve uygula, güvenlik ve onay kuralları dışında ek önceliklidir.

Tek güncelleme aracı kasa kökündeki `beyin.py` dosyasıdır (Windows'ta `py -3`); curl, copy veya git pull ile güncelleme.

- Yalnız sürüm soruluyorsa: `python3 beyin.py update --check --metadata-only`. Kurulum yapma; bu sonuç paketin kurulabildiğini kanıtlamaz.
- Güncelleme isteniyorsa: `python3 beyin.py update`. İstek izindir, ikinci kez sorma. Kullanıcı seçmedikçe stable sürümde kal. Çıktıdaki `after_update_steps` listesinde yetkin olan adımları uygula, kullanıcıya düşenleri söyle.
- Geri dönülecekse: `python3 beyin.py rollback`, ardından `python3 beyin.py doctor`. Kurulumdan sonra hiç güncelleme olmadıysa bu komut Beyin'i kasadan kaldırır (notlar kalır): bir güncelleme olduğunu bilmiyorsan önce bunu söyle ve onay al.
- Sürüm bildirimi (günlük GitHub kontrolü, varsayılan açık, not göndermez): `python3 beyin.py preferences --update-notifications off` ya da `on`. Tek sürümü susturmak için `python3 beyin.py update --dismiss X.Y.Z`.
- Bileşen susturma ya da açma: `python3 beyin.py preferences --exclude-component <ad>` ya da `--include-component <ad>`, sonraki güncellemede uygulanır. Adlar: `agents_block`, `adapters`, `adapters/hermes`, `adapters/kiro`, `adapters/omp`, `adapters/opencode`, `harnesses/antigravity`, `launchers`, `skills`, `skills/beyin`, `skills/beyin-doktor`, `skills/beyin-guncelle`. `beyin-kontrol` ve `veri-cek` yalnız `skills`, Pi uzantısı yalnız `adapters` ile kapanır. Kullanıcının değiştirdiği dosya korunur.

Yarım işlem, indirme hatası, bozuk paket veya dosya çakışmasında zorlama: notları, kullanıcı skill'lerini ve ayarları koru, sürüm damgasını elle değiştirme, yedekten topluca geri yazma. `Reinstall conflict` çıkarsa dosyayı söyle, beceriye eklenen metni `.agents/skills-local/<ad>.md` dosyasına taşı, kullanıcı onaylarsa `python3 beyin.py update --restore-changed` çalıştır; değişen halin kopyası saklanır. Hook tanımı değiştiyse istemcinin güven incelemesini açıkla, güven kaydı uydurma.

Sonuçta önceki ve yeni sürümü, `doctor` sonucunu, gerekiyorsa yeniden başlatmayı ve açık kalan adımı söyle. Aynı sürümde kalmak başarıdır; yeni sürüm yoksa, erişilemediyse ya da sağlık okunmadıysa "güncellendi" deme. Neyin değiştiğini `https://github.com/avenoxai/avenoxbeyin/releases/tag/vX.Y.Z` notundan en çok üç cümleyle özetle; açamadıysan söyle, tahmin etme. Token, yerel yol, kişisel ayar veya ham log paylaşma.
