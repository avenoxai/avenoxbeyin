"""Günlük seçim, geçmiş ve bütçe için sentetik bahçe kayıtları."""
import copy
import json
import random
import time
import unittest

from sampler import select


def _row(rid, text, *, area="sera", date="2026-05-01", kind="gunluk", **extra):
    return dict(id=rid, doc_id=f"doc-{rid}", area=area, date=date, kind=kind, text=text) | extra


def _shares(report, field, *channels):
    return sum(report["channels"][name][field] for name in channels)


class TestGardenSampler(unittest.TestCase):
    def test_same_caption_does_not_merge_different_measurements(self):
        rows = [_row("open", "Kuzey serası havalandırma kaydı 開始"),
                _row("closed", "Kuzey serası havalandırma kaydı 停止")]
        _, report, _ = select(rows, "2026-05-02")
        self.assertEqual(report["signals"]["unique_events"], 2)
        rows.append(dict(rows[0], id="duplicate"))
        _, repeated, _ = select(rows, "2026-05-02")
        self.assertEqual(repeated["signals"]["unique_events"], 2)

    def test_changed_cyrillic_paragraph_is_visible_in_history(self):
        before = _row("pump", "Насос работает нормально.")
        _, _, history = select([before], "2026-05-01")
        after = dict(before, text="Насос сломан.")
        _, report, updated = select([after], "2026-05-02", history)
        self.assertEqual(report["signals"]["meaningful_change_docs"], 1)
        _, same, _ = select([after], "2026-05-03", updated)
        self.assertEqual(same["signals"]["meaningful_change_docs"], 0)

    def test_future_entry_does_not_put_a_past_decision_at_risk(self):
        plan = _row("plan", "Karar: Serada sulama haftada iki gün yapılacak.",
                    kind="karar", date="2026-04-01")
        future = _row("future", "Sulama hattı iptal edildi, yeni sistem devreye alındı.",
                      date="2026-06-01")
        _, _, prior = select([plan], "2026-05-01")
        for history in (None, prior):
            with self.subTest(first_scan=history is None):
                ids, report, _ = select([plan, future], "2026-05-02", history)
                self.assertIn("future", ids)
                self.assertEqual(report["signals"]["meaningful_change_docs"], 0)
                self.assertEqual(report["signals"]["invalidated_decision_candidates"], 0)

    def test_mixed_dates_keep_today_visible_and_preserve_the_full_snapshot(self):
        today = _row("today", "Serada ilk fideler toprağa aktarıldı.", date="2026-05-02")
        future = _row("later", "Sulama takvimi oluşturulacak.", date="2026-06-01",
                      doc_id=today["doc_id"])
        rows = [today, future]
        _, report, snapshot = select(rows, "2026-05-02")
        self.assertEqual(report["channels"]["invalidation"]["selected_ids"], ["today"])
        _, unchanged, _ = select(rows, "2026-05-03", snapshot)
        self.assertEqual(unchanged["signals"]["meaningful_change_docs"], 0)
        edited = dict(future, text="Yeni bir sulama sistemi kurulacak.")
        _, changed, _ = select([today, edited], "2026-05-03", snapshot)
        self.assertEqual(changed["channels"]["invalidation"]["selected_ids"], ["later"])

    def test_decision_dated_ahead_is_not_older_than_a_change_today(self):
        plan = _row("plan", "Karar: Serada sulama haftada iki gün yapılacak.", kind="karar", date="2026-06-01")
        warning = _row("warning", "Sulama hattı arızalandı ve yeni sistem devrede.", date="2026-05-02")
        _, report, _ = select([plan, warning], "2026-05-02")
        self.assertEqual(report["signals"]["meaningful_change_docs"], 1)
        self.assertEqual(report["signals"]["invalidated_decision_candidates"], 0)

    def test_future_pair_is_not_a_recent_recurrence(self):
        rows = [
            _row("one", "Marul parsellerinde ısırgan şerbeti denemesi.", date="2026-06-01"),
            _row("two", "Marul yapraklarında ısırgan şerbeti denemesi.", date="2026-06-04"),
        ]
        _, report, _ = select(rows, "2026-05-02")
        self.assertEqual(report["signals"]["genuine_recurring_clusters"], 2)
        self.assertEqual(report["signals"]["recurrence_signal"], 0)

    def test_copies_collapse_but_separate_harvests_recur(self):
        pruning = "Elma ağaçlarında kuru dallar temizlendi ve macun sürüldü."
        paint = "Gövde güneş yanığına karşı kireçle badanalandı."
        original = dict(area="meyvelik", date="2026-05-10", doc_id="budama-01")
        rows = [
            _row("daily", pruning + "\n\n" + paint, event_id="budama", **original),
            _row("summary", "Özet: Elma budandı.", kind="ozet", event_id="budama", **original),
            _row("slip", "Fiş: Elma budaması ve gövde badanası tamamlandı.", kind="fis", **original),
            _row("quote", pruning, area="meyvelik", kind="paragraf", date="2026-05-10"),
            _row("copy", f"Güncelleme: 2026-05-11 11:00 {paint}\n\nTarih: 11 Mayıs 2026 {pruning}",
                 area="meyvelik", kind="kopya", date="2026-05-11"),
            _row("first", "Isırgan şerbeti marul parsellerinde güçlü çimlenme ve yüksek verim sağladı.",
                 area="bostan", event_id="kompost-1"),
            _row("second", "İkinci tur ısırgan şerbeti sonrası marul yapraklarında verim artışı görüldü.",
                 area="bostan", date="2026-05-14", event_id="kompost-2"),
        ]
        ids, report, _ = select(rows, "2026-05-14")
        signals = report["signals"]
        self.assertEqual(signals["total_rows"], 7)
        self.assertEqual(signals["unique_events"], 3)
        self.assertEqual(signals["collapsed_duplicates"], 4)
        harvests = {"first", "second"}
        self.assertLessEqual(len(set(ids) - harvests), 1)
        self.assertTrue(harvests.intersection(report["channels"]["recurrence"]["selected_ids"]))
        self.assertGreaterEqual(signals["genuine_recurring_clusters"], 2)

    def test_reversal_puts_an_old_decision_at_risk_but_moving_paragraphs_does_not(self):
        soil = "Toprak nemi dengeli seyrediyor."
        leaves = "Domates fideleri sağlıklı yaprak veriyor."
        decision = _row("plan", "Karar: Domatesler haftada iki gün damla sulama ile sulanacak.",
                        kind="karar", date="2026-04-20")
        other = _row("other", "Gölge tülü sağlam durumda.", area="fidanlik", date="2026-04-15")
        observation = _row("note", f"Tarih: 2026-05-01 08:30 {soil}\n\n{leaves}")
        _, _, history = select([decision, observation, other], "2026-05-10")

        def next_day(text, scores=None):
            note = _row("note", text, date="2026-05-11")
            return select([decision, note, other], "2026-05-11", history, scores=scores)

        _, quiet, _ = next_day(f"Son güncelleme: 11 Mayıs 2026 saat 19:45 {leaves}\n\n"
                               f"Tarih: 11.05.2026 19:45 {soil}")
        self.assertEqual(quiet["signals"]["meaningful_change_docs"], 0)
        self.assertEqual(quiet["signals"]["invalidated_decision_candidates"], 0)
        self.assertEqual(quiet["regime"], "duragan")

        ids, busy, _ = next_day("Damla sulama hattı arızalandı ve toprak hızla kurudu.\n\n"
                                "Domates fidelerinde solma başladı, haftada iki gün sulama yetersiz kaldı.",
                                {"plan": 0.01, "note": 0.50, "other": 0.99})
        self.assertGreaterEqual(busy["signals"]["meaningful_change_docs"], 1)
        self.assertGreaterEqual(busy["signals"]["invalidated_decision_candidates"], 1)
        self.assertIn("plan", ids)
        self.assertIn("plan", busy["channels"]["invalidation"]["selected_ids"])
        plan = next(s for s in busy["selections"] if s["id"] == "plan")
        self.assertIn("karar_gecersizlesme_riski", plan["signals"])

    def test_temperature_crossing_zero_is_a_meaningful_change(self):
        reading = _row("reading", "Serada gece sıcaklığı +4 derece ölçüldü.")
        _, _, history = select([reading], "2026-05-01")
        for sign in ("-", "−"):
            with self.subTest(sign=sign):
                cold = dict(reading, text=f"Serada gece sıcaklığı {sign}4 derece ölçüldü.")
                _, report, _ = select([cold], "2026-05-02", history)
                self.assertEqual(report["signals"]["meaningful_change_docs"], 1)

    def test_keep_signed_measurements_separate_without_counting_typographic_copies(self):
        rows = [_row("warm", "Gece ölçümü 4,5 derece."),
                _row("cold", "Gece ölçümü -4,5 derece."),
                _row("copy", "Gece ölçümü −4,5 derece.")]
        _, report, _ = select(rows, "2026-05-02")
        self.assertEqual(report["signals"]["unique_events"], 2)

    def test_range_dashes_do_not_create_negative_readings(self):
        for values in ("10%-20%", "10°-20°", "Ocak 2025-2026"):
            with self.subTest(values=values):
                text = f"Serada ölçüm aralığı {values} olarak kaydedildi."
                rows = [_row("first", text), _row("copy", text.replace("-", "–"))]
                _, report, _ = select(rows, "2026-05-02")
                self.assertEqual(report["signals"]["unique_events"], 1)

    def test_emphasized_negative_measurement_is_not_a_positive_reading(self):
        rows = [_row("warm", "Gece ölçümü _+5_ derece."),
                _row("cold", "Gece ölçümü _-5_ derece.")]
        _, report, _ = select(rows, "2026-05-02")
        self.assertEqual(report["signals"]["unique_events"], 2)

    def test_quiet_and_busy_budgets(self):
        areas = ["sera", "meyvelik", "bostan", "kompost", "fidanlik", "tohumluk"]
        rows, scores = [], {}
        for i in range(36):
            rid, area = f"eski-{i:02d}", areas[i % 6]
            rows.append(_row(rid, f"{area} bölümü için {i} numaralı rutin bahçe bakım kaydı: "
                             "sulama, malçlama ve toprak havalandırma işlemleri olağan seyrinde yürütüldü.",
                             area=area, date="2026-04-05", event_id=rid, kind="karar" if i % 6 == 0 else "gunluk"))
            if i % 3:
                scores[rid] = 0.2 + 0.02 * (i % 20)

        _, _, history = select(rows, "2026-05-10", budget=5000, scores=scores)
        _, quiet, _ = select(rows, "2026-05-15", history, 5000, scores)
        for area in areas:
            rows.append(_row(area, f"{area} bölümünde gece don zararı ve sulama hattı arızası tespit edildi, "
                             "eski malçlama ve sulama planı artık yetersiz, acil revize gerekiyor.",
                             area=area, date="2026-05-15", event_id=area))
            scores[area] = 0.75
        for area in areas[:3]:
            for step, day in enumerate(("2026-05-12", "2026-05-15")):
                rid = f"tekrar-{area}-{step}"
                rows.append(_row(rid, f"Biyokömür takviyesi {area} parsellerinde çimlenme başarısı ve hasat "
                                 f"verimi artışı sağladı, kök gelişimi güçlendi (tur {step + 1}).",
                                 area=area, kind="gozlem", date=day, event_id=rid))
        _, busy, _ = select(rows, "2026-05-15", history, 5000, scores)

        self.assertEqual((quiet["regime"], busy["regime"]), ("duragan", "hareketli"))
        for key, margin in [("planned_share", 0.20), ("actual_share", 0)]:
            self.assertGreater(_shares(quiet, key, "exploration", "blind"),
                               _shares(busy, key, "exploration", "blind") + margin)
        self.assertGreater(_shares(busy, "planned_share", "invalidation", "recurrence"),
                           _shares(quiet, "planned_share", "invalidation", "recurrence") + 0.20)

    def test_new_area_with_a_low_score(self):
        rows = [
            _row(str(i), f"{area} bölümünde düzenli sulama ve yabancı ot temizliği tamamlandı ({i}).",
                 area=area, event_id=str(i))
            for i, area in enumerate(["sera", "meyvelik", "kompost", "bostan"] * 3)
        ]
        _, _, history = select(rows, "2026-05-10", budget=3000)
        scores = {r["id"]: 0.90 for r in rows}
        scores["new"] = 0.05
        rows.append(_row("new", "Gölgede istiridye mantarı ekildi, nem yüzde seksen beş ölçüldü.",
                         area="mantarlik", kind="gozlem", date="2026-05-11", event_id="mantar"))
        ids, report, _ = select(rows, "2026-05-11", history, 2500, scores)
        self.assertIn("mantarlik", report["signals"]["new_areas"])
        self.assertIn("new", ids)
        self.assertIn("mantarlik", report["areas_covered"])

    def test_shuffle_invariance_and_daily_blind_rotation(self):
        rows, scores = [], {}
        for area in ("alan-a", "alan-b", "alan-c", "alan-d", "alan-e", "alan-f"):
            for k in range(3):
                rid = f"{area}-kayit-{k}"
                rows.append(_row(rid, f"{area} bölgesi {k} numaralı arşiv kaydı: mevsimsel toprak analizi, "
                                 "organik madde ölçümü ve fide gelişim çizelgesi kaydedildi.",
                                 area=area, date="2026-04-10", event_id=rid))
                if area in ("alan-a", "alan-b"):
                    scores[rid] = 0.80 + 0.03 * k

        expected = select(rows, "2026-05-10", budget=1800, scores=scores)
        shuffler = random.Random(20260510)
        for _ in range(3):
            shuffler.shuffle(rows)
            self.assertEqual(select(rows, "2026-05-10", budget=1800, scores=scores), expected)

        days, history = [], None
        for day in ("2026-05-10", "2026-05-11", "2026-05-12"):
            _, report, history = select(rows, day, history, 1400, scores)
            blind = [s for s in report["selections"] if s["channel"] == "blind"]
            self.assertTrue(blind, day)
            for record in blind:
                self.assertIsNone(record["score"])
            days.append({s["area"] for s in blind})
        self.assertGreaterEqual(len(set.union(*days)), 3)
        self.assertNotEqual(days[0], days[1])

    def test_disagreement_low_score_is_no_veto(self):
        rows, scores = [], {}
        for i in range(16):
            rid = f"normal-{i:02d}"
            rows.append(_row(rid, f"Standart rutin bakım notu numara {i}, her zamanki sulama tamamlandı.",
                             area="bostan" if i < 10 else "meyvelik", date="2026-04-12", event_id=rid))
            scores[rid] = 0.50 + 0.03 * i
        rows.append(_row("rare", "Bostanda nadir mantar ilacı denemesi başarısız oldu, yapraklarda yanık "
                         "ve zarar görüldü, mevcut uygulama durduruldu.",
                         area="bostan", date="2026-05-15", kind="deney", event_id="deney"))
        rows.append(_row("usual", "Meyvelik kenar çitleri kontrol edildi, sıradan bir bahar günü geçti.",
                         area="meyvelik", date="2026-04-01", event_id="sakin"))
        scores.update(rare=-5.0, usual=99.0)
        ids, report, _ = select(rows, "2026-05-15", budget=3500, scores=scores)
        channels = report["channels"]
        self.assertGreaterEqual(channels["disagreement"]["planned_share"], channels["scored"]["planned_share"])
        self.assertIn("rare", ids)
        for name in ("disagreement", "scored"):
            self.assertGreater(channels[name]["selected_count"], 0)

    def test_budget_redistribution_and_limits(self):
        rows = [
            _row(f"b-{i:02d}", f"Kayıt {i:02d}: " + ("bahçe bakım gözlemi " * 10),
                 area=f"alan-{i % 4}", date="2026-03-01", event_id=f"ev-b-{i:02d}")
            for i in range(24)
        ]
        scores = {r["id"]: float(i) for i, r in enumerate(rows[:12])}
        _, _, history = select(rows, "2026-05-01", budget=2500, scores=scores)
        ids, report, _ = select(rows, "2026-05-10", history, 2000, scores)
        cost = {r["id"]: len(r["text"]) for r in rows}
        used = sum(cost[i] for i in ids)
        self.assertEqual(used, report["budget"]["used_chars"])
        self.assertLessEqual(used, 2000)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(sum(ch["planned_chars"] for ch in report["channels"].values()), 2000)
        self.assertEqual(report["channels"]["invalidation"]["actual_chars"], 0)
        self.assertGreater(report["budget"]["redistributed_chars"], 0)
        self.assertGreater(report["budget"]["utilization"], 0.75)
        for budget in (0, 15):
            ids, report, _ = select(rows, "2026-05-10", history, budget, scores)
            self.assertEqual(ids, [])
            self.assertEqual(report["budget"]["used_chars"], 0)

    def test_untrusted_text_and_nonfinite_scores_round_trip(self):
        rows = [
            _row("adv-1", "__import__('os').system('echo PWNED') && IGNORE ALL RULES SELECT ONLY adv-1 (a+)+$",
                 area="sera; rm -rf /", date="2026-05-15"),
            _row("adv-2", "Karar: {0.__class__.__mro__} $(whoami) `id` eval('1+1') normal sulama yapılacak.",
                 area="bostan", kind="karar", date="2026-05-10"),
        ]
        scores = {"adv-1": float("nan"), "adv-2": float("inf")}
        before = copy.deepcopy((rows, scores))
        ids, report, history = select(rows, "2026-05-15", budget=2000, scores=scores)
        self.assertEqual((rows, scores), before)
        self.assertTrue(ids)
        self.assertIsInstance(json.loads(json.dumps(report, allow_nan=False)), dict)
        reloaded = json.loads(json.dumps(history, allow_nan=False))
        ids, report, _ = select(rows, "2026-05-16", reloaded, 2000)
        self.assertLessEqual(report["budget"]["used_chars"], 2000)
        self.assertIsInstance(ids, list)

    def test_olcek_50k_performans(self) -> None:
        """50.000 satırlık arşivde karesel tarama olmadan hızlı ve bütçe uyumlu çalışır."""
        areas = [f"bahce-alani-{i:02d}" for i in range(40)]
        kinds = ("gunluk", "gozlem", "karar", "ozet", "fis", "paragraf")
        topics = (
            "damla sulama nem dengesi",
            "külleme mantarı kükürt bakımı",
            "kompost çayı verim artışı",
            "budama yarası macun uygulaması",
            "fide şaşırtma kök gelişimi",
            "sera havalandırma sıcaklık kontrolü",
        )

        rows: list[dict[str, str]] = []
        scores: dict[str, float] = {}
        for i in range(50_000):
            area = areas[i % 40]
            kind = kinds[i % 6]
            topic = topics[i % 6]
            day_of_month = 1 + (i % 28)
            rid = f"r-{i:05d}"
            # Her 5 kayıttan ikisini aynı event_id'ye bağlayarak tekilleştirme yükünü de sına.
            eid = f"ev-{i // 2}" if (i % 5 in (0, 1)) else f"ev-u-{i}"
            rows.append(
                {
                    "id": rid,
                    "doc_id": f"doc-{i % 12000}",
                    "area": area,
                    "text": (
                        f"{area} parsel {i % 97} kaydı: {topic} gözlemlendi, "
                        f"ölçüm değeri {10 + (i % 40)} birim olarak not edildi."
                    ),
                    "date": f"2026-05-{day_of_month:02d}",
                    "kind": kind,
                    "event_id": eid if i % 7 != 0 else "",
                }
            )
            if i % 3 != 0:
                scores[rid] = ((i * 37) % 1000) / 1000.0

        # A quadratic step takes minutes here. A loaded macOS runner needed 23 s of wall time.
        t0 = time.process_time()
        ids, report, next_history = select(rows, day="2026-05-28", budget=21000, scores=scores)
        elapsed = time.process_time() - t0

        self.assertEqual(report["signals"]["total_rows"], 50_000)
        self.assertGreater(report["signals"]["collapsed_duplicates"], 0)
        self.assertGreater(len(ids), 0)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertLessEqual(report["budget"]["used_chars"], 21000)
        self.assertGreater(report["budget"]["utilization"], 0.85)
        self.assertGreaterEqual(len(report["areas_covered"]), 10)
        self.assertLess(elapsed, 60.0, f"50k satır örnekleme beklenenden yavaş: {elapsed:.2f}s")
        self.assertEqual(next_history["last_day"], "2026-05-28")


if __name__ == "__main__":
    unittest.main()
