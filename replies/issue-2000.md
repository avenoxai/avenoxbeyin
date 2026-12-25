Merhaba @bakiabaci, adım adım anlattığın için teşekkürler. Aynı sonucu biz de gördük: kart boşalıyor, komut ise başarılı diyordu.

3.35.0 ile `checkpoint`, `card.text` ya da `receipts` gibi tanımadığı bir alan görünce hiçbir şey yazmadan hata verecek ve geçerli alanları gösterecek. Önceki kartın yerinde kalacak.

`learn` ve `receipt` içindeki fazladan alanlar bu sürümde denetlenmiyor.
