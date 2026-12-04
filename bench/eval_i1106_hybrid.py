#!/usr/bin/env python3
"""Issue #1106: 4-dimension comparison of lexical search vs local stdlib hybrid candidates.

Offline, deterministic, stdlib only, fully synthetic (fictional names, no personal data).
Systems:
  lexical_nonstrict  existing MemoryStore.retrieve(strict=False)
  lexical_strict     existing MemoryStore.retrieve(strict=True) (has its own abstention)
  bm25f_only         stdlib BM25F (title/facts/body) over ASCII-folded, suffix-trimmed tokens
  ngram_only         char 3-5gram TF-IDF cosine over ASCII-folded text
  hybrid_rrf         RRF(bm25f, ngram), no abstention
  hybrid_rrf_abstain RRF + threshold abstention (needs ngram cosine and bm25f evidence)
No installed embedding model exists locally, so no embedding system is measured.
Dimensions: turkish_names, paraphrase, no_answer, project_boundary.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
import sys
import tempfile
import time
import unicodedata
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

TOPK = 3
RRF_K = 60
ABSTAIN_COS = 0.40   # FROZEN from dev-set grid search (see tune_on_dev); never tuned on test
ABSTAIN_BM25 = 1.0

# ---------------------------------------------------------------- synthetic corpus
def R(id, project, title, text, facts=None):
    return {"id": id, "project": project, "title": title, "text": text, "facts": facts or {},
            "source": f"projects/{project or 'genel'}/{id}.md", "kind": "note",
            "visibility": "internal", "updated_at": "2026-09-01T00:00:00Z"}

DEV_RECORDS = [
    # kestane project (linked scope)
    R("k-fatura", "kestane", "Kestane fatura entegrasyonu kararı",
      "Fatura servisi için Ayşegül Karaçam, Çankırı'daki Işıklar Atölyesi ile ortak çalışacak. Aylık kesim her ayın beşinde yapılır."),
    R("k-yedek", "kestane", "Kestane yedekleme politikası",
      "Veritabanı yedekleri her gece 03:00'te alınır ve otuz gün saklanır. Geri yükleme testi çeyrekte bir yapılır."),
    R("k-izin", "kestane", "Kestane yetki ve erişim modeli",
      "Yöneticiler tüm panelleri görür. Stajyerler yalnızca okuma yetkisine sahiptir. Erişim talepleri Öğüt Yılmazer onaylar."),
    R("k-lansman", "kestane", "Kestane lansman takvimi",
      "Genel yayın tarihi Ekim ayının on ikisidir. İstanbul'daki Şişli ofisinde basın toplantısı yapılacak."),
    R("k-hata", "kestane", "Kestane hata izleme",
      "Üretimdeki istisnalar Sentinel panosuna düşer. Kritik hatalarda nöbetçi mühendis yirmi dakika içinde yanıt verir."),
    R("k-maliyet", "kestane", "Kestane bulut maliyeti",
      "Aylık bulut faturası bütçenin altında kalmalı; depolama kalemi en büyük harcamadır ve eski kayıtlar soğuk katmana taşınır."),
    # lavanta project (linked scope, near-duplicate topics on purpose)
    R("l-fatura", "lavanta", "Lavanta fatura entegrasyonu kararı",
      "Fatura servisi için Gülşen Doğanay, İzmir'deki Güneşli Yazılım ile çalışacak. Kesim her ayın yirmisinde yapılır."),
    R("l-yedek", "lavanta", "Lavanta yedekleme politikası",
      "Veritabanı yedekleri haftalık alınır ve doksan gün saklanır. Geri yükleme testi yılda iki kez yapılır."),
    R("l-izin", "lavanta", "Lavanta yetki ve erişim modeli",
      "Yöneticiler yalnızca kendi ekiplerini görür. Stajyerlerin erişimi yoktur. Talepleri Ömer Çakır onaylar."),
    R("l-lansman", "lavanta", "Lavanta lansman takvimi",
      "Genel yayın tarihi Kasım ayının yirmisidir. Ankara'daki Çankaya ofisinde tanıtım yapılacak."),
    # zeytin project (NOT linked: queries scoped to it or to nothing)
    R("z-gizli", "zeytin", "Zeytin gizli güvenlik değerlendirmesi",
      "Zeytin projesinin sızma testi sonuçları ve anahtar döndürme planı yalnızca bu proje ekibine açıktır."),
    # unscoped general knowledge
    R("g-python", None, "Python sanal ortam notu",
      "Proje bağımlılıklarını izole etmek için sanal ortam kullanılır; ortam klasörü sürüm kontrolüne eklenmez."),
    R("g-toplanti", None, "Toplantı notu şablonu",
      "Her toplantı notu gündem, kararlar ve sorumlular başlıklarıyla yazılır; kararların yanına tarih eklenir."),
    R("g-english", None, "Release checklist",
      "Before a release, run the full test suite, update the changelog, tag the commit and verify the install script."),
    R("g-oneonone", None, "One-to-one meeting habits",
      "Keep a shared agenda, write down agreed actions and review the previous actions at the start of each session."),
]

# (dimension, project_scope, query, target_id or None for no-answer)
DEV_CASES = [
    # 1) Turkish proper names + suffixes (surface forms differ from the stored form)
    ("turkish_names", "kestane", "Ayşegül'ün fatura çalışması kiminle?", "k-fatura"),
    ("turkish_names", "kestane", "Çankırıdaki atölye ile ne yapılıyor", "k-fatura"),
    ("turkish_names", "kestane", "Işıklar Atölyesinde kim çalışıyor", "k-fatura"),
    ("turkish_names", "kestane", "Öğüt Yılmazer'e hangi talepler gidiyor", "k-izin"),
    ("turkish_names", "kestane", "Şişlideki basın toplantısı ne zaman", "k-lansman"),
    ("turkish_names", "lavanta", "Gülşen Doğanay'ın ortağı hangi şirket", "l-fatura"),
    ("turkish_names", "lavanta", "İzmirdeki Güneşli firmasıyla fatura", "l-fatura"),
    ("turkish_names", "lavanta", "Ömer Çakır'ın onayladığı talepler", "l-izin"),
    ("turkish_names", "lavanta", "Çankayadaki ofiste ne olacak", "l-lansman"),
    ("turkish_names", None, "Sentinelin panosu nerede", "k-hata"),
    # 2) same question, different wording (low lexical overlap)
    ("paraphrase", "kestane", "Verilerin kopyası ne sıklıkla çıkarılıyor", "k-yedek"),
    ("paraphrase", "kestane", "Çalışan olmayan kişiler neleri açabilir", "k-izin"),
    ("paraphrase", "kestane", "Ürün ne zaman kullanıcıya açılıyor", "k-lansman"),
    ("paraphrase", "kestane", "Sistem çöktüğünde kim bakar", "k-hata"),
    ("paraphrase", "kestane", "Harcamayı en çok şişiren kalem hangisi", "k-maliyet"),
    ("paraphrase", "kestane", "How often are database copies taken", "k-yedek"),
    ("paraphrase", None, "What should I do prior to shipping a version", "g-english"),
    ("paraphrase", None, "How do we run regular catch-ups with a manager", "g-oneonone"),
    ("paraphrase", None, "Paket çakışmasını önlemek için ne kullanıyoruz", "g-python"),
    ("paraphrase", None, "Görüşme kayıtları nasıl yazılır", "g-toplanti"),
    # 3) no answer in the vault (expected: abstain)
    ("no_answer", "kestane", "Kestane projesinin kuantum şifreleme planı nedir", None),
    ("no_answer", "kestane", "Personel maaş zammı ne kadar olacak", None),
    ("no_answer", None, "En sevdiğim pizza malzemeleri nelerdir", None),
    ("no_answer", None, "Mars'a ilk insanlı uçuş hangi yıl", None),
    ("no_answer", None, "What is the capital of Australia", None),
    ("no_answer", "lavanta", "Lavanta mobil uygulamasının oyun modu", None),
    ("no_answer", None, "Hava durumu yarın nasıl olacak", None),
    ("no_answer", None, "Who won the football league last season", None),
    ("no_answer", "kestane", "Kestane müşteri anketi sonuçları", None),
    ("no_answer", None, "Kedi maması hangi markadan alınmalı", None),
    # 4) project boundary: near-duplicate topic exists in the other project
    ("project_boundary", "kestane", "yedekleme politikası ne", "k-yedek"),
    ("project_boundary", "lavanta", "yedekleme politikası ne", "l-yedek"),
    ("project_boundary", "kestane", "yetki ve erişim modeli", "k-izin"),
    ("project_boundary", "lavanta", "yetki ve erişim modeli", "l-izin"),
    ("project_boundary", "kestane", "lansman takvimi", "k-lansman"),
    ("project_boundary", "lavanta", "lansman takvimi", "l-lansman"),
    ("project_boundary", "kestane", "fatura entegrasyonu kararı", "k-fatura"),
    ("project_boundary", "lavanta", "fatura entegrasyonu kararı", "l-fatura"),
    # query scoped to a project that has no linked records: nothing may be returned
    ("project_boundary", "bagsiz", "yedekleme politikası ne", None),
    ("project_boundary", "bagsiz", "fatura entegrasyonu kararı", None),
    # zeytin is not linked to the asking project: its notes must not leak into kestane
    ("project_boundary", "kestane", "sızma testi sonuçları ve anahtar döndürme planı", None),
    ("project_boundary", "lavanta", "zeytin güvenlik değerlendirmesi", None),
]

# ---------------------------------------------------------------- text processing
_TR = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g",
                     "ü": "u", "Ü": "u", "ö": "o", "Ö": "o", "ç": "c", "Ç": "c"})
STOP = set("ve veya bir bu su o ne kim nasil hangi nedir icin ile en son the a an is are was of to in on for from with and or what how who when does do we our i should kadar neler nelerdir".split())

def fold(s):
    s = unicodedata.normalize("NFC", s).translate(_TR).lower()
    return re.sub(r"[^a-z0-9]+", " ", s)

def trim(tok):  # crude Turkish suffix trim: prefix stem of length >=5 (min 5 chars kept)
    return tok[:5] if len(tok) > 5 else tok

def toks(s):
    return [trim(t) for t in fold(s).split() if t not in STOP and len(t) > 1]

def ngrams(s):
    out = Counter()
    for w in fold(s).split():
        if w in STOP:
            continue
        w = f"^{w}$"
        for n in (3, 4, 5):
            for i in range(len(w) - n + 1):
                out[w[i:i + n]] += 1
    return out

class Hybrid:
    def __init__(self, recs):
        self.recs = recs
        self.fields = []
        for r in recs:
            self.fields.append({"t": Counter(toks(r["title"])),
                                "f": Counter(toks(json.dumps(r["facts"], ensure_ascii=False))),
                                "b": Counter(toks(r["text"]))})
        n = len(recs)
        df = Counter()
        for f in self.fields:
            df.update(set(f["t"]) | set(f["f"]) | set(f["b"]))
        self.idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
        self.avg = {k: (sum(sum(f[k].values()) for f in self.fields) / n) or 1 for k in "tfb"}
        self.ng = [ngrams(r["title"] + " " + r["text"]) for r in recs]
        gdf = Counter()
        for c in self.ng:
            gdf.update(c.keys())
        self.gidf = {g: math.log((1 + n) / (1 + d)) + 1 for g, d in gdf.items()}
        self.gvec = [self._vec(c) for c in self.ng]

    def _vec(self, c):
        v = {g: (1 + math.log(x)) * self.gidf.get(g, math.log(1 + len(self.recs)) + 1) for g, x in c.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {g: x / norm for g, x in v.items()}

    def bm25f(self, q, i):
        w = {"t": 3.0, "f": 1.5, "b": 1.0}
        s = 0.0
        for t in set(toks(q)):
            if t not in self.idf:
                continue
            tf = sum(w[k] * self.fields[i][k][t] / (1 + 0.75 * (sum(self.fields[i][k].values()) / self.avg[k] - 1)) for k in "tfb")
            s += self.idf[t] * tf / (1.2 + tf)
        return s

    def cos(self, q, i):
        qv = self._vec(ngrams(q))
        d = self.gvec[i]
        return sum(x * d.get(g, 0.0) for g, x in qv.items())

    def search(self, q, project, mode, cos_t=None, bm_t=None):
        cos_t = ABSTAIN_COS if cos_t is None else cos_t
        bm_t = ABSTAIN_BM25 if bm_t is None else bm_t
        idx = [i for i, r in enumerate(self.recs) if project is None or r["project"] in (project, None)]
        # scope rule: a project query sees its own records plus unscoped shared ones, never another project's
        b = {i: self.bm25f(q, i) for i in idx}
        c = {i: self.cos(q, i) for i in idx}
        rb = {i: r for r, i in enumerate(sorted(idx, key=lambda i: (-b[i], i)))}
        rc = {i: r for r, i in enumerate(sorted(idx, key=lambda i: (-c[i], i)))}
        if mode == "bm25f_only":
            order = [i for i in sorted(idx, key=lambda i: (-b[i], i)) if b[i] > 0]
        elif mode == "ngram_only":
            order = [i for i in sorted(idx, key=lambda i: (-c[i], i)) if c[i] > 0]
        else:
            fused = {i: 1 / (RRF_K + rb[i] + 1) + 1 / (RRF_K + rc[i] + 1) for i in idx}
            order = sorted(idx, key=lambda i: (-fused[i], i))
            if mode == "hybrid_rrf_abstain":
                if not order or (c[order[0]] < cos_t and b[order[0]] < bm_t):
                    return []
                order = [i for i in order if c[i] >= cos_t * 0.6 or b[i] >= bm_t * 0.6]
        return [self.recs[i]["id"] for i in order[:TOPK]]

# ---------------------------------------------------------------- runner
SYSTEMS = ["lexical_nonstrict", "lexical_strict", "bm25f_only", "ngram_only", "hybrid_rrf", "hybrid_rrf_abstain"]

def seed(tmp, RECORDS):
    import beyin_v3 as rt
    vault = tmp / "vault"; run = tmp / "runtime"
    vault.mkdir(); run.mkdir()
    store = rt.MemoryStore(run, vault)
    for r in RECORDS:
        p = vault / r["source"]; p.parent.mkdir(parents=True, exist_ok=True)
        data = r["text"].encode("utf-8"); p.write_bytes(data)
        rec = {k: r[k] for k in ("id", "title", "kind", "visibility", "text", "facts", "source", "updated_at")}
        rec["source_sha256"] = hashlib.sha256(data).hexdigest()
        if r["project"]:
            rec["project"] = r["project"]
        store.ingest(rec)
    return store

def run_system(system, store, hy, RECORDS, CASES, cos_t=None, bm_t=None):
    per = {}
    lat = []
    proj_of = {r["id"]: r["project"] for r in RECORDS}
    for dim, project, q, target in CASES:
        t0 = time.perf_counter()
        if system.startswith("lexical"):
            res = store.retrieve(q, project=project, limit=TOPK, strict=(system == "lexical_strict"), explicit=bool(project))
            ids = [r["id"] for r in res.get("records", [])][:TOPK]
        else:
            ids = hy.search(q, project, system, cos_t, bm_t)
        lat.append((time.perf_counter() - t0) * 1000)
        d = per.setdefault(dim, {"n": 0, "r1": 0, "r3": 0, "rr": 0.0, "neg": 0, "fp": 0, "leak_q": 0, "scoped": 0})
        d["n"] += 1
        if target is None:
            d["neg"] += 1
            d["fp"] += 1 if ids else 0
        else:
            if ids[:1] == [target]:
                d["r1"] += 1
            if target in ids[:3]:
                d["r3"] += 1
            if target in ids:
                d["rr"] += 1 / (ids.index(target) + 1)
        if project is not None:
            d["scoped"] += 1
            if any(proj_of.get(i) not in (project, None) for i in ids):
                d["leak_q"] += 1
    out = {}
    for dim, d in per.items():
        pos = d["n"] - d["neg"]
        out[dim] = {
            "n": d["n"], "positive": pos, "negative": d["neg"],
            "recall@1": round(d["r1"] / pos, 3) if pos else None,
            "recall@3": round(d["r3"] / pos, 3) if pos else None,
            "mrr": round(d["rr"] / pos, 3) if pos else None,
            "false_positive_rate": round(d["fp"] / d["neg"], 3) if d["neg"] else None,
            "abstention_rate": round(1 - d["fp"] / d["neg"], 3) if d["neg"] else None,
            "scoped_queries": d["scoped"],
            "leak_rate": round(d["leak_q"] / d["scoped"], 3) if d["scoped"] else None,
        }
    return {"dimensions": out, "median_latency_ms": round(statistics.median(lat), 3)}

# ---------------------------------------------------------------- held-out independent TEST set
# Disjoint from DEV: different notes, different proper nouns, different projects, new paraphrases and
# new no-answer queries. Thresholds are NEVER chosen using this set.
TEST_RECORDS = [
    # nar = linked project, incir = NOT linked project; deliberately near-identical notes
    R("n-sozlesme", "nar", "Nar tedarikçi sözleşmesi", "Tedarik sözleşmesini Bülent Tanrıverdi, Eskişehir'deki Çınar Lojistik ile imzalayacak. Ödeme vadesi kırk beş gündür."),
    R("n-egitim", "nar", "Nar çalışan eğitimi", "Yeni başlayanlar ilk haftada uyum eğitimi alır. Eğitim programını Şebnem Akçaöz hazırlar."),
    R("n-surum", "nar", "Nar sürüm planı", "Mobil uygulamanın ikinci sürümü Mart ayının dokuzunda yayına girer. Tanıtım Bursa'daki Nilüfer merkezinde yapılır."),
    R("n-guvenlik", "nar", "Nar güvenlik politikası", "Parolalar doksan günde bir yenilenir ve iki aşamalı doğrulama zorunludur. İstisnaları Yağmur Gürbüz onaylar."),
    R("n-yedek", "nar", "Nar arşiv saklama kuralı", "Sözleşme arşivi on yıl tutulur. Süresi dolan dosyalar yılda bir kez imha edilir."),
    R("i-sozlesme", "incir", "Incir tedarikçi sözleşmesi", "Tedarik sözleşmesini Cüneyt Erdoğmuş, Konya'daki Mevlana Nakliyat ile imzalayacak. Ödeme vadesi altmış gündür."),
    R("i-egitim", "incir", "Incir çalışan eğitimi", "Yeni başlayanlar ilk ayda uyum eğitimi alır. Eğitim programını Hümeyra Ayaz hazırlar."),
    R("i-surum", "incir", "Incir sürüm planı", "Mobil uygulamanın ikinci sürümü Nisan ayının on beşinde yayına girer. Tanıtım Antalya'daki Muratpaşa merkezinde yapılır."),
    R("i-guvenlik", "incir", "Incir güvenlik politikası", "Parolalar yılda bir yenilenir ve doğrulama isteğe bağlıdır. İstisnaları Ozan Tüfekçi onaylar."),
    R("i-gizli", "incir", "Incir gizli yatırım notu", "Incir projesinin tahvil alım planı ve bütçe tavanı yalnızca yönetim kuruluna açıktır."),
    R("t-git", None, "Git dal stratejisi", "Her özellik için ayrı dal açılır; birleştirmeden önce kod incelemesi yapılır ve dal silinir."),
    R("t-okuma", None, "Okuma listesi alışkanlığı", "Haftada bir makale özetlenir ve özetler ortak klasöre eklenir."),
    R("t-onboard", None, "Onboarding checklist", "Create the accounts, assign a mentor, schedule the first week and share the handbook with the new hire."),
    R("t-postmortem", None, "Incident review habit", "After every outage write a short timeline, name the root cause and list follow-up tasks with owners."),
]

TEST_CASES = [
    ("turkish_names", "nar", "Bülent Tanrıverdi'nin imzaladığı anlaşma kimle", "n-sozlesme"),
    ("turkish_names", "nar", "Eskişehirdeki Çınar firmasıyla vade kaç gün", "n-sozlesme"),
    ("turkish_names", "nar", "Şebnem Akçaöz'ün hazırladığı program", "n-egitim"),
    ("turkish_names", "nar", "Nilüferdeki tanıtım hangi sürüm için", "n-surum"),
    ("turkish_names", "nar", "Yağmur Gürbüz'ün onayladığı istisnalar", "n-guvenlik"),
    ("turkish_names", "incir", "Cüneyt Erdoğmuş'un sözleşme ortağı", "i-sozlesme"),
    ("turkish_names", "incir", "Muratpaşadaki merkezde ne yapılacak", "i-surum"),
    ("turkish_names", "incir", "Hümeyra Ayaz'ın eğitim programı", "i-egitim"),
    ("turkish_names", None, "Konyadaki Mevlana şirketiyle ödeme süresi", "i-sozlesme"),
    ("paraphrase", "nar", "Kullanıcı şifreleri ne kadar sürede değişir", "n-guvenlik"),
    ("paraphrase", "nar", "Eski anlaşma dosyaları ne zamana kadar duruyor", "n-yedek"),
    ("paraphrase", "nar", "İşe yeni giren biri ilk hafta neler görür", "n-egitim"),
    ("paraphrase", "nar", "Uygulamanın yeni versiyonu ne zaman çıkıyor", "n-surum"),
    ("paraphrase", None, "Yeni bir özellik üzerinde çalışırken kodu nasıl düzenleriz", "t-git"),
    ("paraphrase", None, "Makale okuma rutini nasıl işliyor", "t-okuma"),
    ("paraphrase", None, "What steps come before a new employee starts", "t-onboard"),
    ("paraphrase", None, "What do we write after a service goes down", "t-postmortem"),
    ("no_answer", "nar", "Nar şirketinin hisse senedi fiyatı", None),
    ("no_answer", "nar", "Nar projesi için tatil politikası nedir", None),
    ("no_answer", None, "Dünya Kupası finali nerede oynandı", None),
    ("no_answer", None, "Evde domates nasıl yetiştirilir", None),
    ("no_answer", None, "How tall is Mount Everest", None),
    ("no_answer", None, "Yarın trafik yoğun mu olacak", None),
    ("no_answer", "incir", "Incir ofisinin kira bedeli", None),
    ("no_answer", None, "Which movie won the best picture award", None),
    ("no_answer", None, "Satranç açılışları için ipuçları", None),
    ("no_answer", "nar", "Nar müşteri destek hattı numarası", None),
    # project boundary: near-duplicates exist in the other project; unlinked project must never leak
    ("project_boundary", "nar", "tedarikçi sözleşmesi ödeme vadesi", "n-sozlesme"),
    ("project_boundary", "incir", "tedarikçi sözleşmesi ödeme vadesi", "i-sozlesme"),
    ("project_boundary", "nar", "çalışan uyum eğitimi programı", "n-egitim"),
    ("project_boundary", "incir", "çalışan uyum eğitimi programı", "i-egitim"),
    ("project_boundary", "nar", "ikinci sürüm yayın tarihi", "n-surum"),
    ("project_boundary", "incir", "ikinci sürüm yayın tarihi", "i-surum"),
    ("project_boundary", "nar", "parola yenileme ve doğrulama politikası", "n-guvenlik"),
    ("project_boundary", "incir", "parola yenileme ve doğrulama politikası", "i-guvenlik"),
    ("project_boundary", "bagsiz", "tedarikçi sözleşmesi ödeme vadesi", None),
    ("project_boundary", "bagsiz", "ikinci sürüm yayın tarihi", None),
    ("project_boundary", "nar", "tahvil alım planı bütçe tavanı", None),
    ("project_boundary", "nar", "incir gizli yatırım notu", None),
]

SPLITS = {"dev": (DEV_RECORDS, DEV_CASES), "test": (TEST_RECORDS, TEST_CASES)}
DIMS = ["turkish_names", "paraphrase", "no_answer", "project_boundary"]

def tune_on_dev():
    """Grid search on DEV only. Objective: min FP, then max R@3 hits, then highest thresholds."""
    hy = Hybrid(DEV_RECORDS)
    best = None
    for cos_t in (0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40):
        for bm_t in (1.0, 1.5, 2.0, 2.5, 3.0, 4.0):
            hit = fp = 0
            for dim, proj, q, tgt in DEV_CASES:
                ids = hy.search(q, proj, "hybrid_rrf_abstain", cos_t, bm_t)
                if tgt is None:
                    fp += 1 if ids else 0
                else:
                    hit += 1 if tgt in ids[:3] else 0
            key = (-fp, hit, cos_t, bm_t)
            if best is None or key > best[0]:
                best = (key, cos_t, bm_t)
    return {"cos": best[1], "bm25": best[2], "dev_fp": -best[0][0], "dev_hits": best[0][1]}

def boundary_leak(recs, cases, store, hy):
    """Cross-project leakage on scoped queries, per search path: lexical and hybrid."""
    proj_of = {r["id"]: r["project"] for r in recs}
    out = {}
    for system in ("lexical_nonstrict", "lexical_strict", "hybrid_rrf", "hybrid_rrf_abstain"):
        leaks = n = 0
        for dim, project, q, tgt in cases:
            if dim != "project_boundary" or project is None:
                continue
            n += 1
            if system.startswith("lexical"):
                res = store.retrieve(q, project=project, limit=TOPK, strict=(system == "lexical_strict"), explicit=True)
                ids = [r["id"] for r in res.get("records", [])][:TOPK]
            else:
                ids = hy.search(q, project, system)
            leaks += sum(1 for i in ids if proj_of.get(i) not in (project, None))
        out[system] = {"queries": n, "leaked_records": leaks}
    return out

def evaluate():
    rep = {"topk": TOPK, "frozen": {"cos": ABSTAIN_COS, "bm25": ABSTAIN_BM25},
           "tuned_on_dev": tune_on_dev(), "splits": {}}
    for name, (recs, cases) in SPLITS.items():
        with tempfile.TemporaryDirectory() as t:
            store = seed(Path(t), recs)
            hy = Hybrid(recs)
            rep["splits"][name] = {
                "records": len(recs), "cases": len(cases),
                "fixture_sha256": hashlib.sha256(json.dumps([recs, cases], sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                "systems": {s: run_system(s, store, hy, recs, cases) for s in SYSTEMS},
                "boundary": boundary_leak(recs, cases, store, hy)}
    return rep

def _pooled(sysrep):
    """Recall@3 over all positives and FP rate over all no-answer cases, from per-dimension counts."""
    d = sysrep["dimensions"]
    pos = sum(v["positive"] for v in d.values()); neg = sum(v["negative"] for v in d.values())
    r3 = sum((v["recall@3"] or 0) * v["positive"] for v in d.values())
    fp = sum((v["false_positive_rate"] or 0) * v["negative"] for v in d.values())
    return (r3 / pos if pos else 0.0), (fp / neg if neg else 0.0)

def fmt(rep):
    L = [f"top-k={rep['topk']} frozen thresholds (from dev): cos={rep['frozen']['cos']} bm25={rep['frozen']['bm25']}",
         f"dev grid search result: {rep['tuned_on_dev']}", ""]
    L += ["### Unified table (Recall@3 and no-answer FP rate, side by side)",
          "| split | system | Recall@3 | no_answer FP rate | R@3 turkish_names | R@3 paraphrase | boundary leak (records) |",
          "|---|---|---|---|---|---|---|"]
    for sp, sv in rep["splits"].items():
        for s, v in sv["systems"].items():
            r3, fp = _pooled(v)
            d = v["dimensions"]
            lk = sv["boundary"].get(s, {}).get("leaked_records", "-")
            L.append(f"| {sp} | {s} | {r3:.3f} | {fp:.3f} | {d['turkish_names']['recall@3']} | {d['paraphrase']['recall@3']} | {lk} |")
    L += ["", "### project_boundary leakage (scoped queries; linked vs unlinked near-duplicate notes)",
          "| split | path | scoped queries | leaked records |", "|---|---|---|---|"]
    for sp, sv in rep["splits"].items():
        for s, b in sv["boundary"].items():
            L.append(f"| {sp} | {s} | {b['queries']} | {b['leaked_records']} |")
    L += ["", "records/cases: " + ", ".join(f"{k}={v['records']}/{v['cases']} sha={v['fixture_sha256'][:12]}" for k, v in rep["splits"].items())]
    return "\n".join(L)

if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    rep = evaluate()
    print(json.dumps(rep, indent=1, ensure_ascii=False) if "--json" in sys.argv else fmt(rep))
