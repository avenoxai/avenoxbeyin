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
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

TOPK = 3
RRF_K = 60
ABSTAIN_COS = 0.20   # fixed constants; see report caveat (set by hand, small set)
ABSTAIN_BM25 = 2.0

# ---------------------------------------------------------------- synthetic corpus
def R(id, project, title, text, facts=None):
    return {"id": id, "project": project, "title": title, "text": text, "facts": facts or {},
            "source": f"projects/{project or 'genel'}/{id}.md", "kind": "note",
            "visibility": "internal", "updated_at": "2026-09-01T00:00:00Z"}

RECORDS = [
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
CASES = [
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

    def search(self, q, project, mode):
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
                if not order or (c[order[0]] < ABSTAIN_COS and b[order[0]] < ABSTAIN_BM25):
                    return []
                order = [i for i in order if c[i] >= ABSTAIN_COS * 0.6 or b[i] >= ABSTAIN_BM25 * 0.6]
        return [self.recs[i]["id"] for i in order[:TOPK]]

# ---------------------------------------------------------------- runner
SYSTEMS = ["lexical_nonstrict", "lexical_strict", "bm25f_only", "ngram_only", "hybrid_rrf", "hybrid_rrf_abstain"]

def seed(tmp):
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

def run_system(system, store, hy):
    per = {}
    lat = []
    proj_of = {r["id"]: r["project"] for r in RECORDS}
    for dim, project, q, target in CASES:
        t0 = time.perf_counter()
        if system.startswith("lexical"):
            res = store.retrieve(q, project=project, limit=TOPK, strict=(system == "lexical_strict"), explicit=bool(project))
            ids = [r["id"] for r in res.get("records", [])][:TOPK]
        else:
            ids = hy.search(q, project, system)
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

def evaluate():
    with tempfile.TemporaryDirectory() as t:
        store = seed(Path(t))
        hy = Hybrid(RECORDS)
        return {"corpus_records": len(RECORDS), "cases": len(CASES), "topk": TOPK,
                "fixture_sha256": hashlib.sha256(json.dumps([RECORDS, CASES], sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                "systems": {s: run_system(s, store, hy) for s in SYSTEMS}}

def fmt(rep):
    dims = ["turkish_names", "paraphrase", "no_answer", "project_boundary"]
    L = [f"records={rep['corpus_records']} cases={rep['cases']} top-k={rep['topk']} fixture_sha256={rep['fixture_sha256'][:16]}", ""]
    for dim in dims:
        L += [f"### {dim}", "| system | R@1 | R@3 | MRR | FP rate | abstain | leak | med ms |", "|---|---|---|---|---|---|---|---|"]
        for s, v in rep["systems"].items():
            d = v["dimensions"][dim]
            f = lambda x: "-" if x is None else x
            L.append(f"| {s} | {f(d['recall@1'])} | {f(d['recall@3'])} | {f(d['mrr'])} | {f(d['false_positive_rate'])} | {f(d['abstention_rate'])} | {f(d['leak_rate'])} | {v['median_latency_ms']} |")
        L.append("")
    return "\n".join(L)

if __name__ == "__main__":
    rep = evaluate()
    print(json.dumps(rep, indent=1) if "--json" in sys.argv else fmt(rep))
