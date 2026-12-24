# Eksik bilgi (isteğe bağlı paket)

Ajan kasada bir şey arar, bulamaz ve işine devam eder; o notun eksik olduğunu siz öğrenmezsiniz. Bu paket ajanın bulamadığı
soruları bu bilgisayarda biriktirir. Listeye bakıp hangi notu yazmanız gerektiğini görürsünüz:

```text
Kasada eksik kalan 2 soru (en çok aranan üstte):
- 3f9a1c02  Fatura hangi adrese kesiliyor?  [yok, 3 kez, son 2026-12-24]
- b81e44d7  Sunum hangi boyutta hazırlanıyor?  [yarım, 1 kez, son 2026-12-22]
```

## Nasıl çalışır

1. Ajan kasada arama yapınca (`beyin.py context`) kanca ona **oturum başına bir kez** hatırlatır: aradığın bilgi çıkmazsa
   soruyu tek komutla yaz, bulduysan bir şey yapma.
2. Ajan bulamadığı soruyu `yaz` ile bırakır.
3. Siz istediğinizde listeye bakarsınız. Notu ekleyince soruyu kapatırsınız.

```bash
python3 extras/eksik-bilgi/eksik_bilgi.py liste
python3 extras/eksik-bilgi/eksik_bilgi.py kapat 3f9a1c02
```

Aynı soru büyük-küçük harf, aksan ve noktalama farkıyla yazılsa da tek satırda sayılır; başka sözcüklerle sorulursa ayrı satır
olur. Kapatılan soru yeniden aranıp bulunamazsa listeye geri gelir.

`context` çıktısındaki `abstained` ve `unmatched_terms` o aramanın sonucunu ajana bildirir; bu paket eksikleri oturumlar
arasında biriktirir. Oturum açılışına satır eklemez ve kullanıcıya soru sordurmaz.

## Kurulum

Claude Code için kasanın `.claude/settings.local.json`, Codex için kasanın `.codex/hooks.json` dosyasına ekleyin:

```json
{"hooks": {"PostToolUse": [{"matcher": "Bash|PowerShell|Read|Grep|Glob", "hooks": [{"type": "command", "timeout": 10,
  "command": "python3 \"/tam/yol/extras/eksik-bilgi/eksik_bilgi.py\" kanca"}]}]}}
```

- Dosyada `PostToolUse` listesi zaten varsa yalnız içteki öğeyi o listeye ekleyin; aynı adlı ikinci bir anahtar öncekini
  etkisiz bırakır.
- Windows'ta `python3` yerine `py -3` yazın ve yollarda `/` kullanın.
- Codex'te kanca `/hooks` ekranında onaylanmalı; onaylanmamış kanca sessizce atlanır.
- Belirli bir klasörün doğrudan okunması da arama sayılsın isterseniz komutun sonuna `--klasor "/kasa/Profil"` ekleyin
  (tekrarlanabilir). Bu, `Read`, `Grep` ve `Glob` araçlarını görür; Codex dosyaları kabukla okuduğu için orada etkisizdir.
- Claude Code her `yaz` komutunda izin sormasın isterseniz `permissions.allow` listesine
  `Bash(python3 "/tam/yol/extras/eksik-bilgi/eksik_bilgi.py" yaz *)` ekleyin.

## Kayıtlar

- `~/.beyin-eksik-bilgi`: soru başına küçük bir JSON dosyası; ajanın yazdığı soru, sonuç (`yok` ya da `kismen`) ve zaman.
  Başka klasör için bütün komutlara `--kayit <tam yol>` ekleyin.
- Kanca arama metnini, sonucunu, not adını ve oturum kimliğini saklamaz. Hatırlatmayı tekrarlamamak için oturum başına, adı
  özet (hash) olan boş bir dosya bırakır; 24 saat sonra silinir.
- Soru en çok 200 karakterdir. Bilinen anahtar ve parola kalıpları reddedilir; bu bir ek önlemdir, her gizli değeri tanımaz.
- Sorular kendiliğinden silinmez. 500 kayıtta yenisi reddedilir ve `yaz` bunu söyler.
- Liste bütün projelerin sorularını birlikte gösterir ve yalnız siz çalıştırınca görünür; hiçbir oturuma kendiliğinden eklenmez.

## Sınırlar

- Eksik olduğuna **ajan karar verir**. Yazmayı unutabilir ya da var olan notu bulamamış olabilir; not yazmadan önce kasada bakın.
- Gizli (`visibility: private`) bir notta duran bilgi de ajan için "bulunamadı"dır.
- Beyin'in her mesajda kendiliğinden getirdiği bağlam kancayı tetiklemez; yalnız ajanın kendi araması tetikler.
- Kanca komutun metnine bakar: `echo "beyin.py context x"` gibi bir komut da hatırlatmayı harcar.
- Kancanın kendi arızası işi durdurmaz; çıkış 1 ile stderr'e yazar.

Kasaya yazmaz, ağ ve model çağrısı yapmaz, Beyin'in iç modüllerini kullanmaz. Python 3.11+ standart kütüphanesi yeterlidir.

## Kaldırma

Kanca girdisini ayar dosyasından ve `~/.beyin-eksik-bilgi` klasörünü silin.
