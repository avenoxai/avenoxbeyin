"""Local, offline cosine retrieval with a persistent v2-compatible ONNX worker."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

MODEL_DIR = Path(__file__).resolve().parent / "models"
SEM_HOME = MODEL_DIR
MAGIC = b"RUYA_EMBED_1\0"
MODELS = {
    # directory, dimensions, token cap, prefixes, pooling, padding ID
    "e5-small": (SEM_HOME / "cache/e5-small", 384, 192, True, "mean", 1),
    "e5-small-int8": (MODEL_DIR / "e5-small-int8", 384, 192, True, "mean", 1),
    "e5-base": (MODEL_DIR / "e5-base", 768, 192, True, "mean", 1),
    "minilm": (MODEL_DIR / "minilm", 384, 128, False, "mean", 1),
    "bge-m3": (MODEL_DIR / "bge-m3", 1024, 192, False, "cls", 1),
}


_SENSITIVE_ENV_PREFIXES = (
    "CODEX", "OPENAI", "MCP_", "TYPESAFE", "JEV_", "GH_", "GITHUB_", "ANTHROPIC_",
    "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN",
)


def _worker_env():
    env = {
        k: v for k, v in os.environ.items()
        if not k.upper().startswith(_SENSITIVE_ENV_PREFIXES)
    }
    env.update(
        TOKENIZERS_PARALLELISM="false",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        HF_HUB_OFFLINE="1",
    )
    return env


class EmbeddingError(RuntimeError):
    pass


class EmbeddingIndex:
    """An owner process for a local cache. Call refresh with a complete snapshot.

    The caller should supply eligible IDs to search and freshly validate the matches
    before serving them. This layer has no source metadata or network access.
    """

    def __init__(self, cache_path, model="e5-small", *, python=None, model_dir=None,
                 timeout=1800):
        if model not in MODELS:
            raise ValueError(f"Unknown embedding model: {model}")
        from ruya_settings import path
        if model == "e5-base" and model_dir is None:
            model_dir = path("e5_dir")
        self.model = model
        self.cache_path = Path(cache_path).resolve()
        self.timeout = timeout
        self.model_dir = Path(model_dir).resolve() if model_dir else MODELS[model][0]
        self.python = Path(python) if python else path("e5_python")
        self._process = None
        self._lock = threading.Lock()
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _read_stdout(self, stream, responses):
        try:
            for line in stream:
                responses.put(line)
        finally:
            responses.put(None)

    def _start(self):
        env = _worker_env()
        try:
            self._process = subprocess.Popen(
                [str(self.python), "-IuB", str(Path(__file__).resolve()), "--worker",
                 str(self.cache_path), self.model, str(self.model_dir)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise EmbeddingError(f"Worker startup failed ({type(exc).__name__})") from exc
        self._responses = queue.Queue()
        threading.Thread(target=self._read_stdout, args=(self._process.stdout, self._responses),
                         daemon=True).start()

    def _stop(self):
        if self._process is None:
            return
        process, self._process = self._process, None
        try:
            process.stdin.close()
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        finally:
            process.stdout.close()

    def close(self):
        with self._lock:
            self._closed = True
            self._stop()

    def _request(self, operation, **payload):
        with self._lock:
            if self._closed:
                raise EmbeddingError("Embedding index is closed")
            if self._process is None:
                self._start()
            request = json.dumps({"operation": operation, **payload}, ensure_ascii=False)
            try:
                self._process.stdin.write(request.encode("utf-8") + b"\n")
                self._process.stdin.flush()
                reply = self._responses.get(timeout=self.timeout)
                if reply is None:
                    raise EOFError
                response = json.loads(reply)
            except (queue.Empty, EOFError, OSError, ValueError) as exc:
                self._stop()
                raise EmbeddingError(f"Worker did not complete {operation} ({type(exc).__name__})") from exc
            if "error" in response:
                raise EmbeddingError(f"{operation}: {response['error']}")
            return response["result"]

    def refresh(self, documents):
        """Update vectors for ID -> text, deduplicate repeated text and prune missing IDs."""
        return self._request("refresh", documents=dict(documents))

    def search_batch(self, queries, limit=10, allowed_ids=None):
        """Return one ranked list of (ID, cosine score) pairs per query."""
        permitted = None if allowed_ids is None else sorted(set(allowed_ids))
        rows = self._request("search", queries=list(queries), limit=max(0, int(limit)),
                             permitted=permitted)
        return [[(ident, score) for ident, score in row] for row in rows]

    def search(self, query, limit=10, allowed_ids=None):
        return self.search_batch([query], limit, allowed_ids)[0]

    def encode(self, texts, role="passage"):
        """Encode a batch without changing the cache. Roles are query and passage."""
        if role not in ("query", "passage"):
            raise ValueError("Unknown encoding role")
        return self._request("encode", texts=list(texts), role=role)

    def diagnostics(self):
        return self._request("diagnostics")


class _Worker:
    def __init__(self, path, model, model_dir):
        self.path = path
        _, self.dim, self.cap, self.prefix, self.pooling, self.pad_id = MODELS[model]
        self.model = model
        self.weights = model_dir / "model.onnx"
        self.tokenizer_file = model_dir / "tokenizer.json"
        files = [self.weights, self.tokenizer_file]
        revision = model_dir / "revision.txt"
        if revision.is_file():
            files.append(revision)
        self.artifact_bytes = sum(file.stat().st_size for file in files)
        version = [model, self.dim, self.cap, self.prefix, self.pooling, self.pad_id,
                   [(str(file), file.stat().st_size, file.stat().st_mtime_ns) for file in files]]
        self.generation = hashlib.sha256(json.dumps(version).encode("utf-8")).hexdigest()
        self.session = None
        self.model_seconds = 0.0
        self.ids = ()
        self.keys = ()
        self.matrix = np.empty((0, self.dim), dtype="<f4")
        self.cache_version = None
        self.cache_current = False

    def _load_model(self):
        from tokenizers import Tokenizer
        import onnxruntime as ort

        start = time.perf_counter()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.add_session_config_entry("session.inter_op.allow_spinning", "0")
        tokenizer = Tokenizer.from_file(str(self.tokenizer_file))
        tokenizer.enable_truncation(max_length=self.cap)
        tokenizer.enable_padding(pad_id=self.pad_id)
        session = ort.InferenceSession(str(self.weights), options, providers=["CPUExecutionProvider"])
        self.input_names = [item.name for item in session.get_inputs()]
        self.output_name = next((item.name for item in session.get_outputs()
                                 if item.name == "last_hidden_state"), session.get_outputs()[0].name)
        self.tokenizer = tokenizer
        self.session = session
        self.model_seconds = time.perf_counter() - start

    def encode(self, texts, role):
        if not texts:
            return np.empty((0, self.dim), dtype="<f4")
        if self.session is None:
            self._load_model()
        values = [f"{role}: {text.strip()}" if self.prefix else text.strip() for text in texts]
        order = sorted(range(len(values)), key=lambda i: len(values[i]))
        result = np.empty((len(values), self.dim), dtype="<f4")
        fields = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        for start in range(0, len(order), 16):
            positions = order[start:start + 16]
            encoded = self.tokenizer.encode_batch([values[i] for i in positions])
            inputs = {field: np.asarray([getattr(item, fields[field]) for item in encoded], np.int64)
                      for field in self.input_names}
            output = self.session.run([self.output_name], inputs)[0]
            if output.ndim == 3 and self.pooling == "mean":
                mask = np.asarray([item.attention_mask for item in encoded], dtype="float32")
                output = (output * mask[:, :, None]).sum(axis=1)
            elif output.ndim == 3:
                output = output[:, 0, :]
            norm = np.linalg.norm(output, axis=1, keepdims=True)
            if np.any(norm <= 0) or not np.isfinite(norm).all():
                raise ValueError("Invalid embedding")
            result[positions] = output / norm
        return result

    def _stat(self):
        try:
            file = self.path.stat()
        except FileNotFoundError:
            return None
        return (file.st_mtime_ns, file.st_ctime_ns, file.st_size)

    def _load(self):
        version = self._stat()
        if version == self.cache_version:
            return
        current_generation = False
        ids, keys, matrix = (), (), np.empty((0, self.dim), dtype="<f4")
        if version is not None:
            import win32crypt

            blob = self.path.read_bytes()
            if not blob.startswith(MAGIC):
                raise ValueError("Unrecognized embedding cache")
            data = win32crypt.CryptUnprotectData(blob[len(MAGIC):], None, None, None, 1)[1]
            metadata_length = int.from_bytes(data[:8], "little")
            offset = 8 + metadata_length
            generation, saved_ids, saved_keys = json.loads(data[8:offset])
            if generation == self.generation:
                current_generation = True
                if len(saved_ids) != len(saved_keys) or len(data) - offset != len(saved_ids) * self.dim * 4:
                    raise ValueError("Corrupt embedding cache")
                ids, keys = tuple(saved_ids), tuple(saved_keys)
                matrix = np.frombuffer(data, dtype="<f4", offset=offset).reshape(len(ids), self.dim)
        self.ids, self.keys, self.matrix = ids, keys, matrix
        self.cache_version = version
        self.cache_current = current_generation

    def _save(self, ids, keys, matrix):
        import win32crypt

        header = json.dumps([self.generation, ids, keys], ensure_ascii=False).encode("utf-8")
        data = len(header).to_bytes(8, "little") + header + matrix.tobytes(order="C")
        blob = win32crypt.CryptProtectData(data, "Rüya embedding vectors", None, None, None, 1)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, prefix="embed-", delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            with pending.open("wb") as out:
                out.write(MAGIC)
                out.write(blob)
                out.flush()
                os.fsync(out.fileno())
            os.replace(pending, self.path)
        finally:
            pending.unlink(missing_ok=True)

    def refresh(self, documents):
        self._load()
        previous = dict(zip(self.keys, self.matrix))
        ids = tuple(sorted(documents))
        texts = [documents[ident].strip() for ident in ids]
        keys = tuple(hashlib.sha256(text.encode("utf-8")).hexdigest() for text in texts)
        by_key = dict(zip(keys, texts))
        missing = {key: text for key, text in by_key.items() if key not in previous}
        removed = len(set(self.ids).difference(ids))
        cached = sum(key in previous for key in keys)
        if self.ids != ids or self.keys != keys or not self.cache_current:
            previous.update(zip(missing, self.encode(list(missing.values()), "passage")))
            matrix = np.asarray([previous[key] for key in keys], dtype="<f4").reshape(-1, self.dim)
            self._save(ids, keys, matrix)
            self.ids, self.keys, self.matrix = ids, keys, matrix
            self.cache_version = self._stat()
            self.cache_current = True
        return {"indexed": len(ids), "encoded": len(missing), "cached": cached, "removed": removed,
                "duplicates": len(keys) - len(by_key)}

    def search(self, queries, limit, permitted):
        self._load()
        allowed = set(permitted) if permitted is not None else None
        positions = [i for i, ident in enumerate(self.ids) if allowed is None or ident in allowed]
        results = [[] for _ in queries]
        nonempty = [i for i, query in enumerate(queries) if query.strip()]
        if not limit or not positions or not nonempty:
            return results
        vectors = self.encode([queries[i] for i in nonempty], "query")
        matrix = self.matrix if len(positions) == len(self.ids) else self.matrix[positions]
        scores = vectors @ matrix.T
        for pos, row in zip(nonempty, scores):
            order = np.argsort(-row, kind="stable")[:limit]
            results[pos] = [(self.ids[positions[i]], float(row[i])) for i in order]
        return results

    def diagnostics(self):
        import win32api
        import win32process

        memory = win32process.GetProcessMemoryInfo(win32api.GetCurrentProcess())
        return {"generation": self.generation, "model_seconds": self.model_seconds,
                "weights_bytes": self.artifact_bytes, "cpu_seconds": time.process_time(),
                "peak_rss_bytes": memory["PeakWorkingSetSize"],
                "rss_bytes": memory["WorkingSetSize"], "pid": os.getpid(),
                "dimensions": self.dim, "token_cap": self.cap}


def _serve():
    # Only the worker uses third-party packages.
    global np
    import numpy as np

    index = None
    for line in sys.stdin.buffer:
        try:
            if index is None:
                index = _Worker(Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
            request = json.loads(line)
            operation = request.pop("operation")
            if operation == "encode":
                result = index.encode(**request).tolist()
            elif operation in ("refresh", "search", "diagnostics"):
                result = getattr(index, operation)(**request)
            else:
                raise ValueError("Unknown command")
            response = {"result": result}
        except Exception as exc:
            # Exceptions from third-party packages may embed private text or paths.
            response = {"error": type(exc).__name__}
        sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__" and sys.argv[1:2] == ["--worker"]:
    _serve()
