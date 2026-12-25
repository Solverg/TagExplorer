"""Exercise the embedded Tauri frontend, native index and media worker on a disposable profile."""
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
        (profile / "range.txt").write_text("selection", encoding="utf-8")
        env = dict(os.environ, USERPROFILE=str(profile), APPDATA=str(profile / "AppData/Roaming"),
                   LOCALAPPDATA=str(profile / "AppData/Local"), WEBVIEW2_USER_DATA_FOLDER=str(Path(tmp) / "wv2"))
        subprocess.run([str(executable), "--ui-smoke"], env=env, check=True, cwd=executable.parent, timeout=120)
        print("WebView2, GlassKit, panel layout, search, thumbnails, grouped selection, sorter, quick undo, tag editor and viewer passed.")


if __name__ == "__main__":
    main()
