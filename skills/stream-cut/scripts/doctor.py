#!/usr/bin/env python3
"""doctor.py — проверка железа и окружения, выбор Whisper-бэкенда.

Использование:
    python doctor.py                      # config.json рядом со скриптами
    python doctor.py --folder "<запись>"  # ещё и в <запись>/edit/config.json

Запускается один раз перед первым монтажом. Ничего не устанавливает сам —
печатает готовые команды, агент спрашивает разрешение у пользователя.

Логика выбора:
  NVIDIA GPU (CUDA)        -> faster-whisper, device=cuda, модель по VRAM
  Apple Silicon (arm64)    -> whisper.cpp (Core ML/Metal)
  Остальное (CPU)          -> faster-whisper, device=cpu int8

CUDA считается рабочей, только если реально грузятся cuBLAS И cuDNN:
faster-whisper импортируется без них, а падает на первой транскрибации.
"""
import argparse
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import add_nvidia_dll_dirs, setup_io  # noqa: E402
from make_slide import find_browser  # noqa: E402
from slides import find_deckcraft  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")

# Скорость расшифровки 2 часов аудио — грубая оценка для прогноза в конце.
SPEED_HINT = {  # (backend, device, model) -> минут на 2 часа аудио
    ("faster-whisper", "cuda", "large-v3"): 12,
    ("faster-whisper", "cuda", "large-v3-turbo"): 6,
    ("faster-whisper", "cuda", "small"): 4,
    ("faster-whisper", "cpu", "large-v3-turbo"): 70,
    ("faster-whisper", "cpu", "small"): 40,
    ("faster-whisper", "cpu", "base"): 25,
    ("whispercpp", "metal", "large-v3-turbo"): 25,
    ("whispercpp", "metal", "small"): 15,
}


def total_ram_gb():
    """RAM в ГБ без внешних зависимостей."""
    try:
        if sys.platform == "win32":
            class MEMSTAT(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            st = MEMSTAT()
            st.dwLength = ctypes.sizeof(MEMSTAT)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return st.ullTotalPhys / 2**30
        if sys.platform == "darwin":
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True)
            return int(out.strip()) / 2**30
        with open("/proc/meminfo", encoding="utf-8") as fh:
            return int(fh.readline().split()[1]) / 2**20
    except Exception:  # noqa: BLE001
        return None


def nvidia_gpu():
    """(name, vram_gb) первой NVIDIA-карты или None.

    Основной путь — nvidia-smi. Но NVML иногда падает («Failed to initialize»),
    хотя CUDA работает: тогда fallback через ctranslate2. Имя/VRAM тогда
    неизвестны — возвращаем vram=0.0, выбор модели это учитывает.
    """
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            out = subprocess.check_output(
                [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                text=True, timeout=15)
            name, mib = out.strip().splitlines()[0].split(",")
            return name.strip(), float(mib) / 1024
        except Exception:  # noqa: BLE001
            pass  # NVML сломан — пробуем CUDA напрямую
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return "NVIDIA (CUDA, NVML недоступен)", 0.0
    except Exception:  # noqa: BLE001
        pass
    return None


def have(cmd):
    return shutil.which(cmd) is not None


def have_module(name):
    try:
        __import__(name)
        return True
    except Exception:  # noqa: BLE001 — важен факт «не импортируется»
        return False


def _first_loadable(names):
    for lib in names:
        try:
            ctypes.CDLL(lib)
            return lib
        except OSError:
            continue
    return None


def cuda_libs():
    """{'cublas': имя|None, 'cudnn': имя|None} — что реально грузится.

    Проверяем обе библиотеки: faster-whisper нужен и cuBLAS, и cuDNN, а падает
    он только в момент первой транскрибации («Library cublas64_12.dll is not
    found» / «cudnn_ops64_9.dll»). Сначала добавляем в поиск папки pip-пакетов
    nvidia-* — иначе на Windows они не видны.
    """
    add_nvidia_dll_dirs()
    return {
        "cublas": _first_loadable((
            "cublas64_12.dll", "cublas64_13.dll", "cublas64_11.dll",
            "libcublas.so.12", "libcublas.so.13", "libcublas.so.11")),
        "cudnn": _first_loadable((
            "cudnn_ops64_9.dll", "cudnn64_9.dll", "cudnn64_8.dll",
            "libcudnn.so.9", "libcudnn.so.8")),
    }


def cuda_compute_type(vram):
    """float16 там, где он реально поддерживается, иначе int8.

    Pascal (GTX 10xx) float16 не умеет — ctranslate2 молча падает в float32
    и вылезает за 4 ГБ VRAM. Спрашиваем у самой ctranslate2.
    """
    try:
        import ctranslate2
        supported = ctranslate2.get_supported_compute_types("cuda")
        if "float16" in supported and (vram == 0.0 or vram >= 5):
            return "float16"
        if "int8_float16" in supported:
            return "int8_float16"
    except Exception:  # noqa: BLE001
        pass
    return "int8"


def choose_whisper(gpu, ram):
    """(backend, model, device, compute_type, install_hint).

    large-v3-turbo — рабочая лошадка: 4 слоя декодера вместо 24, поэтому в
    разы быстрее medium при сопоставимой памяти и лучшем качестве на русском.
    medium в таблице нет намеренно: он проигрывает turbo по обоим параметрам.
    """
    if gpu:
        name, vram = gpu
        if vram >= 9:
            model = "large-v3"
        elif vram >= 4 or vram == 0.0:
            model = "large-v3-turbo"
        else:
            model = "small"
        compute = cuda_compute_type(vram)
        vram_s = "неизвестен" if vram == 0.0 else f"{vram:.0f} ГБ"
        return ("faster-whisper", model, "cuda", compute,
                f"pip install faster-whisper   # GPU {name}, VRAM {vram_s} -> {model} {compute}")
    if sys.platform == "darwin" and platform.machine() == "arm64":
        model = "large-v3-turbo" if (ram or 0) >= 8 else "small"
        return ("whispercpp", model, "metal", None,
                f"brew install whisper-cpp && whisper-cpp-download-model ggml-{model}"
                f"   # Apple Silicon, RAM {ram or 0:.0f} ГБ -> {model}")
    if (ram or 0) >= 10:
        model = "large-v3-turbo"
    elif (ram or 0) >= 6:
        model = "small"
    else:
        model = "base"
    return ("faster-whisper", model, "cpu", "int8",
            f"pip install faster-whisper   # CPU, RAM {ram:.0f} ГБ -> {model}"
            if ram else "pip install faster-whisper")


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", default=None,
                    help="папка записи: положить копию config.json в <папка>/edit")
    args = ap.parse_args()

    print("=== stream-cut doctor ===\n")
    sysinfo = {"os": f"{platform.system()} {platform.release()}",
               "arch": platform.machine(), "python": platform.python_version()}
    ram = total_ram_gb()
    gpu = nvidia_gpu()
    print(f"Система : {sysinfo['os']} ({sysinfo['arch']}), Python {sysinfo['python']}")
    print(f"RAM     : {ram:.1f} ГБ" if ram else "RAM     : не определена")
    print(f"GPU     : {gpu[0]}, VRAM {gpu[1]:.0f} ГБ" if gpu else "GPU     : NVIDIA не найдена")

    backend, model, device, compute, install = choose_whisper(gpu, ram)
    libs = {}
    if device == "cuda":
        libs = cuda_libs()
        missing = [k for k, v in libs.items() if not v]
        if missing:
            print(f"\nВНИМАНИЕ: CUDA-рантайм неполный, не грузится: {', '.join(missing)}.")
            print("faster-whisper импортируется, но упадёт на первой транскрибации. Варианты:")
            print("  1) pip install nvidia-cublas-cu12 nvidia-cudnn-cu12")
            print("     (transcribe.py сам подхватит их DLL, PATH править не нужно)")
            print("  2) поставить CUDA 12 Toolkit + cuDNN 9 и добавить их bin в PATH")
            print("Пока переключаю config.json на CPU; после установки перезапусти doctor.py.")
            backend, model, device, compute, install = choose_whisper(None, ram)
        else:
            print(f"\nCUDA-рантайм на месте: {libs['cublas']}, {libs['cudnn']}")

    print(f"\nВыбор Whisper: backend={backend}, модель={model}, device={device}"
          + (f", compute={compute}" if compute else ""))

    checks, todo, optional = {}, [], []
    checks["ffmpeg"] = have("ffmpeg")
    checks["ffprobe"] = have("ffprobe")
    checks["pillow"] = have_module("PIL")  # плашки и «карточные» раскладки
    checks["chromium"] = bool(find_browser())  # запасной рендер слайдов
    checks["deckcraft"] = bool(find_deckcraft()) and have("node")  # слайды эфира
    if backend == "faster-whisper":
        checks["faster-whisper"] = have_module("faster_whisper")
    else:
        checks["whisper-cli"] = have("whisper-cli") or have("whisper-cpp") or have("main")

    print("\nПроверки:")
    for k, ok in checks.items():
        print(f"  {'OK ' if ok else 'НЕТ'} {k}")

    if not checks["ffmpeg"] or not checks["ffprobe"]:
        hint = {"Windows": "winget install Gyan.FFmpeg",
                "Darwin": "brew install ffmpeg"}.get(
                    platform.system(), "apt install ffmpeg  # или пакетный менеджер дистрибутива")
        todo.append(f"ffmpeg/ffprobe: {hint}")
    if not checks["pillow"]:
        todo.append("Pillow (плашки callouts.py и раскладки frame_*): pip install pillow")
    if not checks["chromium"]:
        todo.append("браузер на движке Chromium (Chrome/Edge/Chromium) — им "
                    "рендерятся слайды; обычно уже стоит в системе")
    if not checks["deckcraft"]:
        optional.append(
            "DeckCraft — фирменные слайды эфира (нужен Node 18+):\n"
            "      claude plugin marketplace add buttrimovvv-cell/pressent_caude\n"
            "      claude plugin install deckcraft@deckcraft\n"
            "      без него слайды соберутся запасным рендером")
    if backend == "faster-whisper" and not checks.get("faster-whisper"):
        todo.append(f"faster-whisper: {install}")
    if backend == "whispercpp" and not checks.get("whisper-cli"):
        todo.append(f"whisper.cpp: {install}")
        todo.append("либо, если возиться с whisper.cpp не хочется: "
                    "pip install faster-whisper и поправь в config.json "
                    '"backend": "faster-whisper", "device": "cpu", '
                    '"compute_type": "int8" — медленнее Metal в 2–3 раза, '
                    "но ставится одной командой")

    config = {
        "whisper": {"backend": backend, "model": model,
                    "device": device, "compute_type": compute},
        "language": "ru",
        "hardware": {"ram_gb": ram, "gpu": gpu[0] if gpu else None,
                     "vram_gb": gpu[1] if gpu else None, "arch": platform.machine(),
                     "cuda_libs": libs or None},
        "tools": checks,
    }
    targets = [CONFIG_PATH]
    if args.folder:
        edit = os.path.join(os.path.abspath(args.folder), "edit")
        os.makedirs(edit, exist_ok=True)
        targets.append(os.path.join(edit, "config.json"))
    for t in targets:
        with open(t, "w", encoding="utf-8") as fh:
            json.dump(config, fh, ensure_ascii=False, indent=2)
        print(f"\nconfig.json записан: {t}")

    minutes = SPEED_HINT.get((backend, device, model))
    if minutes:
        print(f"\nПрогноз: 2 часа аудио ≈ {minutes} мин расшифровки "
              f"({model} на {device}).")
    if device == "cpu" and gpu:
        print("Это CPU-режим при живой видеокарте — почини CUDA-рантайм выше, "
              "и станет в 10 раз быстрее.")

    if todo:
        print("\nНужно доустановить (СПРОСИ разрешение у пользователя, потом выполни):")
        for t in todo:
            print(f"  - {t}")
        return 1
    print("\nВсё на месте, можно монтировать.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
