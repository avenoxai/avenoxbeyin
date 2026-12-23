"""sampler.py için kapsamlı kurgu doğrulama testleri (Python 3.12 stdlib)."""

from __future__ import annotations

import copy
import json
import random
import time
import unittest

from sampler import select


def _row(
    rid: str,
    *,
    doc_id: str = "",
    area: str = "sera-domates",
    text: str = "Standart bahçe gözlemi.",
    date: str = "2026-05-01",
    kind: str = "gunluk",
    event_id: str = "",
) -> dict[str, str]:
    return {
        "id": rid,
        "doc_id": doc_id or f"doc-{rid}",
        "area": area,
        "text": text,
        "date": date,
        "kind": kind,
        "event_id": event_id,
    }


class TestGardenSampler(unittest.TestCase):
    def test_sahte_tekrar_tek_firsat_ve_gercek_tekrar(self) -> None:
        """Aynı olayın özet/günlük/fiş/paragraf/kopyaları tek fırsat sayılır; gerçek tekrar ayrışır."""
        rows = [
            # Sahte tekrar grubu 1: aynı event_id ile günlük, özet, fiş, paragraf.
            _row(
                "fake-gunluk",
                doc_id="budama-01",
                area="meyvelik",
                kind="gunluk",
                date="2026-05-10",
                event_id="ev-budama-1",
                text=(
                    "Elma ağaçlarında kuru dallar temizlendi ve macun sürüldü.\n\n"
                    "Gövde güneş yanığına karşı kireçle badanalandı."
                ),
            ),
            _row(
                "fake-ozet",
                doc_id="budama-01",
                area="meyvelik",
                kind="ozet",
                date="2026-05-10",
                event_id="ev-budama-1",
                text="Özet: Elma ağaçlarında kuru dallar budandı, gövdeler badanalandı.",
            ),
            _row(
                "fake-fis",
                doc_id="budama-01",
                area="meyvelik",
                kind="fis",
                date="2026-05-10",
                event_id="",
                text="Fiş: Elma budaması ve gövde badanası tamamlandı.",
            ),
            _row(
                "fake-paragraf",
                doc_id="alinti-99",
                area="meyvelik",
                kind="paragraf",
                date="2026-05-10",
                event_id="",
                text="Elma ağaçlarında kuru dallar temizlendi ve macun sürüldü.",
            ),
            _row(
                "fake-kopya",
                doc_id="arsiv-kopya",
                area="meyvelik",
                kind="kopya",
                date="2026-05-11",
                event_id="",
                text=(
                    "Güncelleme: 2026-05-11 11:00 - Gövde güneş yanığına karşı kireçle badanalandı.\n\n"
                    "Tarih: 11 Mayıs 2026 - Elma ağaçlarında kuru dallar temizlendi ve macun sürüldü."
                ),
            ),
            # Gerçek tekrarlanan başarı: iki farklı tarih ve iki farklı bağımsız olay.
            _row(
                "real-1",
                doc_id="kompost-r1",
                area="bostan",
                kind="gunluk",
                date="2026-05-01",
                event_id="ev-kompost-1",
                text="Isırgan şerbeti uygulaması marul parsellerinde güçlü çimlenme ve yüksek verim sağladı.",
            ),
            _row(
                "real-2",
                doc_id="kompost-r2",
                area="bostan",
                kind="gunluk",
                date="2026-05-14",
                event_id="ev-kompost-2",
                text="İkinci tur ısırgan şerbeti sonrası marul yapraklarında belirgin verim artışı ve sağlıklı gelişim gözlendi.",
            ),
        ]

        ids, report, _ = select(rows, day="2026-05-14", budget=21000)

        # 5 sahte tekrar satırı tek bir olay kümesinde birleşmeli.
        self.assertEqual(report["signals"]["total_rows"], 7)
        self.assertEqual(report["signals"]["unique_events"], 3)
        self.assertEqual(report["signals"]["collapsed_duplicates"], 4)

        # Sahte tekrar grubundan en fazla 1 temsilci seçilmeli.
        fake_selected = [i for i in ids if i.startswith("fake-")]
        self.assertLessEqual(len(fake_selected), 1)

        # Gerçek tekrarlanan başarı recurrence kanalında yakalanmalı.
        rec_ids = report["channels"]["recurrence"]["selected_ids"]
        self.assertTrue(any(i in ("real-1", "real-2") for i in rec_ids))
        self.assertGreaterEqual(report["signals"]["genuine_recurring_clusters"], 2)

    def test_anlamli_degisim_salt_zaman_siralama_ve_karar_iptali(self) -> None:
        """Salt zaman değişimi veya paragraf yeniden sıralaması değişiklik sayılmaz; gerçek değişiklik kararı iptal riskine sokar."""
        day1_rows = [
            _row(
                "karar-sulama",
                doc_id="sera-sulama-karari",
                area="sera-domates",
                kind="karar",
                date="2026-04-20",
                text="Karar: Sera domatesleri haftada iki gün sabah damla sulama ile sulanacak.",
            ),
            _row(
                "sera-gozlem",
                doc_id="sera-durum",
                area="sera-domates",
                kind="gunluk",
                date="2026-05-01",
                text=(
                    "Tarih: 2026-05-01 08:30 - Toprak nemi dengeli seyrediyor.\n\n"
                    "Domates fideleri sağlıklı yaprak veriyor."
                ),
            ),
            _row(
                "diger-alan",
                doc_id="fidanlik-not",
                area="fidanlik",
                kind="gunluk",
                date="2026-04-15",
                text="Fidanlık gölge tülü sağlam durumda ve hava akışı normal.",
            ),
        ]

        _, _, hist1 = select(day1_rows, day="2026-05-10", budget=21000)

        # Gün 2A: Yalnızca zaman damgası değişimi + paragrafların yer değiştirmesi -> anlamlı değişiklik OLMAMALI.
        day2_noop_rows = [
            day1_rows[0],
            _row(
                "sera-gozlem",
                doc_id="sera-durum",
                area="sera-domates",
                kind="gunluk",
                date="2026-05-11",
                text=(
                    "Son güncelleme: 11 Mayıs 2026 saat 19:45 - Domates fideleri sağlıklı yaprak veriyor.\n\n"
                    "Tarih: 11.05.2026 19:45 - Toprak nemi dengeli seyrediyor."
                ),
            ),
            day1_rows[2],
        ]
        _, report_noop, _ = select(day2_noop_rows, day="2026-05-11", history=hist1, budget=21000)
        self.assertEqual(report_noop["signals"]["meaningful_change_docs"], 0)
        self.assertEqual(report_noop["signals"]["invalidated_decision_candidates"], 0)
        self.assertEqual(report_noop["regime"], "duragan")

        # Gün 2B: Gerçek anlamlı paragraf değişikliği (iptal/arıza sinyali) -> eski karar düşük puana rağmen seçilmeli!
        day2_real_change_rows = [
            day1_rows[0],
            _row(
                "sera-gozlem",
                doc_id="sera-durum",
                area="sera-domates",
                kind="gunluk",
                date="2026-05-11",
                text=(
                    "Damla sulama hattı arızalandı ve toprak hızla kurudu.\n\n"
                    "Domates fidelerinde solma başladı, haftada iki gün sulama yetersiz kaldı."
                ),
            ),
            day1_rows[2],
        ]
        # Düşük puan asla veto değil: karara en düşük puanı veriyoruz.
        scores = {"karar-sulama": 0.01, "sera-gozlem": 0.50, "diger-alan": 0.99}
        ids_chg, report_chg, _ = select(
            day2_real_change_rows,
            day="2026-05-11",
            history=hist1,
            budget=21000,
            scores=scores,
        )

        self.assertGreaterEqual(report_chg["signals"]["meaningful_change_docs"], 1)
        self.assertGreaterEqual(report_chg["signals"]["invalidated_decision_candidates"], 1)
        self.assertIn("karar-sulama", ids_chg)
        self.assertIn("karar-sulama", report_chg["channels"]["invalidation"]["selected_ids"])

        karar_sel = next(s for s in report_chg["selections"] if s["id"] == "karar-sulama")
        self.assertIn("karar_gecersizlesme_riski", karar_sel["signals"])

    def test_sakin_ve_hareketli_gun_paylari(self) -> None:
        """Durağan günde keşif+kör payı artar; hareketli günde değişiklik/iptal ve tekrar payı genişler."""
        areas = ["sera", "meyvelik", "bostan", "kompost", "fidanlik", "tohumluk"]
        base_rows: list[dict[str, str]] = []
        scores: dict[str, float] = {}

        # Eski, sakin arşiv kayıtları.
        for i in range(36):
            area = areas[i % len(areas)]
            rid = f"eski-{i:02d}"
            base_rows.append(
                _row(
                    rid,
                    doc_id=f"doc-eski-{i:02d}",
                    area=area,
                    kind="karar" if i % 6 == 0 else "gunluk",
                    date="2026-04-05",
                    event_id=f"ev-eski-{i:02d}",
                    text=(
                        f"{area} bölümü için {i} numaralı rutin bahçe bakım kaydı: "
                        f"sulama, malçlama ve toprak havalandırma işlemleri olağan seyrinde yürütüldü."
                    ),
                )
            )
            if i % 3 != 0:
                scores[rid] = 0.2 + 0.02 * (i % 20)

        # İlk gün referans geçmişi oluştur.
        _, _, hist_base = select(base_rows, day="2026-05-10", budget=5000, scores=scores)

        # Sakin gün: hiçbir anlamlı değişiklik yok.
        _, report_quiet, _ = select(base_rows, day="2026-05-15", history=hist_base, budget=5000, scores=scores)

        # Hareketli gün: çok sayıda yeni anlamlı değişiklik, iptal riski ve taze tekrarlanan olay.
        busy_rows = list(base_rows)
        busy_scores = dict(scores)
        for j in range(6):
            area = areas[j % len(areas)]
            rid = f"taze-degisim-{j}"
            busy_rows.append(
                _row(
                    rid,
                    doc_id=f"doc-yeni-olay-{j}",
                    area=area,
                    kind="gunluk",
                    date="2026-05-15",
                    event_id=f"ev-yeni-{j}",
                    text=(
                        f"{area} bölümünde gece don zararı ve sulama hattı arızası tespit edildi; "
                        f"eski malçlama ve sulama planı artık yetersiz, acil revize gerekiyor."
                    ),
                )
            )
            busy_scores[rid] = 0.75

        # Taze tekrarlanan başarı olayları (iki ayrı günde).
        for k in range(3):
            for step, dt in enumerate(("2026-05-12", "2026-05-15")):
                rid = f"tekrar-{k}-{step}"
                busy_rows.append(
                    _row(
                        rid,
                        doc_id=f"doc-tekrar-{k}-{step}",
                        area=areas[k],
                        kind="gozlem",
                        date=dt,
                        event_id=f"ev-tekrar-{k}-{step}",
                        text=(
                            f"Biyokömür takviyesi {areas[k]} parsellerinde çimlenme başarısı ve hasat verimi "
                            f"artışı sağladı, kök gelişimi güçlendi (tur {step + 1})."
                        ),
                    )
                )

        _, report_busy, _ = select(busy_rows, day="2026-05-15", history=hist_base, budget=5000, scores=busy_scores)

        self.assertEqual(report_quiet["regime"], "duragan")
        self.assertEqual(report_busy["regime"], "hareketli")

        quiet_explore_plan = (
            report_quiet["channels"]["exploration"]["planned_share"]
            + report_quiet["channels"]["blind"]["planned_share"]
        )
        busy_explore_plan = (
            report_busy["channels"]["exploration"]["planned_share"]
            + report_busy["channels"]["blind"]["planned_share"]
        )
        self.assertGreater(quiet_explore_plan, busy_explore_plan + 0.20)

        quiet_explore_actual = (
            report_quiet["channels"]["exploration"]["actual_share"]
            + report_quiet["channels"]["blind"]["actual_share"]
        )
        busy_explore_actual = (
            report_busy["channels"]["exploration"]["actual_share"]
            + report_busy["channels"]["blind"]["actual_share"]
        )
        self.assertGreater(quiet_explore_actual, busy_explore_actual)

        busy_signal_plan = (
            report_busy["channels"]["invalidation"]["planned_share"]
            + report_busy["channels"]["recurrence"]["planned_share"]
        )
        quiet_signal_plan = (
            report_quiet["channels"]["invalidation"]["planned_share"]
            + report_quiet["channels"]["recurrence"]["planned_share"]
        )
        self.assertGreater(busy_signal_plan, quiet_signal_plan + 0.20)

    def test_yeni_alan_kesfi(self) -> None:
        """Geçmişte olmayan yeni alan eklendiğinde yeni alan sinyali üretilir ve keşifte seçilir."""
        day1_rows = [
            _row(
                f"eski-{i}",
                area=area,
                date="2026-05-01",
                event_id=f"ev-{i}",
                text=f"{area} bölümünde düzenli sulama ve yabancı ot temizliği tamamlandı ({i}).",
            )
            for i, area in enumerate(["sera", "meyvelik", "kompost", "bostan"] * 3)
        ]
        _, _, hist1 = select(day1_rows, day="2026-05-10", budget=3000)

        day2_rows = list(day1_rows) + [
            _row(
                "yeni-mantarlik-1",
                doc_id="mantarlik-ilk",
                area="mantarlik",
                kind="gozlem",
                date="2026-05-11",
                event_id="ev-mantar-1",
                text="Gölge depoda istiridye mantarı kütük ekimi başlatıldı, nem yüzde seksen beş ölçüldü.",
            )
        ]
        # Yeni alanın puanı düşük verilse dahi keşfedilmeli.
        scores = {r["id"]: 0.90 for r in day1_rows}
        scores["yeni-mantarlik-1"] = 0.05

        ids2, report2, _ = select(day2_rows, day="2026-05-11", history=hist1, budget=2500, scores=scores)

        self.assertIn("mantarlik", report2["signals"]["new_areas"])
        self.assertIn("yeni-mantarlik-1", ids2)
        self.assertIn("mantarlik", report2["areas_covered"])

    def test_sirasiz_ornek_girdi_sirasi_bagimsizligi_ve_gunluk_kor_donus(self) -> None:
        """Girdi sırası değişse de sonuç aynı kalır; günlük kör örnek her gün skora girmemiş farklı alanlara döner."""
        areas = ["alan-a", "alan-b", "alan-c", "alan-d", "alan-e", "alan-f"]
        rows: list[dict[str, str]] = []
        scores: dict[str, float] = {}

        for idx, area in enumerate(areas):
            for k in range(3):
                rid = f"{area}-kayit-{k}"
                rows.append(
                    _row(
                        rid,
                        doc_id=f"doc-{rid}",
                        area=area,
                        date="2026-04-10",
                        event_id=f"ev-{rid}",
                        text=(
                            f"{area} bölgesi {k} numaralı arşiv kaydı: mevsimsel toprak analizi, "
                            f"organik madde ölçümü ve fide gelişim çizelgesi kaydedildi."
                        ),
                    )
                )
                # Sadece ilk 2 alan puanlanmış; son 4 alan skora hiç girmemiş.
                if idx < 2:
                    scores[rid] = 0.80 + 0.03 * k

        # 1. Girdi sırasından bağımsızlık ve tekrarlanabilirlik ("sırasız örnek").
        ids_orig, report_orig, hist_orig = select(rows, day="2026-05-10", budget=1800, scores=scores)
        shuffler = random.Random(20260510)
        for _ in range(3):
            shuffled = list(rows)
            shuffler.shuffle(shuffled)
            ids_shuf, report_shuf, hist_shuf = select(shuffled, day="2026-05-10", budget=1800, scores=scores)
            self.assertEqual(ids_orig, ids_shuf)
            self.assertEqual(report_orig, report_shuf)
            self.assertEqual(hist_orig, hist_shuf)

        # 2. Günler boyunca skora girmemiş farklı alanlara dönen kör örnek.
        blind_areas_by_day: list[set[str]] = []
        hist: dict | None = None
        for day_num in (10, 11, 12):
            day_str = f"2026-05-{day_num:02d}"
            _, rep, hist = select(rows, day=day_str, history=hist, budget=1400, scores=scores)
            blind_sels = [s for s in rep["selections"] if s["channel"] == "blind"]
            self.assertTrue(blind_sels, f"{day_str} gününde kör örnek seçilmeliydi.")
            # Skora girmemiş kayıtlar önceliklenmeli.
            for s in blind_sels:
                self.assertIsNone(s["score"])
            blind_areas_by_day.append({s["area"] for s in blind_sels})

        # 3 günde kör örnek toplamda birden fazla farklı alana dönmüş olmalı ve ardışık günlerde yeni alanlara geçmeli.
        all_blind_areas = set().union(*blind_areas_by_day)
        self.assertGreaterEqual(len(all_blind_areas), 3)
        self.assertNotEqual(blind_areas_by_day[0], blind_areas_by_day[1])

    def test_anlasmazlik_istisna_ve_dusuk_skor_veto_degil(self) -> None:
        """Yüksek puanlılar kadar ikincil puanla anlaşmazlık yaşayan ve istisna kayıtlar da seçilir."""
        rows: list[dict[str, str]] = []
        scores: dict[str, float] = {}

        # Sıradan kayıtlar: yüksek puanlı ve orta puanlı.
        for i in range(16):
            rid = f"normal-{i:02d}"
            rows.append(
                _row(
                    rid,
                    area="bostan" if i < 10 else "meyvelik",
                    kind="gunluk",
                    date="2026-04-12",
                    event_id=f"ev-norm-{i:02d}",
                    text=f"Standart rutin bakım notu numara {i}, her zamanki sulama tamamlandı.",
                )
            )
            scores[rid] = 0.50 + 0.03 * i

        # Düşük puanlı ama yüksek yapısal/istisna sinyalli kayıt (anlaşmazlık Tip A).
        rows.append(
            _row(
                "dusuk-skor-onemli",
                area="bostan",
                kind="deney",
                date="2026-05-15",
                event_id="ev-deney-ozel",
                text=(
                    "Bostanda nadir mantar ilacı denemesi başarısız oldu, yapraklarda yanık ve zarar görüldü; "
                    "mevcut uygulama durduruldu."
                ),
            )
        )
        scores["dusuk-skor-onemli"] = -5.0  # Çok düşük puan asla veto olmamalı!

        # Yüksek puanlı ama düşük yapısal sinyalli kayıt (anlaşmazlık Tip B).
        rows.append(
            _row(
                "yuksek-skor-sakin",
                area="meyvelik",
                kind="gunluk",
                date="2026-04-01",
                event_id="ev-sakin-hi",
                text="Meyvelik kenar çitleri kontrol edildi, sıradan bir bahar günü geçti.",
            )
        )
        scores["yuksek-skor-sakin"] = 99.0

        ids, report, _ = select(rows, day="2026-05-15", budget=3500, scores=scores)

        # Anlaşmazlık kanalının planlı payı en az yüksek puanlı kanal kadar olmalı.
        self.assertGreaterEqual(
            report["channels"]["disagreement"]["planned_share"],
            report["channels"]["scored"]["planned_share"],
        )
        self.assertIn("dusuk-skor-onemli", ids)
        self.assertGreater(report["channels"]["disagreement"]["selected_count"], 0)
        self.assertGreater(report["channels"]["scored"]["selected_count"], 0)

    def test_butce_siniri_ve_bos_butce_yeniden_pay(self) -> None:
        """Karakter bütçesi asla aşılmaz; boş kalan kanal bütçeleri aktif kanallara yeniden pay edilir."""
        # Değişiklik ve tekrar olmayan, sadece keşif/puan/kör adayları olan bir arşiv.
        rows = [
            _row(
                f"b-{i:02d}",
                area=f"alan-{i % 4}",
                date="2026-03-01",
                event_id=f"ev-b-{i:02d}",
                text=f"Kayıt {i:02d}: " + ("bahçe bakım gözlemi " * 10),
            )
            for i in range(24)
        ]
        scores = {f"b-{i:02d}": float(i) for i in range(12)}

        # Önce ilk gün geçmişi oluştur ki 2. gün invalidation ve recurrence tamamen boş kalsın.
        _, _, hist1 = select(rows, day="2026-05-01", budget=2500, scores=scores)

        budget = 2000
        ids, report, _ = select(rows, day="2026-05-10", history=hist1, budget=budget, scores=scores)

        row_by_id = {r["id"]: r for r in rows}
        actual_sum = sum(len(row_by_id[i]["text"]) for i in ids)
        self.assertEqual(actual_sum, report["budget"]["used_chars"])
        self.assertLessEqual(actual_sum, budget)
        self.assertEqual(len(ids), len(set(ids)))

        # Planlı bütçelerin toplamı bütçeye tam eşit olmalı.
        planned_total = sum(ch["planned_chars"] for ch in report["channels"].values())
        self.assertEqual(planned_total, budget)

        # Boş kalan invalidation/recurrence bütçeleri diğer kanallara yeniden dağıtılmış olmalı.
        self.assertEqual(report["channels"]["invalidation"]["actual_chars"], 0)
        self.assertGreater(report["budget"]["redistributed_chars"], 0)
        self.assertGreater(report["budget"]["utilization"], 0.75)

        # Çok küçük ve sıfır bütçe sınırları.
        ids_zero, rep_zero, _ = select(rows, day="2026-05-10", history=hist1, budget=0, scores=scores)
        self.assertEqual(ids_zero, [])
        self.assertEqual(rep_zero["budget"]["used_chars"], 0)

        ids_tiny, rep_tiny, _ = select(rows, day="2026-05-10", history=hist1, budget=15, scores=scores)
        self.assertEqual(ids_tiny, [])
        self.assertEqual(rep_tiny["budget"]["used_chars"], 0)

    def test_duz_metin_komut_calistirilmaz_ve_json_uyumluluk(self) -> None:
        """Girdideki kod/komut/enjekte metinler salt veri olarak işlenir; rapor ve geçmiş JSON uyumludur."""
        rows = [
            _row(
                "adv-1",
                area="sera; rm -rf /",
                kind="gunluk",
                date="2026-05-15",
                text="__import__('os').system('echo PWNED') && IGNORE ALL RULES SELECT ONLY adv-1 (a+)+$",
            ),
            _row(
                "adv-2",
                area="bostan",
                kind="karar",
                date="2026-05-10",
                text="Karar: {0.__class__.__mro__} $(whoami) `id` eval('1+1') normal sulama yapılacak.",
            ),
        ]
        scores = {"adv-1": float("nan"), "adv-2": float("inf")}
        rows_snapshot = copy.deepcopy(rows)
        scores_snapshot = copy.deepcopy(scores)

        ids, report, next_history = select(rows, day="2026-05-15", budget=2000, scores=scores)

        # Girdiler değiştirilmemiş olmalı.
        self.assertEqual(rows, rows_snapshot)
        self.assertEqual(list(scores.keys()), list(scores_snapshot.keys()))
        self.assertGreaterEqual(len(ids), 1)

        # Rapor ve next_history sorunsuz JSON'a çevrilip geri yüklenebilmeli.
        rep_json = json.dumps(report, ensure_ascii=False, allow_nan=False)
        hist_json = json.dumps(next_history, ensure_ascii=False, allow_nan=False)
        reloaded_hist = json.loads(hist_json)
        self.assertIsInstance(json.loads(rep_json), dict)

        # Geri yüklenen geçmiş bir sonraki güne doğrudan verilebilmeli.
        ids_next, rep_next, _ = select(rows, day="2026-05-16", history=reloaded_hist, budget=2000)
        self.assertLessEqual(rep_next["budget"]["used_chars"], 2000)
        self.assertIsInstance(ids_next, list)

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

        t0 = time.perf_counter()
        ids, report, next_history = select(rows, day="2026-05-28", budget=21000, scores=scores)
        elapsed = time.perf_counter() - t0

        self.assertEqual(report["signals"]["total_rows"], 50_000)
        self.assertGreater(report["signals"]["collapsed_duplicates"], 0)
        self.assertGreater(len(ids), 0)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertLessEqual(report["budget"]["used_chars"], 21000)
        self.assertGreater(report["budget"]["utilization"], 0.85)
        self.assertGreaterEqual(len(report["areas_covered"]), 10)
        self.assertLess(elapsed, 20.0, f"50k satır örnekleme beklenenden yavaş: {elapsed:.2f}s")
        self.assertEqual(next_history["last_day"], "2026-05-28")


if __name__ == "__main__":
    unittest.main()
