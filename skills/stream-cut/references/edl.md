# Формат edl.json — монтажные решения

Пути можно писать абсолютными или относительно **папки самого edl.json**
(`render.py` и `validate_edl.py` разрешают их одинаково). Таймкоды — секунды
по общему таймлайну записи.

## Мультикам (раздельные камеры)

```json
{
  "version": 1,
  "sources": {
    "cam_anna": "/abs/path/speaker_a.mp4",
    "cam_igor": "/abs/path/speaker_b.mp4",
    "screen":   "/abs/path/screen_share.mp4",
    "mix":      "/abs/path/audio_only.m4a"
  },
  "segments": [
    {
      "start": 12.40, "end": 65.20,
      "layout": "full",
      "videos": ["cam_anna"],
      "audio": "mix",
      "grade": "webcam_pro",
      "note": "Вступление Анны"
    },
    {
      "start": 65.20, "end": 182.00,
      "layout": "slide_right",
      "videos": ["cam_anna"],
      "audio": "mix",
      "slide": "slides/slide_1.png",
      "grade": "webcam_pro",
      "note": "Цифры рынка — слайд справа"
    },
    {
      "start": 182.00, "end": 260.50,
      "layout": "frame_duo",
      "videos": ["cam_anna", "cam_igor"],
      "audio": "mix",
      "grade": "webcam_pro"
    },
    {
      "start": 260.50, "end": 344.00,
      "layout": "frame_screen",
      "videos": ["cam_anna", "cam_igor", "screen"],
      "audio": "mix",
      "grade": "none",
      "note": "Демо; спикеры карточками слева"
    }
  ],
  "subtitles": "final.srt",
  "burn_subtitles": false
}
```

## Композитная запись (один общий MP4)

Отличие одно, но важное: `layout_params.crop` — область реального контента
внутри кадра, найденная `cropdetect`. Без неё запечённые Zoom чёрные поля
доедут до финала.

```json
{
  "version": 1,
  "sources": {
    "comp": "source_full.mp4",
    "mix":  "audio_only.m4a"
  },
  "segments": [
    {
      "start": 30.10, "end": 412.60,
      "layout": "zoom_duo",
      "videos": ["comp"],
      "audio": "mix",
      "grade": "webcam_pro",
      "layout_params": {"crop": [0, 288, 1920, 540]},
      "note": "разговор двоих, полоса 32:9 по центру кадра"
    },
    {
      "start": 412.60, "end": 448.00,
      "layout": "punch_in",
      "videos": ["comp"],
      "audio": "mix",
      "grade": "webcam_pro",
      "layout_params": {"crop": [0, 288, 1920, 540], "zoom": 1.3}
    },
    {
      "start": 448.00, "end": 502.00,
      "layout": "slide_pip",
      "videos": ["comp"],
      "audio": "mix",
      "slide": "slides/slide_3.png",
      "grade": "webcam_pro",
      "layout_params": {"crop": [0, 288, 1920, 540]}
    },
    {
      "start": 502.00, "end": 903.40,
      "layout": "zoom_screen",
      "videos": ["comp"],
      "audio": "mix",
      "grade": "clarity",
      "layout_params": {"crop": [96, 10, 1728, 1050]},
      "note": "демонстрация экрана — crop мерян в середине ЭТОГО интервала"
    }
  ],
  "burn_subtitles": false
}
```

## Поля сегмента

| Поле | Обяз. | Смысл |
|---|---|---|
| `start`, `end` | да | Секунды по таймлайну записи. Только границы слов + паддинг (Hard Rule 5) |
| `layout` | да | См. таблицу ниже |
| `videos` | да | Ключи из `sources`. Число входов зависит от раскладки |
| `audio` | нет | Ключ источника звука; опущено — звук из `videos[0]`. Можно указать любой источник, в том числе второй видеовход |
| `slide` | для `slide_*` | PNG 1920×1080 |
| `grade` | нет | Пресет из `references/color.md`; по умолчанию `webcam_pop` |
| `layout_params` | нет | `crop: [x,y,w,h]` — работает для любой раскладки; `zoom` для `punch_in`; `zone_w` для `slide_right`; `pip_w` для `slide_pip`; `blur` для `zoom_blur` |
| `note` | нет | Зачем этот сегмент — помогает при правках |

## Сколько видеовходов нужно раскладке

| Раскладка | Входов | Порядок |
|---|---|---|
| `full`, `punch_in`, `screen_full`, `slide_full`, `slide_pip`, `slide_right`, `zoom_duo`, `zoom_blur`, `zoom_screen` | 1 | — |
| `duo`, `duo_slide` | 2 | [левый, правый] |
| `screen_pip` | 2 | [экран, спикер] |
| `frame_duo` | 1 или 2 | композит: один вход (делится пополам); мультикам: [левый, правый] |
| `frame_screen` | 3 | [camL, camR, screen] |

`validate_edl.py` проверяет это до рендера.

## Правила сборки

1. Сегменты покрывают финальный фильм **последовательно и без дыр**: следующий
   начинается там, где кончился предыдущий (вырезанное просто не попадает в EDL —
   его время «схлопывается»).
2. Склейка двух сегментов одной камеры с малой дельтой позы — видимый «прыжок».
   Маскируй сменой раскладки (добавь/убери слайд, перейди в `frame_duo`) или режь
   на фразе, где спикер явно сменил позу.
3. Минимальная длина сегмента — 1.5с, иначе afade съест звук.
4. Пересчёт таймкодов для субтитров, глав и плашек делают скрипты
   (`deliver.py`, `gen_callouts.py`) — руками не считай.
5. Запись нарезана на `zoom_0`/`zoom_1` — сначала склей исходники
   (`ffmpeg -f concat -safe 0 -i parts.txt -c copy source_full.mp4`), иначе
   таймкоды второй части не совпадут ни с чем.
6. Рекламные ролики — обычные источники в `sources`, сегмент `full`, `grade: none`.
   Их таймкоды — от начала ролика (`start: 0`), а не от таймлайна эфира.
