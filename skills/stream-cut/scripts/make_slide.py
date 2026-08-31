#!/usr/bin/env python3
"""make_slide.py — слайд 1920×1080 PNG без внешних зависимостей.

    python make_slide.py --title "4 уровня владения ИИ" \
        -b "Ноль: спрашиваю в чате" -b "Один: пишу промты" \
        -b "Два: собираю скилы" -b "Три: работаю агентами" \
        -o edit/slides/slide_1.png

    python make_slide.py --spec edit/slides.json --out-dir edit/slides
    python make_slide.py --check          # есть ли headless-браузер

Рендер: HTML → headless Chrome/Edge/Chromium → PNG. Браузер уже есть на любой
рабочей машине, ставить нечего.

Зона спикера (`--zone left`) оставляет пустой левую треть холста — под неё
рассчитана раскладка `slide_right`, где в этой зоне стоит камера (Hard Rule 10).
Для `duo_slide`, `slide_full` и `slide_pip` зона не нужна: `--zone none`.

Формат spec-файла (список — соберёт все за один запуск):
    [{"name": "slide_1", "title": "Заголовок",
      "bullets": ["пункт", "пункт"], "zone": "none", "footer": "источник"}]
"""
import argparse
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import setup_io, video_size  # noqa: E402

W, H = 1920, 1080
BG = "#0E0E11"        # тот же фон, что у карточных раскладок
FG = "#FFFFFF"
MUTED = "rgba(255,255,255,0.62)"
ACCENT = "#FF6A28"    # тот же акцент, что у плашек

BROWSERS = {
    "win32": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
    "darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ],
    "linux": [],
}
BROWSER_CMDS = ["google-chrome", "google-chrome-stable", "chromium",
                "chromium-browser", "microsoft-edge", "brave-browser", "chrome"]

TEMPLATE = """<!doctype html><html lang="ru"><meta charset="utf-8">
<style>
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  html,body {{ width:{W}px; height:{H}px; background:{bg}; overflow:hidden; }}
  body {{
    font-family:"Segoe UI","Helvetica Neue",Helvetica,Arial,"Noto Sans",sans-serif;
    color:{fg}; -webkit-font-smoothing:antialiased;
  }}
  .frame {{
    position:absolute; inset:0;
    padding:{pad_t}px {pad_r}px {pad_b}px {pad_l}px;
    display:flex; flex-direction:column; justify-content:center;
  }}
  .bar {{ width:96px; height:8px; background:{accent}; border-radius:4px;
         margin-bottom:44px; flex:none; }}
  h1 {{ font-size:76px; line-height:1.12; font-weight:700; letter-spacing:-0.5px;
       margin-bottom:52px; }}
  ul {{ list-style:none; display:flex; flex-direction:column; gap:26px; }}
  li {{ font-size:42px; line-height:1.28; display:flex; gap:26px;
       align-items:flex-start; }}
  li::before {{ content:""; flex:none; width:14px; height:14px; margin-top:20px;
               border-radius:50%; background:{accent}; }}
  .footer {{ position:absolute; left:{pad_l}px; bottom:52px; font-size:26px;
            color:{muted}; }}
</style>
<div class="frame" id="frame">
  <div class="bar"></div>
  <h1 id="title">{title}</h1>
  <ul id="list">{bullets}</ul>
</div>
{footer}
<script>
  // Уменьшаем кегль, пока содержимое не влезет в холст: длинные заголовки и
  // пять пунктов иначе уезжают за край, а слайд едет в монтаж как есть.
  var frame = document.getElementById('frame');
  var title = document.getElementById('title');
  var list = document.getElementById('list');
  var t = 76, b = 42;
  function overflow() {{
    return frame.scrollHeight > {H} - 8 || frame.scrollWidth > {W} - 8;
  }}
  function apply() {{
    title.style.fontSize = t + 'px';
    list.style.fontSize = b + 'px';
    Array.prototype.forEach.call(list.children, function (li) {{
      li.style.fontSize = b + 'px';
    }});
  }}
  while (overflow() && t > 34) {{ t -= 2; b = Math.max(24, b - 1); apply(); }}
  // Короткий слайд не должен теряться в пустоте: подрастаем, пока влезает.
  while (!overflow() && t < 96) {{
    t += 2; b = Math.min(56, b + 1); apply();
    if (overflow()) {{ t -= 2; b -= 1; apply(); break; }}
  }}
</script>
</html>
"""


def find_browser(override=None):
    if override:
        return override if os.path.exists(override) else None
    for p in BROWSERS.get(sys.platform, []):
        if os.path.exists(p):
            return p
    for c in BROWSER_CMDS:
        p = shutil.which(c)
        if p:
            return p
    return None


def build_html(title, bullets, zone="none", footer=""):
    pad_l = 640 + 96 if zone == "left" else 128   # зона спикера = левая треть
    items = "".join(f"<li>{html.escape(b)}</li>" for b in bullets)
    foot = f'<div class="footer">{html.escape(footer)}</div>' if footer else ""
    return TEMPLATE.format(W=W, H=H, bg=BG, fg=FG, muted=MUTED, accent=ACCENT,
                           pad_l=pad_l, pad_r=128, pad_t=110, pad_b=110,
                           title=html.escape(title), bullets=items, footer=foot)


def render(browser, page_html, out_path):
    tmp_dir = tempfile.mkdtemp(prefix="stream-cut-slide-")
    page = os.path.join(tmp_dir, "slide.html")
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(page_html)
    out_path = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    url = "file:///" + page.replace("\\", "/")
    cmd = [browser, "--headless", "--disable-gpu", "--hide-scrollbars",
           "--force-device-scale-factor=1", "--default-background-color=00000000",
           f"--window-size={W},{H}", f"--screenshot={out_path}",
           f"--user-data-dir={os.path.join(tmp_dir, 'profile')}", url]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    if not os.path.exists(out_path):
        tail = "\n".join((proc.stderr or "").splitlines()[-8:])
        sys.exit(f"Браузер не отдал PNG ({browser}):\n{tail}")
    size = video_size(out_path)
    if size and size != (W, H):
        sys.exit(f"Слайд получился {size[0]}x{size[1]} вместо {W}x{H} — "
                 "проверь масштабирование экрана (device scale factor)")
    return out_path


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("--title")
    ap.add_argument("-b", "--bullet", action="append", default=[])
    ap.add_argument("-o", "--output")
    ap.add_argument("--spec", help="JSON: список слайдов")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--zone", choices=["left", "none"], default="none",
                    help="left — оставить пустой левую треть под камеру (slide_right)")
    ap.add_argument("--footer", default="")
    ap.add_argument("--browser", default=None, help="путь к chrome/edge/chromium")
    ap.add_argument("--check", action="store_true", help="только проверить браузер")
    args = ap.parse_args()

    browser = find_browser(args.browser)
    if args.check:
        print(f"headless-браузер: {browser or 'НЕ НАЙДЕН'}")
        return 0 if browser else 1
    if not browser:
        sys.exit("Не нашёл Chrome/Edge/Chromium для рендера слайдов. Укажи "
                 "--browser <путь> или поставь любой браузер на движке Chromium.")

    made = []
    if args.spec:
        with open(args.spec, encoding="utf-8") as fh:
            spec = json.load(fh)
        if isinstance(spec, dict):
            spec = [spec]
        out_dir = args.out_dir or os.path.dirname(os.path.abspath(args.spec))
        for i, s in enumerate(spec, 1):
            name = s.get("name") or f"slide_{i}"
            out = os.path.join(out_dir, f"{name}.png")
            made.append(render(browser, build_html(
                s["title"], s.get("bullets", []), s.get("zone", args.zone),
                s.get("footer", "")), out))
    else:
        if not args.title or not args.output:
            sys.exit("Нужны --title и -o (или --spec со списком слайдов)")
        made.append(render(browser, build_html(args.title, args.bullet,
                                               args.zone, args.footer), args.output))

    for p in made:
        print(f"слайд: {p}")
    print(f"Готово: {len(made)} шт, {W}x{H}, браузер {os.path.basename(browser)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
