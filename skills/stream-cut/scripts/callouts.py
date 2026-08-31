#!/usr/bin/env python3
"""callouts.py — всплывающие плашки «важный момент» поверх готового видео.

Использование:
    python callouts.py final.mp4 --spec edit/callouts.json -o final_callouts.mp4
    python callouts.py final.mp4 --spec edit/callouts.json --srt edit/final.srt \
        -o final_callouts.mp4          # + вжечь субтитры В ЭТОМ ЖЕ проходе

spec JSON: [{"t": 3.0, "d": 4.5, "title": "Короткий тезис", "sub": "уточнение"}]
  t (или start) — появление, сек; d (или duration) — сколько висит;
  sub (или subtitle) — необязательная вторая строка.
Опции: --no-sound (без pop-звука), --pos left|center, --crf, --preset, --font.

Дизайн: тёмная карточка со скруглением, тонкая акцентная полоса слева (4px),
белый bold-заголовок + серая подпись по центру карточки, БЕЗ тени (на светлом
фоне тень выглядит грязным ореолом). Выезд снизу с ease-out, fade 0.25с,
лёгкий pop-звук (можно выключить).

Это пост-проход поверх утверждённого финала: перекодирует видео один раз
(CRF 18 + preset slow — заодно финальное сжатие мастера).
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import duration_of, setup_io, video_size  # noqa: E402

ACCENT = (255, 106, 40)      # оранжевый акцент
BG = (16, 16, 21, 232)       # тёмная карточка
WHITE = (255, 255, 255, 255)
GRAY = (255, 255, 255, 175)

FONT_CANDIDATES_BOLD = [
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]
FONT_CANDIDATES_REG = [
    r"C:\Windows\Fonts\arial.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
]


def find_font(cands, override=None):
    for p in ([override] if override else []) + cands:
        if p and os.path.exists(p):
            return p
    sys.exit("Не нашёл шрифт с кириллицей (arial/segoe/dejavu). "
             "Укажи файл ключом --font.")


def make_banner(title, sub, path, scale=1.0, font_bold=None, font_reg=None):
    """Рисуем плашку в 2x для чёткости, ffmpeg потом даунскейлит."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        raise SystemExit("Нужен Pillow: pip install pillow "
                         "(проверяется в scripts/doctor.py)")
    S = max(1, int(round(2 * scale)))
    f_title = ImageFont.truetype(find_font(FONT_CANDIDATES_BOLD, font_bold), int(46 * S))
    f_sub = ImageFont.truetype(find_font(FONT_CANDIDATES_REG, font_reg), int(30 * S))
    pad_x, pad_y, bar_w, gap = int(34 * S), int(24 * S), int(4 * S), int(34 * S)
    r = int(28 * S)

    d = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    tw = d.textlength(title, font=f_title)
    sw = d.textlength(sub, font=f_sub) if sub else 0
    text_w = int(max(tw, sw))
    W = pad_x * 2 + bar_w + gap + text_w
    title_h = int(56 * S)
    sub_h = int(40 * S) if sub else 0
    H = pad_y * 2 + title_h + sub_h

    img = Image.new("RGBA", (W + 8 * S, H + 8 * S), (0, 0, 0, 0))
    ox = oy = int(4 * S)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([ox, oy, ox + W, oy + H], radius=r, fill=BG)
    # Акцентная полоса слева: рисуем акцентную копию карточки на отдельном
    # слое и проявляем только вертикальную полоску bar_w — левый край полосы
    # повторяет скругление карточки ровно, без остатков и костылей.
    bar_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(bar_layer).rounded_rectangle([ox, oy, ox + W, oy + H],
                                                radius=r, fill=ACCENT + (255,))
    strip = Image.new("L", img.size, 0)
    ImageDraw.Draw(strip).rectangle([ox, oy, ox + bar_w, oy + H], fill=255)
    img.paste(bar_layer, (0, 0), strip)
    # Текст — каждая строка по центру карточки по горизонтали.
    d.text((ox + (W - tw) / 2, oy + pad_y - int(4 * S)), title, font=f_title, fill=WHITE)
    if sub:
        d.text((ox + (W - sw) / 2, oy + pad_y + title_h - int(6 * S)), sub,
               font=f_sub, fill=GRAY)
    img.save(path)
    return img.size


def run(cmd, label):
    p = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        sys.exit(f"ffmpeg упал на «{label}»:\n"
                 + "\n".join((p.stderr or "").splitlines()[-12:]))


def norm_spec(raw):
    """Принимаем оба набора ключей: t/d/sub и start/duration/subtitle."""
    out = []
    for i, c in enumerate(raw):
        title = c.get("title")
        if not title:
            sys.exit(f"плашка {i}: нет title")
        out.append({
            "t": float(c.get("t", c.get("start", 0.0))),
            "d": float(c.get("d", c.get("duration", 4.0))),
            "title": title,
            "sub": c.get("sub", c.get("subtitle", "")) or "",
        })
    out.sort(key=lambda c: c["t"])
    return out


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--spec", required=True)
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--no-sound", action="store_true")
    ap.add_argument("--pos", choices=["left", "center"], default="left")
    ap.add_argument("--srt", default=None,
                    help="вжечь субтитры в этом же проходе (последними, Hard Rule 2)")
    ap.add_argument("--crf", type=int, default=18,
                    help="качество x264 (18 — мастер, 19–20 — визуально прозрачное сжатие)")
    ap.add_argument("--preset", default="slow")
    ap.add_argument("--font", default=None, help="ttf для заголовка")
    ap.add_argument("--font-regular", default=None, help="ttf для подписи")
    args = ap.parse_args()

    with open(args.spec, encoding="utf-8") as fh:
        spec = norm_spec(json.load(fh))
    if not spec:
        sys.exit("В spec нет ни одной плашки — делать нечего.")

    size = video_size(args.video)
    if not size:
        sys.exit(f"Не читается видео: {args.video}")
    VW, VH = size
    dur = duration_of(args.video)
    late = [c for c in spec if c["t"] > dur]
    if late:
        sys.exit(f"{len(late)} плашек стоят позже конца ролика ({dur:.1f}с) — "
                 "похоже, таймкоды не пересчитаны в шкалу финала.")

    work = os.path.join(os.path.dirname(os.path.abspath(args.output)) or ".", "_callouts")
    os.makedirs(work, exist_ok=True)

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", args.video]
    fc, aud_labels = [], []
    margin_x, margin_y = int(VW * 0.0375), int(VH * 0.083)

    for i, c in enumerate(spec):
        png = os.path.join(work, f"banner_{i}.png")
        w, h = make_banner(c["title"], c["sub"], png, scale=VW / 1920,
                           font_bold=args.font, font_reg=args.font_regular)
        idx = i + 1
        cmd += ["-loop", "1", "-framerate", "30", "-i", png]
        t0, t1 = c["t"], c["t"] + c["d"]
        x = "(W-w)/2" if args.pos == "center" else str(margin_x)
        y0 = VH - margin_y - h // 2  # h в 2x → на экране h/2
        # ease-out: (1-p)^2, p = min(1, (t-t0)/0.35); старт ниже экрана
        y = f"{y0}+(1-min(1,(t-{t0})/0.35))^2*({h // 2 + margin_y})"
        fc.append(f"[{idx}:v]scale=iw/2:ih/2,format=rgba,"
                  f"fade=t=in:st={t0}:d=0.25:alpha=1,"
                  f"fade=t=out:st={t1 - 0.3}:d=0.3:alpha=1[b{i}]")
        base = "0:v" if i == 0 else f"v{i - 1}"
        fc.append(f"[{base}][b{i}]overlay=x={x}:y='{y}':"
                  f"enable='between(t,{t0},{t1})'[v{i}]")
        if not args.no_sound:
            pop_at = int(t0 * 1000 + 350)
            fc.append(f"sine=frequency=740:duration=0.09:sample_rate=48000,"
                      f"afade=t=out:st=0:d=0.09,volume=0.20,"
                      f"adelay={pop_at}|{pop_at}[p{i}]")
            aud_labels.append(f"[p{i}]")

    last_v = f"v{len(spec) - 1}"
    if args.srt:  # субтитры — последний фильтр цепочки (Hard Rule 2)
        srt = os.path.abspath(args.srt).replace("\\", "/").replace(":", "\\:")
        fc.append(f"[{last_v}]subtitles='{srt}'[vsub]")
        last_v = "vsub"

    if aud_labels:
        fc.append("[0:a]aresample=48000[a0]")
        fc.append("[a0]" + "".join(aud_labels)
                  + f"amix=inputs={1 + len(aud_labels)}:normalize=0[aout]")
        amap = "[aout]"
    else:
        amap = "0:a"

    cmd += ["-filter_complex", ";".join(fc), "-map", f"[{last_v}]", "-map", amap,
            "-t", f"{dur:.3f}",
            "-c:v", "libx264", "-preset", args.preset, "-crf", str(args.crf),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart", args.output]
    run(cmd, "callouts")
    print(f"Готово: {args.output} ({len(spec)} плашек, {VW}x{VH}"
          + (", субтитры вжарены" if args.srt else "") + ")")
    density = len(spec) / max(1.0, dur / 60)
    if density > 1 / 8:
        print(f"ВНИМАНИЕ: {len(spec)} плашек на {dur/60:.0f} мин — это часто. "
              "Ориентир: одна на 10–15 минут, только реально важные тезисы.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
