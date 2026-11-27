# PhotoCraft Selection & Patch Bridge

**Cyber-neon floating toolbar · exact-coordinate patch round-trip for comic translators**

A standalone Windows companion for [PhotoCraft](https://github.com/microsoft/photocraft).
Select a region on the canvas, copy the exact pixels to the clipboard (PNG + CF_DIB),
save them as PNG / JPG / WEBP, edit them in any web AI tool, then drop or paste the
result back. The bridge resizes it and places it at the original `[x, y, w, h]`
coordinates as a new layer. No API keys, no accounts, no network calls beyond the
local PhotoCraft control port.

```
   ┌──────────────────────────────────────────────────────────────┐
   │ ✂ PATCH BRIDGE   Selection 320x240 · [140, 90, 320, 240]     │
   │ [▧ preview] [Extract Selection] [PNG|JPG|WEBP] [Save] [Quick] │
   │ ☑ Auto-Copy  ☑ Extract Layer  ☑ Replace  ☐ Keep Aspect       │
   │ ⬇ Drop image here · Ctrl+V · click to browse                 │
   │ [Paste Image] [Undo] [Re-place] [Clear Slot]                 │
   └──────────────────────────────────────────────────────────────┘
        cyan ── violet ── magenta breathing neon border
```

## Features

- **Live selection tracking.** Polls `document.inspect` / `doc.inspect` for
  `selectionBounds`. Auto-copy on select is optional.
- **Lossless extraction.** `edit.copyMerged` honours the active selection; the
  exact pixels go straight to the Windows clipboard as registered PNG and
  `CF_DIB`, ready for `Ctrl+V` in a browser or AI chat.
- **Pinned slot memory.** Thumbnail, exact `[x, y, w, h]` and extracted layer id
  stay pinned until cleared or replaced.
- **Multi-format export.** `patch_{x}_{y}_{w}x{h}.{png|jpg|webp}` via Quick Save
  (Desktop/Downloads by default) or Save As... with a file dialog.
- **Native drag & drop.** `shell32.DragAcceptFiles` + a `WM_DROPFILES` hook on the
  toolbar HWND. Drop `.png`, `.jpg`, `.jpeg`, `.webp` straight from Explorer.
- **Layout-independent paste.** `Ctrl+V` uses physical keycode `VK_V = 86`, so it
  works on Persian and English keyboards. Also right-click → Paste Image and a
  dedicated button, all backed by `PIL.ImageGrab.grabclipboard()`.
- **Exact placement.** LANCZOS resize to the locked size (Exact Fit or Keep Aspect
  with transparent padding), `edit.paste`, real-bounds `layer.translate` to the
  locked origin, named `Replaced Patch (WxH)`. Optional removal of the temporary
  extracted layer, plus Undo / Re-place.
- **Cyber-neon UI.** Dark-obsidian borderless bar, animated cyan → violet →
  magenta border, expand/collapse to a compact `✂ Patch Bridge` pill, bilingual
  RTL-safe status badges, and `after_cancel` cleanup on exit.
- **Native launcher.** `install.bat` wraps `E:\PhotoCraft\photocraft.exe` so the
  toolbar starts with PhotoCraft and closes with it. Fully reversible.

## Requirements

- Windows 10/11
- Python 3.10+ (installer creates a private `.venv`)
- PhotoCraft installed at `E:\PhotoCraft`

## Install

```bat
cd E:\photocraft-selection-bridge
install.bat
```

The installer backs up `photocraft.exe` to `photocraft_original.exe`, renames the
original to `photocraft_core.exe`, installs dependencies, builds a console-less
launcher with PyInstaller, and puts it where the original executable was. Launch
PhotoCraft normally from then on. To undo: `uninstall.bat`.

### Run without installing

```bat
run.bat
```

Start PhotoCraft separately with its control server, using the token from
`config.json`:

```bat
cd E:\PhotoCraft
photocraft_core.exe --control 8765 --control-token <64-hex> ^
  --automation-read-root E:\photocraft-selection-bridge\.tmp ^
  --automation-write-root E:\photocraft-selection-bridge\.tmp
```

## Workflow

1. Make a rectangular selection in PhotoCraft. The bar expands and shows the
   bounds. Click **Extract Selection** (or enable **Auto-Copy on Select**).
2. The pixels are on your clipboard. Paste them into a browser AI tool, translate
   or edit, then save the result as PNG/JPG/WEBP. Optionally Quick Save the
   original patch first.
3. Drag the edited image onto the drop zone, press `Ctrl+V`, right-click →
   Paste Image, or click the drop zone to browse.
4. The bridge resizes it to the locked size and pastes it back at the exact
   `[x, y]` origin as `Replaced Patch (WxH)`. Use **Undo** or **Re-place** as
   needed.

## Configuration

`config.json` (git-ignored) holds the control token, port, save directory,
export format, and the four toggles. The launcher and toolbar share the token,
so they always agree. Environment overrides: `PHOTOCRAFT_HOST`,
`PHOTOCRAFT_PORT`, `PHOTOCRAFT_CONTROL_TOKEN`, `PATCH_SAVE_DIR`, `PATCH_FORMAT`,
`PATCH_AUTO_COPY`, `PATCH_CREATE_LAYER`, `PATCH_REPLACE_LAYER`, `PATCH_FIT_MODE`.

## Architecture

| File | Purpose |
| --- | --- |
| `photocraft_client.py` | JSON-RPC socket client: `document.inspect`, `edit.copyMerged`, `edit.paste`, `layer.translate`, `layer.rename` |
| `clipboard_image.py` | PNG-preferring clipboard read/write with PNG + CF_DIB on write |
| `patch_manager.py` | Selection locking, extraction, export, resizing, exact placement, slot history |
| `drop_zone.py` | Headless `WM_DROPFILES` parsing, image filtering, physical Ctrl+V keycode |
| `ui.py` | Neon floating toolbar, native drop hook, bilingual status, animations |
| `winwindow.py` | Win32 window tracking by process id + pure geometry |
| `rtl.py` | Persian/English status helpers (Tk handles BiDi itself) |
| `launcher.py` | Native wrapper starting core + toolbar |
| `install.bat` / `uninstall.bat` | One-time install and clean reversal |
| `mock_photocraft.py` | Mock control server for tests |
| `test_*.py` | Headless unit and integration tests |

### Protocol notes

- Line-delimited JSON-RPC: `{"id": n, "ok": true, "result": ...}`. The client
  accumulates bytes until a full newline, so large payloads are never parsed early.
- The desktop GUI answers `engine.execute` but no `doc.*` methods. State comes
  from `document.inspect`; pixels move through `edit.copyMerged` / `edit.paste`.
- `edit.paste` reports an offset of `[0, 0]` when a selection is active, so the
  client re-reads the layer's real bounds before calling `layer.translate`.
- Placement calls never retry, so a dropped socket cannot double-place.

## Testing

```bat
python -m unittest -v
```

Headless only: no Tk window is ever opened. The mock server speaks the real
protocol on localhost; clipboard, drop and placement are exercised with fakes.
`py_compile` is used to verify syntax.

## License

[MIT](LICENSE)
