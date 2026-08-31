#!/usr/bin/env python3
"""pack_skill.py — собрать dist/stream-cut.skill (zip-пакет скила).

    python tools/pack_skill.py

Нужен тем, кто ставит скил не плагином, а файлом .skill (Claude Desktop/Cowork)
или просто хочет отдать один архив. В git пакет не коммитим — dist/ в .gitignore.
"""
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "skills", "stream-cut")
OUT = os.path.join(ROOT, "dist", "stream-cut.skill")
SKIP_DIRS = {"__pycache__"}
SKIP_FILES = {"config.json"}  # локальная настройка железа — не для раздачи


def main():
    if not os.path.isdir(SRC):
        sys.exit(f"Нет папки скила: {SRC}")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    n = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(SRC):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in sorted(files):
                if f in SKIP_FILES or f.endswith(".pyc"):
                    continue
                full = os.path.join(root, f)
                z.write(full, os.path.relpath(full, SRC))
                n += 1
    print(f"{OUT}: {n} файлов, {os.path.getsize(OUT)/1024:.0f} КБ")
    return 0


if __name__ == "__main__":
    sys.exit(main())
