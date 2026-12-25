# Sonuç: belge denetiminde bulunan hatalar

Taban: `maint/taban-20261225d` (`c9896e4f`, 3.34.0). Liste: `claude/docs-n-z-verification-o5wlrd` dalındaki SONUC.md, 20 madde.

## Ne girdi (29 düzeltme commit'i, her birinde düzeltme olmadan kalan bir test)
- **3** `rollback`, kurucunun onardığı dosyayı yeniden silmiyor. Asıl durum tabanda düzelmişti; kalan, kurulum kaydındaki kopyanın eksik ya da bozuk olmasıydı.
- **4** State ya da kasa taşındıktan sonra `rollback` eski klasöre dönmüyor, hiçbir şeyi değiştirmeden duruyor. Yarıda kalan taşımada `recover` komutunu söylüyor.
- **5** `--uninstall` state klasörünü kasadan buluyor. Kopya kasada asıl kasanın kaydını silmiyor; yarıda kalırsa aynı komut bitiriyor.
- **6** İlk kurulumu geri alan `rollback`, `beyin` komutunu da kaldırıyor. **7** ve **8** Kurucu ve doctor doğru adımı söylüyor; `update` davranışı değişmedi.
- **9** Doctor silinen kanca kaydını bildiriyor, JSON `status` bozuk exclusions dosyasını sayıyor, ilk `sync` öncesi `not_synced` diyor. **10** Hariç tutulan AGENTS.md bloğuna yönlendirme yok.
- **11** `revision` ya da `id` olmayan görev güncelleniyor. **12** Boş `checkpoint` başarılı demiyor; boş ya da yanlış yazılmış kart eski kartı silmiyor.
- **13** Sayaç, öğrenme kaydı ve işaret dosyaları 0600. **15** Kilitli indekste `busy`. **16** Salt okunur hücre onarılabiliyor. **17** Eksik tarama `partial`; `--modes foo` kullanım hatası veriyor.
- **18** Dört parça: kısayol örneği, `--help`, `kaldir` ve Hatırla'nın önerdiği arama.

## Sayılar
- Taban, 3.13: 530 modül, 1 kaldı (`v3_extras_kapak_codex_sandbox_test`, beklenen).
- Bu dal, 3.13 (`9e85740c`, son kod commit'i; dört parça halinde): 531 modül, yalnız aynı test kaldı.
- `scripts/evaluate_v3.py`: 16/16 geçti, çıktı tabanla aynı.
- Her sonucu ayrı bir ajan bozmaya çalıştı. En önemli bulgu: 5'in ilk hâli kopya kasada asıl kaydı siliyordu. Bulgular ek commit'lerle düzeltildi.

## Dışarıda bırakılan
- **14:** Hedef temizliği denendi; özellik açıkken 30 günü geçen hedef her sıradan mesajda siliniyor. `receipt_evidence_snapshot` yalnız okundu: özet, durum ve tarih tutuyor, kullanıcı metni yok. Ek koda değmez.
- **#2053:** Yapılmadı. `args` 2.1.139 ile geliyor, daha eski sürümde hafıza kancası çalışmıyor; Beyin genel bir alt sınır koymuyor. Ayrıntı: `replies/issue-2053.md`.
- Yalnız `include_goal` içeren kart artık `failed` döner (eskiden hedefi yazardı). Belgelenmemiş bir biçim; eski kart korunur.

## Left for the maintainer
19 ve 20'nin komutu izin istedi, kimse yanıtlayamadığı için bırakıldı. İkisi de uygulanmadı ve denenmiş sayılmamalı.

**19, `SETUP.md` MODE A PHASE 2.** Neden: şablonda `.agents/skills` gerçek klasör; `ln -s` içine kırık `skills/skills` bağı koyuyor.
```diff
-ln -s "../.claude/skills" "{{VAULT_PATH}}/.agents/skills"
+for skill in ./template/.agents/skills/*/; do
+  rm -r "{{VAULT_PATH}}/.agents/skills/$(basename "$skill")"
+done
+rmdir "{{VAULT_PATH}}/.agents/skills" && ln -s "../.claude/skills" "{{VAULT_PATH}}/.agents/skills"
```
**20, `SETUP-WINDOWS.md:24` ve `scripts/skill.beyin-doktor.windows.md:352`.** Neden: V3'e geçiş varken "yol yok" diyorlar. Skill değişince yeni SHA-256'sı `install_v3.py` içindeki `V2_STOCK_DOCTOR_HASHES` listesine eklenmeli, yoksa V3'e geçiş dosya çakışmasıyla durur. `docs/WINDOWS-PORT.md:47` de aynı şeyi söylüyor.
```diff
-4. **Upgrading an existing v1 vault is out of scope.** Never run
+4. **An existing vault goes to V3** (step 3 of [SETUP-V3.md](SETUP-V3.md)), not through this file. Never run
-... Windows'ta yükseltme yolu yok: yeni bir vault kurup hafıza dosyalarını elle taşı.
+... Windows'ta doğrudan V3'e geç: önce `py -3 scripts/install_v3.py --vault "VAULT_YOLU" --plan`, sonra aynı komut `--plan` olmadan.
```

## Sürüm notu cümleleri
- State klasörünü ya da kasayı taşıdıktan sonra `rollback` artık eski klasöre dönüp boş bir hafıza başlatmıyor.
- `--uninstall` özel state klasörünü kendisi buluyor, yarıda kalırsa aynı komutla tamamlanıyor.
- Doctor, silinmiş kanca kaydını ve nasıl geri getirileceğini söylüyor.
- Boş ya da yanlış yazılmış bir `checkpoint` artık başarılı görünmüyor ve kayıtlı kartı silmiyor.
- Elle yazılmış, `revision` alanı olmayan görevler güncellenebiliyor.
- İndeks kullanımdayken `state-compact` hata yerine meşgul olduğunu söylüyor.
- Ana sayfadaki salt okunur bilgiyi kaynağın güncel değerine döndürünce uyarı kapanıyor.
- Yakala'nın önerdiği kısayol her sistemde geçerli; kaldırırken bilgisayarda kalan AudD anahtarı ve kopya kaydı söyleniyor.

## Denenmeyen
- Gerçek Windows ve macOS, Python 3.14, gerçek istemciler. Python 3.11'de yalnız yeni testler ve ilgili modüllerin bir kısmı koştu.
- 15: bağımsız denetimin kilit denemesi izin istediği için bırakıldı; yalnız kendi testleri var. Komut `busy` demeden önce yine yaklaşık 10 saniye bekliyor.
- State klasörü kurucu çalıştırılmadan elle taşınırsa `sync` eski yolda yine boş veritabanı açar. Yarıda kalan taşıma çok erken durduysa eski sürümün `rollback` kodu çalışır.
- Belge dalları (`docs-n-z`, `docs-a-m`) `rollback` ve `--uninstall` uyarılarını eski davranışla anlatıyor; birleştirirken güncellenmeli.
