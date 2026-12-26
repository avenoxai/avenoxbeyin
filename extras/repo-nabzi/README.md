# Repo nabzı (isteğe bağlı paket)

Kasa projenin hafızasını, kod deposu kodu tutar ([neden ayrı](../../docs/PROJECT-WORKFLOW.md)). Beyin bu yüzden bir depoda
commit'siz kalan işi ya da hiç itilmemiş bir dalı görmez. Bu paket, verdiğin klasörlerdeki Git depolarına bakar ve yarım
kalan işi söyler:

```text
$ python3 extras/repo-nabzi/nabiz.py ~/Developer
# Repo nabzı (2026-12-26 21:32)

12 depo tarandı, 3 tanesinde açık iş var. Fetch yapılmadı.

## Açık iş

- **youtube-site**: 4 dosyada commit'siz değişiklik; itilmemiş commit: `main` 3
- **ornek-api**: yalnız bu bilgisayardaki dal: `deneme/onbellek`; 1 stash
- **notlar-botu**: uzak deposu yok, yedeği yalnız bu bilgisayarda

## Son 7 günde çalışılan

- **youtube-site**: 9 commit, sonuncusu 2026-12-26
```

## Kullanım

Kurulum yok; Python 3.11+ ve Git yeter. Windows'ta `python3` yerine `py -3` yaz.

| Seçenek | Ne yapar |
| --- | --- |
| `KLASÖR ...` | Bir depo ya da depoların durduğu klasör; birden çok yazılabilir |
| `--gun 14` | "Son çalışılan" bölümünün penceresi, varsayılan 7 gün |
| `--derinlik 3` | Klasörün kaç kat altına bakılacağı, varsayılan 2. Bulunan bir deponun içine girilmez |
| `--json` | Aynı bilgiyi JSON olarak yazar |

Verilen klasörlerden biri yoksa çıkış kodu 1 olur, bulunanlar yine taranır.

**Ajana yaptırmak için** [SKILL.md](SKILL.md) dosyasını skill olarak ekle. Ajan nabzı alır, açık işi olan projelerin kasadaki
notuna `beyin.py context` ile bakar ve geride kalan notu söyler. Notu sen isteyince günceller.

```sh
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/repo-nabzi --plan
python3 beyin.py skill-import --source /yol/avenoxbeyin/extras/repo-nabzi
```

## Neye dokunmaz

- **Yazmaz.** Depoya, kasaya ya da ayarlara dosya yazmaz; kanca kurmaz. `git status` index'i yenilemesin diye
  `GIT_OPTIONAL_LOCKS=0` ile çalışır.
- **Ağa çıkmaz.** Fetch yapmaz. "İtilmemiş", bu bilgisayarın son fetch ya da push'ta gördüğü hale göredir.
- **İçerik göstermez.** Çıktıda klasör ve dal adları, sayılar ve tarihler vardır. Commit mesajı, dosya adı ve içinde anahtar
  olabilen uzak depo adresi yoktur. JSON'da deponun tam yolu da yazar.
- Depo ayarındaki `core.fsmonitor` programı çalıştırılmaz. Yine de `git status`, depoda tanımlı `clean` filtresini (ör. Git
  LFS) çalıştırabilir; yalnız güvendiğin depoların durduğu klasörü ver.

## Sınırlar

- Sembolik bağlantı ve Windows junction izlenmez.
- Okunamayan depo (ör. sahibi başka kullanıcı olan) atlanmaz, "okunamadı" diye yazılır.
- Ana depo da tarandıysa ek worktree'lerde yalnız o klasörün kendi değişiklikleri yazılır; dallar ve stash bir kez sayılır.
- Alt modüllerin içindeki değişiklik sayılmaz.
