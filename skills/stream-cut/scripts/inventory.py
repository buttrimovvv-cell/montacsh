#!/usr/bin/env python3
"""inventory.py — скан папки записи Zoom и классификация файлов по ролям.

Использование:
    python inventory.py "<папка_записи>" [--out edit/inventory.json]

Для каждого медиафайла берёт ffprobe-метаданные и предлагает роль:
  composite      — единая запись (Zoom сам свёл спикеров и экран)
  composite_part — часть такой записи (zoom_0/zoom_1..., склеиваются подряд)
  screen         — запись экрана
  speaker        — камера спикера
  audio          — только аудио (общая дорожка или дорожка участника)
  transcript     — VTT/SRT от Zoom
Роли ПРЕДЛОЖЕННЫЕ. Агент обязан показать таблицу пользователю и записать
подтверждённые роли обратно в inventory.json (поле role + speaker name).
Таблица дублируется в edit/inventory.md — её удобно показать как есть.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import ffprobe_json, human_dur, setup_io  # noqa: E402

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac"}
TEXT_EXT = {".vtt", ".srt"}
PART_RE = re.compile(r"^(?P<stem>.*?)[_-]?(?P<n>\d+)$")


def guess_role(path, meta):
    name = os.path.basename(path).lower()
    ext = os.path.splitext(path)[1].lower()
    if ext in TEXT_EXT:
        return "transcript", "текстовый транскрипт/субтитры"
    if ext in AUDIO_EXT:
        m = re.search(r"audio_only[_ ]?(.*?)\.\w+$", name)
        if m and m.group(1):
            return "audio", f"отдельная аудиодорожка участника «{m.group(1)}»"
        return "audio", "общая аудиодорожка"
    vids = [s for s in meta.get("streams", []) if s.get("codec_type") == "video"]
    if not vids:
        return "unknown", "видеопоток не найден"
    v = vids[0]
    w, h = v.get("width", 0), v.get("height", 0)
    try:
        num, den = (v.get("avg_frame_rate") or "0/1").split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except Exception:  # noqa: BLE001
        fps = 0.0
    if re.search(r"screen|share|экран", name):
        return "screen", "имя файла указывает на запись экрана"
    if w >= 1280 and 0 < fps <= 12:
        return "screen", f"низкий fps ({fps:.0f}) при {w}x{h} — типично для демонстрации экрана"
    return "speaker", f"{w}x{h}@{fps:.0f}fps — похоже на камеру"


def _recorded_at(path, meta):
    """Когда файл появился: creation_time из метаданных, иначе mtime."""
    tag = (meta.get("format", {}).get("tags", {}) or {}).get("creation_time")
    if tag:
        try:
            from datetime import datetime
            return datetime.fromisoformat(tag.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def detect_parts(files):
    """Zoom режет длинные записи на zoom_0/zoom_1/... — это ОДНА запись.

    Одинаковый формат и имя-серия — только половина признака: у облачной
    записи две камеры тоже бывают одного формата. Решает время: части пишутся
    ПОСЛЕДОВАТЕЛЬНО, поэтому их отметки времени разъезжаются примерно на
    длительность части, а две одновременные камеры закрываются вместе.

    Возвращает (части, ambiguous): ambiguous=True — похоже на части, но время
    не подтверждает; тогда роли не трогаем, а агент спрашивает пользователя.
    """
    vids = [f for f in files if f["role"] in ("speaker", "screen", "composite")]
    if len(vids) < 2:
        return [], False
    groups = {}
    for f in vids:
        stem = os.path.splitext(f["file"])[0]
        m = PART_RE.match(stem)
        if not m:
            continue
        key = (m.group("stem"), f.get("width"), f.get("height"), round(f.get("fps") or 0))
        groups.setdefault(key, []).append((int(m.group("n")), f))
    for key, items in groups.items():
        if len(items) < 2 or any(k is None for k in key[1:3]):
            continue
        ordered = [f for _, f in sorted(items)]
        stamps = [f.get("recorded_at") or 0.0 for f in ordered]
        shortest = min(f.get("duration_s") or 0.0 for f in ordered)
        deltas = [abs(b - a) for a, b in zip(stamps, stamps[1:])]
        sequential = shortest > 0 and all(d >= shortest * 0.5 for d in deltas)
        return ordered, not sequential
    return [], False


def human_size(n):
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.0f} ГБ"


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--out", default=None,
                    help="путь inventory.json (по умолчанию <папка>/edit/inventory.json)")
    args = ap.parse_args()

    folder = os.path.abspath(args.folder)
    if not os.path.isdir(folder):
        sys.exit(f"Папка не найдена: {folder}")
    out_path = args.out or os.path.join(folder, "edit", "inventory.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    files = []
    for entry in sorted(os.listdir(folder)):
        p = os.path.join(folder, entry)
        if not os.path.isfile(p):
            continue
        ext = os.path.splitext(entry)[1].lower()
        if ext not in VIDEO_EXT | AUDIO_EXT | TEXT_EXT:
            continue
        item = {"file": entry, "path": p, "size": os.path.getsize(p)}
        meta = {}
        if ext in VIDEO_EXT | AUDIO_EXT:
            meta = ffprobe_json(p)
            item["duration_s"] = float(meta.get("format", {}).get("duration", 0) or 0)
            streams = meta.get("streams", [])
            item["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
            vids = [s for s in streams if s.get("codec_type") == "video"]
            if vids:
                item["width"], item["height"] = vids[0].get("width"), vids[0].get("height")
                try:
                    num, den = (vids[0].get("avg_frame_rate") or "0/1").split("/")
                    item["fps"] = float(num) / float(den) if float(den) else 0.0
                except Exception:  # noqa: BLE001
                    item["fps"] = 0.0
            item["recorded_at"] = _recorded_at(p, meta)
        role, why = guess_role(p, meta if meta else item)
        item.update({"role": role, "why": why, "speaker": None})
        files.append(item)

    # Пост-проход 1: единственное видео на всю запись -> композитный режим.
    videos = [f for f in files if f["role"] in ("speaker", "screen")]
    if len(videos) == 1:
        videos[0]["role"] = "composite"
        videos[0]["why"] = ("единственное видео — общая композитная запись "
                            "(спикеры и экран перемешаны Zoom); исходная "
                            f"оценка: {videos[0]['why']}")

    # Пост-проход 2: zoom_0/zoom_1... одинакового формата — части одной записи.
    parts, ambiguous = detect_parts(files)
    offset = 0.0
    ambiguous_files = []
    if parts and ambiguous:
        ambiguous_files = [f["file"] for f in parts]
        for f in parts:
            f["why"] += ("; ВНИМАНИЕ: имя-серия и одинаковый формат — возможно, "
                         "это части одной записи, а не разные камеры. Спроси "
                         "пользователя")
        parts = []
    elif parts:
        for i, f in enumerate(parts):
            f["role"] = "composite_part"
            f["part_index"] = i
            f["offset_s"] = round(offset, 3)
            f["why"] = (f"часть {i} единой записи (одинаковый формат, имя-серия); "
                        f"смещение в общем таймлайне {offset:.1f}с")
            offset += f.get("duration_s", 0.0)

    composite = any(f["role"] in ("composite", "composite_part") for f in files)
    inv = {"folder": folder, "confirmed": False, "composite": composite,
           "ambiguous_parts": ambiguous_files or None,
           "total_source_s": round(offset, 3) if parts else None, "files": files}
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(inv, fh, ensure_ascii=False, indent=2)

    header = f"{'Файл':<40} {'Роль':<15} {'Длит.':<9} {'Размер':<8} Причина"
    rows = [f"{f['file'][:39]:<40} {f['role']:<15} "
            f"{human_dur(f.get('duration_s', 0)):<9} "
            f"{human_size(f['size']):<8} {f['why']}" for f in files]
    print(f"Найдено файлов: {len(files)}\n")
    print(header)
    print("-" * 110)
    print("\n".join(rows))

    md = os.path.join(os.path.dirname(out_path), "inventory.md")
    with open(md, "w", encoding="utf-8") as fh:
        fh.write("| Файл | Роль | Длительность | Размер | Почему так решил |\n")
        fh.write("|---|---|---|---|---|\n")
        for f in files:
            fh.write(f"| `{f['file']}` | {f['role']} | {human_dur(f.get('duration_s', 0))} "
                     f"| {human_size(f['size'])} | {f['why']} |\n")

    print(f"\ninventory.json: {out_path}")
    print(f"таблица для показа: {md}")
    if parts:
        print(f"\nЗапись нарезана Zoom на {len(parts)} части — это ОДИН эфир. "
              "Склей их до анализа:")
        lst = os.path.join(os.path.dirname(out_path), "parts.txt")
        with open(lst, "w", encoding="utf-8") as fh:
            for f in parts:
                fh.write("file '{}'\n".format(f["path"].replace("\\", "/")))
        print(f"  ffmpeg -f concat -safe 0 -i \"{lst}\" -c copy "
              f"\"{os.path.join(os.path.dirname(out_path), 'source_full.mp4')}\"")
        print("  (или веди offset_s из inventory.json при пересчёте таймкодов)")
    if ambiguous_files:
        print(f"\nНЕОДНОЗНАЧНО: {', '.join(ambiguous_files)} — одинаковый формат и "
              "имена-серия. Это части одной записи или разные камеры? "
              "СПРОСИ пользователя, от этого зависит вся ветка пайплайна.")
    print("\nПОКАЖИ таблицу пользователю. После подтверждения: проставь в JSON")
    print("поля role/speaker, выстави \"confirmed\": true.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
