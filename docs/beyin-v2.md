# V2 kurulumu için ajan rehberi

Güncel kurulumda [beyin.md](../beyin.md), mevcut bir kasada [geçiş rehberi](v3/MIGRATION.md) kullanılır. Bu sayfadaki kopyalamayı yalnız yeni bir V2 kasası için kullan.

## Rules for you, Claude (read before doing anything)

Route first, interview second, build third. Ask before installing software or sending text to a model.
Placeholders you must resolve are listed in the platform guide.

## STEP -1: Platform gate (before every other step)

### Native Windows: hand off and stop this file

Do **not** execute STEP 0, `SETUP.md`, `upgrade.sh` or Bash on native Windows. Use PowerShell for a new vault only.

Git gerekir. Temiz bir geçici klasörde çalış.

```powershell
$BeyinRepo = Join-Path $env:TEMP ("avenoxbeyin-" + [guid]::NewGuid().ToString("N"))
git clone https://github.com/avenoxai/avenoxbeyin.git $BeyinRepo
if ($LASTEXITCODE -ne 0) { throw "avenoxbeyin klonlanamadi; kurulum baslatilmadi" }
Set-Location $BeyinRepo
```

Follow `docs/SETUP-WINDOWS-V2.md`. **Stop reading this
file now.**

### WSL: stay entirely inside the Linux lane

Continue with STEP 0 and then the existing `SETUP.md` POSIX path. Run Git, Claude Code, Python,
the hooks, and future brain sessions inside the **same WSL distro**. Keep the vault on the WSL
Linux filesystem (for example `~/Documents/AylinOS`), not under `/mnt/c`; the hook engine relies
on POSIX permissions and symlinks. Do not use `docs/SETUP-WINDOWS-V2.md` or PowerShell hooks from WSL.

This WSL support claim covers the installer and memory engine inside WSL. Opening that Linux vault
from a separate Windows Obsidian process is a mixed-runtime integration and is not claimed as
verified. For the simplest Windows + Obsidian path, use the native Windows lane above.

### macOS or Linux: keep the existing POSIX lane

Continue with STEP 0.

## STEP 0: Mevcut beyin var mı? (ask this before anything else)

Mevcut kasayı taşıma veya üzerine yazma. Yalnız yeni V2 kurulumu için devam et.

## FAST PATH: clone the open-source template

```bash
BEYIN_REPO="$(mktemp -d "${TMPDIR:-/tmp}/avenoxbeyin.XXXXXX")/avenoxbeyin" \
  && git clone https://github.com/avenoxai/avenoxbeyin.git "$BEYIN_REPO" && cd "$BEYIN_REPO" && pwd
```

If cloning fails, stop. Then read and follow `SETUP.md` in that repo only on success.

## PHASE 7: Desktop launcher (brain icon 🧠)

Yalnız eksik V2 kısayolunu yeniden oluştururken kullan. SETUP bu adımı yaptıysa tekrarlama. Obsidian'da açtığın kasanın harf ve rakamlardan oluşan adını `{{OS_NAME}}` yerine yaz.

```bash
if [ "$(uname -s)" != "Darwin" ]; then
  mkdir -p "$HOME/.local/share/applications"
  cat > "$HOME/.local/share/applications/{{OS_NAME}}.desktop" <<'DESKTOP'
[Desktop Entry]
Type=Application
Name={{OS_NAME}}
Comment=Ikinci beyin vault
Exec=xdg-open "obsidian://open?vault={{OS_NAME}}"
Icon=obsidian
Terminal=false
Categories=Utility;
DESKTOP
  chmod +x "$HOME/.local/share/applications/{{OS_NAME}}.desktop"
  echo "BASLATICI: Linux .desktop yazıldı (gerçek bir Linux masaüstünde doğrulanmadı)"
  exit 0
fi

osacompile -o "$HOME/Desktop/{{OS_NAME}}.app" \
  -e 'do shell script "open \"obsidian://open?vault={{OS_NAME}}\""'

# Icon: everything goes into a fresh private folder from mktemp -d, never a fixed name in a shared
# temp folder. Any failed step skips the icon; the launcher still works with the default icon.
if command -v swift >/dev/null 2>&1 && ICON_DIR=$(mktemp -d "${TMPDIR:-/tmp}/beyin-icon.XXXXXX"); then
  (
    cat > "$ICON_DIR/render_brain.swift" <<'SWIFT' || exit 1
import AppKit
let out = CommandLine.arguments[1]; let size = 1024.0
let img = NSImage(size: NSSize(width: size, height: size)); img.lockFocus()
let pt = size * 0.78
let font = NSFont(name: "Apple Color Emoji", size: pt) ?? NSFont.systemFont(ofSize: pt)
let s = "🧠" as NSString; let b = s.size(withAttributes: [.font: font])
s.draw(at: NSPoint(x: (size-b.width)/2, y: (size-b.height)/2), withAttributes: [.font: font])
img.unlockFocus()
if let t = img.tiffRepresentation, let r = NSBitmapImageRep(data: t),
   let p = r.representation(using: .png, properties: [:]) { try? p.write(to: URL(fileURLWithPath: out)) }
SWIFT
    cat > "$ICON_DIR/set_icon.swift" <<'SWIFT' || exit 1
import AppKit
let img = NSImage(contentsOfFile: CommandLine.arguments[1])!
print(NSWorkspace.shared.setIcon(img, forFile: CommandLine.arguments[2], options: []) ? "icon ✓" : "icon FAILED")
SWIFT
    swift "$ICON_DIR/render_brain.swift" "$ICON_DIR/brain.png" || exit 1
    [ -s "$ICON_DIR/brain.png" ] || exit 1
    swift "$ICON_DIR/set_icon.swift" "$ICON_DIR/brain.png" "$HOME/Desktop/{{OS_NAME}}.app"
  ) || echo "ikon atlandı, varsayılan ikon kaldı"
  rm -rf -- "$ICON_DIR"
else
  echo "swift yok ya da geçici klasör açılamadı, ikon atlandı"
fi

touch "$HOME/Desktop/{{OS_NAME}}.app"
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$HOME/Desktop/{{OS_NAME}}.app" 2>/dev/null || true
```
