Merhaba, hem hatayı hem de dosyanın aslında yazılmış olduğunu göstermen sayesinde sorunu hemen anladık. Aynı sonucu cp1252 kodlamasını taklit ederek aldık.

Artık `bridge --install`, `--uninstall` ve `--print-config` proje yolunda `İ` ya da `ş` olsa da sonucu düzgün yazıyor ve başarı bildiriyor. Düzeltme #2028 ile geldi, biz de terminalin kodlamasını koruyan küçük bir ek yaptık.

Bu hatayı daha önce aldıysan köprü büyük olasılıkla kuruludur. Güncelledikten sonra komutu bir kez daha çalıştırman yeterli.

3.35.0 ile yayında olacak.

Küçük bir uyarı: Bu kayda gelen, PowerShell'e komut yapıştırmanı isteyen yorum bizden değil ve zararlı. Lütfen o komutu çalıştırma.
