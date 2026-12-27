"""Exercise the embedded Tauri frontend, native index and media worker on a disposable profile."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def main():
    executable = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "build/installer/app/TagExplorer.exe"
    with TemporaryDirectory(prefix="TagExplorer UI ", ignore_cleanup_errors=True) as tmp:
        profile = Path(tmp) / "Профиль"
        profile.mkdir()
        shutil.copyfile(ROOT / "web/vendor/glasskit/mountain-lake.webp", profile / "Тест [Фото].webp")
        shutil.copyfile(ROOT / "app-icon.png", profile / "Значок.png")
        # Keep the plain image before the text file in the untagged queue.
        (profile / "Ярлык.txt").write_text("selection", encoding="utf-8")
        (profile / ".tagexplorer.json").write_text(json.dumps({
            "version": 1, "items": {"Ярлык.txt": {"kind": "file", "tags": ["Тест"]},
                                    "Прежнее имя.png": {"kind": "file", "tags": ["Архив"]}},
        }, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, USERPROFILE=str(profile), APPDATA=str(profile / "AppData/Roaming"),
                   LOCALAPPDATA=str(profile / "AppData/Local"), WEBVIEW2_USER_DATA_FOLDER=str(Path(tmp) / "wv2"))
        originals = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in profile.iterdir()}
        subprocess.run([str(executable), "--ui-smoke"], env=env, check=True, cwd=executable.parent, timeout=120)
        for path, expected in originals.items():
            if (path.read_bytes(), path.stat().st_mtime_ns) != expected:
                raise AssertionError(f"Read-only UI checks changed {path.name}")
        print("WebView2, GlassKit, panels, search, thumbnails, grouped selection, sorter, "
              "undo/redo, sequential tagging, draft review, tag editor, viewer, storage switching, metadata recovery, "
              "migration preview and interrupted migration dialogs passed.")


if __name__ == "__main__":
    main()
