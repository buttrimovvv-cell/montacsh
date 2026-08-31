#!/usr/bin/env python3
"""build_layout.py — генерация filter_complex для раскладок.

Использование (отладка):
    python build_layout.py --mode slide_right
    python build_layout.py --mode zoom_duo --crop 0,288,1920,540
    python build_layout.py --mode duo_slide --width 1280 --height 720

Импорт из render.py:
    from build_layout import video_chain
    fc = video_chain("duo_slide", n_videos=2, has_slide=True, W=1920, H=1080)

Конвенция входов: [0:v], [1:v] — камеры (порядок = порядок в EDL),
[s:v] — слайд (render.py подставляет реальный индекс). Выход — метка [vout].
Камеры масштабируются с заполнением зоны (scale increase + crop), слайды и
экраны вписываются (scale decrease + паддинг фоном) — картинку не режем.

`layout_params.crop = [x, y, w, h]` работает для ЛЮБОЙ раскладки и режет
первый вход ДО всей остальной геометрии. Это ключ к композитным записям Zoom,
где чёрные поля запечены в файл: один и тот же crop чинит и `full`, и
`punch_in`, и `slide_pip`, и zoom-раскладки.
"""
import os

CANVAS = (1920, 1080)
BG = "0x0A0A0A"


def _fill(src, w, h, out):
    """Видео -> зона w×h, кадрирование по центру (crop)."""
    return (f"[{src}]scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h},setsar=1[{out}]")


def _fit(src, w, h, out):
    """Картинка/видео -> вписать в w×h без кадрирования."""
    return (f"[{src}]scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"setsar=1[{out}]")


def video_chain(mode, n_videos=1, has_slide=False, W=CANVAS[0], H=CANVAS[1], params=None):
    """Вернуть filter_complex (строку), завершающийся меткой [vout]."""
    params = params or {}
    k = W / CANVAS[0]  # масштаб для preview-размеров
    s = lambda x: max(2, int(round(x * k)) & ~1)  # noqa: E731 — чётные размеры
    c = []

    # Общий пре-кроп первого входа: снимает запечённые чёрные поля Zoom.
    v0 = "0:v"
    crop = params.get("crop")
    if crop:
        cx, cy, cw, ch = (int(x) for x in crop)
        c.append(f"[0:v]crop={cw}:{ch}:{cx}:{cy},setsar=1[src0]")
        v0 = "src0"

    if mode == "full":
        c.append(_fill(v0, W, H, "vout"))

    elif mode == "punch_in":
        # Акцентный зум для коротких битов 2–5с: оживляет статичную голову и
        # маскирует склейку. Через scale increase + crop — без искажения
        # пропорций, даже если исходник не 16:9 (Zoom пишет 1920×1118 и т.п.).
        z = float(params.get("zoom", 1.3))
        c.append(f"[{v0}]scale={int(W*z)}:{int(H*z)}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{H},setsar=1[vout]")

    elif mode == "duo":
        hw = (W // 2) & ~1
        c.append(_fill(v0, hw, H, "v0"))
        c.append(_fill("1:v", W - hw, H, "v1"))
        c.append("[v0][v1]hstack=inputs=2[vout]")

    elif mode == "slide_right":
        # Фон = слайд 1920×1080 (у DeckCraft зона спикера = левая треть).
        # Камера вписывается в левую зону поверх.
        zone_w = s(params.get("zone_w", 640))
        c.append(_fit("s:v", W, H, "bg"))
        c.append(f"[bg]pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color={BG}[bgp]")
        c.append(_fill(v0, zone_w, H, "cam"))
        c.append("[bgp][cam]overlay=0:0[vout]")

    elif mode == "duo_slide":
        # Спикеры по бокам (по 420px в 1080p), слайд в центре.
        side = s(420)
        mid = W - 2 * side
        c.append(f"color=c={BG}:s={W}x{H}[bg]")
        c.append(_fill(v0, side, H, "camL"))
        c.append(_fill("1:v", side, H, "camR"))
        c.append(_fit("s:v", mid, s(950), "slide"))
        c.append("[bg][camL]overlay=0:0[t1]")
        c.append(f"[t1][camR]overlay={W - side}:0[t2]")
        c.append(f"[t2][slide]overlay={side}+({mid}-w)/2:({H}-h)/2[vout]")

    elif mode == "screen_full":
        c.append(_fit(v0, W, H, "scr"))
        c.append(f"[scr]pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color={BG}[vout]")

    elif mode == "screen_pip":
        # Экран на весь кадр + камера спикера в правом нижнем углу.
        pip_w = s(360)
        pip_h = int(pip_w * 9 / 16) & ~1
        margin = s(32)
        c.append(_fit(v0, W, H, "scr"))
        c.append(f"[scr]pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color={BG}[bg]")
        c.append(_fill("1:v", pip_w, pip_h, "pip"))
        c.append(f"[bg][pip]overlay={W - pip_w - margin}:{H - pip_h - margin}[vout]")

    elif mode == "slide_full":
        # Слайд на весь кадр (говорящей головы в кадре нет).
        c.append(_fit("s:v", W, H, "bg"))
        c.append(f"[bg]pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color={BG}[vout]")

    elif mode == "slide_pip":
        # Видео на весь кадр + слайд плашкой в правом ВЕРХНЕМ углу
        # (низ зарезервирован под субтитры).
        pip_w = s(params.get("pip_w", 560))
        pip_h = int(pip_w * 9 / 16) & ~1
        margin = s(32)
        c.append(_fill(v0, W, H, "bg"))
        c.append(_fit("s:v", pip_w, pip_h, "pip"))
        c.append(f"[bg][pip]overlay={W - pip_w - margin}:{margin}[vout]")

    # --- Zoom-композит: один вход = вся запись ---

    elif mode == "zoom_duo":
        # Полоса 32:9 (две камеры 16:9 рядом): делим пополам и каждого спикера
        # заполняем на свою половину кадра. crop (см. выше) уже снял поля.
        hw = (W // 2) & ~1
        c.append(f"[{v0}]split=2[bL][bR]")
        c.append(f"[bL]crop=iw/2:ih:0:0,scale={hw}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={hw}:{H},setsar=1[v0s]")
        c.append(f"[bR]crop=iw/2:ih:iw/2:0,scale={W-hw}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={W-hw}:{H},setsar=1[v1s]")
        c.append("[v0s][v1s]hstack=inputs=2[vout]")

    elif mode == "zoom_blur":
        # Узкий контент (слайд, форма, телефон): вписать, фон — размытый зум.
        c.append(f"[{v0}]split=2[zbg][zfg]")
        c.append(f"[zbg]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                 f"gblur=sigma={params.get('blur', 40)},eq=brightness=-0.06[bgb]")
        c.append(f"[zfg]scale={W}:{H}:force_original_aspect_ratio=decrease,setsar=1[fgs]")
        c.append("[bgb][fgs]overlay=(W-w)/2:(H-h)/2[vout]")

    elif mode == "zoom_screen":
        # Демонстрация экрана почти во весь кадр: заполнить после снятия полей.
        c.append(_fill(v0, W, H, "vout"))

    # --- «Оформленные» раскладки: карточки со скруглением на бренд-фоне ---
    # Требуют params: plate/mask_a/mask_b(/mask_s) — индексы входов-ассетов,
    # cards — геометрия. Ассеты генерит frame_assets() (вызывает render.py).

    elif mode == "frame_duo":
        card_w, card_h, mx, my, gap = params["cards"]
        p, ma, mb = params["plate"], params["mask_a"], params["mask_b"]
        if n_videos == 1:  # композит: один вход, делим пополам
            c.append(f"[{v0}]split=2[zbL][zbR]")
            c.append("[zbL]crop=iw/2:ih:0:0[srL]")
            c.append("[zbR]crop=iw/2:ih:iw/2:0[srR]")
        else:
            c.append(f"[{v0}]copy[srL]")
            c.append("[1:v]copy[srR]")
        c.append(f"[srL]scale={card_w}:{card_h}:force_original_aspect_ratio=increase,"
                 f"crop={card_w}:{card_h},setsar=1,format=rgba[cA]")
        c.append(f"[srR]scale={card_w}:{card_h}:force_original_aspect_ratio=increase,"
                 f"crop={card_w}:{card_h},setsar=1,format=rgba[cB]")
        c.append(f"[cA][{ma}:v]alphamerge[cAm]")
        c.append(f"[cB][{mb}:v]alphamerge[cBm]")
        c.append(f"[{p}:v]format=rgba[bg]")
        c.append(f"[bg][cAm]overlay={mx}:{my}[t1]")
        c.append(f"[t1][cBm]overlay={mx + card_w + gap}:{my}[vout]")

    elif mode == "frame_screen":
        # Спикеры карточками в колонке слева, экран в большой карточке справа.
        # 3 видеовхода: camL, camR, screen (порядок = порядок в EDL).
        col_w, card_h, mx, my, gapv, sx, sy, sw, sh = params["cards"]
        p, ma, ms = params["plate"], params["mask_a"], params["mask_s"]
        c.append(f"[{v0}]scale={col_w}:{card_h}:force_original_aspect_ratio=increase,"
                 f"crop={col_w}:{card_h},setsar=1,format=rgba[cA]")
        c.append(f"[1:v]scale={col_w}:{card_h}:force_original_aspect_ratio=increase,"
                 f"crop={col_w}:{card_h},setsar=1,format=rgba[cB]")
        c.append(f"[2:v]scale={sw}:{sh}:force_original_aspect_ratio=decrease,setsar=1,"
                 f"format=rgba,pad={sw}:{sh}:(ow-iw)/2:(oh-ih)/2:color=0x00000000[cS]")
        c.append(f"[cA][{ma}:v]alphamerge[cAm]")
        c.append(f"[cB][{ma}:v]alphamerge[cBm]")
        c.append(f"[cS][{ms}:v]alphamerge[cSm]")
        c.append(f"[{p}:v]format=rgba[bg]")
        c.append(f"[bg][cAm]overlay={mx}:{my}[t1]")
        c.append(f"[t1][cBm]overlay={mx}:{my + card_h + gapv}[t2]")
        c.append(f"[t2][cSm]overlay={sx}:{sy}[vout]")

    else:
        raise ValueError(f"Неизвестная раскладка: {mode}. Доступны: {', '.join(MODES)}")

    return ";".join(c)


MODES = ["full", "punch_in", "duo", "slide_right", "duo_slide", "screen_full",
         "screen_pip", "slide_full", "slide_pip",
         "zoom_duo", "zoom_blur", "zoom_screen",
         "frame_duo", "frame_screen"]

FRAME_MODES = ("frame_duo", "frame_screen")
# Сколько видеовходов ждёт раскладка (frame_duo — 2 при мультикаме, 1 в композите)
VIDEO_INPUTS = {"duo": 2, "duo_slide": 2, "screen_pip": 2, "frame_screen": 3}
# Раскладкам нужен вход слайда
WITH_SLIDE = ("slide_right", "duo_slide", "slide_full", "slide_pip")


def frame_geometry(mode, W, H):
    """Геометрия карточек (масштабируется от 1080p)."""
    s = lambda x: max(2, int(round(x * W / CANVAS[0])) & ~1)  # noqa: E731
    if mode == "frame_duo":
        mx, my, gap = s(56), s(64), s(32)
        card_w = ((W - 2 * mx - gap) // 2) & ~1
        card_h = H - 2 * my
        return {"cards": (card_w, card_h, mx, my, gap),
                "rects": [(mx, my, card_w, card_h), (mx + card_w + gap, my, card_w, card_h)],
                "radius": s(40)}
    mx, my, gapv = s(48), s(48), s(24)
    col_w, card_h = s(440), s(248)
    sx, sy = mx + col_w + s(28), my
    sw, sh = W - sx - mx, H - 2 * my
    return {"cards": (col_w, card_h, mx, my, gapv, sx, sy, sw, sh),
            "rects": [(mx, my, col_w, card_h), (mx, my + card_h + gapv, col_w, card_h),
                      (sx, sy, sw, sh)],
            "radius": s(28)}


def frame_assets(mode, W, H, out_dir):
    """Сгенерировать (один раз) пластину-фон и маски скруглений для frame-режима.

    Возвращает {"plate": path, "masks": {...}, "cards": геометрия}.
    Маски — grayscale PNG (белое = видно), для alphamerge.
    Обводка рисуется СНАРУЖИ карточки (радиус + ширина), иначе карточка
    ложится ровно поверх неё и рамки не видно.
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        raise SystemExit(
            "Для раскладок frame_* нужен Pillow: pip install pillow "
            "(проверяется в scripts/doctor.py)")
    geo = frame_geometry(mode, W, H)
    os.makedirs(out_dir, exist_ok=True)
    tag = f"{mode}_{W}x{H}"

    plate = os.path.join(out_dir, f"{tag}_plate.png")
    if not os.path.exists(plate):
        img = Image.new("RGBA", (W, H), (14, 14, 17, 255))
        d = ImageDraw.Draw(img)
        bw = max(2, int(round(3 * W / CANVAS[0])))
        for (x, y, w, h) in geo["rects"]:
            d.rounded_rectangle([x - bw, y - bw, x + w + bw, y + h + bw],
                                radius=geo["radius"] + bw,
                                outline=(255, 255, 255, 90), width=bw)
        img.save(plate)

    def mask(path, w, h):
        if not os.path.exists(path):
            m = Image.new("L", (w, h), 0)
            ImageDraw.Draw(m).rounded_rectangle([0, 0, w - 1, h - 1],
                                                radius=geo["radius"], fill=255)
            m.save(path)
        return path

    masks = {}
    if mode == "frame_duo":
        card_w, card_h = geo["cards"][0], geo["cards"][1]
        masks["mask_a"] = mask(os.path.join(out_dir, f"{tag}_maskA.png"), card_w, card_h)
        masks["mask_b"] = masks["mask_a"]
    else:
        col_w, card_h = geo["cards"][0], geo["cards"][1]
        sw, sh = geo["cards"][7], geo["cards"][8]
        masks["mask_a"] = mask(os.path.join(out_dir, f"{tag}_maskA.png"), col_w, card_h)
        masks["mask_s"] = mask(os.path.join(out_dir, f"{tag}_maskS.png"), sw, sh)
    return {"plate": plate, "masks": masks, "cards": geo["cards"]}


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=MODES)
    ap.add_argument("--width", type=int, default=CANVAS[0])
    ap.add_argument("--height", type=int, default=CANVAS[1])
    ap.add_argument("--crop", default=None, help="x,y,w,h — пре-кроп первого входа")
    ap.add_argument("--videos", type=int, default=None, help="сколько видеовходов")
    args = ap.parse_args()

    n_videos = args.videos or VIDEO_INPUTS.get(args.mode, 1)
    params = {}
    if args.crop:
        params["crop"] = [int(x) for x in args.crop.split(",")]
    if args.mode in FRAME_MODES:  # отладке нужны те же ассеты, что и рендеру
        geo = frame_geometry(args.mode, args.width, args.height)
        params.update({"cards": geo["cards"], "plate": "P",
                       "mask_a": "MA", "mask_b": "MB", "mask_s": "MS"})
    print(video_chain(args.mode, n_videos, args.mode in WITH_SLIDE,
                      args.width, args.height, params))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
