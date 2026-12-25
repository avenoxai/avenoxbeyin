Ölçüm ve kod yerleri için teşekkürler, fariskaya'ya da sürüm denemeleri için. Bu biçime şimdi geçmiyoruz; Windows kaydı bugünkü gibi kalıyor. Nedenleri:

- **Eski sürümler:** `args`, Claude Code değişiklik listesinde 2.1.139 ile geliyor. Hooks belgesi bu alan için en düşük sürüm yazmıyor. Beyin de genel bir alt sınır koymuyor; kendi eki `extras/uzun-cikti` 2.1.121'i destekliyor. Yukarıdaki denemeye göre 2.1.138 `args` alanını yok sayıyor; Windows'ta kanca 127 ile bitiyor, Linux'ta hata göstermeden hiç çalışmıyor. Hafızanın sessizce durması, olay başına kazanılan 0,2 saniyeden pahalı.
- **Sürüme bakmak yetmiyor:** Kurucu kaydı bir kez yazıyor. Aynı kasa sonra başka bir bilgisayarda, başka bir Claude Code kurulumuyla ya da eski sürüme dönülmüş hâliyle açılabilir. Kurulum anındaki sürüm bunu garanti etmez.
- **Kaldırma ve geri alma:** Kurucu kendi kaydını önce `command` metninden tanıyor (`install_v3.py`, `managed_handler`). Yeni biçimde bu metin yalnız `python.exe` yolu olur. Denedik: kayıtlı komut bu yol olduğunda, kullanıcının aynı Python'la çalışan kendi `args` kancası da Beyin'in sayılıyor. Yeni sürümde düzeltsek bile `rollback` ile dönülen eski sürüm bu ayrımı bilmez.
- **Silinmiş betik:** Bugünkü global köprü komutu, betik silinmişse 0 ile çıkıyor. Doğrudan başlatmada Python 2 döndürür; Claude Code bunu engelleme sayar ve makinedeki bütün oturumlarda mesaj durur.

Yeniden bakmak için gerekenler:

1. Desteklenen en düşük Claude Code sürümünün en az 2.1.139 olarak belirlenmesi.
2. Önce yalnız tanıma kodunun (`managed_handler`, doctor'daki `hook_paths`, köprüdeki `hook_arguments`) iki biçimi de `args` ile birlikte ayırt etmesi. Kaydı yazan değişiklik, bir önceki sürüm de bu biçimi tanıyana kadar bekler.
3. Windows'ta gerçek `beyin_v3_hook.py` ile `PostToolUse` dahil uçtan uca bir deneme ve silinmiş betik için bir koruma.

Biz bu biçimi Windows'ta denemedik; sürüm davranışı yukarıdaki yorumdan, `args`'ın geldiği sürüm Claude Code'un değişiklik listesinden.
