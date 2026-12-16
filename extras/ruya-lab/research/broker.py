"""Bind model-facing read tools to current local, citable evidence."""

from copy import deepcopy
import sqlite3
from threading import Lock

from tools_read import ToolsRead


class Broker:
    def __init__(self, corpus, tools):
        self.corpus = corpus
        self.tools = tools
        self.refs = {}
        self._passages = {}
        self._tool_results = []
        self._lock = Lock()

    def _passage(self, safe):
        chunk = self.corpus.get_chunk(safe["id"])
        if chunk is None:
            return None
        self.refs[chunk.id] = dict(path=chunk.path, start=chunk.start, end=chunk.end,
                                   source_hash=chunk.source_hash, doc_id=chunk.doc_id, text=safe["text"],
                                   derived=chunk.evidence["derived"], event=chunk.evidence["event"],
                                   column_start=safe["column_start"], column_end=safe["column_end"])
        self._passages[chunk.id] = deepcopy(safe)
        return safe

    def packet(self, ids):
        with self._lock:
            return [item for safe in self.tools.packet(ids) if (item := self._passage(safe))]

    def _page_evidence(self, page):
        """Mint range-bound IDs for the actual text this page makes available."""
        doc_id = page["doc_id"]
        doc, source = self.corpus._get_lines(doc_id, False, None)
        if source is None or self.corpus._evidence(doc)["version"] != page["evidence"]["version"]:
            return None
        groups = []
        group = []
        group_chars = 0
        for row in page["lines"]:
            if row.get("withheld") or group_chars + len(row.get("text", "")) > 1100:
                if group:
                    groups.append(group)
                group, group_chars = [], 0
            if not row.get("withheld"):
                group.append(row)
                group_chars += 1 + len(row["text"])
        if group:
            groups.append(group)
        citations = []
        for rows in groups:
            start, end = rows[0]["number"], rows[-1]["number"]
            outgoing = "\n".join(row["text"] for row in rows)
            if not outgoing.strip():
                continue
            left = rows[0].get("offset", 0)
            right = rows[-1].get("offset", 0) + len(rows[-1]["text"])
            identity = self.corpus.opaque("r_", f"{doc_id}:{doc['sha']}:{start}:{end}:{left}:{right}:{outgoing}")
            citation = dict(id=identity, doc_id=doc_id, start=start, end=end, text=outgoing,
                            column_start=left, column_end=right, evidence=page["evidence"])
            citations.append(citation)
            evidence = self.corpus._evidence(doc)
            self.refs[identity] = dict(path=doc["path"], start=start, end=end, source_hash=doc["sha"],
                                       doc_id=doc_id, text=outgoing, derived=evidence["derived"],
                                       event=evidence["event"], column_start=left, column_end=right)
        return {**page, "citations": citations}

    def call(self, name, args):
        if not isinstance(args, dict):
            return {"error": "invalid_tool_request"}
        parameters = dict(args)
        if name == "compare" and "doc_id" in parameters and "other_id" in parameters:
            parameters["left_doc_id"] = parameters.pop("doc_id")
            parameters["right_doc_id"] = parameters.pop("other_id")
        if name in ("read", "compare") and type(parameters.get("limit")) is int:
            parameters["limit"] = min(parameters["limit"], 60)
        if name == "read" and parameters.get("start") == 0:
            parameters["start"] = 1
        if name == "search" and type(parameters.get("limit")) is int:
            parameters["limit"] = min(parameters["limit"], 16)
        result = self.tools.call(name, parameters)
        if result.get("error"):
            return result
        with self._lock:
            if name in ("search", "nearby"):
                hits = [item for safe in result["hits"] if (item := self._passage(safe))]
                return {**result, "hits": hits}
            if name == "read":
                page = self._page_evidence(result)
                if page is None:
                    return {"error": "unavailable"}
                self._tool_results.append((name, parameters, deepcopy(result)))
                return page
            if name == "compare":
                staged = dict(self.refs)
                left = self._page_evidence(result["left"])
                right = self._page_evidence(result["right"])
                if left is None or right is None:
                    self.refs.clear()
                    self.refs.update(staged)
                    return {"error": "unavailable"}
                self._tool_results.append((name, parameters, deepcopy(result)))
                return dict(left=left, right=right)
            if name == "related":
                self._tool_results.append((name, parameters, deepcopy(result)))
            return result

    def guard(self):
        """Recheck only actual outward evidence, including link and policy dependencies."""
        with self._lock:
            passages = dict(self._passages)
            tool_results = tuple(self._tool_results)
        try:
            with self.corpus.read_only() as current:
                tools = ToolsRead(current)
                session = current.remote_session()
                if {item["id"]: item for item in tools.packet(passages, session=session)} != passages:
                    return False
                return all(tools.call(name, args, session=session) == original for name, args, original in tool_results)
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            return False
