#!/usr/bin/env python3
"""render.py — EDL → готовое видео.

Использование:
    python render.py edit/edl.json -o edit/final.mp4
    python render.py edit/edl.json -o edit/final.mp4 --crf 20      # файл поменьше
    python render.py edit/edl.json -o edit/preview.mp4 --preview   # опц., 720p

Порядок (Hard Rules 2–4, 9):
  1. Каждый сегмент: extract -ss/-to -> раскладка -> грейд -> afade 30мс
     -> промежуточный mp4 (единые кодек/размер/fps).
  2. concat -c copy (без перекодирования).
  3. loudnorm ОДИН раз на весь фильм (-16 LUFS, TP -1.5, LRA 11), два прохода:
     первый мерит, второй применяет — иначе громкость «плывёт» по фильму.
     Аудио выходит 48 кГц AAC (loudnorm сам работает на 192 кГц).
  4. Субтитры вжарляются ПОСЛЕДНИМИ и только если в EDL "burn_subtitles": true
     (по умолчанию нет — YouTube берёт SRT отдельно).

Кэш сегментов: имя = seg_<индекс>_<хэш>.mp4, где хэш считается от содержимого
сегмента, путей и mtime источников, холста, crf/preset/fps и версии
build_layout.py. Меняешь что угодно — кэш промахивается сам, `--only` не нужен.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import (fps_of, has_audio, resolve, setup_io, video_size)  # noqa: E402
from build_layout import (FRAME_MODES, MODES, VIDEO_INPUTS, WITH_SLIDE,  # noqa: E402
                          frame_assets, video_chain)

GRADES = {
    "none": None,
    # Лёгкая рука под веб-камеры Zoom: чуть сочнее, чуть контрастнее.
    "webcam_pop": "eq=saturation=1.12:contrast=1.06:brightness=0.015",
    # Заметный апгрейд веб-камер: сочность + контраст + лёгкий шарпенинг.
    "webcam_pro": "eq=saturation=1.18:contrast=1.10:brightness=0.02,unsharp=5:5:0.5:5:5:0.0",
    # Для экранов/слайдов: без перенасыщения, только чёткость текста.
    "clarity": "eq=contrast=1.03,unsharp=5:5:0.3:5:5:0.0",
    # Тёплый телесный тон для холодного света.
    "warm_skin": "eq=saturation=1.10:contrast=1.05,colorbalance=rs=0.03:gs=0.01:bs=-0.03:rm=0.02:bm=-0.02",
    # Холодный «студийный» для жёлтых ламп.
    "cool_clean": "eq=saturation=1.08:contrast=1.07:gamma=1.02,colorbalance=bs=0.02:bm=0.01",
}

FULL = (1920, 1080)
PREVIEW = (1280, 720)
FADE = 0.03  # Hard Rule 3
LAYOUT_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "build_layout.py")


def run(cmd, label, capture_stderr=False):
    print(f"  [{label}] ...", flush=True)
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join((proc.stderr or "").splitlines()[-15:])
        sys.exit(f"ffmpeg упал на «{label}»:\n{tail}")
    return proc.stderr if capture_stderr else ""


def file_stamp(path):
    try:
        st = os.stat(path)
        return [os.path.basename(path), st.st_size, int(st.st_mtime)]
    except OSError:
        return [os.path.basename(path), None, None]


def seg_hash(seg, srcs, W, H, crf, preset, fps):
    """Хэш всего, что влияет на картинку сегмента."""
    payload = {
        "seg": json.loads(json.dumps(seg, sort_keys=True)),
        "sources": [file_stamp(p) for p in srcs],
        "canvas": [W, H], "crf": crf, "preset": preset, "fps": fps,
        "layout_lib": file_stamp(LAYOUT_SRC),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:10]


def validate(edl, base, segments, sources):
    """Ранние проверки: лучше упасть до часа рендера, чем после."""
    problems = []
    for key, path in sources.items():
        if not os.path.exists(path):
            problems.append(f"источник «{key}» не найден: {path}")
    for i, seg in enumerate(segments):
        if seg.get("layout") not in MODES:
            problems.append(f"сегмент {i}: неизвестная раскладка {seg.get('layout')!r}")
            continue
        need = VIDEO_INPUTS.get(seg["layout"], 1)
        vids = seg.get("videos") or []
        if seg["layout"] == "frame_duo" and len(vids) in (1, 2):
            need = len(vids)  # frame_duo умеет и композит (1 вход), и мультикам
        if len(vids) != need:
            problems.append(f"сегмент {i} ({seg['layout']}): нужно {need} видео, "
                            f"дано {len(vids)}")
        for v in vids:
            if v not in sources:
                problems.append(f"сегмент {i}: источник «{v}» не описан в sources")
        if seg["layout"] in WITH_SLIDE and not seg.get("slide"):
            problems.append(f"сегмент {i} ({seg['layout']}): не задан slide")
        if seg.get("slide") and not os.path.exists(resolve(base, seg["slide"])):
            problems.append(f"сегмент {i}: слайд не найден: {seg['slide']}")
        if seg.get("audio") and seg["audio"] not in sources:
            problems.append(f"сегмент {i}: аудио-источник «{seg['audio']}» не описан")
        if float(seg.get("end", 0)) - float(seg.get("start", 0)) <= 0:
            problems.append(f"сегмент {i}: end <= start")
    if problems:
        sys.exit("EDL не собран:\n  - " + "\n  - ".join(problems)
                 + "\n(подробная проверка: python scripts/validate_edl.py)")


def segment_parts(seg, sources, base):
    """(videos, slide, audio_path) с уже разрешёнными путями."""
    videos = [sources[v] for v in seg["videos"]]
    slide = resolve(base, seg.get("slide")) if seg.get("slide") else None
    audio_path = sources[seg["audio"]] if seg.get("audio") else videos[0]
    return videos, slide, audio_path


def segment_path(idx, seg, sources, base, W, H, crf, preset, fps, out_dir):
    videos, slide, audio_path = segment_parts(seg, sources, base)
    stamp_srcs = videos + ([slide] if slide else []) + [audio_path]
    return os.path.join(
        out_dir,
        f"seg_{idx:03d}_{seg_hash(seg, stamp_srcs, W, H, crf, preset, fps)}.mp4")


def render_segment(idx, seg, sources, base, W, H, crf, preset, fps, out_dir):
    """Один сегмент -> промежуточный mp4. Вернуть путь."""
    layout = seg["layout"]
    videos, slide, audio_path = segment_parts(seg, sources, base)
    s_start, s_end = float(seg["start"]), float(seg["end"])
    dur = s_end - s_start

    out = segment_path(idx, seg, sources, base, W, H, crf, preset, fps, out_dir)
    if os.path.exists(out):
        print(f"  seg {idx}: кэш актуален, пропуск")
        return out

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for v in videos:
        cmd += ["-ss", f"{s_start:.3f}", "-to", f"{s_end:.3f}", "-i", v]
    if slide:
        cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", slide]
    # Аудио отдельным входом — только если оно не одно из уже открытых видео.
    if audio_path in videos:
        a_idx = videos.index(audio_path)
        separate_audio = False
    else:
        separate_audio = True
        a_idx = len(videos) + (1 if slide else 0)
        cmd += ["-ss", f"{s_start:.3f}", "-to", f"{s_end:.3f}", "-i", audio_path]
    if not has_audio(audio_path):
        sys.exit(f"сегмент {idx}: у источника звука нет аудиодорожки: {audio_path}")

    params = dict(seg.get("layout_params") or {})
    if layout in FRAME_MODES:
        fa = frame_assets(layout, W, H, out_dir)
        params["cards"] = fa["cards"]
        next_idx = len(videos) + (1 if slide else 0) + (1 if separate_audio else 0)
        path_idx = {}
        for key, path in [("plate", fa["plate"])] + list(fa["masks"].items()):
            if path not in path_idx:
                cmd += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", path]
                path_idx[path] = next_idx
                next_idx += 1
            params[key] = path_idx[path]

    fc = video_chain(layout, len(videos), bool(slide), W, H, params)
    # Конвенция: слайд — символический вход [s:v], заменяем на реальный индекс
    fc = fc.replace("[s:v]", f"[{len(videos)}:v]")

    grade = GRADES.get(seg.get("grade", "webcam_pop"))
    if grade:
        fc += f";[vout]{grade}[vg]"
        vout = "[vg]"
    else:
        vout = "[vout]"

    fade_out_st = max(0.0, dur - FADE)
    a_chain = (f"[{a_idx}:a]aresample=48000,"
               f"afade=t=in:st=0:d={FADE},"
               f"afade=t=out:st={fade_out_st:.3f}:d={FADE}[aout]")

    cmd += ["-filter_complex", fc + ";" + a_chain,
            "-map", vout, "-map", "[aout]",
            "-r", str(fps), "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f"{dur:.3f}", out]
    run(cmd, f"seg {idx} {layout} {dur:.1f}s")
    return out


def measure_loudness(path):
    """Первый проход loudnorm: измеренные значения для второго прохода."""
    err = run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-vn",
               "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
               "-f", "null", "-"], "loudnorm: замер", capture_stderr=True)
    m = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", err, re.S)
    if not m:
        return None
    try:
        data = json.loads(m[-1])
        return {k: float(data[k]) for k in
                ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except (ValueError, KeyError):
        return None


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("edl")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--preview", action="store_true", help="720p, быстрый пресет")
    ap.add_argument("--crf", type=int, default=None,
                    help="качество x264 (умолч. 18 для финала; 19–20 — файл меньше)")
    ap.add_argument("--preset", default=None, help="пресет x264 (умолч. slow)")
    ap.add_argument("--fps", default="auto", help="кадры/с: auto (из исходника) или число")
    ap.add_argument("--only", default=None, help="перерендерить только сегменты, напр. 0,3,5")
    ap.add_argument("--one-pass-loudnorm", action="store_true",
                    help="без замера (быстрее на минуту, точность хуже)")
    args = ap.parse_args()

    edl_path = os.path.abspath(args.edl)
    with open(edl_path, encoding="utf-8") as fh:
        edl = json.load(fh)
    base = os.path.dirname(edl_path)
    sources = {k: resolve(base, v) for k, v in edl["sources"].items()}
    segments = edl["segments"]
    W, H = PREVIEW if args.preview else FULL
    crf = args.crf if args.crf is not None else (23 if args.preview else 18)
    preset = args.preset or ("veryfast" if args.preview else "slow")
    validate(edl, base, segments, sources)

    if args.fps == "auto":
        first_video = sources[segments[0]["videos"][0]]
        raw = fps_of(first_video)
        fps = min((24, 25, 30, 50, 60), key=lambda x: abs(x - raw))
    else:
        fps = int(float(args.fps))

    # Кэш сегментов привязан к разрешению: иначе финал молча склеится из
    # 720p-сегментов превью.
    seg_dir = os.path.join(base, "segments_preview" if args.preview else "segments")
    os.makedirs(seg_dir, exist_ok=True)

    only = set(int(x) for x in args.only.split(",")) if args.only else None

    print(f"Сегментов: {len(segments)}, холст {W}x{H}, crf {crf}, preset {preset}, {fps} fps")
    total = sum(float(s["end"]) - float(s["start"]) for s in segments)
    print(f"Ожидаемая длительность: {total:.1f}с ({total/60:.1f} мин)\n")

    paths = []
    for i, seg in enumerate(segments):
        if only is not None and i in only:  # принудительный перерендер
            p = segment_path(i, seg, sources, base, W, H, crf, preset, fps, seg_dir)
            if os.path.exists(p):
                os.remove(p)
        paths.append(render_segment(i, seg, sources, base, W, H, crf, preset, fps, seg_dir))

    keep = set(os.path.basename(p) for p in paths)
    for f in os.listdir(seg_dir):  # чужие/протухшие сегменты не должны копиться
        if f.startswith("seg_") and f.endswith(".mp4") and f not in keep:
            os.remove(os.path.join(seg_dir, f))

    list_path = os.path.join(seg_dir, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as fh:
        for p in paths:
            fh.write(f"file '{p}'\n".replace("\\", "/"))
    concat_out = os.path.join(seg_dir, "_concat.mp4")
    if os.path.exists(concat_out):
        os.remove(concat_out)
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy", concat_out],
        "concat")

    # Одна нормализация на весь фильм (Hard Rule 9). Два прохода: измерить,
    # затем применить линейно — однопроходный режим динамический и «дышит».
    ln = "loudnorm=I=-16:TP=-1.5:LRA=11"
    if not args.one_pass_loudnorm:
        m = measure_loudness(concat_out)
        if m:
            ln += (f":measured_I={m['input_i']}:measured_TP={m['input_tp']}"
                   f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
                   f":offset={m['target_offset']}:linear=true")
            print(f"  замер: I={m['input_i']} LUFS, TP={m['input_tp']} dBTP")
        else:
            print("  замер не удался — однопроходная нормализация")
    final_audio = os.path.join(seg_dir, "_loudnorm.mp4")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", concat_out,
         "-c:v", "copy", "-af", f"{ln},aresample=48000",
         "-c:a", "aac", "-b:a", "192k", "-ar", "48000", final_audio], "loudnorm")

    burn = edl.get("burn_subtitles") and edl.get("subtitles")
    if burn:
        # Субтитры ПОСЛЕДНИМИ (Hard Rule 2) — единственный повод перекодировать видео
        srt = resolve(base, edl["subtitles"]).replace("\\", "/").replace(":", "\\:")
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", final_audio,
             "-vf", f"subtitles='{srt}'", "-c:v", "libx264", "-preset", preset,
             "-crf", str(crf), "-pix_fmt", "yuv420p", "-c:a", "copy",
             "-movflags", "+faststart", args.output], "subtitles")
        print("\nВНИМАНИЕ: субтитры вжарены. Если планировались плашки — сначала "
              "callouts.py, вжигание делай его же ключом --srt: иначе плашки "
              "лягут поверх текста и будет лишнее перекодирование (Hard Rule 2).")
    else:
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", final_audio,
             "-c", "copy", "-movflags", "+faststart", args.output], "faststart")

    probe = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
         "-of", "csv=p=0", args.output], capture_output=True, text=True)
    actual = float(probe.stdout.strip() or 0)
    drift = abs(actual - total)
    size = video_size(args.output)
    print(f"\nГотово: {args.output}")
    print(f"Кадр: {size[0]}x{size[1]}, длительность {actual:.1f}с, план {total:.1f}с, "
          f"расхождение {drift:.1f}с" + ("  <-- ПРОВЕРЬ EDL" if drift > 1.0 else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
