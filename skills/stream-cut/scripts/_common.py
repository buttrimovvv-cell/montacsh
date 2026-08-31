#!/usr/bin/env python3
"""_common.py — общие мелочи для скриптов stream-cut.

Вывод в UTF-8 (иначе на Windows кириллица приходит мохабрами), обёртки над
ffprobe, поиск config.json и разбор путей относительно файла EDL.
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def setup_io():
    """Кириллица в stdout/stderr на любой консоли (Windows cp866/cp1251)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 — на экзотических потоках просто молчим
            pass


def ffprobe_json(path, *extra):
    """ffprobe -show_format -show_streams в dict; {} при любой ошибке."""
    cmd = ["ffprobe", "-v", "quiet", "-print_format", "json",
           "-show_format", "-show_streams", *extra, path]
    try:
        out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL,
                                      timeout=120)
        return json.loads(out)
    except FileNotFoundError:
        sys.exit("ffprobe не найден. Сначала: python scripts/doctor.py")
    except Exception:  # noqa: BLE001
        return {}


def streams(path, kind=None):
    st = ffprobe_json(path).get("streams", [])
    return [s for s in st if kind is None or s.get("codec_type") == kind]


def has_audio(path):
    return bool(streams(path, "audio"))


def video_size(path):
    v = streams(path, "video")
    if not v:
        return None
    return int(v[0].get("width") or 0), int(v[0].get("height") or 0)


def duration_of(path):
    d = ffprobe_json(path).get("format", {}).get("duration")
    try:
        return float(d)
    except (TypeError, ValueError):
        return 0.0


def fps_of(path, default=30.0):
    v = streams(path, "video")
    if not v:
        return default
    raw = v[0].get("avg_frame_rate") or v[0].get("r_frame_rate") or "0/1"
    try:
        num, den = raw.split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    return fps or default


def resolve(base_dir, path):
    """Путь из EDL: абсолютный — как есть, относительный — от папки EDL."""
    if not path:
        return path
    return path if os.path.isabs(path) else os.path.normpath(
        os.path.join(base_dir, path))


def find_config(start_dir=None):
    """config.json: сначала <папка>/edit, затем вверх по дереву, затем scripts/.

    Позволяет держать настройку железа рядом с записью (как в SKILL.md),
    но не ломает старый вариант «рядом со скриптами».
    """
    cands = []
    d = os.path.abspath(start_dir or os.getcwd())
    for _ in range(4):
        cands += [os.path.join(d, "edit", "config.json"),
                  os.path.join(d, "config.json")]
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    cands.append(os.path.join(HERE, "config.json"))
    for c in cands:
        if os.path.exists(c):
            return c
    return None


def load_config(start_dir=None):
    path = find_config(start_dir)
    if not path:
        sys.exit("config.json не найден. Сначала: python scripts/doctor.py "
                 "(можно с --folder <папка_записи>)")
    with open(path, encoding="utf-8") as fh:
        cfg = json.load(fh)
    cfg["_path"] = path
    return cfg


def human_dur(sec):
    sec = int(float(sec or 0))
    return f"{sec // 3600}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


def hhmmss(sec):
    """Таймкод для chapters.txt: h:mm:ss или m:ss для роликов < часа."""
    sec = int(round(float(sec or 0)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def add_nvidia_dll_dirs():
    """Windows: положить в поиск DLL папки pip-пакетов nvidia-*.

    `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` кладёт DLL в
    site-packages/nvidia/*/bin, которых нет в PATH — и faster-whisper падает
    на первой транскрибации, хотя всё «установлено». torch делает то же самое
    у себя в __init__; ctranslate2 — нет.
    """
    if os.name != "nt":
        return []
    added = []
    try:
        import site
        roots = list(site.getsitepackages())
        if hasattr(site, "getusersitepackages"):
            roots.append(site.getusersitepackages())
    except Exception:  # noqa: BLE001
        roots = []
    for root in roots:
        nv = os.path.join(root, "nvidia")
        if not os.path.isdir(nv):
            continue
        for pkg in sorted(os.listdir(nv)):
            for sub in ("bin", "lib"):
                d = os.path.join(nv, pkg, sub)
                if os.path.isdir(d):
                    try:
                        os.add_dll_directory(d)
                        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                        added.append(d)
                    except OSError:
                        pass
    return added
