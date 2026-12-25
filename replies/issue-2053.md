Teşekkürler @zPfizer ve @fariskaya, ölçümleriniz işimizi çok kolaylaştırdı. Öneri doğru yönde, ama bu sürümde açmıyoruz. Nedeni eski Claude Code sürümleri.

Bizim Linux denemelerimiz de @fariskaya'nın bulduğuyla aynı çıktı:

| Claude Code | `args` taşıyan kanca |
| --- | --- |
| 2.1.138 | `args` yok sayılıyor, hafıza çalışmıyor. Linux'ta hata da görünmüyor |
| 2.1.139 ve 2.1.358 | Doğru çalışıyor. Boşluk, `ğ`, `$HOME`, `%PATH%` ve tırnak olduğu gibi geçiyor |

@fariskaya'nın denemesinde 2.1.138 Windows'ta 127 hatası verdi, 2.1.302 ise doğru çalıştı. @zPfizer'ın yazdığı gibi en düşük sürüm 2.1.139, Linux'ta biz de doğruladık.

Kurucu, kasayı hangi Claude Code'un açacağını güvenle bilemiyor, çünkü aynı bilgisayarda birden fazla sürüm bulunabiliyor. Eski bir sürümde hafıza tümüyle durur. Düzenleme başına 0,2 saniye için bu riski almak istemedik. Silinmiş bir kasanın bütün mesajları durdurmaması için köprüye de ayrı bir koruma gerekiyor.

Linux'ta kabuğun payı yaklaşık 1 milisaniye, orada değiştirecek bir şey yok. Kazanç yalnız Windows'ta.

Bir haber daha: Claude Code 2.1.333 notlarında Windows'ta kancaların Git Bash altında daha hızlı başladığı yazıyor. Belki farkın bir kısmı güncellemeyle kapanmıştır.

@zPfizer, yardım etmek isterseniz tek bir deneme yeter: boş bir deneme kasasında, 2.1.333 ya da daha yeni bir Claude Code ile bir bugünkü kayıtla, bir de `args` biçimiyle birkaç dosya düzenleyin. Bize sürümü, gördüğünüz süre farkını ve Python'un nereden kurulu olduğunu (python.org ya da Microsoft Store) yazmanız yeterli. Fark sürüyorsa kurucuyu, köprüyü ve `doctor`'ı birlikte değiştiririz. Kayıt açık kalıyor.
