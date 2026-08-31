#!/usr/bin/env python3
"""transcribe.py — локальная транскрибация с word-level timestamps и кэшем.

Использование:
    python transcribe.py <аудио/видео> [--speaker "Имя"] [--lang ru]
                         [--out-dir edit/transcripts] [--force]

Бэкенд и модель берутся из config.json (его пишет doctor.py; ищется в
<папка_записи>/edit, выше по дереву, затем рядом со скриптами).

Кэш (Hard Rule 7): если JSON для файла есть, исходник не менялся (размер+mtime)
И модель/бэкенд те же — транскрибация не запускается.

Формат результата (единообразен для обоих бэкендов):
    {"file", "speaker", "language", "duration_s",
     "words": [{"start", "end", "word"}...],
     "segments": [{"start", "end", "text"}...]}
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import add_nvidia_dll_dirs, load_config, setup_io  # noqa: E402


def cache_path(src, out_dir):
    base = os.path.splitext(os.path.basename(src))[0]
    return os.path.join(out_dir, base + ".json")


def cache_valid(src, cached_path, backend, model):
    if not os.path.exists(cached_path):
        return False
    try:
        with open(cached_path, encoding="utf-8") as fh:
            meta = json.load(fh).get("_cache", {})
        st = os.stat(src)
        return (meta.get("size") == st.st_size
                and meta.get("mtime") == int(st.st_mtime)
                and meta.get("backend") == backend
                and meta.get("model") == model)
    except Exception:  # noqa: BLE001
        return False


def _run_faster_whisper(src, model_name, device, compute, lang):
    from faster_whisper import WhisperModel  # noqa: PLC0415 — тяжёлый импорт

    model = WhisperModel(model_name, device=device, compute_type=compute or "default")
    segments, info = model.transcribe(
        src, language=lang, word_timestamps=True, vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 300})
    words, segs, last = [], [], -60.0
    t0 = time.time()
    for seg in segments:
        segs.append({"start": round(seg.start, 3), "end": round(seg.end, 3),
                     "text": seg.text.strip()})
        for wd in seg.words or []:
            words.append({"start": round(wd.start, 3), "end": round(wd.end, 3),
                          "word": wd.word})
        # прогресс каждые ~60с обработанного аудио: часовые файлы идут долго,
        # без flush лог пуст до самого конца
        if seg.end - last >= 60:
            last = seg.end
            rate = seg.end / max(1e-9, time.time() - t0)
            print(f"  ... {seg.end/60:.1f} мин аудио за {time.time()-t0:.0f}с "
                  f"(x{rate:.1f})", flush=True)
    return words, segs, getattr(info, "duration", None)


def via_faster_whisper(src, cfg, lang):
    """GPU с откатом на CPU: CUDA-рантайм ломается тихо и уже в процессе."""
    w = cfg["whisper"]
    add_nvidia_dll_dirs()
    try:
        return _run_faster_whisper(src, w["model"], w["device"],
                                   w.get("compute_type"), lang)
    except Exception as exc:  # noqa: BLE001
        if w["device"] != "cuda":
            raise
        print(f"\nCUDA не сработала ({str(exc).splitlines()[0][:120]}).")
        print("Откатываюсь на CPU int8 — медленнее, но доедет. "
              "Чтобы починить GPU: python scripts/doctor.py", flush=True)
        return _run_faster_whisper(src, w["model"], "cpu", "int8", lang)


def via_whispercpp(src, cfg, lang):
    """whisper-cli -ojf --token-timestamps → парсим в единый формат.

    Токены whisper.cpp отдают offsets в 10-мс тиках. Слова собираем из токенов;
    если token-timestamps недоступны в сборке — откат на сегментный уровень
    (точности хватит для плана, но склейки будут грубее — предупреди
    пользователя).
    """
    exe = next((c for c in ("whisper-cli", "whisper-cpp", "main")
                if subprocess.run(["where" if os.name == "nt" else "which", c],
                                  capture_output=True).returncode == 0), None)
    if not exe:
        sys.exit("whisper-cli не найден. Доустанови whisper.cpp (см. doctor.py).")
    model = cfg["whisper"]["model"]
    model_path = os.environ.get("WHISPER_MODEL", f"ggml-{model}.bin")
    if not os.path.exists(model_path):
        sys.exit(f"Модель не найдена: {model_path}. "
                 "Скачай: whisper-cpp-download-model ggml-<модель> "
                 "или задай путь через WHISPER_MODEL.")
    tmp_out = src + ".whispercpp"
    subprocess.run([exe, "-m", model_path, "-f", src, "-l", lang,
                    "-ojf", "--token-timestamps", "-of", tmp_out], check=True)
    with open(tmp_out + ".json", encoding="utf-8") as fh:
        raw = json.load(fh)
    words, segs = [], []
    for item in raw.get("transcription", []):
        off = item.get("offsets", {})
        segs.append({"start": off.get("from", 0) / 1000, "end": off.get("to", 0) / 1000,
                     "text": item.get("text", "").strip()})
        for tok in item.get("tokens", []):
            t0, t1 = tok.get("t0"), tok.get("t1")
            text = tok.get("text", "")
            if t0 is None or not text.strip() or text.startswith("[_"):
                continue
            words.append({"start": t0 / 100, "end": t1 / 100, "word": text})
    try:
        os.remove(tmp_out + ".json")
    except OSError:
        pass
    return words, segs, None


def main():
    setup_io()
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--speaker", default=None, help="имя спикера (для разметки)")
    ap.add_argument("--lang", default=None, help="язык (по умолчанию из config.json, ru)")
    ap.add_argument("--out-dir", default=None,
                    help="куда писать JSON (по умолчанию <папка исходника>/edit/transcripts)")
    ap.add_argument("--force", action="store_true", help="игнорировать кэш")
    args = ap.parse_args()

    src = os.path.abspath(args.src)
    if not os.path.exists(src):
        sys.exit(f"Файл не найден: {src}")
    cfg = load_config(os.path.dirname(src))
    lang = args.lang or cfg.get("language", "ru")
    out_dir = args.out_dir or os.path.join(os.path.dirname(src), "edit", "transcripts")
    os.makedirs(out_dir, exist_ok=True)
    out_path = cache_path(src, out_dir)
    backend = cfg["whisper"]["backend"]
    model = cfg["whisper"]["model"]

    if not args.force and cache_valid(src, out_path, backend, model):
        print(f"Кэш актуален, транскрибация не нужна: {out_path}")
        return 0

    print(f"Транскрибация: {os.path.basename(src)} "
          f"[{backend}/{model}, lang={lang}], config: {cfg['_path']}", flush=True)
    if backend == "whispercpp":
        words, segs, dur = via_whispercpp(src, cfg, lang)
    else:
        words, segs, dur = via_faster_whisper(src, cfg, lang)

    st = os.stat(src)
    result = {
        "_cache": {"size": st.st_size, "mtime": int(st.st_mtime),
                   "backend": backend, "model": model},
        "file": src, "speaker": args.speaker, "language": lang,
        "duration_s": dur, "words": words, "segments": segs,
    }
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False)
    print(f"Готово: {len(words)} слов, {len(segs)} сегментов -> {out_path}")
    if words:
        print(f"Диапазон: {words[0]['start']:.1f}с .. {words[-1]['end']:.1f}с")
    elif segs:
        print("ВНИМАНИЕ: слов нет, только сегменты — склейки будут грубые "
              "(проверь, что бэкенд отдаёт word-level, Hard Rule 6).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
