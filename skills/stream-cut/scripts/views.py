#!/usr/bin/env python3
"""views.py — анализ единой композитной записи: что на экране и когда.

Когда Zoom-запись — один общий MP4 (спикеры и демонстрация экрана перемешаны),
нужно понять, в какие моменты что показано. Скрипт:

  1. Снимает кадры каждые N секунд и собирает их в контакт-листы
     (по умолчанию 6×5 = 30 кадров, при шаге 6с это 3 минуты записи на лист)
     в edit/views/sheet_001.jpg ...
  2. Прогоняет детектор смены сцен ffmpeg -> scene_changes в manifest.
  3. Пишет edit/views/manifest.json с картой «лист -> таймкоды ячеек».

Дальше АГЕНТ смотрит листы (инструмент чтения изображений) и заполняет
edit/views/views.json — таймлайн видов:

  [{"start": 0.0, "end": 145.0, "view": "gallery", "note": "оба спикера"},
   {"start": 145.0, "end": 402.0, "view": "screen", "note": "демо продукта"},
   ...]

Значения view: solo (один спикер крупно), gallery (сетка), screen (демонстрация
экрана), screen_pip (экран + спикер углом), black/transition — техническое.
Ячейка (row, col) листа k соответствует времени start_s + (row*cols+col)*interval.

Использование:
    python views.py <видео> [--interval 6] [--cols 6] [--rows 5] [--out-dir edit/views]
"""
import argparse
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import duration_of, setup_io  # noqa: E402

PTS_RE = re.compile(r"pts_time:\s*([0-9.]+)")
SCORE_RE = re.compile(r"lavfi\.scene_score\s*=\s*([0-9.]+)")


def run_capture(cmd, label):
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").splitlines()[-10:])
        sys.exit(f"ffmpeg упал на «{label}»:\n{tail}")
    return proc.stderr or ""


def parse_scene_changes(stderr_text):
    """metadata=print печатает pts_time и scene_score РАЗНЫМИ строками.

    frame:748  pts:747000  pts_time:29.88
    lavfi.scene_score=0.416000

    Поэтому запоминаем последний pts_time и ждём следующую строку со score.
    """
    out, pending = [], None
    for line in stderr_text.splitlines():
        m = PTS_RE.search(line)
        if m:
            pending = float(m.group(1))
        s = SCORE_RE.search(line)
        if s and pending is not None:
            out.append({"t": round(pending, 2), "score": round(float(s.group(1)), 3)})
            pending = None
    return out


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--interval", type=float, default=6.0, help="шаг кадров, сек")
    ap.add_argument("--cols", type=int, default=6)
    ap.add_argument("--rows", type=int, default=5)
    ap.add_argument("--threshold", type=float, default=0.3, help="порог смены сцены")
    ap.add_argument("--out-dir", default=None,
                    help="по умолчанию <папка видео>/edit/views")
    args = ap.parse_args()

    video = os.path.abspath(args.video)
    if not os.path.exists(video):
        sys.exit(f"Файл не найден: {video}")
    out_dir = args.out_dir or os.path.join(os.path.dirname(video), "edit", "views")
    os.makedirs(out_dir, exist_ok=True)
    dur = duration_of(video)
    per_sheet = args.cols * args.rows
    sheet_s = per_sheet * args.interval

    for old in os.listdir(out_dir):  # чужие листы прошлого прогона путают карту
        if old.startswith("sheet_") and old.endswith(".jpg"):
            os.remove(os.path.join(out_dir, old))

    est = max(1, int(dur / sheet_s + 0.999))
    print(f"Длительность: {dur/60:.1f} мин, шаг {args.interval}с, "
          f"плитка {args.cols}x{args.rows} = {sheet_s/60:.1f} мин на лист")
    print(f"Ожидается листов: ~{est} (все нужно просмотреть)", flush=True)

    pattern = os.path.join(out_dir, "sheet_%03d.jpg")
    vf = f"fps=1/{args.interval},scale=320:180,tile={args.cols}x{args.rows}"
    run_capture(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                 "-i", video, "-vf", vf, "-q:v", "4", pattern], "контакт-листы")
    sheets = sorted(f for f in os.listdir(out_dir)
                    if f.startswith("sheet_") and f.endswith(".jpg"))

    err = run_capture(
        ["ffmpeg", "-hide_banner", "-i", video,
         "-vf", f"select='gt(scene,{args.threshold})',metadata=print",
         "-f", "null", "-"], "детектор сцен")
    scene_changes = parse_scene_changes(err)

    manifest = {
        "video": video, "duration_s": dur, "interval_s": args.interval,
        "cols": args.cols, "rows": args.rows, "per_sheet": per_sheet,
        "sheets": [
            {"file": s, "start_s": round(i * sheet_s, 2),
             "end_s": round(min((i + 1) * sheet_s, dur), 2),
             "cell_time": f"start_s + (row*{args.cols}+col)*{args.interval}, row/col с нуля"}
            for i, s in enumerate(sheets)
        ],
        "scene_changes": scene_changes,
        "next_step": "Агент: просмотри листы, заполни views.json "
                     "[{start,end,view,note}]. view: solo|gallery|screen|"
                     "screen_pip|black. Смены сцен из scene_changes — кандидаты "
                     "на границы видов."
    }
    mpath = os.path.join(out_dir, "manifest.json")
    with open(mpath, "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)

    print(f"Контакт-листов: {len(sheets)}")
    print(f"Смен сцен (score>{args.threshold}): {len(scene_changes)}")
    if scene_changes:
        head = ", ".join(f"{c['t']:.0f}с" for c in scene_changes[:8])
        print(f"  первые: {head}{' ...' if len(scene_changes) > 8 else ''}")
    print(f"Листы: {out_dir}")
    print("\nДальше: просмотри каждый лист, классифицируй ячейки "
          "(solo/gallery/screen/screen_pip) и запиши views.json — "
          "формат в manifest.json. Границы уточняй по scene_changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
