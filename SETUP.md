# Eski V2 kurulumu

Yeni kurulum için [üç adımı](README.md#kurulum) izle. Elinde bir kasa varsa (eski doktorun B modu dahil) [V3'e geçişi](docs/v3/MIGRATION.md) oku. Aşağıdaki kopyalama adımını mevcut kasada kullanma.

Bu bölüm yalnız V2 isteyenler içindir. [Windows](docs/SETUP-WINDOWS-V2.md) ayrı kurulur. macOS, Linux veya WSL'de Git deposunun kökünden Bash kullan. Python 3 ve oturum açılmış Claude Code ya da Antigravity gerekir. V2, `geçmiş import` ile alınan metinler dahil günlükleri derlerken Claude veya Antigravity modeline gönderir ve hesabın kotasını kullanır. Önce onay al.

## PHASE 2: Place the vault

Yeni ve henüz var olmayan bir klasör seç. `{{VAULT_PATH}}` yerine onaylanan tam yolu kabuk için güvenli biçimde yaz. Hata olursa dur.

```bash
set -e
mkdir -p "$(dirname "{{VAULT_PATH}}")"
mkdir "{{VAULT_PATH}}"
cp -R ./template/.claude ./template/.gitignore ./template/.beyin-version ./template/* "{{VAULT_PATH}}/"
find "{{VAULT_PATH}}/.claude/hooks" -maxdepth 1 -type f -name "*.sh" -exec chmod +x {} +
find "{{VAULT_PATH}}/.claude/hooks" -maxdepth 1 -type f -name "*.sh" -exec bash -n {} \; \
  && echo "KANCA SOZDIZIMI: tamam"
mkdir -p "{{VAULT_PATH}}/.agents" "{{VAULT_PATH}}/.codex"
ln -s "CLAUDE.md" "{{VAULT_PATH}}/AGENTS.md"
ln -s "../.claude/skills" "{{VAULT_PATH}}/.agents/skills"
ln -s "../.claude/hooks" "{{VAULT_PATH}}/.codex/hooks"
python3 "{{VAULT_PATH}}/.claude/scripts/render_codex_hooks.py" \
  --vault "{{VAULT_PATH}}" --platform posix
python3 "{{VAULT_PATH}}/.claude/scripts/render_antigravity_hooks.py" \
  --vault "{{VAULT_PATH}}" --platform posix
```

Yeni kasanın Markdown dosyalarında `{{OS_NAME}}` yerine kasa adını, `{{USER_NAME}}` ve `{{USER_BIO}}` yerine kullanıcının adını ve kısa tanıtımını, `{{COMPANION}}` yerine ortağın adını, `{{TODAY}}` yerine bugünün tarihini yaz. Obsidian'ın `{{date:YYYY-MM-DD}}` alanını koru.

```bash
cd "{{VAULT_PATH}}"
ls -l AGENTS.md .agents/skills .codex/hooks
python3 -m json.tool .codex/hooks.json >/dev/null && echo "Codex kancaları ✓"
python3 -m json.tool .agents/hooks.json >/dev/null && echo "Antigravity kancaları ✓"
ls -d daily knowledge/concepts knowledge/connections
cat .beyin-version
```

Sürüm `2.3.0` olmalı. Kasayı uygulamada aç ve `beyin doktor` iste. Codex'te kancaları `/hooks` ekranından incele.

## PHASE 5: Desktop launcher (brain icon 🧠)

İsteğe bağlı. Önce klasörü Obsidian'da aç. `{{OS_NAME}}` için yalnız harf ve rakamlardan oluşan kasa adını yaz. Aynı adlı kısayol varsa bu adımı atla.

```bash
if [ "$(uname -s)" = "Darwin" ]; then
  # 1) launcher applet
  osacompile -o "$HOME/Desktop/{{OS_NAME}}.app" \
    -e 'do shell script "open \"obsidian://open?vault={{OS_NAME}}\""'

  # 2) render 🧠 to PNG and 3) set it as the app icon (Swift + AppKit, present on every Mac with
  #    Command Line Tools). Everything goes into a fresh private folder from mktemp -d, never a
  #    fixed name in a shared temp folder. Any failed step skips the icon; the launcher still works.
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
      # set_icon writes the custom Icon resource, overriding the default applet icon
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

  # 4) refresh Finder
  touch "$HOME/Desktop/{{OS_NAME}}.app"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister \
    -f "$HOME/Desktop/{{OS_NAME}}.app" 2>/dev/null || true
  [ -d "$HOME/Desktop/{{OS_NAME}}.app" ] && echo "BASLATICI: macOS .app hazır" || echo "BASLATICI: kurulamadı"
else
  # Linux: XDG desktop entry. No osacompile, no AppKit, no .app bundle.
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
  command -v update-desktop-database >/dev/null 2>&1 \
    && update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
  [ -f "$HOME/.local/share/applications/{{OS_NAME}}.desktop" ] \
    && echo "BASLATICI: Linux .desktop yazıldı (gerçek bir Linux masaüstünde doğrulanmadı)" \
    || echo "BASLATICI: kurulamadı"
fi
```
