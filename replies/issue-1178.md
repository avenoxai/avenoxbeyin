Teşekkürler @TahaZahit ve @oguzhangokduman. İkinizin yazdıkları sayesinde bunu gerçek Hermes 1.0.0 ve 1.1.1 ile deneyebildik.

Kararımız: bu ayarı şimdilik eklemiyoruz. Bizim #1180'de önerdiğimiz koşul da yetmedi.

Denemede yerel Desktop'ta bir sohbet açtık. Sonra aynı sohbeti uzak bağlantı kipindeki ikinci bir Desktop ile sürdürdük. Eklenti iki turda da aynı bilgiyi gördü: `turn_client()` türü `desktop`, `turn_origin()` boş, klasör kasa. Bu koşulla yazdığımız deneme ayarı, kasadaki özel deneme notunu uzaktaki istemciye de verdi. Uzaktaki istemci bunun için yalan söylemek zorunda bile değil. CLI ve TUI ise hiç tür göndermiyor, yani ayar onlarda zaten çalışmazdı.

Bugün yapabileceğiniz şu: Hermes oturumunu kasa klasöründe açın. Hermes oradaki `AGENTS.md` dosyasını kendisi okuyor. Bu dosya, otomatik bağlam gelmediğinde ajana hafıza dosyalarını okumasını söylüyor. Eksik kalırsa ajandan kasada şu komutu çalıştırmasını isteyin:

```
python3 beyin.py context "konu" --harness hermes
```

Windows'ta `python3` yerine `py -3` yazın.

@oguzhangokduman, kendi eklentin de aynı bilgiye baktığı için uzaktan bağlanan bir Desktop'a bağlam verebilir. Hermes'e yalnız kendi bilgisayarından bağlanıyorsan bu seni etkilemez.

Kararı değiştirecek şey belli: Hermes'in, mesajı gönderen bağlantının aynı bilgisayardan geldiğini her tur için eklentiye bildirmesi. Hermes bunu kendi içinde biliyor ama eklentilere iletmiyor. Bu bilgi gelirse ayar küçük bir iş olur ve hemen yeniden bakarız. O zamana kadar bu kaydı açık tutuyoruz.
