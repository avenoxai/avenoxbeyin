# Eski notlarını Beyin'e taşı

Beyin'e boş başlama. Bu araç Notion, Google Keep, ChatGPT ve Claude'dan indirdiğin arşivi ya da `.md` ve `.txt` dolu bir
klasörü okur, kasanda `Eski Notlar` klasörüne yazar. İnternete bağlanmaz, arşivini değiştirmez. Bilgisayarında Python 3.11
veya üstü ve kurulu bir Beyin (3.37.0 veya üstü) olmalı.

## Kullanım

1. Arşivini indir ve kasanın dışında bir yere koy. Zip'i açman gerekmez.

   | Nereden | Nasıl |
   | --- | --- |
   | Notion | Settings, General, Export all workspace content. Biçim: Markdown & CSV |
   | Google Keep | [takeout.google.com](https://takeout.google.com), yalnız Keep'i seç |
   | ChatGPT | Settings, Data controls, Export data |
   | Claude | Settings, Privacy, Export data |
   | Apple Notes | Mac'te notları seç, Dosya menüsünden Markdown olarak dışa aktar. Çıkan klasörü ver |

2. [aktar.py](aktar.py) dosyasını indir ve önce ne geleceğine bak. Windows'ta `python3` yerine `py -3` yaz:

   ```bash
   python3 aktar.py ~/Downloads/arsiv.zip --vault ~/Beynim
   ```

3. Liste doğruysa aynı komutu sonuna `--yaz` ekleyip çalıştır. Sonra ajanına eski bir notunu sor.

İstemediğin konular için `--atla` ekle: `--atla sağlık --atla maaş`. Bu sözcük geçen kayıtlar alınmaz.
Vazgeçersen kasadaki `Eski Notlar` klasörünü sil.

Zaten Obsidian kullanıyorsan bu araca gerek yok: `.md` dosyalarının klasörünü olduğu gibi kasana kopyala.

## Ne nasıl gelir?

- **Notlar** (Notion, Keep, klasör) eksiksiz gelir ve hemen aranır. Notion sayfaları klasörlerini korur, tabloların satırları
  liste olur. Resimler ve ekler gelmez, çöp kutusu alınmaz.
- **Sohbetler** için yalnız senin yazdıkların gelir, yapay zekanın cevapları gelmez. İçlerinde yapıştırdığın yabancı
  metinler olabildiği için `trust: untrusted` işaretlidir, aramada kendiliğinden çıkmaz. Ajanına şunu yaz:

  > Eski Notlar klasöründeki sohbetlerimi oku, hakkımda kalıcı olan bilgileri ve kararlarımı listele, onayladıklarımı not yap.

## Gizlilik

- Taşınan notları ajanın okuyabilir ve kullandığın modele gönderebilir, kasandaki öteki notlar gibi.
- İçinde tanınan bir parola ya da anahtar olan not `visibility: private` ile yazılır, aramada çıkmaz. Sohbetlerde o değer
  silinir. Bu süzgeç her parolayı tanımaz, Keep'te parola tutuyorsan `--atla şifre` kullan.
- `Finans` ya da `Özel` gibi adlı klasörlerdeki sayfalar kasada da aranmaz.
- Bir dosyanın üst bilgisindeki gizlilik işareti korunur. Öteki alanları notun sonuna yazılır, Beyin'e komut olmaz.
