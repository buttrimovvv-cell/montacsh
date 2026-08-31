#!/usr/bin/env python3
"""validate_edl.py — механическая проверка EDL до рендера.

Использование:
    python validate_edl.py edit/edl.json --transcript edit/transcripts/a.json
    python validate_edl.py edit/edl.json --transcript a.json --callouts edit/callouts.json
    python validate_edl.py edit/edl.json --strict     # предупреждения = ошибки

Переводит Hard Rules из «вкуса» в проверяемое:
  * резка только по границам слов, паддинг 80–250 мс (HR5);
  * сегмент не короче 1.5с (иначе afade съест звук);
  * сегменты идут подряд, без перекрытий и дыр внутри одного keep;
  * раскладка меняется не чаще раза в 8 секунд;
  * слайд не чаще одного на 2 минуты экранного времени;
  * плашки: не чаще одной на 10 минут, все внутри хронометража;
  * источники, слайды, число видеовходов, наличие звука, известные грейды;
  * crop не выходит за пределы кадра.

Код возврата 1 — есть ошибки (или --strict и есть предупреждения).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import has_audio, resolve, setup_io, video_size  # noqa: E402
from build_layout import MODES, VIDEO_INPUTS, WITH_SLIDE  # noqa: E402

MIN_SEG = 1.5
PAD_IN = (0.05, 0.35)     # 80–150 мс + допуск на плавающие таймкоды Whisper
PAD_OUT = (0.10, 0.45)    # 150–250 мс + допуск
LAYOUT_HOLD = 8.0
SLIDE_GAP = 120.0
CALLOUT_GAP = 600.0
GRADES = {"none", "webcam_pop", "webcam_pro", "clarity", "warm_skin", "cool_clean"}


class Report:
    def __init__(self):
        self.errors, self.warns = [], []

    def err(self, msg):
        self.errors.append(msg)

    def warn(self, msg):
        self.warns.append(msg)

    def show(self, strict):
        for e in self.errors:
            print(f"  ОШИБКА   {e}")
        for w in self.warns:
            print(f"  ВНИМАНИЕ {w}")
        if not self.errors and not self.warns:
            print("  Всё чисто.")
        print(f"\nИтого: ошибок {len(self.errors)}, предупреждений {len(self.warns)}")
        return 1 if self.errors or (strict and self.warns) else 0


def load_words(paths):
    words = []
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            tr = json.load(fh)
        words += [(float(w["start"]), float(w["end"])) for w in tr.get("words", [])]
    words.sort()
    return words


def check_word_boundary(rep, i, seg, words):
    """Резать можно только в паузе между словами, с паддингом."""
    if not words:
        return
    a, b = float(seg["start"]), float(seg["end"])
    inside_a = [w for w in words if w[0] < a < w[1]]
    inside_b = [w for w in words if w[0] < b < w[1]]
    if inside_a:
        rep.err(f"сегмент {i}: начало {a:.2f}с внутри слова "
                f"({inside_a[0][0]:.2f}–{inside_a[0][1]:.2f}) — Hard Rule 5")
    if inside_b:
        rep.err(f"сегмент {i}: конец {b:.2f}с внутри слова "
                f"({inside_b[0][0]:.2f}–{inside_b[0][1]:.2f}) — Hard Rule 5")
    nxt = next((w for w in words if w[0] >= a), None)
    if nxt and not inside_a:
        gap = nxt[0] - a
        if gap < PAD_IN[0]:
            rep.warn(f"сегмент {i}: паддинг перед первым словом {gap*1000:.0f} мс "
                     f"(< 80 мс) — Whisper плавает, начало срежется")
        elif gap > PAD_IN[1] + 0.5:
            rep.warn(f"сегмент {i}: пауза перед первым словом {gap:.2f}с — "
                     "лишняя тишина в начале сегмента")
    prv = next((w for w in reversed(words) if w[1] <= b), None)
    if prv and not inside_b:
        gap = b - prv[1]
        if gap < PAD_OUT[0]:
            rep.warn(f"сегмент {i}: паддинг после последнего слова {gap*1000:.0f} мс "
                     "(< 150 мс) — хвост слова обрежется")


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("edl")
    ap.add_argument("--transcript", action="append", default=[])
    ap.add_argument("--callouts", default=None)
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()

    edl_path = os.path.abspath(args.edl)
    with open(edl_path, encoding="utf-8") as fh:
        edl = json.load(fh)
    base = os.path.dirname(edl_path)
    sources = {k: resolve(base, v) for k, v in edl["sources"].items()}
    segments = edl["segments"]
    rep = Report()

    for key, path in sources.items():
        if not os.path.exists(path):
            rep.err(f"источник «{key}» не найден: {path}")

    words = load_words(args.transcript) if args.transcript else []
    if not words and args.transcript:
        rep.warn("в транскриптах нет words[] — границы слов проверить нечем "
                 "(Hard Rule 6: нужен word-level, не SRT)")

    prev_end = None
    prev_layout, prev_layout_t = None, None
    last_slide_t = None
    final_t = 0.0

    for i, seg in enumerate(segments):
        a, b = float(seg.get("start", 0)), float(seg.get("end", 0))
        layout = seg.get("layout")
        dur = b - a

        if layout not in MODES:
            rep.err(f"сегмент {i}: неизвестная раскладка {layout!r}")
            continue
        if dur <= 0:
            rep.err(f"сегмент {i}: end <= start ({a:.2f} → {b:.2f})")
            continue
        if dur < MIN_SEG:
            rep.warn(f"сегмент {i}: длительность {dur:.2f}с < {MIN_SEG}с — "
                     "afade 30 мс съест края")
        if prev_end is not None and a < prev_end - 0.001:
            rep.err(f"сегмент {i}: перекрывает предыдущий "
                    f"({a:.2f} < {prev_end:.2f})")

        need = VIDEO_INPUTS.get(layout, 1)
        vids = seg.get("videos") or []
        if layout == "frame_duo" and len(vids) in (1, 2):
            need = len(vids)
        if len(vids) != need:
            rep.err(f"сегмент {i} ({layout}): нужно {need} видеовходов, дано {len(vids)}")
        for v in vids:
            if v not in sources:
                rep.err(f"сегмент {i}: источник «{v}» не описан в sources")

        if layout in WITH_SLIDE and not seg.get("slide"):
            rep.err(f"сегмент {i} ({layout}): раскладка требует slide")
        if seg.get("slide"):
            sp = resolve(base, seg["slide"])
            if not os.path.exists(sp):
                rep.err(f"сегмент {i}: слайд не найден: {seg['slide']}")
            elif video_size(sp) and video_size(sp) != (1920, 1080):
                rep.warn(f"сегмент {i}: слайд не 1920×1080 ({video_size(sp)})")
            if last_slide_t is not None and final_t - last_slide_t < SLIDE_GAP:
                rep.warn(f"сегмент {i}: слайд через {final_t - last_slide_t:.0f}с "
                         f"после предыдущего (< {SLIDE_GAP:.0f}с) — слайд должен "
                         "быть событием, а не фоном")
            last_slide_t = final_t

        akey = seg.get("audio")
        if akey and akey not in sources:
            rep.err(f"сегмент {i}: аудио-источник «{akey}» не описан")
        else:
            apath = sources.get(akey) if akey else (sources.get(vids[0]) if vids else None)
            if apath and os.path.exists(apath) and not has_audio(apath):
                rep.err(f"сегмент {i}: у источника звука нет аудиодорожки: {apath}")

        grade = seg.get("grade", "webcam_pop")
        if grade not in GRADES:
            rep.err(f"сегмент {i}: неизвестный грейд {grade!r} "
                    f"(есть: {', '.join(sorted(GRADES))})")

        crop = (seg.get("layout_params") or {}).get("crop")
        if crop and vids and os.path.exists(sources.get(vids[0], "")):
            size = video_size(sources[vids[0]])
            if size:
                cx, cy, cw, ch = (int(x) for x in crop)
                if cx < 0 or cy < 0 or cx + cw > size[0] or cy + ch > size[1]:
                    rep.err(f"сегмент {i}: crop {crop} выходит за кадр {size}")
                elif ch < size[1] * 0.2:
                    rep.warn(f"сегмент {i}: crop оставляет {ch}px по высоте — "
                             "проверь, не срезаны ли головы")

        if prev_layout is not None and layout != prev_layout:
            held = final_t - prev_layout_t
            if held < LAYOUT_HOLD:
                rep.warn(f"сегмент {i}: раскладка сменилась через {held:.1f}с "
                         f"(< {LAYOUT_HOLD:.0f}с) — «прыгающий» монтаж")
            prev_layout_t = final_t
        if prev_layout is None:
            prev_layout_t = final_t
        prev_layout = layout

        check_word_boundary(rep, i, seg, words)
        prev_end = b
        final_t += dur

    if args.callouts:
        with open(args.callouts, encoding="utf-8") as fh:
            spec = json.load(fh)
        times = sorted(float(c.get("t", c.get("start", 0))) for c in spec)
        for t in times:
            if t > final_t:
                rep.err(f"плашка на {t:.1f}с выходит за хронометраж финала "
                        f"({final_t:.1f}с) — таймкоды не пересчитаны в шкалу финала")
        for x, y in zip(times, times[1:]):
            if y - x < CALLOUT_GAP:
                rep.warn(f"плашки на {x:.0f}с и {y:.0f}с — интервал "
                         f"{(y-x)/60:.1f} мин (ориентир: 10–15 мин)")
        if times and len(times) > final_t / CALLOUT_GAP + 1:
            rep.warn(f"плашек {len(times)} на {final_t/60:.0f} мин — многовато")

    print(f"Проверка {edl_path}")
    print(f"Сегментов: {len(segments)}, финал по EDL: {final_t:.1f}с "
          f"({final_t/60:.1f} мин)\n")
    return rep.show(args.strict)


if __name__ == "__main__":
    sys.exit(main())
