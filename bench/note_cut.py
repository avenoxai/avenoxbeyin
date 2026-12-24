#!/usr/bin/env python3
"""How many notes a prompt gets, and whether the right ones are among them (#1235).

    python3 -B bench/note_cut.py
    python3 -B bench/note_cut.py --repo /path/to/baseline

Offline and synthetic: a small Turkish vault written by hand, read through the hook's
delivery path (context_for strict, then render_context at 5,000 characters). The prompts
and their right notes were fixed before any threshold was measured. Do not edit an
expectation to improve a number; add a new case instead. Groups:

  one        one note answers
  two        the prompt asks two things and a different note answers each
  exact      a version, part number, ticket or file name decides which note is right
  chatty     the question sits inside a long, conversational message
  closed     the right note is a finished task, which ranking puts last
  silent     nothing in the vault answers; a delivered note is noise
"""
import argparse
import json
from pathlib import Path
import sys
import tempfile

BUDGET = 5000
NOTES = {
    'projeler/degirmen/fiyat.md': '# Değirmen fiyat listesi\n\nTam buğday ununun kilosu 48 lira, çavdar ununun kilosu 61 lira. Toptan alımda yüzde on indirim uygulanır. Liste her ayın ilk pazartesi günü güncellenir.',
    'projeler/degirmen/teslimat.md': '# Değirmen teslimat düzeni\n\nUn çuvalları salı ve cuma sabahı dağıtılır. Kadıköy rotasını Selin, Üsküdar rotasını Cem sürer. Geciken teslimat aynı gün müşteriye telefonla bildirilir.',
    'projeler/degirmen/bakim.md': '# Taş değirmenin bakımı\n\nTaşlar altı ayda bir dişlenir. Rulman yağı her hafta kontrol edilir. Son dişleme mart ayında Hasan Usta tarafından yapıldı.',
    'projeler/degirmen/tedarik.md': '# Buğday tedariki\n\nBuğday Polatlı kooperatifinden alınır. Sözleşme yıllıktır ve eylülde yenilenir. Nem oranı yüzde on üçün üstündeyse kamyon geri çevrilir.',
    'projeler/degirmen/kararlar.md': '# Değirmen kararları\n\n## Ambalaj\nKraft torbaya geçildi, plastik çuval bırakıldı.\n\n## Etiket\nEtikette hasat yılı yazacak.\n\n## Satış\nPazar yerinde satış yapılmayacak, yalnız dükkândan ve internetten satılacak.',
    'projeler/degirmen/web.md': '# Değirmen internet sitesi\n\nSite Hetzner sunucusunda çalışır. Ödeme altyapısı iyzico. Alan adı kasım ayında yenilenir. Yedek her gece alınır.',
    'projeler/seramik/firin.md': '# Seramik fırını\n\nBisküvi pişirimi 980 derecede, sır pişirimi 1220 derecede yapılır. Fırın soğumadan kapak açılmaz. Rezistanslar geçen kış değişti.',
    'projeler/seramik/sir.md': '# Sır tarifleri\n\nMat beyaz sırda kaolin oranı yüzde yirmi. Yeşil sır bakır karbonat ister. Kurşunlu sır kullanılmaz.',
    'projeler/seramik/kurs.md': '# Seramik kursu\n\nKurs çarşamba akşamları yedide başlar, sekiz hafta sürer. Kontenjan on iki kişi. Ücret malzeme dahil 6500 lira.',
    'projeler/seramik/sergi.md': '# Seramik sergisi\n\nSergi mayısta Karaköy galerisinde açılacak. Otuz parça seçildi. Davetiyeyi Deniz tasarlıyor.',
    'projeler/seramik/kararlar.md': '# Atölye kararları\n\nÇamur Kütahya\'dan alınacak. Atölye kirası iki kişi arasında bölüşülecek. Cumartesi günleri atölye ziyaretçiye açık.',
    'projeler/uygulama/surumler.md': '# Uygulama sürümleri\n\n## 2.4.1\nTakvim ekranındaki donma giderildi.\n\n## 2.5.0\nKaranlık tema ve bildirim ayarları geldi.\n\n## 2.6.0\nÇevrimdışı kullanım eklendi.',
    'projeler/uygulama/hatalar.md': '# Açık hatalar\n\nTKT-418: bildirimler Android 14 cihazlarda iki kez geliyor.\n\nTKT-422: takvim ekranında saat dilimi yanlış görünüyor.\n\nTKT-431: dışa aktarılan dosya boş çıkıyor.',
    'projeler/uygulama/bildirim.md': '# Bildirim tasarımı\n\nBildirimler sabah dokuzdan önce gönderilmez. Kullanıcı bildirim türlerini ayrı ayrı kapatabilir. Android ve iOS için aynı kuyruk kullanılır. Bildirim metni altmış karakteri geçmez.',
    'projeler/uygulama/takvim.md': '# Takvim ekranı\n\nTakvim haftalık görünümle açılır. Saat dilimi cihazdan okunur. Etkinlik renkleri takvim başına seçilir.',
    'projeler/uygulama/veritabani.md': '# Veritabanı seçimi\n\nYerelde SQLite, sunucuda PostgreSQL kullanılıyor. Şema değişiklikleri numaralı dosyalarla yapılır. Yedek geri yükleme her ay denenir.',
    'projeler/uygulama/yayin.md': '# Yayın adımları\n\nÖnce testler çalışır, sonra sürüm etiketi atılır. Mağaza incelemesi iki gün sürebilir. Cuma günü yayın yapılmaz.',
    'projeler/uygulama/gelir.md': '# Gelir modeli\n\nAylık abonelik 79 lira, yıllık abonelik 790 lira. Deneme süresi on dört gün. Öğrencilere yarı fiyat.',
    'atolye/parcalar.md': '# Yedek parçalar\n\nKayış için A-1250 gerekiyor. Rulman 6204-2RS, conta takımı KX-77. Hepsi alt çekmecede.',
    'atolye/bisiklet.md': '# Bisiklet bakımı\n\nZincir her üç yüz kilometrede yağlanır. Arka fren balatası değişti. Lastik basıncı 80 psi. Rulman ve kayış kontrolü ilkbaharda yapılır, yedek parçalar bisikletçiden alınır.',
    'atolye/matkap.md': '# Sütunlu matkap\n\nMatkabın kayışı gevşeyince ses yapıyor. Hız ayarı kasnaktan değiştirilir. Kayış değişirken fişi çek.',
    'atolye/torna.md': '# Ahşap torna\n\nTorna bıçakları 25 derece bilenir. Ceviz ve akçaağaç iyi sonuç veriyor. Toz maskesi olmadan çalışılmaz.',
    'ev/kombi.md': '# Kombi\n\nKombi bakımı her ekimde yapılır. Servis numarası buzdolabının üstünde. Su basıncı 1,5 bar olmalı.',
    'ev/bahce.md': '# Bahçe planı\n\nDomates nisanda, biber mayısta dikilir. Damla sulama sabah altıda çalışır. Limon ağacı kışın içeri alınır.',
    'ev/fatura.md': '# Faturalar\n\nElektrik faturası ayın onunda, internet faturası ayın yirmisinde ödenir. Doğalgaz otomatik ödemede.',
    'ev/kedi.md': '# Kedimiz Pamuk\n\nPamuk günde iki öğün yer. Aşısı şubatta yenilenir. Veteriner Moda\'da, adı Elif Hanım.',
    'ev/tarifler.md': '# Tarifler\n\n## Ekşi mayalı ekmek\nHamur on iki saat dinlenir, 240 derecede kırk dakika pişer.\n\n## Mercimek çorbası\nKırmızı mercimek, soğan ve havuç. Limon ile servis edilir.',
    'ev/tasinma.md': '# Taşınma\n\nYeni ev Bostancı\'da. Nakliye firması Yıldız, fiyat 18 bin lira. Anahtar teslimi haziranın üçünde.',
    'saglik/kosu.md': '# Koşu programı\n\nPazartesi beş, perşembe sekiz kilometre. Yarı maraton kasımda. Diz ağrısı olursa bir hafta ara.',
    'saglik/uyku.md': '# Uyku notları\n\nKahve öğleden sonra ikiden sonra içilmeyecek. Yatma saati on bir. Ekran bir saat önce kapanır.',
    'saglik/dis.md': '# Diş tedavisi\n\nKanal tedavisi bitti. Kontrol randevusu eylülde Dr. Aksoy ile. Gece plağı kullanılacak.',
    'kisiler/selin.md': '# Selin\n\nDeğirmende teslimat ve müşteri ilişkilerine bakar. Doğum günü 14 Nisan. Kahveyi sade içer.',
    'kisiler/hasan-usta.md': '# Hasan Usta\n\nTaş dişleme ustası, Eskişehir\'de oturur. Yılda iki kez gelir. Ücreti elden alır.',
    'kisiler/deniz.md': '# Deniz\n\nGrafik tasarımcı. Seramik sergisinin afişini ve değirmenin etiketini çizdi. Cuma günleri çalışmaz.',
    'okuma/kitaplar.md': '# Okunan kitaplar\n\nTutunamayanlar yarım kaldı. Sırada Saatleri Ayarlama Enstitüsü var. Kütüphane kartı ocakta bitiyor.',
    'okuma/yazma.md': '# Yazma alışkanlığı\n\nHer sabah yarım sayfa yazılır. Taslaklar ayın sonunda gözden geçirilir.',
    'gezi/kapadokya.md': '# Kapadokya gezisi\n\nBalon turu Göreme\'den kalkar, kişi başı 150 euro. Otel Uçhisar\'da. Ekim ortası havası uygun.',
    'gezi/likya.md': '# Likya yolu\n\nFethiye ile Kaş arası altı günde yürünür. Su kaynakları haritada işaretli. Çadır ağırlığı iki kiloyu geçmesin.',
    'sunucu/ag.md': '# Ev ağı\n\nYönlendirici api.evag.local adresinde. Misafir ağı ayrı. Yedek sunucu dolapta, dosya paylaşımı açık.',
    'sunucu/yedek.md': '# Yedekleme düzeni\n\nFotoğraflar her pazar harici diske kopyalanır. İkinci kopya Backblaze üzerinde. Şifre kasası ayrıca saklanır.',
    'sunucu/gunluk.md': '# Sunucu günlüğü\n\nDisk doluluğu yüzde yetmiş. nginx.conf içinde zaman aşımı altmış saniyeye çıkarıldı. Güncelleme sonrası yeniden başlatıldı.',
    'toplanti/ocak.md': '# Ocak toplantısı\n\nBütçe konuşuldu, karar çıkmadı. Teslimat, fiyat ve bakım konuları şubata kaldı. Sergi, kurs ve abonelik için yeni öneriler istendi.',
    'toplanti/subat.md': '# Şubat toplantısı\n\nTeslimat ve fiyat gözden geçirildi. Yayın, sürüm ve yedek konuları sonraki toplantıya bırakıldı. Herkes kendi listesini güncelleyecek.',
    'toplanti/mart.md': '# Mart toplantısı\n\nTakvim, bildirim ve fatura başlıkları kısaca geçildi. Kira ve sözleşme için avukata sorulacak.',
}
TASKS = {
    'gorevler/etiket.md': ('done', '# Etiket baskısı\n\nHasat yılı yazan yeni etiketler Matbaa Nokta\'da bastırıldı, 2000 adet.'),
    'gorevler/sigorta.md': ('done', '# Dükkân sigortası\n\nDükkân sigortası Anadolu ile yenilendi, poliçe bir yıl geçerli.'),
    'gorevler/domain.md': ('active', '# Alan adı yenileme\n\nDeğirmen alan adı kasımda yenilenecek, kart bilgisi güncellenecek.'),
}
D, S, U = 'projeler/degirmen/', 'projeler/seramik/', 'projeler/uygulama/'
CASES = {
    'one': [
        ('çavdar ununun kilosu kaç lira', [D + 'fiyat.md']),
        ('Kadıköy rotasını kim sürüyor', [D + 'teslimat.md']),
        ('değirmen taşları ne zaman dişlendi', [D + 'bakim.md']),
        ('buğday hangi kooperatiften alınıyor', [D + 'tedarik.md']),
        ('plastik çuval yerine ne kullanıyoruz', [D + 'kararlar.md']),
        ('değirmen sitesinin ödeme altyapısı ne', [D + 'web.md']),
        ('sır pişirimi kaç derecede yapılıyor', [S + 'firin.md']),
        ('yeşil sır için hangi karbonat lazım', [S + 'sir.md']),
        ('seramik kursu ücreti ne kadar', [S + 'kurs.md']),
        ('sergi davetiyesini kim tasarlıyor', [S + 'sergi.md']),
        ('sunucuda hangi veritabanı kullanılıyor', [U + 'veritabani.md']),
        ('yıllık abonelik fiyatı neydi', [U + 'gelir.md']),
        ('mağaza incelemesi kaç gün sürer', [U + 'yayin.md']),
        ('lastik basıncı kaç psi olmalı', ['atolye/bisiklet.md']),
        ('kombi su basıncı kaç bar olmalı', ['ev/kombi.md']),
        ('domates ne zaman dikilir', ['ev/bahce.md']),
        ('Pamuk aşısı ne zaman yenilenecek', ['ev/kedi.md']),
        ('nakliye firması ve fiyatı neydi', ['ev/tasinma.md']),
        ('balon turu nereden kalkıyor', ['gezi/kapadokya.md']),
        ('fotoğraflar hangi gün yedekleniyor', ['sunucu/yedek.md']),
    ],
    'two': [
        ('çavdar ununun kilosu kaç lira ve Kadıköy rotasını kim sürüyor', [D + 'fiyat.md', D + 'teslimat.md']),
        ('sır pişirimi kaç derece, seramik kursu ücreti ne kadar', [S + 'firin.md', S + 'kurs.md']),
        ('yıllık abonelik fiyatı ne, mağaza incelemesi kaç gün sürer', [U + 'gelir.md', U + 'yayin.md']),
        ('kombi bakımı hangi ay, elektrik faturası ayın kaçında ödenir', ['ev/kombi.md', 'ev/fatura.md']),
        ('buğday sözleşmesi ne zaman yenileniyor, taşlar kaç ayda bir dişleniyor', [D + 'tedarik.md', D + 'bakim.md']),
        ('Pamuk aşısı ile diş kontrol randevusu hangi aylarda', ['ev/kedi.md', 'saglik/dis.md']),
        ('takvim hangi görünümle açılıyor, bildirim metni en fazla kaç karakter', [U + 'takvim.md', U + 'bildirim.md']),
        ('sergi nerede açılacak ve çamur nereden alınacak', [S + 'sergi.md', S + 'kararlar.md']),
        ('ekşi mayalı ekmek kaç derecede pişer, torna bıçakları kaç derece bilenir', ['ev/tarifler.md', 'atolye/torna.md']),
        ('yarı maraton ne zaman, kahve en geç saat kaçta içilir', ['saglik/kosu.md', 'saglik/uyku.md']),
        ('Hasan Usta nerede oturuyor ve Selin doğum günü ne zaman', ['kisiler/hasan-usta.md', 'kisiler/selin.md']),
        ('Kapadokya oteli nerede, Likya yolu kaç gün sürüyor', ['gezi/kapadokya.md', 'gezi/likya.md']),
        ('misafir ağı ayrı mı, disk doluluğu yüzde kaç', ['sunucu/ag.md', 'sunucu/gunluk.md']),
        ('kayış değişirken neye dikkat edilir ve zincir kaç kilometrede yağlanır', ['atolye/matkap.md', 'atolye/bisiklet.md']),
    ],
    'exact': [
        ('TKT-418 bildirim sorunu Android ve iOS kuyruk kararı', [U + 'hatalar.md', U + 'bildirim.md']),
        ('TKT-422 saat dilimi takvim ekranı', [U + 'hatalar.md', U + 'takvim.md']),
        ('2.5.0 sürümünde bildirim ayarları var mı', [U + 'surumler.md']),
        ('takvim ekranı haftalık görünüm saat dilimi 2.4.1 donma', [U + 'surumler.md', U + 'takvim.md']),
        ('A-1250 kayış bisiklet rulman kontrolü ilkbaharda mı', ['atolye/parcalar.md', 'atolye/bisiklet.md']),
        ('6204-2RS rulman bisiklet yedek parçalar ilkbaharda kontrol', ['atolye/parcalar.md', 'atolye/bisiklet.md']),
        ('KX-77 conta takımı nerede', ['atolye/parcalar.md']),
        ('nginx.conf zaman aşımı kaç saniye', ['sunucu/gunluk.md']),
        ('api.evag.local adresindeki yönlendirici hangi ağ', ['sunucu/ag.md']),
        ('Android 14 cihazlarda bildirimler sabah kaçta gönderilir, TKT-418 açık mı', [U + 'hatalar.md', U + 'bildirim.md']),
    ],
    'chatty': [
        ('Bugün biraz dağınığım, kusura bakma. Dün akşam konuştuğumuz şeye dönecektim ama önce şunu sorayım: çavdar ununun kilosu kaç liraydı bizde? Kısaca söylesen yeter.', [D + 'fiyat.md']),
        ('Selam, elimde birkaç iş var, sırayla gideceğiz. İlk olarak seramik fırınında sır pişirimi kaç derecede yapılıyordu, onu hatırlat, sonra diğer işe geçelim.', [S + 'firin.md']),
        ('Şimdi müşteri aradı ve biraz sinirliydi, ona cevap yazmam lazım. Geciken teslimat müşteriye nasıl bildiriliyor bizde, bir de Üsküdar rotasını kim sürüyor?', [D + 'teslimat.md']),
        ('Ya bu akşam misafir geliyor, evi toparlıyorum bir yandan. Mercimek çorbası için ne lazımdı, listeyi çıkar, birazdan markete uğrayacağım.', ['ev/tarifler.md']),
        ('Yeni bir arkadaş ekibe katıldı, ona anlatmam gerekiyor. Şema değişiklikleri nasıl yapılıyor ve yedek geri yükleme ne sıklıkta deneniyor, bana kısa bir özet yaz.', [U + 'veritabani.md']),
        ('Tatil planını netleştirelim artık, izin alacağım. Balon turu kişi başı kaç euro ve otel nerede, ayrıca Likya yolu için çadır ağırlığı en fazla ne olmalı?', ['gezi/kapadokya.md', 'gezi/likya.md']),
    ],
    'closed': [
        ('hasat yılı yazan etiketler kaç adet bastırıldı', ['gorevler/etiket.md']),
        ('dükkân sigortası hangi firmayla yenilendi', ['gorevler/sigorta.md']),
        ('etikette hasat yılı kararı ve etiketlerin baskısı bitti mi', [D + 'kararlar.md', 'gorevler/etiket.md']),
        ('değirmen alan adı ne zaman yenileniyor', [D + 'web.md', 'gorevler/domain.md']),
    ],
    'silent': [(prompt, []) for prompt in (
        'tamam devam et', 'bu dosyadaki hatayı düzelt', 'testleri çalıştır ve sonucu yaz',
        'dün akşamki maç kaç kaç bitti', 'bana kısa bir fıkra anlat', 'hava yarın yağmurlu mu',
        'yeni telefon alsam hangisini önerirsin', 'please summarize what changed',
        'pull request açıklamasını yaz', 'uçak bileti fiyatları neden arttı',
        'doların kuru bugün kaç lira', 'arabanın muayenesi kaç günde bir yapılır')],
}


def seed(runtime, root):
    vault = root / 'vault'
    store = runtime.MemoryStore(root / 'state', vault)
    rows = [(source, {'kind': 'note', 'status': 'active'}, text) for source, text in NOTES.items()]
    rows += [(source, {'kind': 'task', 'status': status}, text) for source, (status, text) in TASKS.items()]
    for source, extra, text in rows:
        path = vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        store.ingest(dict(extra, id=source, source=source, text=text, facts={}, visibility='internal',
                          title=text.partition('\n')[0].removeprefix('# '), updated_at='2026-11-02T09:00:00Z'))
    return store


def measure(repo):
    sys.path.insert(0, str(repo / 'template/.claude/scripts'))
    import beyin_v3 as runtime
    report, lost = {}, []
    with tempfile.TemporaryDirectory(prefix='beyin-note-cut-') as folder:
        root = Path(folder).resolve()
        (root / 'vault').mkdir()
        store = seed(runtime, root)
        for group, cases in CASES.items():
            right = wanted = notes = chars = quiet = 0
            for query, expected in cases:
                context = store.context_for('claude', query, strict=True, budget_chars=BUDGET)
                text, delivered = runtime.render_context(context, BUDGET)
                sources = [record['source'] for record in delivered['records']]
                wanted += len(expected)
                right += len(set(expected) & set(sources))
                notes += len(sources)
                chars += len(text) if sources else 0
                quiet += not sources
                lost += [dict(group=group, query=query, missing=source) for source in expected if source not in sources]
            report[group] = dict(prompts=len(cases), right=right, wanted=wanted, silent=quiet,
                                 notes_per_prompt=round(notes / len(cases), 2),
                                 chars_per_prompt=round(chars / len(cases)))
        store.close()
    return dict(groups=report, lost=lost)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    print(json.dumps(measure(parser.parse_args().repo.resolve()), ensure_ascii=False, indent=1))
