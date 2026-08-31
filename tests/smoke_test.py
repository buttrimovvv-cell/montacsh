#!/usr/bin/env python3
"""smoke_test.py — сквозная проверка скила stream-cut на синтетических записях.

    python tests/smoke_test.py            # полный прогон, ~2–4 минуты
    python tests/smoke_test.py --keep     # не удалять рабочую папку

Реальных эфиров тут нет: ffmpeg генерирует «композитную запись» 1920×1118 с
запечёнными чёрными полями и «мультикам» из двух камер, экрана и общей
аудиодорожки. Проверяется то, что ломалось молча: разрешение и длительность
финала, частота дискретизации, инвалидация кэша сегментов, выбор аудиовхода,
детектор сцен, ключи спеки плашек, пересчёт таймкодов в шкалу финала.

Транскрибация Whisper не запускается (нужна модель и минуты времени) —
для SRT/плашек подкладывается синтетический word-level транскрипт.
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "skills", "stream-cut", "scripts")
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
PY = sys.executable
ENV = dict(os.environ, PYTHONIOENCODING="utf-8")

PASSED, FAILED, SKIPPED = [], [], []


def check(name, ok, detail=""):
    (PASSED if ok else FAILED).append(name)
    print(f"  [{'OK  ' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


def skip(name, why):
    SKIPPED.append(name)
    print(f"  [SKIP] {name} — {why}")


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=ENV, **kw)


def script(name, *args):
    return sh([PY, os.path.join(SCRIPTS, name), *args])


def ffprobe(path, entries, stream=None):
    cmd = ["ffprobe", "-v", "error"]
    if stream:
        cmd += ["-select_streams", stream]
    cmd += ["-show_entries", entries, "-of", "default=nw=1:nk=1", path]
    return sh(cmd).stdout.split()


def make_media(d):
    """Синтетические «записи Zoom»."""
    comp = os.path.join(d, "rec_composite")
    multi = os.path.join(d, "rec_multicam")
    os.makedirs(comp, exist_ok=True)
    os.makedirs(multi, exist_ok=True)
    # композит 1920×1118: полоса 32:9 в центре, вокруг запечённые чёрные поля
    sh(["ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=960x540:rate=25:duration=40",
        "-f", "lavfi", "-i", "smptebars=size=960x540:rate=25:duration=40",
        "-f", "lavfi", "-i", "sine=frequency=300:duration=40:sample_rate=48000",
        "-filter_complex",
        "[0:v][1:v]hstack=inputs=2,pad=1920:1118:0:289:color=black,format=yuv420p[v]",
        "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast",
        "-crf", "26", "-r", "25", "-c:a", "aac", "-shortest",
        os.path.join(comp, "zoom_0.mp4")])
    sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "sine=frequency=300:duration=40:sample_rate=48000", "-c:a", "aac",
        os.path.join(comp, "audio_only.m4a")])
    # мультикам: две камеры, экран (низкий fps, без звука), общий микс
    for name, src, freq in (("zoom_0.mp4", "testsrc2", 440), ("zoom_1.mp4", "smptebars", 660)):
        sh(["ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", f"{src}=size=1280x720:rate=30:duration=30",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:duration=30:sample_rate=48000",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", "-c:a", "aac",
            "-shortest", os.path.join(multi, name)])
    sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "testsrc=size=1920x1080:rate=8:duration=30", "-c:v", "libx264",
        "-preset", "ultrafast", "-crf", "26", "-r", "8", "-an",
        os.path.join(multi, "shared_screen.mp4")])
    sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "sine=frequency=500:duration=30:sample_rate=48000", "-c:a", "aac",
        os.path.join(multi, "audio_only.m4a")])
    slide = os.path.join(d, "slide.png")
    sh(["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "color=c=0x123456:s=1920x1080:d=1", "-frames:v", "1", slide])
    # видео с явными сменами сцен — для детектора видов
    scenes = os.path.join(d, "scenes.mp4")
    sh(["ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=10:duration=10",
        "-f", "lavfi", "-i", "smptebars=size=640x360:rate=10:duration=10",
        "-f", "lavfi", "-i", "color=c=red:size=640x360:rate=10:duration=10",
        "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1[v]", "-map", "[v]",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", scenes])
    return comp, multi, slide, scenes


def make_transcript(path, phrases):
    words, segments = [], []
    for start, end, text in phrases:
        segments.append({"start": start, "end": end, "text": text})
        toks = text.split()
        step = (end - start) / max(1, len(toks))
        for i, tok in enumerate(toks):
            words.append({"start": round(start + i * step, 3),
                          "end": round(start + (i + 1) * step - 0.02, 3), "word": tok})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"file": "synthetic", "speaker": "S0", "language": "ru",
                   "duration_s": phrases[-1][1], "words": words,
                   "segments": segments}, fh, ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("Нужен ffmpeg в PATH")
    work = tempfile.mkdtemp(prefix="stream-cut-smoke-")
    print(f"Рабочая папка: {work}\n")
    try:
        return run_all(work)
    finally:
        if args.keep:
            print(f"\nОставил файлы: {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


def run_all(work):  # noqa: PLR0915 — это тест, линейность тут ценнее
    from importlib import import_module
    sys.path.insert(0, SCRIPTS)
    comp, multi, slide, scenes = make_media(work)
    have_pil = sh([PY, "-c", "import PIL"]).returncode == 0

    print("1. Инвентаризация")
    r = script("inventory.py", comp)
    inv = json.load(open(os.path.join(comp, "edit", "inventory.json"), encoding="utf-8"))
    check("композит распознан", inv["composite"] is True)
    check("роль composite проставлена",
          any(f["role"] == "composite" for f in inv["files"]))
    check("таблица ролей выгружена в inventory.md",
          os.path.exists(os.path.join(comp, "edit", "inventory.md")))
    check("вывод не поломан по кодировке", "Найдено файлов" in r.stdout)
    r = script("inventory.py", multi)
    inv2 = json.load(open(os.path.join(multi, "edit", "inventory.json"), encoding="utf-8"))
    check("мультикам не считается композитом", inv2["composite"] is False)
    check("экран определён", any(f["role"] == "screen" for f in inv2["files"]))
    # разрезанная запись: две одинаковые части zoom_0/zoom_1
    parts = os.path.join(work, "rec_parts")
    os.makedirs(parts, exist_ok=True)
    import time
    now = time.time()
    for n in (0, 1):
        dst = os.path.join(parts, f"zoom_{n}.mp4")
        shutil.copy(os.path.join(comp, "zoom_0.mp4"), dst)
        # части пишутся одна за другой: вторая закрыта на 40с (длину части) позже
        os.utime(dst, (now + n * 40, now + n * 40))
    script("inventory.py", parts)
    invp = json.load(open(os.path.join(parts, "edit", "inventory.json"), encoding="utf-8"))
    check("zoom_0+zoom_1 — части одной записи, а не две камеры",
          invp["composite"] and all(f["role"] == "composite_part"
                                    for f in invp["files"] if f["file"].endswith(".mp4")))
    check("смещение второй части посчитано",
          any(f.get("offset_s", 0) > 30 for f in invp["files"]))

    print("\n2. Раскладки")
    bl = import_module("build_layout")
    bad = []
    for mode in bl.MODES:
        params = {"crop": [0, 289, 1920, 540]}
        if mode in bl.FRAME_MODES:
            geo = bl.frame_geometry(mode, 1920, 1080)
            params.update({"cards": geo["cards"], "plate": "P", "mask_a": "MA",
                           "mask_b": "MB", "mask_s": "MS"})
        try:
            chain = bl.video_chain(mode, bl.VIDEO_INPUTS.get(mode, 1),
                                   mode in bl.WITH_SLIDE, 1920, 1080, params)
            if not chain.endswith("[vout]"):
                bad.append(mode)
        except Exception as exc:  # noqa: BLE001
            bad.append(f"{mode}: {exc}")
    check("все раскладки собираются с crop", not bad, ", ".join(map(str, bad)))
    r = script("build_layout.py", "--mode", "frame_duo")
    check("CLI отладки работает для frame_*", r.returncode == 0, r.stderr[-120:])

    print("\n2.5 Слайды: спека для DeckCraft")
    slides_spec_dc = {
        "title": "Монтаж эфиров агентом",
        "thesis": "Рутину монтажа можно отдать агенту.",
        "promise": "Зритель уносит рабочую схему.",
        "style": "corporate-clarity", "zone": "none",
        "slides": [
            {"type": "list", "kicker": "С чего начать",
             "title": "Четыре уровня владения ИИ",
             "body": ["Ноль: спрашиваю в чате", "Три: работаю агентами"]},
            {"type": "steps", "title": "Три шага монтажа", "zone": "left",
             "body": ["Транскрибация", "План на утверждение", "Рендер"]},
        ],
    }
    slides_mod = import_module("slides")
    story, cover_added = slides_mod.build_story(slides_spec_dc, "efir")
    check("DeckCraft получает обложку первым слайдом",
          cover_added and story["slides"][0]["type"] == "cover")
    check("зона спикера доезжает до story.json",
          story["slides"][2]["speakerZone"] == "left"
          and story["slides"][1]["speakerZone"] == "none")
    check("слаг транслитерируется, а не схлопывается",
          slides_mod.slug_of(slides_spec_dc, "x.json").startswith("montazh"),
          slides_mod.slug_of(slides_spec_dc, "x.json"))
    profile = slides_mod.build_profile(slides_spec_dc)
    check("профиль DeckCraft: один формат 16x9",
          profile["formats"] == ["16x9"] and profile["style"] == "corporate-clarity")

    dc = slides_mod.find_deckcraft()
    if dc and shutil.which("node"):
        spec_path = os.path.join(work, "slides_dc.json")
        json.dump(slides_spec_dc, open(spec_path, "w", encoding="utf-8"),
                  ensure_ascii=False)
        out_dir = os.path.join(work, "slides_dc")
        r = script("slides.py", "build", "--spec", spec_path, "--out-dir", out_dir,
                   "--project", os.path.join(work, "deck"))
        pngs = sorted(glob.glob(os.path.join(out_dir, "*.png")))
        check("DeckCraft собрал слайды эфира", len(pngs) == 3,
              (r.stdout + r.stderr)[-200:])
        if pngs:
            sizes = {tuple(ffprobe(p, "stream=width,height", "v:0")[:2]) for p in pngs}
            check("слайды DeckCraft 1920x1080", sizes == {("1920", "1080")}, str(sizes))
            # в зоне спикера должен быть ровный фон: разброс яркости почти нулевой
            out = sh(["ffmpeg", "-hide_banner", "-nostats", "-i", pngs[2], "-vf",
                      "crop=600:1040:20:20,signalstats,metadata=print", "-f", "null",
                      "-"]).stderr
            def stat(key):
                vals = [float(l.split("=")[-1]) for l in out.splitlines() if key in l]
                return vals[0] if vals else None
            ymin, ymax = stat("YMIN"), stat("YMAX")
            check("зона спикера на слайде DeckCraft пуста",
                  ymin is not None and ymax - ymin < 30, f"яркость {ymin}..{ymax}")
        check("находки аудита показаны агенту, а не спрятаны в json",
              "Находки сборки" in r.stdout or "Всё чисто" in r.stdout
              or not pngs, r.stdout[-160:])
    else:
        skip("сборка слайдов через DeckCraft", "плагин или node не найдены")

    print("\n2.6 Запасной рендер слайдов")
    if script("make_slide.py", "--check").returncode == 0:
        slides_spec = os.path.join(work, "slides.json")
        json.dump([{"name": "s_full", "title": "Четыре уровня владения ИИ",
                    "bullets": ["Ноль: спрашиваю в чате", "Один: пишу промты",
                                "Два: собираю скилы", "Три: работаю агентами"],
                    "zone": "none"},
                   {"name": "s_zone", "title": "Что закрывает подписка",
                    "bullets": ["Тариф $200 в месяц", "Токены можно не экономить"],
                    "zone": "left"}],
                  open(slides_spec, "w", encoding="utf-8"), ensure_ascii=False)
        slides_dir = os.path.join(work, "slides")
        r = script("make_slide.py", "--spec", slides_spec, "--out-dir", slides_dir)
        made = [os.path.join(slides_dir, f"{n}.png") for n in ("s_full", "s_zone")]
        check("слайды собираются без DeckCraft",
              all(os.path.exists(p) for p in made), (r.stdout + r.stderr)[-160:])
        if all(os.path.exists(p) for p in made):
            sizes = [tuple(ffprobe(p, "stream=width,height", "v:0")[:2]) for p in made]
            check("слайды 1920x1080", all(s == ("1920", "1080") for s in sizes), str(sizes))
            # зона спикера должна остаться пустой: в левой трети только фон
            out = sh(["ffmpeg", "-hide_banner", "-nostats", "-i", made[1], "-vf",
                      "crop=640:1080:0:0,signalstats,metadata=print:key=lavfi.signalstats.YMAX",
                      "-f", "null", "-"]).stderr
            ymax = max([float(l.split("=")[-1]) for l in out.splitlines()
                        if "YMAX=" in l] or [255])
            check("в зоне спикера пусто (слайд не перекроет лицо)", ymax < 48,
                  f"YMAX={ymax}")
    else:
        skip("рендер слайдов", "нет браузера на движке Chromium")

    print("\n3. Виды композитной записи")
    r = script("views.py", scenes, "--interval", "2", "--cols", "5", "--rows", "4",
               "--out-dir", os.path.join(work, "views"))
    man = json.load(open(os.path.join(work, "views", "manifest.json"), encoding="utf-8"))
    check("смены сцен найдены", len(man["scene_changes"]) >= 2,
          f"найдено {len(man['scene_changes'])}")
    check("контакт-листы собраны", len(man["sheets"]) >= 1)

    print("\n4. Рендер композита (zoom-раскладки со снятием полей)")
    edit_c = os.path.join(comp, "edit")
    edl_c = os.path.join(edit_c, "edl.json")
    crop = {"crop": [0, 289, 1920, 540]}
    json.dump({
        "version": 1,
        "sources": {"comp": os.path.join(comp, "zoom_0.mp4"),
                    "mix": os.path.join(comp, "audio_only.m4a"),
                    "slide": slide},
        "segments": [
            {"start": 1.0, "end": 6.0, "layout": "zoom_duo", "videos": ["comp"],
             "audio": "mix", "grade": "webcam_pro", "layout_params": crop},
            {"start": 8.0, "end": 12.0, "layout": "punch_in", "videos": ["comp"],
             "audio": "mix", "grade": "webcam_pop", "layout_params": crop},
            {"start": 14.0, "end": 18.0, "layout": "slide_full", "videos": ["comp"],
             "audio": "mix", "slide": slide, "grade": "clarity"},
            {"start": 20.0, "end": 24.0, "layout": "slide_pip", "videos": ["comp"],
             "audio": "mix", "slide": slide, "grade": "webcam_pop",
             "layout_params": crop},
            {"start": 26.0, "end": 30.0, "layout": "zoom_blur", "videos": ["comp"],
             "grade": "clarity", "layout_params": crop},
        ],
        "subtitles": "final.srt", "burn_subtitles": False,
    }, open(edl_c, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    final_c = os.path.join(edit_c, "final.mp4")
    r = script("render.py", edl_c, "-o", final_c)
    check("рендер прошёл", r.returncode == 0, r.stdout[-200:] + r.stderr[-200:])
    if os.path.exists(final_c):
        w, h = ffprobe(final_c, "stream=width,height", "v:0")[:2]
        check("финал 1920x1080", (w, h) == ("1920", "1080"), f"{w}x{h}")
        dur = float(ffprobe(final_c, "format=duration")[0])
        check("длительность = сумме сегментов ±1с", abs(dur - 21.0) <= 1.0, f"{dur:.2f}с")
        ar = ffprobe(final_c, "stream=sample_rate", "a:0")[0]
        check("аудио 48 кГц (loudnorm не оставил 96)", ar == "48000", f"{ar} Гц")
        codec = ffprobe(final_c, "stream=codec_name", "a:0")[0]
        check("аудио AAC", codec == "aac", codec)
        # чёрных полей быть не должно: строка полей сверху < 2% высоты
        crops = sh(["ffmpeg", "-hide_banner", "-nostats", "-ss", "2", "-i", final_c,
                    "-vframes", "40", "-vf", "cropdetect=24:2:0", "-f", "null", "-"]).stderr
        last = [ln for ln in crops.splitlines() if "crop=" in ln]
        detected = last[-1].split("crop=")[1].strip() if last else "?"
        check("на разговорной сцене нет чёрных полей",
              detected.startswith("1920:1080"), f"cropdetect={detected}")
        lufs = sh(["ffmpeg", "-hide_banner", "-nostats", "-i", final_c,
                   "-af", "ebur128", "-f", "null", "-"]).stderr
        val = None
        for ln in lufs.splitlines():
            if "I:" in ln and "LUFS" in ln:
                val = float(ln.split("I:")[1].split("LUFS")[0])
        check("громкость −16 LUFS ±1", val is not None and abs(val + 16) <= 1.0,
              f"{val} LUFS")

    print("\n5. Кэш сегментов ключуется по содержимому")
    edl = json.load(open(edl_c, encoding="utf-8"))
    edl["segments"][1]["grade"] = "clarity"          # та же длительность, другой грейд
    json.dump(edl, open(edl_c, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    r = script("render.py", edl_c, "-o", final_c)
    check("правка грейда без --only ведёт к перерендеру",
          "seg 1 punch_in" in r.stdout, r.stdout[-200:])
    check("непричастные сегменты взяты из кэша", "seg 0: кэш актуален" in r.stdout)
    stale = [f for f in os.listdir(os.path.join(edit_c, "segments"))
             if f.startswith("seg_") and f.endswith(".mp4")]
    check("протухшие сегменты удалены", len(stale) == len(edl["segments"]),
          f"файлов {len(stale)} при {len(edl['segments'])} сегментах")

    print("\n6. Мультикам: выбор аудиовхода и frame-раскладки")
    edit_m = os.path.join(multi, "edit")
    os.makedirs(edit_m, exist_ok=True)
    edl_m = os.path.join(edit_m, "edl.json")
    json.dump({
        "version": 1,
        "sources": {"camA": os.path.join(multi, "zoom_0.mp4"),
                    "camB": os.path.join(multi, "zoom_1.mp4"),
                    "screen": os.path.join(multi, "shared_screen.mp4"),
                    "mix": os.path.join(multi, "audio_only.m4a")},
        "segments": [
            {"start": 1.0, "end": 5.0, "layout": "full", "videos": ["camA"],
             "audio": "mix", "grade": "webcam_pop"},
            {"start": 5.0, "end": 9.0, "layout": "duo", "videos": ["camA", "camB"],
             "audio": "mix", "grade": "webcam_pop"},
            {"start": 9.0, "end": 13.0, "layout": "slide_right", "videos": ["camA"],
             "audio": "mix", "slide": slide, "grade": "webcam_pop"},
            {"start": 13.0, "end": 17.0, "layout": "duo_slide",
             "videos": ["camA", "camB"], "audio": "mix", "slide": slide},
            # звук со ВТОРОГО видеовхода: у экрана дорожки нет вовсе
            {"start": 17.0, "end": 21.0, "layout": "screen_pip",
             "videos": ["screen", "camB"], "audio": "camB", "grade": "none"},
        ],
        "burn_subtitles": False,
    }, open(edl_m, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    final_m = os.path.join(edit_m, "final.mp4")
    r = script("render.py", edl_m, "-o", final_m)
    check("звук берётся из указанного видеовхода, а не из первого",
          r.returncode == 0, (r.stdout + r.stderr)[-300:])
    if os.path.exists(final_m):
        dur = float(ffprobe(final_m, "format=duration")[0])
        check("мультикам-финал по длительности", abs(dur - 20.0) <= 1.0, f"{dur:.2f}с")

    if have_pil:
        edl = json.load(open(edl_m, encoding="utf-8"))
        edl["segments"] = [
            {"start": 1.0, "end": 4.0, "layout": "frame_duo",
             "videos": ["camA", "camB"], "audio": "mix", "grade": "webcam_pro"},
            {"start": 4.0, "end": 7.0, "layout": "frame_screen",
             "videos": ["camA", "camB", "screen"], "audio": "mix", "grade": "none"},
        ]
        edl_f = os.path.join(edit_m, "edl_frame.json")
        json.dump(edl, open(edl_f, "w", encoding="utf-8"), ensure_ascii=False)
        r = script("render.py", edl_f, "-o", os.path.join(edit_m, "final_frame.mp4"))
        check("карточные раскладки frame_* рендерятся", r.returncode == 0,
              (r.stdout + r.stderr)[-200:])
    else:
        skip("карточные раскладки frame_*", "нет Pillow")

    print("\n7. Валидатор EDL")
    tr_path = os.path.join(edit_c, "transcripts", "comp.json")
    make_transcript(tr_path, [
        (1.2, 5.6, "первая фраза про монтаж эфира"),
        (8.3, 11.7, "вторая фраза с цифрами и списком"),
        (14.4, 17.6, "третья фраза о слайдах"),
        (20.3, 23.6, "четвёртая фраза для плашки про тариф"),
        (26.4, 29.6, "пятая фраза финальная"),
    ])
    r = script("validate_edl.py", edl_c, "--transcript", tr_path)
    check("валидатор проходит по чистому EDL", r.returncode == 0, r.stdout[-200:])
    broken = json.load(open(edl_c, encoding="utf-8"))
    broken["segments"][0]["end"] = 3.0        # рез внутри слова
    broken["segments"][1]["end"] = 8.5        # сегмент короче 1.5с
    broken["segments"][2]["grade"] = "нечто"  # неизвестный грейд
    edl_bad = os.path.join(edit_c, "edl_bad.json")
    json.dump(broken, open(edl_bad, "w", encoding="utf-8"), ensure_ascii=False)
    r = script("validate_edl.py", edl_bad, "--transcript", tr_path)
    check("валидатор ловит рез внутри слова", "внутри слова" in r.stdout)
    check("валидатор ловит короткий сегмент", "0.50с" in r.stdout or "< 1.5" in r.stdout)
    check("валидатор ловит неизвестный грейд", "неизвестный грейд" in r.stdout)
    check("валидатор возвращает ненулевой код", r.returncode == 1)

    print("\n8. Субтитры и главы")
    srt = os.path.join(edit_c, "final.srt")
    r = script("deliver.py", edl_c, "--transcript", tr_path, "--srt", srt)
    check("SRT собран", os.path.exists(srt) and os.path.getsize(srt) > 0, r.stdout[-120:])
    if os.path.exists(srt):
        body = open(srt, encoding="utf-8").read()
        check("первая реплика в шкале финала", body.startswith("1\n00:00:00,"),
              body.splitlines()[1] if body else "")
        check("строки субтитров не длиннее 42 символов",
              max((len(x) for x in body.splitlines() if "-->" not in x and x.strip()),
                  default=0) <= 42)
    ch_src = os.path.join(edit_c, "chapters_src.txt")
    # 1с и 20с исходника -> 0с и 13с финала (вырезано 7с до этой точки);
    # 26с дало бы 17с — ближе 10с к предыдущей, YouTube такую главу не примет
    open(ch_src, "w", encoding="utf-8").write(
        "00:00:01 Вступление\n00:00:20 Слайды и цифры\n00:00:26 Итоги\n")
    ch_out = os.path.join(edit_c, "chapters.txt")
    r = script("deliver.py", edl_c, "--chapters", ch_src, "--chapters-out", ch_out)
    lines = open(ch_out, encoding="utf-8").read().splitlines() if os.path.exists(ch_out) else []
    check("главы пересчитаны в шкалу финала",
          lines[:2] == ["00:00 Вступление", "00:13 Слайды и цифры"], "; ".join(lines))
    check("глава ближе 10с к предыдущей отброшена (правило YouTube)", len(lines) == 2,
          "; ".join(lines))

    print("\n9. Плашки")
    spec_src = os.path.join(edit_c, "callouts_src.json")
    json.dump([{"keyword": "цифрами", "after": 5, "title": "Четыре уровня",
                "sub": "от нуля до агентов", "d": 4.0}],
              open(spec_src, "w", encoding="utf-8"), ensure_ascii=False)
    spec = os.path.join(edit_c, "callouts.json")
    r = script("gen_callouts.py", "--spec", spec_src, "--transcript", tr_path,
               "--edl", edl_c, "--out", spec)
    made = json.load(open(spec, encoding="utf-8")) if os.path.exists(spec) else []
    check("gen_callouts нашёл фразу и пересчитал время", len(made) == 1, r.stdout[-160:])
    check("gen_callouts пишет ключи, понятные callouts.py",
          bool(made) and {"t", "d", "title", "sub"} <= set(made[0]))
    if have_pil and os.path.exists(final_c):
        # спека в «старых» ключах: подпись не должна потеряться
        mixed = os.path.join(edit_c, "callouts_mixed.json")
        json.dump([{"start": 3.0, "duration": 4.0, "title": "Тариф закрывает всё",
                    "subtitle": "токены можно не экономить"}],
                  open(mixed, "w", encoding="utf-8"), ensure_ascii=False)
        out_c = os.path.join(edit_c, "final_callouts.mp4")
        r = script("callouts.py", final_c, "--spec", mixed, "-o", out_c, "--no-sound",
                   "--crf", "23", "--preset", "veryfast")
        check("callouts.py принимает ключи start/duration/subtitle",
              r.returncode == 0, (r.stdout + r.stderr)[-200:])
        banner = os.path.join(edit_c, "_callouts", "banner_0.png")
        if os.path.exists(banner):
            import struct
            with open(banner, "rb") as fh:
                head = fh.read(33)
            bw, bh = struct.unpack(">II", head[16:24])
            check("подпись subtitle не потерялась (плашка в две строки)", bh > 260,
                  f"высота баннера {bh}px")
        if os.path.exists(out_c):
            ar = ffprobe(out_c, "stream=sample_rate", "a:0")[0]
            check("после плашек аудио остаётся 48 кГц", ar == "48000", ar)
        # вжигание субтитров тем же проходом (Hard Rule 2)
        r = script("callouts.py", final_c, "--spec", mixed, "--srt", srt,
                   "-o", os.path.join(edit_c, "final_burn.mp4"), "--no-sound",
                   "--crf", "28", "--preset", "ultrafast")
        check("плашки + вжигание субтитров одним проходом", r.returncode == 0,
              (r.stdout + r.stderr)[-200:])
    else:
        skip("рендер плашек", "нет Pillow" if not have_pil else "нет финала")

    print("\n10. Прочее")
    r = script("pack.py", "--transcripts", os.path.join(edit_c, "transcripts"),
               "--out", os.path.join(edit_c, "packed.md"))
    check("packed.md собирается", r.returncode == 0 and
          "Общий таймлайн" in open(os.path.join(edit_c, "packed.md"), encoding="utf-8").read())
    r = script("doctor.py")
    check("doctor.py отрабатывает", "Выбор Whisper" in r.stdout, r.stderr[-160:])
    check("doctor.py проверяет Pillow", "pillow" in r.stdout.lower())

    print("\n" + "=" * 60)
    print(f"OK: {len(PASSED)}   FAIL: {len(FAILED)}   SKIP: {len(SKIPPED)}")
    if FAILED:
        print("Провалились:\n  - " + "\n  - ".join(FAILED))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
