#!/usr/bin/env python3
"""gen_callouts.py — точные таймкоды плашек из пословного транскрипта.

Использование:
    python gen_callouts.py --spec edit/callouts_src.json \
        --transcript edit/transcripts/comp.json --edl edit/edl.json \
        --out edit/callouts.json

На вход — тезисы с ключевой фразой для поиска (агент пишет их по packed.md):

    [{"keyword": "ни одного слайда", "after": 400,
      "title": "Ни одного слайда руками", "sub": "презентация собрана агентом",
      "d": 5.0}]

  keyword — кусок фразы (регистр не важен, пробелы игнорируются при поиске);
  after   — искать не раньше этой секунды ИСХОДНИКА (снимает ложные совпадения);
  d       — сколько плашка висит, сек (по умолчанию 5).

На выход — callouts.json для callouts.py, где `t` привязан к ФИНАЛУ фразы
(конец последнего слова: плашка подтверждает сказанное, а не опережает) и
пересчитан в шкалу финала по вырезам EDL.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import hhmmss, setup_io  # noqa: E402


def load_keeps(path):
    with open(path, encoding="utf-8") as fh:
        edl = json.load(fh)
    segs = sorted(((float(s["start"]), float(s["end"])) for s in edl["segments"]),
                  key=lambda x: x[0])
    merged = []
    for a, b in segs:
        if merged and a <= merged[-1][1] + 0.05:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def src_to_final(t, keeps):
    """final_t = t - сумма вырезов до t; внутри выреза — прижать к его началу."""
    cut = keeps[0][0]
    if t <= keeps[0][0]:
        return 0.0
    for i in range(1, len(keeps)):
        gap_s, gap_e = keeps[i - 1][1], keeps[i][0]
        if gap_e <= t:
            cut += gap_e - gap_s
        elif gap_s < t < gap_e:
            return gap_s - cut
        else:
            break
    return max(0.0, t - cut)


def find_phrase(words, keyword, after=0.0):
    """(конец последнего слова фразы, контекст) или (None, None).

    Ищем по строке без пробелов — так «200 баксов» найдётся, даже если Whisper
    разбил слова иначе.
    """
    joined, spans = "", []
    for w in words:
        token = re.sub(r"\s+", "", w["word"])
        spans.append((len(joined), len(joined) + len(token), w))
        joined += token
    low = joined.lower()
    needle = re.sub(r"\s+", "", keyword).lower()
    if not needle:
        return None, None
    pos = low.find(needle)
    while pos != -1:
        end_char = pos + len(needle) - 1
        starts = [i for i, (cs, ce, _) in enumerate(spans) if cs <= pos < ce] or \
                 [i for i, (cs, _, _) in enumerate(spans) if cs <= pos]
        ends = [i for i, (cs, ce, _) in enumerate(spans) if cs <= end_char < ce] or \
               [i for i, (cs, _, _) in enumerate(spans) if cs <= end_char]
        if starts and ends and float(spans[starts[-1]][2]["start"]) >= after:
            lo, hi = max(0, starts[-1] - 5), min(len(spans), ends[-1] + 6)
            ctx = " ".join(w["word"].strip() for _, _, w in spans[lo:hi])
            return float(spans[ends[-1]][2]["end"]), ctx
        pos = low.find(needle, pos + 1)
    return None, None


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True, help="тезисы с ключевыми фразами")
    ap.add_argument("--transcript", required=True, help="word-level JSON")
    ap.add_argument("--edl", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    with open(args.spec, encoding="utf-8") as fh:
        specs = json.load(fh)
    with open(args.transcript, encoding="utf-8") as fh:
        words = json.load(fh).get("words", [])
    if not words:
        sys.exit("В транскрипте нет words[] — нужен word-level (Hard Rule 6).")
    keeps = load_keeps(args.edl)

    out, report, missed = [], [], []
    for spec in specs:
        kw = spec.get("keyword") or spec.get("kw", "")
        t_src, ctx = find_phrase(words, kw, float(spec.get("after", 0)))
        if t_src is None:
            missed.append(kw)
            continue
        ft = round(src_to_final(t_src, keeps), 2)
        out.append({"t": ft, "d": float(spec.get("d", spec.get("duration", 5.0))),
                    "title": spec["title"], "sub": spec.get("sub", spec.get("subtitle", ""))})
        report.append((ft, t_src, spec["title"], ctx))

    out.sort(key=lambda c: c["t"])
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)

    print(f"{args.out}: {len(out)} плашек")
    for ft, t_src, title, ctx in sorted(report):
        print(f"  {hhmmss(ft)} (исходник {hhmmss(t_src)})  {title:<34} | ...{ctx}...")
    if missed:
        print("\nНе найдено в транскрипте (проверь ключевые фразы): "
              + ", ".join(f"«{m}»" for m in missed))
    if len(out) >= 2:
        gaps = [b["t"] - a["t"] for a, b in zip(out, out[1:])]
        if min(gaps) < 600:
            print(f"\nВНИМАНИЕ: минимальный интервал между плашками "
                  f"{min(gaps)/60:.1f} мин. Ориентир — 10–15 минут.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
