#!/usr/bin/env python3
"""slides.py — слайды эфира через DeckCraft.

Обвязка вокруг плагина DeckCraft: из одного описания слайдов монтажа делает
`story.json` и профиль, зовёт его рендер и раскладывает PNG в `edit/slides/`.
Дизайном и качеством слайда занимается DeckCraft — этот скрипт только сантехника.

    python slides.py where                       # где установлен DeckCraft
    python slides.py styles                      # каталог стилевых пакетов
    python slides.py samples --spec edit/slides.json \
        --styles editorial-serif,swiss-editorial,bento
    python slides.py build --spec edit/slides.json --out-dir edit/slides
    python slides.py build --spec edit/slides.json --out-dir edit/slides \
        --round 2 --only 3,5                     # пересобрать отдельные слайды

Формат `edit/slides.json` (пишет агент по утверждённому плану монтажа):

    {
      "title": "Название эфира",
      "thesis": "Главная мысль эфира одной фразой",
      "promise": "Что зритель унесёт с собой",
      "style": "editorial-serif", "palette": "cream",
      "fonts": {"display": "Prata", "text": "Commissioner"},
      "zone": "none",
      "slides": [
        {"type": "list", "title": "Четыре уровня владения ИИ",
         "body": ["Ноль: спрашиваю в чате", "Три: работаю агентами"],
         "kicker": "С чего начать", "zone": "left"}
      ]
    }

`zone` — где на слайде живёт камера: `none` (слайд во весь кадр: раскладки
`slide_full`, `slide_pip`, `duo_slide`) или `left` (пустая левая треть под
камеру: раскладка `slide_right`, Hard Rule 10). У слайда `zone` перебивает общий.

DeckCraft не найден — скрипт скажет об этом и предложит `make_slide.py`.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import setup_io  # noqa: E402

FORMAT = "16x9"          # монтажу нужен только горизонт
ZONE_MAP = {"none": "none", "left": "left", "right": "right"}


def find_deckcraft(override=None):
    """Корень DeckCraft: переменная окружения, плагин, соседний проект."""
    cands = []
    if override:
        cands.append(override)
    if os.environ.get("DECKCRAFT_DIR"):
        cands.append(os.environ["DECKCRAFT_DIR"])
    home = os.path.expanduser("~")
    reg = os.path.join(home, ".claude", "plugins", "known_marketplaces.json")
    try:
        with open(reg, encoding="utf-8") as fh:
            for name, entry in json.load(fh).items():
                loc = entry.get("installLocation") or (entry.get("source") or {}).get("path")
                if loc:
                    cands.append(loc)
    except Exception:  # noqa: BLE001 — реестра может не быть вовсе
        pass
    cands += glob.glob(os.path.join(home, ".claude", "plugins", "cache", "*", "*", "*"))
    cands += glob.glob(os.path.join(home, ".claude", "plugins", "cache", "*", "*"))
    for c in cands:
        if c and os.path.exists(os.path.join(c, "bin", "render.mjs")) \
                and os.path.exists(os.path.join(c, "lib", "tokens.mjs")):
            return os.path.abspath(c)
    return None


def need_deckcraft(args):
    dc = find_deckcraft(getattr(args, "deckcraft", None))
    if not dc:
        sys.exit(
            "DeckCraft не найден. Варианты:\n"
            "  1) поставить: claude plugin marketplace add buttrimovvv-cell/pressent_caude\n"
            "     затем claude plugin install deckcraft@deckcraft (нужен перезапуск Claude Code)\n"
            "  2) указать путь: --deckcraft <папка> или переменная DECKCRAFT_DIR\n"
            "  3) собрать слайды запасным рендером: python scripts/make_slide.py --help")
    if not shutil.which("node"):
        sys.exit("Нужен Node.js 18+ — на нём работает DeckCraft: https://nodejs.org")
    return dc


def node_eval(dc, js, *argv):
    """Выполнить кусок JS в контексте DeckCraft; пути передаём через argv."""
    proc = subprocess.run(["node", "-e", js, "--", *argv], cwd=dc,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    if proc.returncode != 0:
        sys.exit(f"DeckCraft ответил ошибкой:\n{(proc.stderr or proc.stdout).strip()[-800:]}")
    return proc.stdout


def load_spec(path):
    with open(path, encoding="utf-8") as fh:
        spec = json.load(fh)
    if not spec.get("slides"):
        sys.exit("В spec нет слайдов")
    return spec


TRANSLIT = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
            "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
            "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
            "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch",
            "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"}


def slug_of(spec, path):
    raw = spec.get("slug") or spec.get("title") or os.path.splitext(os.path.basename(path))[0]
    lat = "".join(TRANSLIT.get(ch, ch) for ch in str(raw).lower())
    slug = re.sub(r"[^a-z0-9\-]+", "-", lat).strip("-")
    return (slug or "efir")[:48]


def build_story(spec, slug):
    """(story, добавлена_ли_обложка).

    DeckCraft требует, чтобы план начинался со слайда типа `cover` — это его
    правило про презентацию целиком. Монтажу обложка тоже пригодится титром в
    начале ролика (references/youtube.md), поэтому не спорим: если своей нет,
    делаем её из названия эфира и честно говорим, что номера сдвинулись.
    """
    src = list(spec["slides"])
    cover_added = False
    if not src or src[0].get("type") != "cover":
        cover_added = True
        src.insert(0, {"type": "cover", "title": spec.get("title") or "Эфир",
                       "subtitle": spec.get("subtitle") or spec.get("promise") or "",
                       "kicker": spec.get("kicker") or ""})
    slides = []
    for i, s in enumerate(src, 1):
        item = {"n": i, "type": s.get("type", "list"), "title": s["title"]}
        for key in ("subtitle", "kicker", "note", "layoutHint"):
            if s.get(key):
                item[key] = s[key]
        if s.get("body"):
            item["body"] = list(s["body"])
        if s.get("figure"):
            item["figure"] = s["figure"]
        zone = s.get("zone", spec.get("zone", "none"))
        item["speakerZone"] = ZONE_MAP.get(zone, "none")
        slides.append(item)
    story = {
        "version": 1, "slug": slug,
        "title": spec.get("title") or "Эфир",
        "thesis": spec.get("thesis") or spec.get("title") or "Разбор темы эфира",
        "promise": spec.get("promise") or "Зритель уносит разобранную тему",
        "audience": spec.get("audience") or "",
        "slides": slides,
    }
    return story, cover_added


def build_profile(spec, style=None, palette=None, fonts=None):
    st = style or spec.get("style") or "swiss-editorial"
    pal = palette or spec.get("palette")
    f = fonts or spec.get("fonts") or {}
    profile = {"version": 1, "name": "stream-cut", "style": st,
               "formats": [FORMAT],
               "speakerZone": ZONE_MAP.get(spec.get("zone", "none"), "none"),
               "assetsDir": "assets", "createdAt": None}
    if pal:
        profile["palette"] = pal
    if f.get("display") and f.get("text"):
        profile["fonts"] = {"display": f["display"], "text": f["text"]}
    return profile


def defaults_for_style(dc, style):
    """Первая палитра и первая шрифтовая пара пакета — опорный вариант."""
    out = node_eval(dc, """
      const [style] = process.argv.slice(1);
      import('./lib/tokens.mjs').then(m => {
        const p = m.listStylePacks().find(x => x.id === style);
        if (!p) { console.error('Нет такого стиля: ' + style); process.exit(1); }
        const pal = (p.palettes || [])[0] || {};
        const pair = (p.fontPairs || [])[0] || {};
        console.log(JSON.stringify({
          palette: pal.id || pal.name || null,
          display: pair.display || null, text: pair.text || null,
        }));
      });
    """, style)
    return json.loads(out.strip().splitlines()[-1])


def write_project(dc, spec, spec_path, project, style=None):
    slug = slug_of(spec, spec_path)
    os.makedirs(os.path.join(project, ".deckcraft"), exist_ok=True)
    st = style or spec.get("style") or "swiss-editorial"
    d = defaults_for_style(dc, st)
    profile = build_profile(spec, style=st,
                            palette=spec.get("palette") or d["palette"],
                            fonts=spec.get("fonts") or
                            ({"display": d["display"], "text": d["text"]}
                             if d["display"] else None))
    with open(os.path.join(project, ".deckcraft", "profile.json"), "w",
              encoding="utf-8") as fh:
        json.dump(profile, fh, ensure_ascii=False, indent=2)
    story, cover_added = build_story(spec, slug)
    story_path = os.path.join(project, "story.json")
    with open(story_path, "w", encoding="utf-8") as fh:
        json.dump(story, fh, ensure_ascii=False, indent=2)

    # Проверяем оба файла инструментами самого DeckCraft: его ошибки понятнее
    node_eval(dc, """
      const [dir, storyPath] = process.argv.slice(1);
      const fs = require('fs');
      Promise.all([import('./lib/profile.mjs'), import('./lib/story.mjs')])
        .then(([p, s]) => {
          const prof = p.loadProfile(dir);
          if (!prof.ok) { console.error('Профиль: ' + prof.errors.join('; ')); process.exit(1); }
          const st = s.validateStory(JSON.parse(fs.readFileSync(storyPath, 'utf8')));
          if (!st.ok) { console.error('План слайдов: ' + st.errors.join('; ')); process.exit(1); }
        });
    """, os.path.abspath(project), os.path.abspath(story_path))
    return slug, story_path, profile, cover_added


def render(dc, project, story_path, rnd=1, only=None):
    cmd = ["node", os.path.join(dc, "bin", "render.mjs"), os.path.abspath(story_path),
           "--dir", os.path.abspath(project), "--format", FORMAT, "--round", str(rnd)]
    if only:
        cmd += ["--slide", only]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=1800)
    print(proc.stdout.strip())
    if proc.returncode != 0:
        sys.exit(f"DeckCraft не собрал слайды:\n{(proc.stderr or '').strip()[-800:]}")
    return proc.stdout


def show_findings(project, slug, rnd, cover_added):
    """Находки сборки DeckCraft — сразу в лог: их чинит агент, а не скрипт."""
    path = os.path.join(project, ".deckcraft", "work", slug, str(rnd), "render.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001
        return 0
    findings = data.get("findings", [])
    errors = [f for f in findings if f.get("level") == "error"]
    if data.get("missingFonts"):
        print(f"\nШрифты не подтянулись: {', '.join(data['missingFonts'])} — "
              "слайды собраны системными и выглядят не так, как задуманы.")
    if not findings:
        print("\nНаходки сборки: нет, аудит чист. Остался взгляд на PNG.")
    else:
        print(f"\nНаходки сборки ({len(errors)} ошибок, "
              f"{len(findings) - len(errors)} предупреждений):")
        for f in findings:
            n = f.get("slide")
            plan_n = f"слайд {n} (план {n - 1})" if cover_added and n and n > 1 \
                else f"слайд {n}"
            mark = "ОШИБКА  " if f.get("level") == "error" else "внимание"
            print(f"  {mark} {plan_n}: {f.get('detail', '')}")
            if f.get("fix"):
                print(f"           чинить: {f['fix']}")
    if errors:
        print("\nОшибки уровня error чинятся ТЕКСТОМ слайда или подсказкой "
              "layoutHint — и пересборкой: --round <N+1> --only <номера>. "
              "Правило приёмки DeckCraft: ни одной ошибки.")
    return len(errors)


def collect(project, slug, rnd, out_dir):
    src = os.path.join(project, ".deckcraft", "work", slug, str(rnd), FORMAT)
    pngs = sorted(glob.glob(os.path.join(src, "*.png")))
    if not pngs:
        sys.exit(f"PNG не найдены в {src}")
    os.makedirs(out_dir, exist_ok=True)
    made = []
    for p in pngs:
        n = int(os.path.splitext(os.path.basename(p))[0])
        dst = os.path.join(out_dir, f"slide_{n}.png")
        shutil.copyfile(p, dst)
        made.append(dst)
    return made


def cmd_where(args):
    dc = find_deckcraft(args.deckcraft)
    print(f"DeckCraft: {dc or 'НЕ НАЙДЕН'}")
    if dc:
        print(f"node: {shutil.which('node') or 'НЕ НАЙДЕН (нужен 18+)'}")
    return 0 if dc else 1


def cmd_styles(args):
    dc = need_deckcraft(args)
    out = node_eval(dc, """
      import('./lib/tokens.mjs').then(m => {
        console.log(JSON.stringify(m.listStylePacks().map(p => ({
          id: p.id, title: p.title,
          goodFor: (p.goodFor || [])[0] || '', notFor: (p.notFor || [])[0] || '',
          palettes: (p.palettes || []).map(x => x.id || x.title),
          pairs: (p.fontPairs || []).map(f => f.display + ' / ' + f.text),
        }))));
      });
    """)
    packs = json.loads(out.strip().splitlines()[-1])
    print(f"Стилевых пакетов: {len(packs)}\n")
    for p in packs:
        print(f"{p['id']:<20} {p['title']}")
        print(f"{'':<20} для чего: {p['goodFor']}")
        print(f"{'':<20} не для:   {p['notFor']}")
        print(f"{'':<20} палитры:  {', '.join(p['palettes'])}")
        print(f"{'':<20} шрифты:   {'; '.join(p['pairs'][:3])}\n")
    print("Показать глазами: python slides.py samples --spec <spec> --styles a,b,c")
    return 0


def cmd_samples(args):
    dc = need_deckcraft(args)
    spec = load_spec(args.spec)
    base = os.path.dirname(os.path.abspath(args.spec))
    out_dir = args.out_dir or os.path.join(base, "slides", "samples")
    os.makedirs(out_dir, exist_ok=True)
    idx = max(1, args.slide) - 1
    one = dict(spec)
    one["slides"] = [spec["slides"][idx]]
    made = []
    for style in [s.strip() for s in args.styles.split(",") if s.strip()]:
        project = os.path.join(base, "deck_samples", style)
        one["style"] = style
        one.pop("palette", None)
        one.pop("fonts", None)
        slug, story_path, profile, cover_added = write_project(
            dc, one, args.spec, project, style=style)
        render(dc, project, story_path, rnd=1)
        pngs = collect(project, slug, 1, os.path.join(project, "_out"))
        dst = os.path.join(out_dir, f"{style}.png")
        shutil.copyfile(pngs[1] if cover_added and len(pngs) > 1 else pngs[0], dst)
        made.append((style, profile, dst))
    print("\nОбразцы одного и того же слайда в разных стилях:")
    for style, profile, dst in made:
        print(f"  {style:<20} палитра {profile.get('palette')}, "
              f"шрифты {profile.get('fonts', {}).get('display')}/"
              f"{profile.get('fonts', {}).get('text')}  ->  {dst}")
    print("\nПОКАЖИ картинки пользователю по одной с подписью и спроси, какой стиль брать.")
    return 0


def cmd_build(args):
    spec = load_spec(args.spec)
    base = os.path.dirname(os.path.abspath(args.spec))
    out_dir = args.out_dir or os.path.join(base, "slides")
    dc = find_deckcraft(args.deckcraft)
    if not dc:
        return fallback_build(spec, out_dir)
    if not shutil.which("node"):
        print("Node.js не найден — DeckCraft не запустится, собираю запасным рендером.")
        return fallback_build(spec, out_dir)
    project = args.project or os.path.join(base, "deck")
    slug, story_path, profile, cover_added = write_project(dc, spec, args.spec, project)
    print(f"DeckCraft: {dc}")
    print(f"Профиль: стиль {profile['style']}, палитра {profile.get('palette')}, "
          f"шрифты {profile.get('fonts', {}).get('display')}/"
          f"{profile.get('fonts', {}).get('text')}, зона {profile['speakerZone']}\n")
    render(dc, project, story_path, rnd=args.round, only=args.only)
    made = collect(project, slug, args.round, out_dir)
    print(f"\nСлайды ({len(made)}):")
    titles = ([f"титр эфира: {spec.get('title', '')}"] if cover_added else []) \
        + [s["title"] for s in spec["slides"]]
    for i, p in enumerate(made):
        mark = "  <- добавлен автоматически, ставь титром в начало или не используй" \
            if cover_added and i == 0 else ""
        print(f"  {p}  — {titles[i] if i < len(titles) else '?'}{mark}")
    if cover_added:
        print("\nНумерация сдвинута на обложку: слайд N плана = slide_(N+1).png")
    errors = show_findings(project, slug, args.round, cover_added)
    print(f"\nОтчёт сборки: {os.path.join(project, '.deckcraft', 'work', slug, str(args.round))}")
    print("ПОСМОТРИ каждый PNG инструментом чтения изображений (deck-render, шаг 4):"
          " точка входа, мысль за три секунды, зона спикера пуста.")
    return 2 if errors else 0


def fallback_build(spec, out_dir):
    """DeckCraft недоступен — собираем простыми слайдами, но говорим об этом."""
    from make_slide import build_html, find_browser, render as render_slide
    print("DeckCraft не найден — собираю запасным рендером make_slide.py.")
    print("Это функциональные слайды без фирменного стиля; поставить DeckCraft:")
    print("  claude plugin marketplace add buttrimovvv-cell/pressent_caude")
    print("  claude plugin install deckcraft@deckcraft\n")
    browser = find_browser()
    if not browser:
        sys.exit("Не нашёл ни DeckCraft, ни браузера на движке Chromium — "
                 "слайды собрать нечем.")
    os.makedirs(out_dir, exist_ok=True)
    for i, s in enumerate(spec["slides"], 1):
        zone = s.get("zone", spec.get("zone", "none"))
        out = os.path.join(out_dir, f"slide_{i}.png")
        render_slide(browser, build_html(s["title"], s.get("body", []),
                                         "left" if zone == "left" else "none",
                                         s.get("note", "")), out)
        print(f"  {out}")
    return 0


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("--deckcraft", default=None, help="путь к DeckCraft")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("where")
    sub.add_parser("styles")

    s = sub.add_parser("samples")
    s.add_argument("--spec", required=True)
    s.add_argument("--styles", required=True, help="id стилей через запятую")
    s.add_argument("--slide", type=int, default=1, help="какой слайд показать (номер)")
    s.add_argument("--out-dir", default=None)

    b = sub.add_parser("build")
    b.add_argument("--spec", required=True)
    b.add_argument("--out-dir", default=None)
    b.add_argument("--project", default=None, help="папка проекта DeckCraft (умолч. edit/deck)")
    b.add_argument("--round", type=int, default=1)
    b.add_argument("--only", default=None, help="пересобрать только эти слайды: 3,5")

    args = ap.parse_args()
    return {"where": cmd_where, "styles": cmd_styles,
            "samples": cmd_samples, "build": cmd_build}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
