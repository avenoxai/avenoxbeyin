Teşekkürler @eminqurbanov, karşılaştırma görüntüleriniz konuyu netleştirdi. Bu sürümde pencerelere dokunmadık, ama yumuşaklığın nedenini Tk'nin kaynak kodunda aradık.

Tk, Windows'ta tuvali ve yazı alanlarını önce bellekteki bir resme çiziyor, sonra ekrana kopyalıyor (8.6.14 ve sizin kullandığınız 9.0 serisinde aynı). Bizim pencere %100 ölçekte sayıldığı için bu resim de küçük boyutta oluşuyor. Windows büyük olasılıkla hazır resmi büyütüyor, yazıyı yeniden çizmiyor. Gördüğünüz yumuşak yazı ve ince çizgiler buna uyuyor. Son adımı Windows'ta kendimiz deneyemedik.

Bu, sizin yolunuzu destekliyor: ayarı değiştirmek yetmez, pencerenin gerçek boyutta çizilmesi gerekir. İki pencerenin ortak kullandığı küçük bir ölçek yardımcısı hala doğru çözüm. Elimizde Windows ekranı olmadan bunu sürüme koymak istemedik, çünkü yazıların karttan taşması bugünkü yumuşaklıktan daha kötü olur.

%125 denemesi teklifiniz için teşekkürler, başlangıç için yeterli. İsterseniz PR'ı da siz açabilirsiniz, sevinerek bakarız. Denemediğiniz ölçekleri yazmanız yeter, kalanını birlikte tamamlarız.
