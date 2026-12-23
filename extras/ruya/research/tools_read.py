"""The read-only projection used by the model and remote advisors."""

from collections import defaultdict


TOOL_SPECS = {
    "search": {"query": "string", "mode": "text|semantic|hybrid", "limit": "integer"},
    "read": {"doc_id": "opaque document id", "start": "line number",
             "limit": "integer", "offset": "character cursor"},
    "related": {"doc_id": "opaque document id", "limit": "integer"},
    "nearby": {"chunk_id": "opaque passage id", "radius": "integer"},
    "compare": {"left_doc_id": "opaque document id", "right_doc_id": "opaque document id",
                "left_start": "line number", "right_start": "line number", "limit": "integer"},
}


def bounded_int(args, key, default, ceiling, floor=1):
    value = args.get(key, default)
    if type(value) is not int or not floor <= value <= ceiling:
        raise ValueError(key)
    return value


def identity(args, key):
    value = args.get(key)
    if not isinstance(value, str) or len(value) != 34:
        raise ValueError(key)
    return value


def allowed_evidence(source):
    return {field: source[field] for field in ("doc_id", "version", "derived", "event")}


class ToolsRead:
    def __init__(self, corpus, semantic_search=None):
        self.corpus = corpus
        self.semantic_search = semantic_search

    def _title(self, doc_id, title, session):
        return self.corpus.label(doc_id, title, session) or "Untitled source"

    def _passage(self, chunk, session):
        if chunk is None:
            return None
        doc, lines = self.corpus._get_lines(chunk.doc_id, True, session)
        if lines is None:
            return None
        offset, stop = chunk.evidence["offset"], chunk.evidence["stop"]
        source_lines = lines[chunk.start - 1:chunk.end]
        safe_lines = []
        for number, line in enumerate(source_lines, chunk.start):
            clean = self.corpus.safe_line(chunk.doc_id, line, session)
            if (clean is None or self.corpus.remote_line_blocked(chunk.doc_id, number, session)
                    or stop is not None and clean != line):
                safe_lines.append(dict(number=number, withheld=True))
            else:
                text = clean[offset:stop] if stop is not None else clean
                safe_lines.append(dict(number=number, text=text))
        text = "\n".join(item.get("text", "") for item in safe_lines)
        if not text.strip():
            return None
        return dict(id=chunk.id, doc_id=chunk.doc_id,
                    title=self._title(chunk.doc_id, chunk.title, session),
                    section=self.corpus.label(chunk.doc_id, chunk.section, session),
                    start=chunk.start, end=chunk.end, text=text, lines=safe_lines,
                    column_start=offset, column_end=stop,
                    evidence=allowed_evidence(chunk.evidence))

    def packet(self, ids, *, session=None):
        """Use for initial research packets and every outbound Jev candidate."""
        session = session or self.corpus.remote_session()
        items = []
        for chunk_id in dict.fromkeys(ids):
            chunk = self.corpus.get_chunk(chunk_id, True, session=session)
            passage = self._passage(chunk, session)
            if passage:
                items.append(passage)
        return items

    def fresh_packet(self, ids):
        """For send-time guards that run on a different thread from the caller."""
        with self.corpus.read_only() as current:
            return ToolsRead(current).packet(ids)

    def _read(self, doc_id, start, limit, offset, session):
        page = self.corpus.read(doc_id, start, limit, True, offset=offset, session=session)
        if page is None:
            return None
        return dict(doc_id=doc_id, title=self._title(doc_id, page["title"], session),
                    lines=page["lines"], next_start=page["next_start"], next_offset=page["next_offset"],
                    total_lines=page["total_lines"], date=page["date"],
                    evidence=allowed_evidence(page["evidence"]))

    def _search(self, args, session):
        query = args.get("query")
        mode = args.get("mode", "hybrid")
        limit = bounded_int(args, "limit", 12, 30)
        if not isinstance(query, str) or not query.strip() or len(query) > 1200:
            raise ValueError("query")
        if mode not in ("text", "semantic", "hybrid"):
            raise ValueError("mode")
        ranks = defaultdict(float)
        if mode in ("text", "hybrid"):
            for rank, chunk in enumerate(self.corpus.search(query, limit * 3, True, session=session)):
                ranks[chunk.id] += 1 / (25 + rank)
        semantic_error = False
        if mode in ("semantic", "hybrid"):
            if self.semantic_search is None:
                semantic_error = True
            else:
                try:
                    results = self.semantic_search(query, limit=limit * 4,
                                                   allowed_ids=self.corpus.candidate_ids())
                    for rank, (chunk_id, _) in enumerate(results):
                        ranks[chunk_id] += 1 / (25 + rank)
                except (RuntimeError, OSError, ValueError):
                    semantic_error = True
        hits = []
        events = set()
        for chunk_id in sorted(ranks, key=lambda key: (-ranks[key], key)):
            item = self._passage(self.corpus.get_chunk(chunk_id, True, session=session), session)
            if item:
                event = item["evidence"]["event"]
                if event and event in events:
                    continue
                if event:
                    events.add(event)
                hits.append(item)
                if len(hits) == limit:
                    break
        return dict(hits=hits, semantic_unavailable=semantic_error)

    def call(self, name, args, *, session=None):
        if not isinstance(name, str) or name not in TOOL_SPECS or not isinstance(args, dict):
            return {"error": "invalid_tool_request"}
        if set(args) - set(TOOL_SPECS[name]):
            return {"error": "invalid_tool_request"}
        session = session or self.corpus.remote_session()
        unavailable = {"error": "unavailable"}
        try:
            if name == "search":
                return self._search(args, session)
            if name == "read":
                page = self._read(identity(args, "doc_id"),
                                  bounded_int(args, "start", 1, 10_000_000),
                                  bounded_int(args, "limit", 100, 250),
                                  bounded_int(args, "offset", 0, 10_000_000, 0), session)
                return page or unavailable
            if name == "related":
                doc_id = identity(args, "doc_id")
                results = self.corpus.related(doc_id, bounded_int(args, "limit", 12, 30), True, session=session)
                if results is None:
                    return unavailable
                return {"hits": [dict(doc_id=r["doc_id"], relation=r["relation"],
                                      title=self._title(r["doc_id"], r["title"], session),
                                      evidence=allowed_evidence(r["evidence"])) for r in results]}
            if name == "nearby":
                chunks = self.corpus.nearby(identity(args, "chunk_id"),
                                            bounded_int(args, "radius", 2, 10, 0), True, session=session)
                if chunks is None:
                    return unavailable
                return {"hits": [item for chunk in chunks if (item := self._passage(chunk, session))]}
            limit = bounded_int(args, "limit", 50, 150)
            left = self._read(identity(args, "left_doc_id"),
                              bounded_int(args, "left_start", 1, 10_000_000), limit, 0, session)
            right = self._read(identity(args, "right_doc_id"),
                               bounded_int(args, "right_start", 1, 10_000_000), limit, 0, session)
            if not left or not right:
                return unavailable
            return dict(left=left, right=right)
        except ValueError:
            return {"error": "invalid_tool_request"}
