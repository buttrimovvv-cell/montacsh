#!/usr/bin/env python3
"""deliver.py — финальные артефакты: final.srt и chapters.txt, retimed по EDL.

Использование:
    python deliver.py edit/edl.json --transcript edit/transcripts/a.json \
        [--transcript edit/transcripts/b.json] --srt edit/final.srt

    python deliver.py edit/edl.json --chapters edit/chapters_src.txt \
        --chapters-out edit/chapters.txt

Транскриптов можно передать несколько (Zoom с отдельной дорожкой на участника):
реплики сливаются в один хронологический таймлайн, при перекрытии не
склеиваются. Каждая фраза обрезается по границам оставленных (keep) сегментов
EDL и пересчитывается во временную шкалу финала; куски, попавшие в вырезы,
пропускаются.

Главы: на вход строки «<таймкод исходника> Название» (`00:12:41 Название`,
`761.5 Название` или `761.5|Название`), на выход — chapters.txt в шкале ФИНАЛА,
как того требует YouTube.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import hhmmss, setup_io  # noqa: E402

MAX_LINE = 42          # символов в строке субтитра
MAX_LINES = 2
MIN_CUE = 0.8          # короче — читать невозможно
TC_RE = re.compile(r"^\s*(?:(\d+):)?(\d{1,2}):(\d{2}(?:\.\d+)?)\s*[|\t ]\s*(.+)$")
SEC_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[|\t ]\s*(.+)$")


def load_keeps(edl_path):
    with open(edl_path, encoding="utf-8") as fh:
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


def src_to_final(t, keeps, snap=None):
    """Исходный таймкод -> финальный.

    None, если точка внутри выреза; snap="prev"/"next" притягивает к ближайшей
    сохранённой границе (нужно для глав и краёв фраз).
    """
    cut = keeps[0][0]
    if t < keeps[0][0]:
        return 0.0 if snap else None
    for i in range(1, len(keeps)):
        gap_s, gap_e = keeps[i - 1][1], keeps[i][0]
        if gap_e <= t:
            cut += gap_e - gap_s
        elif gap_s < t < gap_e:
            if snap == "prev":
                return gap_s - cut
            if snap == "next":
                return gap_e - (cut + gap_e - gap_s)
            return None
        else:
            break
    if t > keeps[-1][1]:
        return keeps[-1][1] - cut if snap else None
    return t - cut


def fmt(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def wrap(text, max_line=MAX_LINE, max_lines=MAX_LINES):
    """Текст -> список блоков по <=2 строки <=42 символа."""
    words, lines, cur = text.split(), [], ""
    for w in words:
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= max_line:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return ["\n".join(lines[i:i + max_lines]) for i in range(0, len(lines), max_lines)] or [""]


def collect_cues(transcripts, keeps, with_speaker):
    raw = []
    for path in transcripts:
        with open(path, encoding="utf-8") as fh:
            tr = json.load(fh)
        tag = tr.get("speaker") or os.path.splitext(os.path.basename(path))[0]
        for seg in tr.get("segments", []):
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            raw.append((float(seg["start"]), float(seg["end"]), tag, text))
    raw.sort(key=lambda x: (x[0], x[1]))

    cues = []
    for a, b, tag, text in raw:
        fa = src_to_final(a, keeps, snap="next")
        fb = src_to_final(b, keeps, snap="prev")
        if fa is None or fb is None or fb - fa < 0.3:
            continue  # фраза целиком вырезана
        if with_speaker and len(set(t for _, _, t, _ in raw)) > 1:
            text = f"{tag}: {text}"
        blocks = wrap(text)
        span = (fb - fa) / len(blocks)
        for i, block in enumerate(blocks):
            cues.append([fa + i * span, fa + (i + 1) * span, block])

    cues.sort(key=lambda c: c[0])
    out = []
    for cue in cues:
        if out and cue[0] < out[-1][1]:      # реплики наложились (перебивание)
            out[-1][1] = min(out[-1][1], cue[0])
            if out[-1][1] - out[-1][0] < 0.2:
                out.pop()
        if cue[1] - cue[0] >= 0.2:
            cue[1] = max(cue[1], cue[0] + MIN_CUE)
            out.append(cue)
    for i in range(len(out) - 1):            # не наезжать на следующую
        out[i][1] = min(out[i][1], out[i + 1][0] - 0.01)
    return [c for c in out if c[1] > c[0]]


def parse_chapter_line(line):
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    m = TC_RE.match(line)
    if m:
        h = int(m.group(1) or 0)
        return h * 3600 + int(m.group(2)) * 60 + float(m.group(3)), m.group(4).strip()
    m = SEC_RE.match(line)
    if m:
        return float(m.group(1)), m.group(2).strip()
    return None


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("edl")
    ap.add_argument("--transcript", action="append", default=[],
                    help="JSON от transcribe.py; можно указать несколько раз")
    ap.add_argument("--srt", default=None)
    ap.add_argument("--speaker-prefix", action="store_true",
                    help="дописывать «Имя: » в субтитры (для многоголосых записей)")
    ap.add_argument("--chapters", default=None,
                    help="файл глав в таймкодах ИСХОДНИКА")
    ap.add_argument("--chapters-out", default=None)
    args = ap.parse_args()

    keeps = load_keeps(args.edl)
    total_final = sum(b - a for a, b in keeps)

    if args.srt:
        if not args.transcript:
            sys.exit("--srt требует хотя бы один --transcript")
        cues = collect_cues(args.transcript, keeps, args.speaker_prefix)
        with open(args.srt, "w", encoding="utf-8") as fh:
            for i, (a, b, text) in enumerate(cues, 1):
                fh.write(f"{i}\n{fmt(a)} --> {fmt(b)}\n{text}\n\n")
        print(f"SRT: {len(cues)} реплик из {len(args.transcript)} дорожек -> {args.srt}")

    if args.chapters:
        out_path = args.chapters_out or os.path.join(
            os.path.dirname(os.path.abspath(args.chapters)), "chapters.txt")
        rows, skipped = [], 0
        with open(args.chapters, encoding="utf-8") as fh:
            for line in fh:
                parsed = parse_chapter_line(line)
                if not parsed:
                    if line.strip():
                        skipped += 1
                    continue
                t, title = parsed
                ft = src_to_final(t, keeps, snap="next")
                if ft is None:
                    skipped += 1
                    continue
                rows.append((max(0.0, ft), title))
        rows.sort()
        if rows and rows[0][0] > 0.5:
            print("ВНИМАНИЕ: первая глава не с 00:00 — YouTube требует нулевую.")
        if rows:
            rows[0] = (0.0, rows[0][1])
        merged = []
        for t, title in rows:  # главы короче 10с YouTube не принимает
            if merged and t - merged[-1][0] < 10:
                continue
            merged.append((t, title))
        with open(out_path, "w", encoding="utf-8") as fh:
            for t, title in merged:
                fh.write(f"{hhmmss(t)} {title}\n")
        print(f"Главы: {len(merged)} шт -> {out_path}"
              + (f" (пропущено строк: {skipped})" if skipped else ""))
        if len(merged) < 3:
            print("ВНИМАНИЕ: глав меньше трёх — YouTube не покажет оглавление.")

    if not args.srt and not args.chapters:
        sys.exit("Нечего делать: укажи --srt и/или --chapters")
    print(f"Длительность финала по EDL: {total_final:.1f}с ({total_final/60:.1f} мин)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
