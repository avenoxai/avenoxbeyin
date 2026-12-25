Merhaba, örneği uydurma parolayla ve bu kadar açık verdiğin için teşekkürler. Aynı sonucu biz de aldık: tırnaklı tam yolda parola nota olduğu gibi giriyordu.

Artık `mysql`, `mysqldump`, `docker login`, `redis-cli`, `sshpass`, `curl -u`, `sqlcmd` ve `bcp` tırnaklı tam yolla çağrıldığında da parola maskeleniyor. Düzeltme #1995 ile geldi. Biz de `find ... -print` ve `Test-Path ... -PathType` gibi zararsız satırların bozulmaması için küçük bir ek yaptık.

3.35.0 ile yayında olacak. Daha önce nota girmiş gerçek bir parola varsa onu değiştirmeni öneririz.

Küçük bir uyarı: Bu kayda gelen, PowerShell'e komut yapıştırmanı isteyen yorum bizden değil ve zararlı. Lütfen o komutu çalıştırma.
