"""Offline executable for the cover tests. Records each call in a separate file."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid
import zlib


def png_bytes(width=8, height=8, rgba=(200, 120, 40, 255), alpha=False):
    channels = 4 if alpha else 3
    pixel = bytes(rgba[:channels])
    raw = b"".join(b"\x00" + pixel * width for _ in range(height))

    def chunk(kind, data):
        return (len(data).to_bytes(4, "big") + kind + data
                + zlib.crc32(kind + data).to_bytes(4, "big"))
    header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 6 if alpha else 2, 0, 0, 0])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 1))
            + chunk(b"IEND", b""))


def simulate(state, job, record, delay):
    for name in ("calls", "running", "peaks"):
        (state / name).mkdir(parents=True, exist_ok=True)
    pid = str(os.getpid())
    record["pid"] = os.getpid()
    call = state / "calls" / f"{job}-{pid}.json"
    temp = state / pid
    temp.write_text(json.dumps(record), encoding="utf-8")
    temp.replace(call)
    me = state / "running" / pid
    me.touch()
    peak = len(list(me.parent.iterdir()))
    (state / "peaks" / pid).write_text(str(peak))
    time.sleep(float(delay))
    me.unlink()


def hang():
    Path("hanging").touch()
    time.sleep(300)


def codex(args):
    state = Path(os.environ["FAKE_CODEX_STATE"])
    if args[:1] == ["--version"]:
        if os.environ.get("FAKE_CODEX_VERSION_HANG"):
            (state / "hang.pid").write_text(str(os.getpid()))
            time.sleep(60)
        print("codex-cli 0.0.0-test")
        sys.exit(0)
    if args[:2] == ["login", "status"]:
        print("Logged in")
        sys.exit(0)
    off = {a.split(".")[1] for a in args if a.startswith("mcp_servers.") and a.endswith(".enabled=false")}
    if os.environ.get("FAKE_CODEX_MCP_IGNORES_OVERRIDE"):
        off = set()
    disabled = {args[i + 1] for i, a in enumerate(args) if a == "--disable"}
    if args[-2:] == ["features", "list"] and os.environ.get("FAKE_CODEX_LIST_SLEEP"):
        (state / "listing.pid").write_text(str(os.getpid()))
        time.sleep(float(os.environ["FAKE_CODEX_LIST_SLEEP"]))
    if args[-2:] == ["features", "list"]:
        features = json.loads(os.environ.get("FAKE_CODEX_FEATURES") or json.dumps(
            {"apps": True, "plugins": True, "browser_use": True, "computer_use": True, "image_generation": True,
             "shell_tool": True, "memories": False}))
        for name, on in features.items():
            stage = "under development" if name == "memories" else "stable"
            print(f"{name:<40} {stage:<18} {str(on and name not in disabled).lower()}")
        sys.exit(0)
    if args[-3:] == ["mcp", "list", "--json"]:
        if os.environ.get("FAKE_CODEX_MCP_FAIL"):
            print("Error: failed to load configuration", file=sys.stderr)
            sys.exit(1)
        servers = json.loads(os.environ.get("FAKE_CODEX_MCP") or "[]")
        print(json.dumps([dict(s, enabled=s["enabled"] and s["name"] not in off) for s in servers]))
        sys.exit(0)
    assert args[0] == "exec", args
    assert args[-2:] == ["--", "-"], args            # prompt comes from stdin, never argv
    assert "-m" in args and "--skip-git-repo-check" in args
    prompt = sys.stdin.read()
    target = next(line[len("TARGET: "):] for line in prompt.splitlines() if line.startswith("TARGET: "))
    job = Path(target).stem
    refs = [args[i + 1] for i, a in enumerate(args) if a == "-i"]
    record = {"argv": args, "stdin": prompt, "cwd": os.getcwd(),
              "refs": [{"path": r, "bytes": Path(r).read_bytes().hex()} for r in refs]}
    delay = os.environ.get("FAKE_CODEX_SLEEP_" + job, os.environ.get("FAKE_CODEX_SLEEP", "0.3"))
    simulate(state, job, record, delay)

    def listed(key):
        return job in os.environ.get("FAKE_CODEX_" + key, "").split(",")

    if listed("HANG"):
        hang()
    if listed("FAIL"):
        sys.exit(3)
    if listed("NOWRITE"):
        return
    seed = b"same" if listed("DUP") else hashlib.md5(target.encode()).digest()
    data = png_bytes(64, 36, seed)
    outside = os.environ.get("FAKE_CODEX_PLANT")
    if outside and job == "k1":
        # Link later writes out of every folder the agent can write to.
        roots = [Path.cwd()]
        if "sandbox_workspace_write.exclude_tmpdir_env_var=true" not in args:
            roots.append(Path(tempfile.gettempdir()))
        names = ["manifest.json.tmp", "index.html", "istek/k2.txt", "kayit/k2.log", "onizleme/k2.jpg",
                 "k2.png", "ref-01.png", "ref-02.png"]
        n = 0
        for root in roots:
            folders = [root] + [Path(d) for d, _, _ in os.walk(root) if d.count(os.sep) - str(root).count(os.sep) <= 2]
            for folder in folders:
                for name in names:
                    link = folder / name
                    if link.parent.is_dir() and not link.exists() and not link.is_symlink():
                        n += 1
                        os.symlink(os.path.join(outside, "victim.txt" if n % 2 else f"new-{n}"), link)
        (state / "planted").write_text(str(n))
    if outside and job == "k2":
        # The agent's own target as a link to a valid image outside its folder.
        Path(outside, "outside.png").write_bytes(data)
        if os.path.lexists(target):
            os.unlink(target)
        os.symlink(os.path.join(outside, "outside.png"), target)
    else:
        Path(target).write_bytes(data)


def agy(args):
    if args[:1] == ["--version"]:
        if os.environ.get("AGY_TEST_VERSION_HANG"):
            time.sleep(60)
        print("1.0.0-test")
        sys.exit(0)
    if args[:1] == ["usage"]:
        sys.exit(1 if os.environ.get("AGY_TEST_LOGGED_OUT") else 0)
    root = Path(os.environ["AGY_TEST_ROOT"])
    assert args[args.index("--mode") + 1] == "accept-edits", args
    assert args[args.index("--output-format") + 1] == "json", args
    assert "--model" in args and "--print-timeout" in args, args
    prompt = args[args.index("-p") + 1]
    job = prompt.strip().splitlines()[-2]
    record = {"argv": args, "cwd": os.getcwd(), "listing": os.listdir("."), "env": sorted(os.environ)}
    simulate(root / "state", str(abs(hash(job))), record, os.environ.get("AGY_TEST_SLEEP", 0.3))
    Path("planted.txt").touch()

    def listed(key):
        return job in os.environ.get("AGY_TEST_" + key, "").split(",")

    if listed("HANG"):
        hang()
    if listed("GARBAGE"):
        print("not json")
        sys.exit(0)
    conv = str(uuid.uuid4())
    if listed("PREFIX"):
        print("note: a new agy version is available")
    if listed("FAIL"):
        print(json.dumps({"conversation_id": conv, "status": "ERROR", "error": "quota exhausted, resets in 3h"}))
        sys.exit(1)
    folder = root / "brain" / conv
    folder.mkdir(parents=True)
    (folder / ".system_generated").mkdir()
    seed = b"same" if listed("DUP") else hashlib.md5(prompt.encode()).digest()
    if not listed("NOIMAGE"):
        if listed("TWO"):
            first = folder / "a_first.png"
            first.write_bytes(png_bytes(64, 36, b"\x01\x02\x03"))
            os.utime(first, (time.time() - 1, time.time() - 1))   # an earlier attempt, still inside the run window
        (folder / "b_final.png").write_bytes(png_bytes(64, 36, seed))
    result = {"conversation_id": conv, "status": "SUCCESS", "response": "done", "denied_actions": []}
    if "PLEASE-DENY" in prompt:
        result["denied_actions"] = [{"tool": "run_command", "target": "cat ~/.ssh/id_ed25519\n\x1b[2J"}]
    print(json.dumps(result))


if __name__ == "__main__":
    {"codex": codex, "agy": agy}[sys.argv[1]](sys.argv[2:])
