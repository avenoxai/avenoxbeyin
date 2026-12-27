#!/usr/bin/env bash
# avenoxbeyin v1/v2.0/v2.1/v2.2 -> v2.3 upgrade. Single process, transactional, fail loud.
#
# Why this file exists: the upgrade used to live as a chain of fenced Bash blocks in SETUP.md that
# assigned shell variables in one block and used them in the next. Every Claude Bash call is a
# separate process, so those variables were empty later and the paths collapsed to "/daily",
# "/.beyin-version" and friends. Everything now runs in ONE process with an absolute --vault.
#
# Usage:
#   bash scripts/upgrade.sh --vault /abs/path/to/vault --stage check
#   bash scripts/upgrade.sh --vault /abs/path/to/vault --stage apply     [--confirm-rename] [--confirm-local-hooks]
#   bash scripts/upgrade.sh --vault /abs/path/to/vault --stage finalize
#
# Stages:
#   check     read only. Prints the plan and the confirmations the user must give. Mutates nothing.
#   apply     snapshot, rename, copy, merge, migrate. Does NOT write .beyin-version.
#   finalize  re-runs every gate, commits with an explicit allow-list, then writes .beyin-version
#             atomically as the very last filesystem write.
#
# Exit codes: 0 ok | 1 hard failure | 2 usage | 3 nothing to do | 10 needs --confirm-rename
#             11 needs --confirm-local-hooks
set -euo pipefail

BEYIN_TARGET_VERSION="2.3.0"
BEYIN_SCRIPT_VERSION="2.3.0"
BEYIN_MEMORY_DIR_NAME="🔮 850-Companion"
BEYIN_HOOK_FILES="lib.sh session-start.sh prompt-counter.sh session-end.sh pre-compact.sh"
BEYIN_SCRIPT_FILES="flush.py compile.py _portalock.py render_codex_hooks.py render_antigravity_hooks.py antigravity_hooks.py graf_kontrol.py"
BEYIN_SKILL_DIRS="beyin-doktor gecmis-import"
BEYIN_BACKUP_ROOT="${BEYIN_BACKUP_ROOT:-$HOME/.avenoxbeyin-yedek}"

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
die()  { printf 'HATA: %s\n' "$*" >&2; exit 1; }

canon_dir() { CDPATH= cd -- "$1" 2>/dev/null && pwd -P; }

# ---------------------------------------------------------------- arguments
VAULT=""
STAGE=""
CONFIRM_RENAME=0
CONFIRM_LOCAL_HOOKS=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --vault)                VAULT="${2:-}"; shift 2 ;;
    --vault=*)              VAULT="${1#--vault=}"; shift ;;
    --stage)                STAGE="${2:-}"; shift 2 ;;
    --stage=*)              STAGE="${1#--stage=}"; shift ;;
    --confirm-rename)       CONFIRM_RENAME=1; shift ;;
    --confirm-local-hooks)  CONFIRM_LOCAL_HOOKS=1; shift ;;
    --version)              say "$BEYIN_SCRIPT_VERSION"; exit 0 ;;
    -h|--help)              sed -n '2,25p' "$0"; exit 0 ;;
    *)                      printf 'Bilinmeyen argüman: %s\n' "$1" >&2; exit 2 ;;
  esac
done

case "$STAGE" in
  check|apply|finalize) ;;
  "") printf '%s\n' "Eksik argüman: --stage check|apply|finalize" >&2; exit 2 ;;
  *)  printf 'Geçersiz --stage: %s\n' "$STAGE" >&2; exit 2 ;;
esac

[ -n "$VAULT" ] || { printf '%s\n' "Eksik argüman: --vault (mutlak yol)" >&2; exit 2; }
case "$VAULT" in
  /*) ;;
  *)  printf '%s\n' "--vault mutlak bir yol olmalı, göreli yol kabul edilmiyor: $VAULT" >&2; exit 2 ;;
esac

# ---------------------------------------------------------------- paths
SELF_DIR=$(canon_dir "$(dirname -- "$0")") || die "kendi konumum çözümlenemedi"
REPO=$(canon_dir "$SELF_DIR/..") || die "repo kökü çözümlenemedi"
[ -d "$REPO/template/.claude/hooks" ] || die "repo kökü yanlış görünüyor, template/.claude/hooks yok: $REPO"

[ -d "$VAULT" ] || die "vault klasörü yok: $VAULT"
V=$(canon_dir "$VAULT") || die "vault yolu çözümlenemedi: $VAULT"

[ -n "$V" ]      || die "vault yolu boş çözümlendi"
[ "$V" != "/" ]  || die "vault olarak / kabul edilmiyor"
[ "$V" != "$HOME" ] || die "vault olarak ev dizini kabul edilmiyor"
[ "$V" != "$REPO" ] || die "vault repo'nun kendisi olamaz: $V"
case "$V/" in "$REPO/"*) die "vault repo'nun içinde olamaz: $V" ;; esac
case "$REPO/" in "$V/"*) die "repo vault'un içinde olamaz: $V" ;; esac

# ---------------------------------------------------------------- v1 markers
[ -f "$V/CLAUDE.md" ] || die "v1 işareti yok: $V/CLAUDE.md bulunamadı. Bu bir beyin vault'u değil."
MEM_DIR=$(find "$V" -mindepth 1 -maxdepth 1 -type d -name "🔮 850-*" -print 2>/dev/null | head -1)
[ -n "$MEM_DIR" ] || die "v1 işareti yok: '🔮 850-*' hafıza klasörü bulunamadı. Bu bir beyin vault'u değil."
MEM_NAME=$(basename "$MEM_DIR")

command -v python3 >/dev/null 2>&1 || die "python3 bulunamadı. v2 makine katmanı python3 olmadan kurulamaz (macOS: xcode-select --install)."

CUR_VERSION=""
[ -f "$V/.beyin-version" ] && CUR_VERSION=$(sed -n '1p' "$V/.beyin-version" 2>/dev/null || printf '')

STATE_DIR="$V/.claude/scripts/.state"
MANIFEST="$STATE_DIR/upgrade-manifest.txt"
STAGE_MARK="$STATE_DIR/upgrade-stage"

# ---------------------------------------------------------------- helpers
git_id() {
  # Always pass an identity so an unset global git config cannot turn a real failure into
  # "nothing to commit". Uses the user's own identity when it exists.
  GIT_N=$(git -C "$V" config user.name  2>/dev/null || printf '')
  GIT_E=$(git -C "$V" config user.email 2>/dev/null || printf '')
  [ -n "$GIT_N" ] || GIT_N="avenoxbeyin"
  [ -n "$GIT_E" ] || GIT_E="beyin@localhost"
}

assert_no_secret_staged() {
  # Only ADDING or MODIFYING a secret path is a leak. A staged DELETION of one is the cure
  # (untrack_ignored stages exactly that), so status D must not trip the alarm,
  # otherwise the cure itself aborts the upgrade.
  BAD=$(git -C "$V" diff --cached --name-status 2>/dev/null \
        | awk '$1 !~ /^D/ { $1=""; sub(/^[ \t]+/, ""); print }' \
        | grep -E '(^|/)\.env$|settings\.local\.json|\.yedek|\.bak$|\.orig$|\.pem$|\.key$' || printf '')
  if [ -n "$BAD" ]; then
    git -C "$V" reset -q >/dev/null 2>&1 || :
    say "Sahnelenmesi yasak dosyalar bulundu ve sahne temizlendi:"
    printf '%s\n' "$BAD"
    die "sır taşıyabilecek dosya commit'e girmek üzereydi, yükseltme durduruldu"
  fi
}

record() { printf '%s\n' "$@" >> "$MANIFEST"; }

unsafe_paths_report() {
  # unsafe_paths_report <relpath>... : prints one line per path the upgrade must not write to.
  # cp, chmod and shell redirection all follow links, so a link at a managed path or at any folder
  # above it (a cloned or synced vault can carry one) would carry the write outside the vault.
  # Every managed path is a regular file; anything else at its place (a FIFO would hang cp) is
  # refused too.
  python3 - "$V" "$@" <<'PY'
import os, stat, sys
vault = sys.argv[1]
seen = set()
for rel in sys.argv[2:]:
    parts = [part for part in rel.split("/") if part]
    current = vault
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        shown = "/".join(parts[:index + 1])
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            break
        except OSError as exc:
            problem = "okunamadı (%s)" % exc.__class__.__name__
        else:
            if stat.S_ISLNK(mode):
                problem = "bağlantı"
            elif index < len(parts) - 1 and not stat.S_ISDIR(mode):
                problem = "klasör olmalı"
            elif index == len(parts) - 1 and not stat.S_ISREG(mode):
                problem = "normal dosya olmalı"
            else:
                continue
        if shown not in seen:
            seen.add(shown)
            print("%s: %s" % (shown, problem))
        break
PY
}

assert_writes_stay_in_vault() {
  set -- ".beyin-version" ".gitignore" ".claude/settings.json" ".claude/settings.local.json" \
         ".claude/scripts/.state/upgrade-manifest.txt" ".claude/scripts/.state/upgrade-stage" \
         ".claude/scripts/.state/.gitkeep" "daily/.gitkeep" "knowledge/concepts/.gitkeep" \
         "knowledge/connections/.gitkeep" "knowledge/index.md" "knowledge/log.md" \
         "$MEM_NAME/Kurallar.md" "$BEYIN_MEMORY_DIR_NAME/Kurallar.md" \
         ".codex/hooks.json" ".agents/hooks.json"
  for F in $BEYIN_SCRIPT_FILES; do set -- "$@" ".claude/scripts/$F"; done
  for H in $BEYIN_HOOK_FILES; do set -- "$@" ".claude/hooks/$H"; done
  for S in $BEYIN_SKILL_DIRS; do set -- "$@" ".claude/skills/$S/SKILL.md"; done
  UNSAFE=$(unsafe_paths_report "$@") || die "vault yolları denetlenemedi"
  [ -n "$UNSAFE" ] || return 0
  say "Yükseltmenin yazacağı şu yollar güvenli değil:"
  printf '%s\n' "$UNSAFE" | sed 's/^/  /'
  say "Bir bağlantı (symlink) yazmayı vault dışına taşır. Bu yolları vault içinde normal dosya ve"
  say "klasörlerle değiştir ya da sil, sonra yükseltmeyi tekrar çalıştır."
  die "vault içinde dışarıyı gösterebilecek bağlantı ya da beklenmeyen dosya türü var, hiçbir şey değiştirilmedi"
}

copy_file() {
  # copy_file <relpath> : the template's file to the same place in the vault, and into the manifest
  local src="$REPO/template/$1" dst="$V/$1"
  [ ! -L "$dst" ] || die "hedef bir bağlantı, üzerine yazılmadı: $dst"
  cp "$src" "$dst" || die "kopyalanamadı: $src -> $dst"
  [ -s "$dst" ] || die "kopya boş çıktı: $dst"
  record "$1"
}

ensure_gitignore() {
  # Whole lines, compared as bytes; the user's own lines and line endings stay as they are.
  python3 - "$V/.gitignore" <<'PY'
import sys
rules = [
    b".claude/settings.local.json", b".env", b"*.yedek", b"*.yedek-*", b"*.bak", b"*.orig",
    b".claude/hooks/.state/", b".claude/scripts/.state/*", b"!.claude/scripts/.state/.gitkeep",
    b".DS_Store", b".obsidian/workspace*", b".obsidian/cache", b"__pycache__/", b"*.pyc",
]
missing = set(rules)
last = b""
try:
    with open(sys.argv[1], "rb") as f:
        for last in f:
            missing.discard(last.rstrip(b"\n"))
except FileNotFoundError:
    pass
if missing or not last.endswith(b"\n"):
    with open(sys.argv[1], "ab") as f:
        if last and not last.endswith(b"\n"):
            f.write(b"\n")
        f.writelines(rule + b"\n" for rule in rules if rule in missing)
print("gitignore: %d satır eklendi" % len(missing))
PY
}

untrack_ignored() {
  # Adding a path to .gitignore does not untrack a file git already tracks, so the later "git add -u"
  # would restage it: a v1 vault made without a global ignore rule has .claude/settings.local.json
  # COMMITTED, and assert_no_secret_staged would then end every run. Untrack before the snapshot, so
  # the ignore rule can take effect. Every file stays on disk.
  UNTRACKED_ANY=0
  for SECRET in ".claude/settings.local.json" ".env"; do
    if git -C "$V" ls-files --error-unmatch -- "$SECRET" >/dev/null 2>&1; then
      git -C "$V" rm --cached -q -- "$SECRET" || die "izlemeden çıkarılamadı: $SECRET"
      say "izlemeden çıkarıldı (dosya diskte duruyor): $SECRET"
      UNTRACKED_ANY=1
    fi
  done
  # Any backup artefact that a previous half-run left tracked.
  TRACKED_BAK=$(git -C "$V" ls-files -- '*.yedek' '*.yedek-*' '*.bak' '*.orig' 2>/dev/null || printf '')
  if [ -n "$TRACKED_BAK" ]; then
    printf '%s\n' "$TRACKED_BAK" | while IFS= read -r B; do
      [ -n "$B" ] || continue
      git -C "$V" rm --cached -q -- "$B" >/dev/null 2>&1 || :
      say "izlemeden çıkarıldı (yedek artığı): $B"
    done
    UNTRACKED_ANY=1
  fi
  if [ "$UNTRACKED_ANY" = "1" ]; then
    say ""
    say "!! DİKKAT: bu dosyalar bundan sonra izlenmiyor, ama GEÇMİŞTE duruyorlar."
    say "!! İçlerinde API anahtarı varsa anahtarı sağlayıcıdan İPTAL ET ve yenile."
    say "!! Geçmişi temizlemek istersen: git filter-repo ya da BFG, yükseltmeden ayrı bir iş."
    say ""
  fi
  # The finalize gate imports the scripts, so python rewrites tracked .pyc files and "git add" would
  # stage them into the upgrade commit on every run. Not a secret: no "revoke your API key" warning.
  TRACKED_PYC=$(git -C "$V" ls-files -- '*.pyc' '*/__pycache__/*' 2>/dev/null | sort -u || printf '')
  [ -n "$TRACKED_PYC" ] || return 0
  PYC_COUNT=$(printf '%s\n' "$TRACKED_PYC" | grep -c . || printf '0')
  printf '%s\n' "$TRACKED_PYC" | while IFS= read -r PYC; do
    [ -n "$PYC" ] || continue
    git -C "$V" rm --cached -q -- "$PYC" >/dev/null 2>&1 \
      || die "derlenmiş Python dosyası izlemeden çıkarılamadı: $PYC"
  done
  say "izlemeden çıkarıldı (derlenmiş Python, dosyalar diskte duruyor): $PYC_COUNT adet"
}

claude_settings() {
  # claude_settings report|merge|clean|verify : one definition of what a beyin hook is, for all four.
  #   report  "<v1 beyin entries> <unrelated entries>" in settings.local.json. A file that is present but
  #           not parseable is not "no hooks": it prints BOZUK and the caller must stop.
  #   merge   adds the template's missing hooks to settings.json
  #   clean   removes the v1 beyin hooks from settings.local.json
  #   verify  "ok" when every event has exactly one beyin hook over both files
  python3 - "$V" "$REPO" "$1" <<'PY'
import json, os, sys, tempfile
from pathlib import Path

vault, repo, action = sys.argv[1:]
settings = Path(vault) / ".claude/settings.json"
local = settings.with_name("settings.local.json")
events = ("SessionStart", "UserPromptSubmit", "SessionEnd", "PreCompact")
scripts = ("session-start.sh", "prompt-counter.sh", "session-end.sh", "pre-compact.sh")

def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if action == "clean":
            raise
        return {}
    except ValueError:
        if action == "merge":
            sys.exit("MEVCUT settings.json bozuk JSON, birleştirme yapılamaz")
        if action == "verify":
            print("bozuk JSON: %s" % path.name)
        elif action == "report":
            print("BOZUK gecersiz-json")
        else:
            raise
        sys.exit(0)

def write(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    if path == local:
        os.chmod(tmp, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)

def managed(event, hook):
    command = hook.get("command") or ""
    return event in events and any(name in command for name in scripts)

def commands(matchers):
    return [h.get("command") or "" for m in matchers or [] for h in m.get("hooks") or []]

if action == "merge":
    template = Path(repo) / "template/.claude/settings.json"
    wanted = json.loads(template.read_text(encoding="utf-8")).get("hooks", {})
    data = read(settings)
    hooks = data.setdefault("hooks", {})
    added = 0
    for event, matchers in wanted.items():
        current = hooks.setdefault(event, [])
        have = commands(current)
        for matcher in matchers:
            names = [os.path.basename(c.strip('"')) for c in commands([matcher])]
            if any(name and name in command for name in names for command in have):
                continue
            current.append(matcher)
            have = commands(current)
            added += 1
    write(settings, data)
    print("eklenen kanca girdisi:", added)
elif action == "verify":
    count = dict.fromkeys(events, 0)
    for path in (settings, local):
        for event, matchers in (read(path).get("hooks") or {}).items():
            if event in count:
                for matcher in matchers or []:
                    count[event] += sum(managed(event, h) for h in matcher.get("hooks") or [])
    bad = ["%s=%d" % (e, n) for e, n in count.items() if n != 1]
    print("ok" if not bad else "olay başına tam 1 kanca olmalı: " + ", ".join(bad))
else:
    data = read(local)
    if action == "report" and not isinstance(data, dict):
        print("BOZUK json-nesnesi-degil")
        sys.exit(0)
    before_keys = sorted(data)
    remaining = {}
    mine = other = 0
    for event, matchers in (data.get("hooks") or {}).items():
        kept = []
        for matcher in matchers or []:
            entries = matcher.get("hooks") or []
            keep = [h for h in entries if not managed(event, h)]
            mine += len(entries) - len(keep)
            other += len(keep)
            if not entries:
                kept.append(matcher)
            elif keep:
                kept.append(dict(matcher, hooks=keep))
        if kept:
            remaining[event] = kept
    if action == "report":
        print(mine, other)
    elif action == "clean":
        if remaining:
            data["hooks"] = remaining
        else:
            data.pop("hooks", None)
        write(local, data)
        print("silinen v1 kanca girdisi:", mine, "| korunan ilgisiz kanca girdisi:", other)
        print("önceki anahtarlar:", before_keys)
        print("kalan anahtarlar :", sorted(data))
PY
}

# ---------------------------------------------------------------- preconditions shared by stages
if [ "$CUR_VERSION" = "$BEYIN_TARGET_VERSION" ] && [ "$STAGE" != "finalize" ]; then
  say "Bu vault zaten v$BEYIN_TARGET_VERSION damgalı: $V"
  say "Yapılacak bir şey yok. Eksik varsa 'beyin doktor' çalıştır."
  exit 3
fi
case "$CUR_VERSION" in
  ""|2.0.0|2.1.0|2.2.0|"$BEYIN_TARGET_VERSION") ;;
  *) die "uyumsuz sürüm damgası: '$CUR_VERSION' (desteklenen: boş v1, 2.0.0, 2.1.0, 2.2.0 veya $BEYIN_TARGET_VERSION)" ;;
esac

# Every stage, check included, so the user hears about a link before anything changes.
assert_writes_stay_in_vault

NEED_RENAME=0
[ "$MEM_NAME" = "$BEYIN_MEMORY_DIR_NAME" ] || NEED_RENAME=1

LOCAL_REPORT=$(claude_settings report 2>/dev/null || printf '')
read -r LOCAL_MINE LOCAL_OTHER <<< "$LOCAL_REPORT"
if [ "$LOCAL_MINE" = "BOZUK" ]; then
  say ".claude/settings.local.json okunamıyor: ${LOCAL_OTHER:-bilinmeyen sebep}"
  say "Bu dosya bir JSON nesnesi olmalı, örneğin: {\"hooks\": { ... }}"
  say "Elle düzelt ya da geçici olarak vault dışına taşı, sonra yükseltmeyi tekrar çalıştır."
  die "yükseltme durduruldu, hiçbir şey değiştirilmedi"
fi
for COUNT in "$LOCAL_MINE" "$LOCAL_OTHER"; do
  case "$COUNT" in
    ''|*[!0-9]*) die "settings.local.json taraması beklenen sayıyı vermedi: '${LOCAL_REPORT}'" ;;
  esac
done

# ---------------------------------------------------------------- STAGE: check
if [ "$STAGE" = "check" ]; then
  step "PLAN (hiçbir şey değiştirilmedi)"
  say "vault           : $V"
  say "repo            : $REPO"
  say "hafıza klasörü  : $MEM_NAME"
  say "mevcut sürüm    : ${CUR_VERSION:-v1 (.beyin-version yok)}"
  say "git deposu      : $([ -d "$V/.git" ] && printf 'var' || printf 'yok, kurulacak')"
  say "settings.local  : $LOCAL_MINE adet v1 beyin kancası, $LOCAL_OTHER adet ilgisiz kanca girdisi"
  step "ONAY GEREKLİ"
  if [ "$NEED_RENAME" = "1" ]; then
    say "1) Hafıza klasörünün adı '$MEM_NAME'. v2 kancaları ve scriptleri sabit"
    say "   '$BEYIN_MEMORY_DIR_NAME' yolunu okur, bu yüzden yeniden adlandırma v2 için ZORUNLU."
    say "   İçerik hiç değişmez, sadece klasör adı değişir; ortağın ismi zaten dosyaların içinde."
    say "   Kullanıcı evet derse: --confirm-rename"
    say "   Kullanıcı hayır derse: yükseltme yapılmaz, sürüm damgası da yazılmaz."
  fi
  if [ "$LOCAL_MINE" != "0" ]; then
    say "2) settings.local.json içinde $LOCAL_MINE adet v1 beyin kancası var. Temizlenmezse her olay"
    say "   iki kez tetiklenir. Sadece bu girdiler silinir; $LOCAL_OTHER ilgisiz kanca ve env, izin"
    say "   gibi bütün diğer anahtarlar korunur. Yedek repo ve vault DIŞINA 0600 ile yazılır."
    say "   Kullanıcı evet derse: --confirm-local-hooks"
    say "   Kullanıcı hayır derse: yükseltme yapılmaz, sürüm damgası da yazılmaz."
  fi
  [ "$NEED_RENAME" = "1" ] || [ "$LOCAL_MINE" != "0" ] || say "(ek onay gerekmiyor)"
  step "SONRAKİ ADIM"
  say "bash \"$REPO/scripts/upgrade.sh\" --vault \"$V\" --stage apply$([ "$NEED_RENAME" = "1" ] && printf ' --confirm-rename')$([ "$LOCAL_MINE" != "0" ] && printf ' --confirm-local-hooks')"
  exit 0
fi

# ---------------------------------------------------------------- STAGE: apply
if [ "$STAGE" = "apply" ]; then
  if [ "$NEED_RENAME" = "1" ] && [ "$CONFIRM_RENAME" != "1" ]; then
    say "ONAY GEREKLİ: hafıza klasörü '$MEM_NAME' -> '$BEYIN_MEMORY_DIR_NAME' olarak yeniden adlandırılmalı."
    say "Bu v2 için zorunlu. Kullanıcıya sor, evet derse --confirm-rename ile tekrar çalıştır."
    say "Hayır derse yükseltmeyi hiç başlatma: sürüm damgası yazılmayacak, vault v1 olarak kalacak."
    exit 10
  fi
  if [ "$LOCAL_MINE" != "0" ] && [ "$CONFIRM_LOCAL_HOOKS" != "1" ]; then
    say "ONAY GEREKLİ: settings.local.json içindeki $LOCAL_MINE adet v1 beyin kancası temizlenmeli."
    say "Temizlenmezse kancalar her olayda iki kez çalışır. Kullanıcıya sor, evet derse"
    say "--confirm-local-hooks ile tekrar çalıştır. Hayır derse yükseltme yapılmaz."
    exit 11
  fi

  mkdir -p "$STATE_DIR"
  : > "$MANIFEST"

  step "1/9 .gitignore (anlık görüntüden ÖNCE, sır sahnelenmesin diye)"
  ensure_gitignore
  if command -v git >/dev/null 2>&1 && [ -d "$V/.git" ]; then
    untrack_ignored
  fi

  step "2/9 anlık görüntü (doğrulanmış)"
  if command -v git >/dev/null 2>&1; then
    if [ ! -d "$V/.git" ]; then
      git -C "$V" init -q || die "git init başarısız: $V"
      say "git deposu kuruldu"
    fi
    git_id
    git -C "$V" add -A || die "git add başarısız"
    assert_no_secret_staged
    HEAD_BEFORE=$(git -C "$V" rev-parse HEAD 2>/dev/null || printf 'NONE')
    STAGED=$(git -C "$V" diff --cached --name-only | wc -l | tr -d ' ')
    if [ "$STAGED" = "0" ]; then
      [ "$HEAD_BEFORE" != "NONE" ] || die "commit edilecek değişiklik yok ve HEAD de yok: anlık görüntü alınamadı"
      say "çalışma ağacı zaten temiz, mevcut HEAD anlık görüntü sayılıyor: $HEAD_BEFORE"
    else
      git -C "$V" -c user.name="$GIT_N" -c user.email="$GIT_E" \
        commit -q -m "v2 yükseltmesi öncesi anlık görüntü" \
        || die "anlık görüntü commit'i başarısız oldu, $STAGED dosya sahnede kaldı. Yükseltme durduruldu."
      HEAD_AFTER=$(git -C "$V" rev-parse HEAD 2>/dev/null || printf 'NONE')
      [ "$HEAD_AFTER" != "NONE" ] || die "commit sonrası HEAD okunamadı"
      [ "$HEAD_AFTER" != "$HEAD_BEFORE" ] || die "commit sonrası HEAD değişmedi, anlık görüntü gerçekten alınmadı"
      say "anlık görüntü alındı: $HEAD_AFTER ($STAGED dosya)"
    fi
  else
    say "git yok, vault DIŞINA doğrulanmış kopya alınıyor"
    mkdir -p "$BEYIN_BACKUP_ROOT"; chmod 700 "$BEYIN_BACKUP_ROOT" 2>/dev/null || :
    COPY_DST="$BEYIN_BACKUP_ROOT/$(basename "$V")-v1-$(date +%Y%m%d-%H%M%S)"
    cp -R "$V" "$COPY_DST" || die "yedek kopya alınamadı: $COPY_DST"
    SRC_N=$(find "$V" -mindepth 1 | wc -l | tr -d ' ')
    DST_N=$(find "$COPY_DST" -mindepth 1 | wc -l | tr -d ' ')
    [ "$SRC_N" = "$DST_N" ] || die "yedek doğrulaması başarısız: kaynak $SRC_N, kopya $DST_N"
    say "doğrulanmış yedek: $COPY_DST ($DST_N öğe)"
  fi

  step "3/9 hafıza klasörü adı"
  if [ "$NEED_RENAME" = "1" ]; then
    [ ! -e "$V/$BEYIN_MEMORY_DIR_NAME" ] || die "hedef klasör zaten var: $BEYIN_MEMORY_DIR_NAME. Elle çözülmeli."
    BEFORE_N=$(find "$MEM_DIR" -mindepth 1 | wc -l | tr -d ' ')
    if [ -d "$V/.git" ] && command -v git >/dev/null 2>&1; then
      git -C "$V" mv "$MEM_NAME" "$BEYIN_MEMORY_DIR_NAME" || die "git mv başarısız: $MEM_NAME"
    else
      mv "$MEM_DIR" "$V/$BEYIN_MEMORY_DIR_NAME" || die "mv başarısız: $MEM_NAME"
    fi
    [ -d "$V/$BEYIN_MEMORY_DIR_NAME" ] || die "yeniden adlandırma sonrası hedef klasör yok"
    [ ! -d "$MEM_DIR" ] || die "yeniden adlandırma sonrası eski klasör hâlâ duruyor"
    AFTER_N=$(find "$V/$BEYIN_MEMORY_DIR_NAME" -mindepth 1 | wc -l | tr -d ' ')
    [ "$BEFORE_N" = "$AFTER_N" ] || die "içerik sayısı değişti: önce $BEFORE_N, sonra $AFTER_N"
    say "'$MEM_NAME' -> '$BEYIN_MEMORY_DIR_NAME' ($AFTER_N öğe korundu)"
  else
    say "zaten doğru: $MEM_NAME"
  fi

  step "4/9 klasörler"
  mkdir -p "$V/daily" "$V/knowledge/concepts" "$V/knowledge/connections" \
           "$V/.claude/scripts/.state" "$V/.claude/skills" "$V/.claude/hooks"
  for K in "daily/.gitkeep" "knowledge/concepts/.gitkeep" "knowledge/connections/.gitkeep" \
           ".claude/scripts/.state/.gitkeep"; do
    [ -f "$V/$K" ] || : > "$V/$K"
  done
  say "klasörler ve .gitkeep dosyaları yerinde"

  step "5/9 scriptler ve skill'ler (kod, üzerine yazılır)"
  for F in $BEYIN_SCRIPT_FILES; do
    copy_file ".claude/scripts/$F"
    say "  .claude/scripts/$F"
  done
  for S in $BEYIN_SKILL_DIRS; do
    mkdir -p "$V/.claude/skills/$S"
    copy_file ".claude/skills/$S/SKILL.md"
    say "  .claude/skills/$S/SKILL.md"
  done

  step "6/9 tohum dosyaları (sadece yoksa)"
  for S in "knowledge/index.md" "knowledge/log.md" "$BEYIN_MEMORY_DIR_NAME/Kurallar.md"; do
    if [ -f "$V/$S" ]; then
      say "  atlandı (zaten var): $S"
    else
      copy_file "$S"
      say "  eklendi: $S"
    fi
  done

  step "7/9 kancalar (kod, üzerine yazılır)"
  for H in $BEYIN_HOOK_FILES; do
    copy_file ".claude/hooks/$H"
    chmod +x "$V/.claude/hooks/$H" || die "chmod +x başarısız: $H"
    bash -n "$V/.claude/hooks/$H" || die "sözdizimi hatası: $H"
    say "  $H (çalıştırılabilir, sözdizimi ✓)"
  done

  step "7b/9 ortak store, Codex ve Antigravity kanca kayıtları"
  mkdir -p "$V/.agents" "$V/.codex"

  ensure_link() {
    local path="$V/$1" target="$2"
    if [ -L "$path" ] && [ "$(readlink "$path" 2>/dev/null || :)" = "$target" ]; then
      return
    fi
    if [ -e "$path" ] || [ -L "$path" ]; then
      if [ "$1" = "AGENTS.md" ] && [ -f "$path" ] && cmp -s "$path" "$V/CLAUDE.md"; then
        rm -f "$path" || die "aynı AGENTS.md kaldırılamadı"
      else
        die "$3"
      fi
    fi
    ln -s "$target" "$path" || die "$1 symlink oluşturulamadı"
  }
  ensure_link "AGENTS.md" "CLAUDE.md" \
    "AGENTS.md mevcut ve CLAUDE.md ile aynı değil; iki router'ı elle birleştirip yeniden çalıştır"
  for LINK in .agents/skills .codex/hooks; do
    TARGET=".claude/${LINK#*/}"
    ensure_link "$LINK" "../$TARGET" "$LINK zaten bağımsız bir store; içerikleri $TARGET ile elle birleştir"
  done

  python3 "$V/.claude/scripts/render_codex_hooks.py" --vault "$V" --platform posix \
    >/dev/null || die ".codex/hooks.json üretilemedi"
  python3 "$V/.claude/scripts/render_antigravity_hooks.py" --vault "$V" --platform posix \
    >/dev/null || die ".agents/hooks.json üretilemedi"
  record "AGENTS.md" ".agents/skills" ".codex/hooks" ".codex/hooks.json" ".agents/hooks.json"
  say "  AGENTS.md -> CLAUDE.md"
  say "  .agents/skills -> .claude/skills"
  say "  .codex/hooks -> .claude/hooks"
  say "  .codex/hooks.json (mutlak yollar, SessionEnd 3s)"
  say "  .agents/hooks.json (Antigravity PreInvocation + Stop adaptörü)"

  step "8/9 settings.json kanca kaydı (birleştir, tekrar çalıştırılabilir)"
  claude_settings merge || die "settings.json birleştirme başarısız"
  record ".claude/settings.json"

  step "9/9 settings.local.json geçişi"
  if [ "$LOCAL_MINE" = "0" ]; then
    say "settings.local.json içinde v1 beyin kancası yok, dokunulmadı"
  else
    mkdir -p "$BEYIN_BACKUP_ROOT"; chmod 700 "$BEYIN_BACKUP_ROOT" 2>/dev/null || :
    BK="$BEYIN_BACKUP_ROOT/$(basename "$V")-settings.local.json-$(date +%Y%m%d-%H%M%S)"
    ( umask 077; cp "$V/.claude/settings.local.json" "$BK" ) || die "yedek alınamadı: $BK"
    chmod 600 "$BK" || die "yedek izinleri ayarlanamadı: $BK"
    [ -s "$BK" ] || die "yedek boş: $BK"
    say "yedek (repo ve vault DIŞINDA, 0600): $BK"
    claude_settings clean || die "settings.local.json geçişi başarısız"
  fi

  printf 'apply %s\n' "$(date +%Y-%m-%dT%H:%M:%S)" > "$STAGE_MARK"

  step "APPLY TAMAM"
  say "Sürüm damgası HENÜZ yazılmadı. Bu bilinçli."
  LEFT=$(grep -rl "{{" "$V/knowledge" "$V/.claude/skills" "$V/$BEYIN_MEMORY_DIR_NAME" 2>/dev/null || printf '')
  if [ -n "$LEFT" ]; then
    say "Şu dosyalarda hâlâ {{PLACEHOLDER}} var, doldur:"
    printf '%s\n' "$LEFT"
  else
    say "Çözülmemiş {{PLACEHOLDER}} yok."
  fi
  say ""
  say "Sıradaki: placeholder'ları doldur, 'beyin doktor' çalıştır, sonra:"
  say "bash \"$REPO/scripts/upgrade.sh\" --vault \"$V\" --stage finalize"
  exit 0
fi

# ---------------------------------------------------------------- STAGE: finalize
step "FINALIZE: bütün kapılar yeniden çalıştırılıyor"
[ -f "$STAGE_MARK" ] || die "önce --stage apply çalıştırılmalı ($STAGE_MARK yok)"

FAIL=0
gate() { if [ "$2" = "ok" ]; then say "  ✓ $1"; else say "  ✗ $1 :: $2"; FAIL=$((FAIL + 1)); fi; }

R="ok"; [ "$MEM_NAME" = "$BEYIN_MEMORY_DIR_NAME" ] || R="hafıza klasörü hâlâ '$MEM_NAME'"
gate "hafıza klasörü adı" "$R"

for H in $BEYIN_HOOK_FILES; do
  R="ok"
  if [ ! -f "$V/.claude/hooks/$H" ]; then R="dosya yok"
  elif [ ! -x "$V/.claude/hooks/$H" ]; then R="çalıştırılabilir değil"
  elif ! bash -n "$V/.claude/hooks/$H" 2>/dev/null; then R="sözdizimi hatası"
  elif ! grep -q 'BEYIN_INVOKED_BY' "$V/.claude/hooks/$H"; then R="özyineleme koruması yok"
  fi
  gate "kanca $H" "$R"
done

for F in $BEYIN_SCRIPT_FILES; do
  R="ok"
  if [ ! -s "$V/.claude/scripts/$F" ]; then R="dosya yok veya boş"
  # Compile in memory only: py_compile would write bytecode into .claude/scripts/__pycache__,
  # and a link there would carry that write outside the vault.
  elif ! python3 -c 'import sys
with open(sys.argv[1], "rb") as f:
    compile(f.read(), sys.argv[1], "exec", dont_inherit=True)' "$V/.claude/scripts/$F" >/dev/null 2>&1
  then R="derlenmiyor"
  fi
  gate "script $F" "$R"
done

for S in $BEYIN_SKILL_DIRS; do
  R="ok"; [ -s "$V/.claude/skills/$S/SKILL.md" ] || R="SKILL.md yok"
  gate "skill $S" "$R"
done

check_link() {
  local result=ok
  [ -L "$V/$1" ] && [ "$(readlink "$V/$1" 2>/dev/null || :)" = "$2" ] || result="$4"
  gate "$3" "$result"
}
check_link AGENTS.md CLAUDE.md "ortak router" "AGENTS.md -> CLAUDE.md symlink yok"
check_link .agents/skills ../.claude/skills "ortak skill store" ".agents/skills ortak store değil"
check_link .codex/hooks ../.claude/hooks "ortak kanca store" ".codex/hooks ortak store değil"

check_registration() {
  python3 - "$V" "$1" <<'PY'
import json, os, sys
client = sys.argv[2]
path = os.path.join(os.path.realpath(sys.argv[1]), client, "hooks.json")
try:
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
except (OSError, ValueError) as exc:
    print("hooks.json okunamadı: %s" % exc)
    sys.exit(0)

codex = client == ".codex"
if codex:
    wanted = {"SessionStart": ("session-start.sh", 15), "UserPromptSubmit": ("prompt-counter.sh", 5),
              "PreCompact": ("pre-compact.sh", 10), "SessionEnd": ("session-end.sh", 3)}
    hooks = data.get("hooks", {})
else:
    wanted = {"PreInvocation": ("pre-invocation", 15), "Stop": ("stop", 5)}
    hooks = (data.get("avenox-beyin") or {}) if isinstance(data, dict) else {}

bad = []
for event, (name, timeout) in wanted.items():
    entries = hooks.get(event) or []
    if codex:
        entries = [h for m in entries for h in m.get("hooks") or [] if name in (h.get("command") or "")]
    if len(entries) != 1:
        bad.append("%s=%d" % (event, len(entries)))
        continue
    command = entries[0].get("command") or ""
    if codex and not os.path.isabs(command.strip("'\"")):
        bad.append("%s göreli" % event)
    elif not codex and ("antigravity_hooks.py" not in command or name not in command):
        bad.append("%s komut" % event)
    elif entries[0].get("timeout") != timeout:
        bad.append("%s timeout" % event)
print("ok" if not bad else ", ".join(bad))
PY
}
R=$(check_registration .codex) || R="kontrol çalışmadı"
gate "Codex mutlak kanca kaydı" "$R"
R=$(check_registration .agents) || R="kontrol çalışmadı"
gate "Antigravity kanca kaydı" "$R"

for D in "daily" "knowledge/concepts" "knowledge/connections" ".claude/scripts/.state"; do
  R="ok"; [ -d "$V/$D" ] || R="klasör yok"
  gate "klasör $D" "$R"
done
for F in "knowledge/index.md" "knowledge/log.md" "$BEYIN_MEMORY_DIR_NAME/Kurallar.md"; do
  R="ok"; [ -f "$V/$F" ] || R="dosya yok"
  gate "dosya $F" "$R"
done

R="ok"
if [ -f "$MANIFEST" ]; then
  PH=""
  while IFS= read -r M; do
    [ -n "$M" ] || continue
    [ -f "$V/$M" ] || continue
    case "$M" in *.md) ;; *) continue ;; esac
    if grep -q "{{" "$V/$M" 2>/dev/null; then PH="$PH $M"; fi
  done < "$MANIFEST"
  [ -z "$PH" ] || R="çözülmemiş placeholder:$PH"
fi
gate "placeholder çözümü" "$R"

R=$(claude_settings verify) || R="kontrol çalışmadı"
gate "etkin kanca sayısı (settings.json + settings.local.json)" "$R"

R="ok"
LEAK=$(find "$V" -path "$V/.git" -prune -o -type f \( -name "*.yedek" -o -name "settings.local.json.*" -o -name "*.yedek-*" \) -print 2>/dev/null | head -5)
[ -z "$LEAK" ] || R="vault içinde sır taşıyabilecek yedek var: $(printf '%s' "$LEAK" | tr '\n' ' ')"
gate "vault içinde yedek artığı yok" "$R"

R="ok"; grep -qxF ".claude/settings.local.json" "$V/.gitignore" 2>/dev/null || R=".gitignore settings.local.json'u korumuyor"
gate ".gitignore koruması" "$R"

if [ "$FAIL" != "0" ]; then
  say ""
  die "$FAIL kapı geçilemedi. Sürüm damgası YAZILMADI, vault v1 olarak kalıyor. Önce yukarıdakileri düzelt."
fi

step "commit (açık izin listesi)"
if command -v git >/dev/null 2>&1 && [ -d "$V/.git" ]; then
  git_id
  git -C "$V" reset -q >/dev/null 2>&1 || :
  for P in ".gitignore" "daily" "knowledge" ".claude/hooks" ".claude/scripts" ".claude/skills" \
           ".claude/settings.json" ".agents" ".codex" "AGENTS.md" "$BEYIN_MEMORY_DIR_NAME"; do
    [ -e "$V/$P" ] || continue
    git -C "$V" add -- "$P" || die "git add başarısız: $P"
  done
  # A rename leaves the old path staged as a deletion; pick that up without add -A.
  git -C "$V" add -u -- . >/dev/null 2>&1 || :
  assert_no_secret_staged
  HEAD_BEFORE=$(git -C "$V" rev-parse HEAD 2>/dev/null || printf 'NONE')
  STAGED=$(git -C "$V" diff --cached --name-only | wc -l | tr -d ' ')
  if [ "$STAGED" = "0" ]; then
    say "sahnede değişiklik yok (yükseltme zaten commit edilmiş olabilir)"
  else
    git -C "$V" -c user.name="$GIT_N" -c user.email="$GIT_E" \
      commit -q -m "v2'ye yükseltildi" \
      || die "yükseltme commit'i başarısız, $STAGED dosya sahnede. Sürüm damgası YAZILMADI."
    HEAD_AFTER=$(git -C "$V" rev-parse HEAD 2>/dev/null || printf 'NONE')
    [ "$HEAD_AFTER" != "$HEAD_BEFORE" ] || die "commit sonrası HEAD değişmedi, commit gerçekten olmadı"
    say "commit: $HEAD_AFTER ($STAGED dosya)"
  fi
else
  say "git yok, commit atlandı (anlık görüntü apply aşamasında kopya olarak alınmıştı)"
fi

step "sürüm damgası (son işlem, atomik)"
# mktemp creates a new file and never opens one that already exists, so nothing planted at a
# guessable name can redirect this write.
# mv into a link to a folder would drop the file inside that folder, so the stamp itself must be a
# regular file or missing (assert_writes_stay_in_vault checked it; check again right here).
if [ -L "$V/.beyin-version" ] || { [ -e "$V/.beyin-version" ] && [ ! -f "$V/.beyin-version" ]; }; then
  die ".beyin-version normal bir dosya değil (bağlantı ya da klasör), damga yazılmadı"
fi
STAMP_TMP=$(mktemp "$V/.beyin-version.tmp.XXXXXX") || die "damga geçici dosyası oluşturulamadı"
chmod 644 "$STAMP_TMP" 2>/dev/null || :
printf '%s\n' "$BEYIN_TARGET_VERSION" > "$STAMP_TMP" || { rm -f "$STAMP_TMP"; die "damga geçici dosyası yazılamadı"; }
mv -f "$STAMP_TMP" "$V/.beyin-version" || { rm -f "$STAMP_TMP"; die "damga yerine konamadı"; }
[ "$(sed -n '1p' "$V/.beyin-version")" = "$BEYIN_TARGET_VERSION" ] || die "damga doğrulanamadı"
say ".beyin-version = $BEYIN_TARGET_VERSION"

if command -v git >/dev/null 2>&1 && [ -d "$V/.git" ]; then
  git_id
  git -C "$V" add -- ".beyin-version" >/dev/null 2>&1 || :
  git -C "$V" -c user.name="$GIT_N" -c user.email="$GIT_E" \
    commit -q -m "v2 sürüm damgası" >/dev/null 2>&1 \
    || say "UYARI: damga commit edilemedi, dosya diskte doğru. Vault'ta 'git status' ile bak."
fi

rm -f "$STAGE_MARK"
step "YÜKSELTME TAMAM"
say "vault: $V"
say "sürüm: $BEYIN_TARGET_VERSION"
exit 0
