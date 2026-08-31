#!/usr/bin/env python3
"""pack.py — сырые word-level транскрипты → packed.md, читаемый вид для анализа.

Использование:
    python pack.py --transcripts edit/transcripts --out edit/packed.md
    python pack.py --transcripts edit/transcripts --out edit/packed.md --by-file

По умолчанию все дорожки сливаются в ОДИН хронологический таймлайн — для
интервью это важно: агент видит диалог репликами, а не два монолога подряд.
`--by-file` возвращает старое поведение (блок на файл).

Фразы режутся на паузе >= 0.5с или смене спикера. Каждая строка:
    [012.34-018.20] S0 текст фразы
S0/S1... — спикеры по файлам (или имена из --speaker при транскрибации).
Это основной артефакт, по которому строится план монтажа: точность слов,
цена в токенах в 5–10 раз ниже сырого JSON.
"""
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import setup_io  # noqa: E402

GAP_S = 0.5


def load_words(path):
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    speaker = data.get("speaker") or os.path.splitext(os.path.basename(path))[0]
    words = [(w["start"], w["end"], w["word"].strip()) for w in data.get("words", [])
             if w["word"].strip()]
    if not words:  # бэкенд без word-level: хотя бы фразы
        words = [(s["start"], s["end"], s["text"].strip())
                 for s in data.get("segments", []) if s.get("text", "").strip()]
    return speaker, data.get("duration_s"), words


def phrases(words, gap=GAP_S):
    """[(start, end, text)] — фразы по паузам."""
    out, cur_start, cur_end, buf = [], None, None, []
    for start, end, word in words:
        if cur_end is not None and start - cur_end >= gap:
            out.append((cur_start, cur_end, " ".join(buf)))
            cur_start, buf = None, []
        if cur_start is None:
            cur_start = start
        cur_end = end
        buf.append(word)
    if buf:
        out.append((cur_start, cur_end, " ".join(buf)))
    return out


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("--transcripts", required=True, help="папка с JSON от transcribe.py")
    ap.add_argument("--out", required=True)
    ap.add_argument("--gap", type=float, default=GAP_S, help="пауза разрыва фразы, сек")
    ap.add_argument("--by-file", action="store_true",
                    help="блок на файл вместо общего таймлайна")
    args = ap.parse_args()

    paths = sorted(glob.glob(os.path.join(args.transcripts, "*.json")))
    if not paths:
        sys.exit(f"В {args.transcripts} нет JSON-транскриптов")

    speakers, docs = {}, []
    for p in paths:
        speaker, dur, words = load_words(p)
        if speaker not in speakers:
            speakers[speaker] = f"S{len(speakers)}"
        docs.append((p, speaker, speakers[speaker], dur, phrases(words, args.gap)))

    legend = ", ".join(f"{tag} = {name}" for name, tag in speakers.items())
    lines = [f"<!-- speakers: {legend} -->",
             "<!-- формат: [начало-конец в секундах ИСХОДНИКА] спикер текст -->", ""]

    if args.by_file:
        for path, speaker, tag, dur, phr in docs:
            dur_s = f"{dur:.1f}s" if dur else "?"
            lines.append(f"## {os.path.basename(path)}  (speaker: {tag} / {speaker}, "
                         f"duration: {dur_s}, {len(phr)} phrases)\n")
            for start, end, text in phr:
                lines.append(f"  [{start:07.2f}-{end:07.2f}] {tag} {text}")
            lines.append("")
    else:
        merged = [(s, e, tag, text)
                  for _, _, tag, _, phr in docs for s, e, text in phr]
        merged.sort(key=lambda x: (x[0], x[1]))
        total = max((e for _, e, _, _ in merged), default=0.0)
        lines.append(f"## Общий таймлайн ({len(merged)} фраз, до {total/60:.1f} мин)\n")
        prev_end, prev_tag = None, None
        for start, end, tag, text in merged:
            mark = ""
            if prev_end is not None and start - prev_end >= 3.0:
                mark = f"  <!-- пауза {start - prev_end:.1f}с -->"
            if prev_tag and tag != prev_tag and prev_end is not None and start < prev_end - 0.3:
                mark += "  <!-- перебивание -->"
            lines.append(f"  [{start:07.2f}-{end:07.2f}] {tag} {text}{mark}")
            prev_end = max(prev_end or 0.0, end)
            prev_tag = tag

    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    total_phr = sum(len(d[4]) for d in docs)
    print(f"packed.md: {args.out}")
    print(f"Спикеры: {legend}")
    print(f"Фраз всего: {total_phr}"
          + ("  (общий таймлайн)" if not args.by_file else "  (по файлам)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
