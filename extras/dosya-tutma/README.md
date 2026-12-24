# Dosya tutma (isteğe bağlı paket)

Aynı kasada iki oturum açıksa ikisi de aynı notu düzenleyebilir ve birbirinden habersiz kalır. Bu paket, bir oturum notu
düzenlediğinde o nota başka bir oturum az önce yazdıysa ajana tek satır haber verir:

```text
[Dosya tutma] Başka bir oturum da az önce düzenledi: "/kasa/Görevler.md" (Codex, 3 dk önce). Devam etmeden dosyayı
diskten yeniden oku ve öteki oturumun yazdıklarını koru; çelişki varsa kullanıcıya söyle. Yalnız uyarıdır, düzenleme durdurulmadı.
```

Beyin'in [paralel oturum bildirimi](../../docs/v3/PREFERENCES.md#paralel-oturum-bildirimi) (#170) kasada başka bir oturumun
açık olduğunu oturum başına bir kez söyler, hangi nota dokunduğunu bilmez. Bu paket not düzeyinde çalışır: oturumlar farklı
notlardaysa hiç konuşmaz. İkisi birlikte kullanılabilir.

## Ne zaman uyarır

- Başka bir oturum aynı dosyayı son 45 dakikada düzenlediyse (`--dakika` ile 1-1440 arası).
- Aynı düzenleme bir kez söylenir. Öteki oturum yeniden yazarsa yeniden söylenir. (İki oturum aynı anda yazarsa uyarı
  bir kez tekrarlanabilir.)
- İki taraf da haber alır: B, A'nın notuna yazarsa önce B uyarılır, A da nota bir sonraki yazışında uyarılır.
- Biten oturum sayılmaz; kaydı `SessionEnd` ile silinir.
- Aynı dosyanın farklı yazımı (göreli yol, sembolik bağ, Windows ve macOS'ta büyük-küçük harf) tek dosya sayılır.

Claude Code ile Codex aynı kayıt klasörünü kullandığı için birbirini de görür.

## Kurulum (Claude Code)

Kancayı kasanın `.claude/settings.local.json` dosyasına ekleyin. Kasa dışındaki projelerden kasaya yazan oturumlar da
sayılsın isterseniz `~/.claude/settings.json` kullanın. Beyin'in kendi kancalarını değiştirmez.

```json
{"hooks": {
  "PostToolUse": [{"matcher": "Write|Edit|MultiEdit|NotebookEdit", "hooks": [{"type": "command", "timeout": 10,
    "command": "python3 \"/tam/yol/extras/dosya-tutma/dosya_tutma.py\" --kasa \"/kasa\""}]}],
  "SessionEnd": [{"hooks": [{"type": "command", "timeout": 3,
    "command": "python3 \"/tam/yol/extras/dosya-tutma/dosya_tutma.py\" --kasa \"/kasa\""}]}]}}
```

Dosyada `PostToolUse` ya da `SessionEnd` listesi zaten varsa yalnız içteki öğeyi o listeye ekleyin; aynı adlı ikinci bir
anahtar öncekini etkisiz bırakır. Windows'ta `python3` yerine `py -3` yazın ve yollarda `/` kullanın.

## Kurulum (Codex)

Aynı iki kancayı kasanın `.codex/hooks.json` dosyasına ekleyin. Orada Beyin'in kendi kancaları var; dosyanın yerine yazmayın:

```json
{"hooks": {
  "PostToolUse": [{"matcher": "apply_patch", "hooks": [{"type": "command", "timeout": 10,
    "command": "python3 \"/tam/yol/extras/dosya-tutma/dosya_tutma.py\" --kasa \"/kasa\""}]}],
  "SessionEnd": [{"hooks": [{"type": "command", "timeout": 3,
    "command": "python3 \"/tam/yol/extras/dosya-tutma/dosya_tutma.py\" --kasa \"/kasa\""}]}]}}
```

Windows'ta yine `py -3` yazın. Kanca Codex'teki `/hooks` ekranında onaylanmalı; onaylanmamış kanca sessizce atlanır.

Kurulduğunu görmek için ajana kasada bir notu düzenletin: `~/.beyin-dosya-tutma` içinde bir dosya oluşur.

## Kayıtlar

- `~/.beyin-dosya-tutma` (`--kayit <tam yol>` ile değişir): oturum ve not başına bir küçük dosya. Adı iki özetten (hash) oluşur,
  içinde yalnız istemcinin adı yazar. Not adı, not içeriği ve oturum kimliği yazılmaz.
- Kasanın dışındadır; git'e ve dosya eşitlemeye girmez. Klasör kasanın içine düşerse kanca çalışmayı reddeder.
- 24 saatten eski kayıtlar bir sonraki düzenlemede silinir. Klasörde bu kancanın adlandırmadığı dosyalara dokunulmaz.
- Ortak defter ve kilit yoktur, her oturum yalnız kendi dosyasına yazar. Aynı anda yazan iki oturumdan en az biri uyarılır.

## Sınırlar

- **Kilit değildir, düzenlemeyi durdurmaz.** Uyarı ajana aracın sonucuyla birlikte, yazma bittikten sonra ulaşır.
- Yalnız başarılı düzenleme araçlarını görür. Kabuk komutuyla (`sed -i`, `>`), `beyin.py` ile, MCP aracıyla ya da
  Obsidian'da elle yapılan değişikliği görmez.
- Düzenlemeyi sayar, okumayı saymaz: notu yalnız okumuş olan oturum, kendisi yazana kadar haber almaz.
- Alt ajanlar ana oturumun kimliğini taşır, birbirlerine karşı uyarılmaz.
- Açık bırakılan ama işi biten oturum da, `SessionEnd` çalışmadan kapanan (çöken, zorla kapatılan) oturum da süre
  dolana kadar sayılır.
- Codex oturumu ancak kapanınca ya da 30 dakika boşta kalınca bitmiş sayar; kaydı o zamana kadar durur.
- Yalnız bu bilgisayar, yalnız Claude Code ve Codex. Başka makinedeki oturumu görmez.
- Kancanın kendi arızası (bozuk girdi, bulunamayan kasa, yazılamayan klasör) işi durdurmaz; çıkış 1 ile stderr'e yazar.

Kasaya yazmaz, ağ ve model çağrısı yapmaz. Python 3.11+ standart kütüphanesi yeterlidir.

## Kaldırma

İki kanca girdisini ayar dosyasından ve `~/.beyin-dosya-tutma` klasörünü silin.
