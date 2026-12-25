# Semantik test sözleşmesi

Arama kodunu değiştiren katkıcılar için: küçük, sabit bir örnekle aramanın doğru kaydı bulduğunu denetler.

```sh
python3 scripts/evaluate_v3.py
python3 scripts/evaluate_v3.py --split holdout
```

Komut, dondurulmuş sentetik örnekte kaynak bulmayı ve durum bilgisini ölçer; model, embedding, ağ veya gerçek kasa kullanmaz. Bütün kapılar geçerse 0, geçmezse 1 koduyla çıkar. CI ve yayın akışı da bunu çalıştırır.

**Örnek:** [`semantic_scenarios.json`](../../tests/fixtures/v3/semantic_scenarios.json) içinde 12 kayıt ve 16 senaryo vardır: 10 geliştirme, 6 ayrılmış (holdout). SHA-256 özeti yanındaki dosyada ve testte sabittir; uyuşmazsa ölçüm başlamaz. Puanı yükseltmek için beklenen sonuçları değiştirme ve koda örneğin kimliklerini gömme. Haklı bir değişiklik ayrı, belgelenmiş bir sürüm ister.

**Senaryolar:** düzeltilmiş bilgi, projelerin ayrılması, karar sahibi, planın tamamlanma sayılmaması, bilinmeyende susma, public görünürlük, etkin durum süzgeci, güvenilmeyen metin ve en son karar.

**Geçme koşulları (her senaryoda):**

- Beklenen kayıtların tümü ilk 5 sonuçta (recall %100)
- Yasak kayıt ve özel deneme metni sızıntısı sıfır
- Yanıt olmayan soruda boş sonuç, olanda en az bir kayıt
- Beklenen `facts` değerleri ve kaynak atıfları korunmuş
- `codex_context` ve `claude_context` çıktıları `retrieve` ile aynı
- En çok 5 kayıt, yinelenen yok

`precision_at_5` yalnız bilgidir, kapı değildir. Geliştirme ve ayrılmış sonuçlar ayrı raporlanır. Bu küçük sentetik ölçüm genel dil anlama başarısını kanıtlamaz.

Ölçülen motor çağrıları: [RUNTIME.md](RUNTIME.md#depo-ve-kasa-bağı).
