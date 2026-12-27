# PR 69 ölçüm planı

[Deneyde](../../../tests/fixtures/v3/decision_quality.json) 18 konuşma turu ve
elle girilmiş 8 sorgu var. Beklenen, aday gösterilen ve ajana ulaşan kaynaklar
ayrı sayılır. Hiç not gerekmeyen sorularda sessizlik de ölçülür.

Betik aynı örnekleri Jev kapalıyken, yalnız gözlem yaparken ve seçime katılırken
iki aday sırasıyla dener. Tekrarları yeni soru sayma. Seçici doğru yanıtları
önceden bilir. Test sırasında dışarıya sorgu gönderilmez.

Bugünkü kodu aynı verilerle sınamak için depo kökünde çalıştır. Betik geçici
kasalar kullanır ve sonucu belirtilen dosyaya yazar. Dosya varsa yeni bir ad seç.
Windows'ta `python3` yerine `py -3` kullan.

```sh
python3 scripts/evaluate_v3_decisions.py --output ~/karar-denemesi.json --check
```

[İnceleme ve sınırlar](REVIEW.md)
