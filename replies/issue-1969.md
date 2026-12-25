Merhaba, iki komutu da `--dene` ile, hiçbir şey silmeden gösterdiğin için teşekkürler. Aynı sonucu biz de hemen aldık.

Artık `docker-compose exec` ve `podman-compose exec` de `docker exec` gibi denetleniyor. `mysql -e"DROP TABLE x"` ve `psql -c"DELETE FROM x"` gibi bitişik yazımlar da duruyor. Düzeltme #1970 ile geldi, biz de kapsayıcıdaki komutun çıktısını izleyen küçük bir ek yaptık.

Şunu bilmende yarar var: kapsayıcının içindeki `rm` artık `docker-compose` ile de durur, `docker exec` ile zaten duruyordu. `docker-compose run web rm x` ise henüz denetlenmiyor.

3.35.0 ile yayında olacak.
