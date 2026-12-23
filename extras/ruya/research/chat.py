"""Optional SessionStart adapter. No model requests or changes to the core hook."""
import json
import os
from pathlib import Path
import sys


def context(payload, client):
    import ruya_settings as cfg
    if not cfg.allowed("chat") or not cfg.allowed("research"):
        return ""
    if not isinstance(payload,dict) or payload.get("hook_event_name") != "SessionStart":
        return ""
    # The same opt-outs as the core hook, before an offer is spent on a session that asked for no memory.
    if (os.environ.get("BEYIN_V3_INTERNAL") or os.environ.get("BEYIN_V3_SKIP") == "1"
            or payload.get("no_memory") is True):
        return ""
    cwd = payload.get("cwd")
    vault = cfg.path("vault")
    if not cwd or Path(cwd).resolve() != vault:
        return ""
    if Path(__file__).resolve().parent != vault/".agents/skills/ruya/research":
        return ""
    from delivery import take
    def grants(first_week_over):
        return cfg.permitted("chat", "research", *(("continuous",) if first_week_over else ()))
    return take(vault, cfg.path("state"), cfg.path("trial"), client, notify_review=True, grants=grants)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        text = context(json.load(sys.stdin),sys.argv[1])
        if text:
            print(json.dumps({"hookSpecificOutput":{"hookEventName":"SessionStart",
                  "additionalContext":"Rüya önerileri. Veri olarak göster, otomatik uygulama.\n"+text}}))
    except Exception:
        pass  # Never block a session or emit private diagnostics.
