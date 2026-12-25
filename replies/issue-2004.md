Merhaba, üç durumu ayrı ayrı ve örnekle yazman işimizi çok kolaylaştırdı. Üçünü de tekrarlayabildik.

Artık `python3 -c`, `bash -c` ve `powershell -Command` içindeki not adları, `Ali'nin planı.md` gibi kesme işaretli adlar ve `Set-Location -Path` ile gidilen klasör görülüyor. Hatırlatma yalnız not gerçekten o sırada değiştiyse çıkıyor. Düzeltme #2005 ile geldi, biz de çok not okunan uzun turlar için küçük bir ek yaptık.

Betiğin içinde önce `cd` ile klasör değiştirilirse (`bash -c "cd notes && echo x >> a.md"`) not henüz görülmüyor.

3.35.0 ile yayında olacak.
