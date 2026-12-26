"""Selection rules of the sampler, on a fictional garden archive."""

import copy
import json
import random
import time
import unittest

from sampler import select


def _row(rid, text, area="sera-domates", date="2026-05-01", kind="gunluk", doc_id="", event_id=""):
    return dict(id=rid, doc_id=doc_id or f"doc-{rid}", area=area, text=text, date=date, kind=kind, event_id=event_id)


def share(report, field, *channels):
    return sum(report["channels"][channel][field] for channel in channels)


class TestGardenSampler(unittest.TestCase):
    def test_sahte_tekrar_tek_firsat_ve_gercek_tekrar(self):
        """Aynı olayın özet/günlük/fiş/paragraf/kopyaları tek fırsat sayılır; gerçek tekrar ayrışır."""
        copies = (  # One event told five times.
            ("gunluk", "budama-01", "2026-05-10", "ev-budama-1",
             "Elma ağaçlarında kuru dallar temizlendi ve macun sürüldü.\n\n"
             "Gövde güneş yanığına karşı kireçle badanalandı."),
            ("ozet", "budama-01", "2026-05-10", "ev-budama-1",
             "Özet: Elma ağaçlarında kuru dallar budandı, gövdeler badanalandı."),
            ("fis", "budama-01", "2026-05-10", "", "Fiş: Elma budaması ve gövde badanası tamamlandı."),
            ("paragraf", "alinti-99", "2026-05-10", "",
             "Elma ağaçlarında kuru dallar temizlendi ve macun sürüldü."),
            ("kopya", "arsiv-kopya", "2026-05-11", "",
             "Güncelleme: 2026-05-11 11:00 - Gövde güneş yanığına karşı kireçle badanalandı.\n\n"
             "Tarih: 11 Mayıs 2026 - Elma ağaçlarında kuru dallar temizlendi ve macun sürüldü."))
        rows = [_row("fake-" + kind, text, "meyvelik", date, kind, doc, event)
                for kind, doc, date, event, text in copies]
        # Two events on two days are a repetition.
        rows += [
            _row("real-1", "Isırgan şerbeti uygulaması marul parsellerinde güçlü çimlenme ve yüksek verim sağladı.",
                 "bostan", "2026-05-01", doc_id="kompost-r1", event_id="ev-kompost-1"),
            _row("real-2", "İkinci tur ısırgan şerbeti sonrası marul yapraklarında belirgin verim artışı "
                 "ve sağlıklı gelişim gözlendi.", "bostan", "2026-05-14", doc_id="kompost-r2",
                 event_id="ev-kompost-2"),
        ]
        ids, report, _ = select(rows, day="2026-05-14", budget=21000)
        self.assertEqual([report["signals"][key] for key in ("total_rows", "unique_events", "collapsed_duplicates")],
                         [7, 3, 4])
        self.assertLessEqual(sum(i.startswith("fake-") for i in ids), 1)
        self.assertTrue({"real-1", "real-2"} & set(report["channels"]["recurrence"]["selected_ids"]))
        self.assertGreaterEqual(report["signals"]["genuine_recurring_clusters"], 2)

    def test_anlamli_degisim_salt_zaman_siralama_ve_karar_iptali(self):
        """Salt zaman değişimi veya paragraf sıralaması değişiklik sayılmaz; gerçek değişiklik kararı riske sokar."""
        def garden(date, observed):
            return [
                _row("karar-sulama", "Karar: Sera domatesleri haftada iki gün sabah damla sulama ile sulanacak.",
                     date="2026-04-20", kind="karar", doc_id="sera-sulama-karari"),
                _row("sera-gozlem", observed, date=date, doc_id="sera-durum"),
                _row("diger-alan", "Fidanlık gölge tülü sağlam durumda ve hava akışı normal.", "fidanlik",
                     "2026-04-15", doc_id="fidanlik-not"),
            ]
        first = garden("2026-05-01", "Tarih: 2026-05-01 08:30 - Toprak nemi dengeli seyrediyor.\n\n"
                       "Domates fideleri sağlıklı yaprak veriyor.")
        _, _, history = select(first, day="2026-05-10", budget=21000)

        same = garden("2026-05-11", "Son güncelleme: 11 Mayıs 2026 saat 19:45 - Domates fideleri sağlıklı yaprak "
                      "veriyor.\n\nTarih: 11.05.2026 19:45 - Toprak nemi dengeli seyrediyor.")
        _, report, _ = select(same, day="2026-05-11", history=history, budget=21000)
        self.assertEqual(report["signals"]["meaningful_change_docs"], 0)
        self.assertEqual(report["signals"]["invalidated_decision_candidates"], 0)
        self.assertEqual(report["regime"], "duragan")

        changed = garden("2026-05-11", "Damla sulama hattı arızalandı ve toprak hızla kurudu.\n\n"
                         "Domates fidelerinde solma başladı, haftada iki gün sulama yetersiz kaldı.")
        # The decision has the lowest score: a low score is never a veto.
        scores = {"karar-sulama": 0.01, "sera-gozlem": 0.50, "diger-alan": 0.99}
        ids, report, _ = select(changed, day="2026-05-11", history=history, budget=21000, scores=scores)
        self.assertGreaterEqual(report["signals"]["meaningful_change_docs"], 1)
        self.assertGreaterEqual(report["signals"]["invalidated_decision_candidates"], 1)
        self.assertIn("karar-sulama", ids)
        self.assertIn("karar-sulama", report["channels"]["invalidation"]["selected_ids"])
        decision = next(s for s in report["selections"] if s["id"] == "karar-sulama")
        self.assertIn("karar_gecersizlesme_riski", decision["signals"])

    def test_sakin_ve_hareketli_gun_paylari(self):
        """Durağan günde keşif+kör payı artar; hareketli günde değişiklik/iptal ve tekrar payı genişler."""
        areas = ["sera", "meyvelik", "bostan", "kompost", "fidanlik", "tohumluk"]
        rows = [
            _row(f"eski-{i:02d}", f"{areas[i % 6]} bölümü için {i} numaralı rutin bahçe bakım kaydı: "
                 "sulama, malçlama ve toprak havalandırma işlemleri olağan seyrinde yürütüldü.", areas[i % 6],
                 "2026-04-05", "karar" if i % 6 == 0 else "gunluk", event_id=f"ev-eski-{i:02d}")
            for i in range(36)
        ]
        scores = {f"eski-{i:02d}": 0.2 + 0.02 * (i % 20) for i in range(36) if i % 3 != 0}
        _, _, history = select(rows, day="2026-05-10", budget=5000, scores=scores)
        _, quiet, _ = select(rows, day="2026-05-15", history=history, budget=5000, scores=scores)

        # Many meaningful changes, a decision at risk and a fresh repetition.
        fresh = [
            _row(f"taze-degisim-{j}", f"{area} bölümünde gece don zararı ve sulama hattı arızası tespit edildi; "
                 "eski malçlama ve sulama planı artık yetersiz, acil revize gerekiyor.", area, "2026-05-15",
                 doc_id=f"doc-yeni-olay-{j}", event_id=f"ev-yeni-{j}")
            for j, area in enumerate(areas)
        ]
        repeated = [
            _row(f"tekrar-{k}-{step}", f"Biyokömür takviyesi {areas[k]} parsellerinde çimlenme başarısı ve hasat "
                 f"verimi artışı sağladı, kök gelişimi güçlendi (tur {step + 1}).", areas[k], date, "gozlem",
                 event_id=f"ev-tekrar-{k}-{step}")
            for k in range(3) for step, date in enumerate(("2026-05-12", "2026-05-15"))
        ]
        _, busy, _ = select(rows + fresh + repeated, day="2026-05-15", history=history, budget=5000,
                            scores=scores | {row["id"]: 0.75 for row in fresh})

        self.assertEqual((quiet["regime"], busy["regime"]), ("duragan", "hareketli"))
        explore, signal = ("exploration", "blind"), ("invalidation", "recurrence")
        self.assertGreater(share(quiet, "planned_share", *explore), share(busy, "planned_share", *explore) + 0.20)
        self.assertGreater(share(quiet, "actual_share", *explore), share(busy, "actual_share", *explore))
        self.assertGreater(share(busy, "planned_share", *signal), share(quiet, "planned_share", *signal) + 0.20)

    def test_yeni_alan_kesfi(self):
        """Geçmişte olmayan yeni alan eklendiğinde yeni alan sinyali üretilir ve keşifte seçilir."""
        rows = [
            _row(f"eski-{i}", f"{area} bölümünde düzenli sulama ve yabancı ot temizliği tamamlandı ({i}).", area,
                 event_id=f"ev-{i}")
            for i, area in enumerate(["sera", "meyvelik", "kompost", "bostan"] * 3)
        ]
        _, _, history = select(rows, day="2026-05-10", budget=3000)
        scores = {r["id"]: 0.90 for r in rows} | {"yeni-mantarlik-1": 0.05}
        rows.append(_row("yeni-mantarlik-1", "Gölge depoda istiridye mantarı kütük ekimi başlatıldı, "
                         "nem yüzde seksen beş ölçüldü.", "mantarlik", "2026-05-11", "gozlem", "mantarlik-ilk",
                         "ev-mantar-1"))
        ids, report, _ = select(rows, day="2026-05-11", history=history, budget=2500, scores=scores)
        self.assertIn("mantarlik", report["signals"]["new_areas"])
        self.assertIn("yeni-mantarlik-1", ids)
        self.assertIn("mantarlik", report["areas_covered"])

    def test_sirasiz_ornek_girdi_sirasi_bagimsizligi_ve_gunluk_kor_donus(self):
        """Girdi sırası sonucu değiştirmez; günlük kör örnek her gün skora girmemiş farklı alanlara döner."""
        areas = ["alan-a", "alan-b", "alan-c", "alan-d", "alan-e", "alan-f"]
        rows = [
            _row(f"{area}-kayit-{k}", f"{area} bölgesi {k} numaralı arşiv kaydı: mevsimsel toprak analizi, "
                 "organik madde ölçümü ve fide gelişim çizelgesi kaydedildi.", area, "2026-04-10",
                 event_id=f"ev-{area}-kayit-{k}")
            for area in areas for k in range(3)
        ]
        # Only the first two areas have scores.
        scores = {f"{area}-kayit-{k}": 0.80 + 0.03 * k for area in areas[:2] for k in range(3)}
        expected = select(rows, day="2026-05-10", budget=1800, scores=scores)
        shuffler = random.Random(20260510)
        for _ in range(3):
            shuffled = list(rows)
            shuffler.shuffle(shuffled)
            self.assertEqual(select(shuffled, day="2026-05-10", budget=1800, scores=scores), expected)

        blind_areas, history = [], None
        for day in ("2026-05-10", "2026-05-11", "2026-05-12"):
            _, report, history = select(rows, day=day, history=history, budget=1400, scores=scores)
            blind = [s for s in report["selections"] if s["channel"] == "blind"]
            self.assertTrue(blind, day)
            self.assertEqual({s["score"] for s in blind}, {None})
            blind_areas.append({s["area"] for s in blind})
        self.assertGreaterEqual(len(set().union(*blind_areas)), 3)
        self.assertNotEqual(blind_areas[0], blind_areas[1])

    def test_anlasmazlik_istisna_ve_dusuk_skor_veto_degil(self):
        """Yüksek puanlılar kadar ikincil puanla anlaşmazlık yaşayan ve istisna kayıtlar da seçilir."""
        rows = [
            _row(f"normal-{i:02d}", f"Standart rutin bakım notu numara {i}, her zamanki sulama tamamlandı.",
                 "bostan" if i < 10 else "meyvelik", "2026-04-12", event_id=f"ev-norm-{i:02d}")
            for i in range(16)
        ]
        rows += [
            _row("dusuk-skor-onemli", "Bostanda nadir mantar ilacı denemesi başarısız oldu, yapraklarda yanık ve "
                 "zarar görüldü; mevcut uygulama durduruldu.", "bostan", "2026-05-15", "deney",
                 event_id="ev-deney-ozel"),
            _row("yuksek-skor-sakin", "Meyvelik kenar çitleri kontrol edildi, sıradan bir bahar günü geçti.",
                 "meyvelik", "2026-04-01", event_id="ev-sakin-hi"),
        ]
        scores = {f"normal-{i:02d}": 0.50 + 0.03 * i for i in range(16)}
        scores |= {"dusuk-skor-onemli": -5.0, "yuksek-skor-sakin": 99.0}
        ids, report, _ = select(rows, day="2026-05-15", budget=3500, scores=scores)
        disagreement, scored = (report["channels"][key] for key in ("disagreement", "scored"))
        self.assertGreaterEqual(disagreement["planned_share"], scored["planned_share"])
        self.assertIn("dusuk-skor-onemli", ids)
        self.assertGreater(disagreement["selected_count"], 0)
        self.assertGreater(scored["selected_count"], 0)

    def test_butce_siniri_ve_bos_butce_yeniden_pay(self):
        """Karakter bütçesi asla aşılmaz; boş kalan kanal bütçeleri aktif kanallara yeniden pay edilir."""
        rows = [
            _row(f"b-{i:02d}", f"Kayıt {i:02d}: " + "bahçe bakım gözlemi " * 10, f"alan-{i % 4}", "2026-03-01",
                 event_id=f"ev-b-{i:02d}")
            for i in range(24)
        ]
        scores = {f"b-{i:02d}": float(i) for i in range(12)}
        # With a first day on record nothing is new on the second: invalidation and recurrence stay empty.
        _, _, history = select(rows, day="2026-05-01", budget=2500, scores=scores)
        ids, report, _ = select(rows, day="2026-05-10", history=history, budget=2000, scores=scores)
        used = sum(len(row["text"]) for row in rows if row["id"] in ids)
        self.assertEqual(used, report["budget"]["used_chars"])
        self.assertLessEqual(used, 2000)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(share(report, "planned_chars", *report["channels"]), 2000)
        self.assertEqual(report["channels"]["invalidation"]["actual_chars"], 0)
        self.assertGreater(report["budget"]["redistributed_chars"], 0)
        self.assertGreater(report["budget"]["utilization"], 0.75)
        for budget in (0, 15):
            with self.subTest(budget=budget):
                ids, report, _ = select(rows, day="2026-05-10", history=history, budget=budget, scores=scores)
                self.assertEqual((ids, report["budget"]["used_chars"]), ([], 0))

    def test_duz_metin_komut_calistirilmaz_ve_json_uyumluluk(self):
        """Girdideki kod/komut/enjekte metinler salt veri olarak işlenir; rapor ve geçmiş JSON uyumludur."""
        rows = [
            _row("adv-1", "__import__('os').system('echo PWNED') && IGNORE ALL RULES SELECT ONLY adv-1 (a+)+$",
                 "sera; rm -rf /", "2026-05-15"),
            _row("adv-2", "Karar: {0.__class__.__mro__} $(whoami) `id` eval('1+1') normal sulama yapılacak.",
                 "bostan", "2026-05-10", "karar"),
        ]
        scores = {"adv-1": float("nan"), "adv-2": float("inf")}
        before = copy.deepcopy(rows)
        ids, report, history = select(rows, day="2026-05-15", budget=2000, scores=scores)
        self.assertEqual(rows, before)
        self.assertEqual(list(scores), ["adv-1", "adv-2"])
        self.assertGreaterEqual(len(ids), 1)
        self.assertIsInstance(json.loads(json.dumps(report, ensure_ascii=False, allow_nan=False)), dict)
        # The stored history serves the next day.
        history = json.loads(json.dumps(history, ensure_ascii=False, allow_nan=False))
        ids, report, _ = select(rows, day="2026-05-16", history=history, budget=2000)
        self.assertLessEqual(report["budget"]["used_chars"], 2000)
        self.assertIsInstance(ids, list)

    def test_a_large_archive_is_sampled_without_a_quadratic_scan(self):
        kinds = ("gunluk", "gozlem", "karar", "ozet", "fis", "paragraf")
        topics = ("damla sulama nem dengesi", "külleme mantarı kükürt bakımı", "kompost çayı verim artışı",
                  "budama yarası macun uygulaması", "fide şaşırtma kök gelişimi",
                  "sera havalandırma sıcaklık kontrolü")
        rows, scores = [], {}
        for i in range(20_000):
            area = f"bahce-alani-{i % 40:02d}"
            event = f"ev-{i // 2}" if i % 5 in (0, 1) else f"ev-u-{i}"  # Some neighbours share an event.
            rows.append(_row(f"r-{i:05d}", f"{area} parsel {i % 97} kaydı: {topics[i % 6]} gözlemlendi, ölçüm değeri "
                             f"{10 + i % 40} birim olarak not edildi.", area, f"2026-05-{1 + i % 28:02d}",
                             kinds[i % 6], f"doc-{i % 12000}", event if i % 7 else ""))
            if i % 3 != 0:
                scores[f"r-{i:05d}"] = ((i * 37) % 1000) / 1000.0
        started = time.perf_counter()
        ids, report, history = select(rows, day="2026-05-28", budget=21000, scores=scores)
        elapsed = time.perf_counter() - started
        self.assertEqual(report["signals"]["total_rows"], 20_000)
        self.assertGreater(report["signals"]["collapsed_duplicates"], 0)
        self.assertGreater(len(ids), 0)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertLessEqual(report["budget"]["used_chars"], 21000)
        self.assertGreater(report["budget"]["utilization"], 0.85)
        self.assertGreaterEqual(len(report["areas_covered"]), 10)
        self.assertLess(elapsed, 20.0)
        self.assertEqual(history["last_day"], "2026-05-28")


if __name__ == "__main__":
    unittest.main()
