# Установка Stream Cut — по шагам

Инструкция для человека, который Claude Code видит второй месяц. Кроме самого
Claude Code нужны Python и ffmpeg. Всё остальное скил проверит и подскажет сам.

## Самый быстрый путь: пусть поставит ваш Claude

Скопируйте текст ниже и вставьте своему Claude Code.

> Установи мне плагин Stream Cut — он монтирует записи Zoom-эфиров в
> YouTube-ролики. Ставь командами в терминале, а не слэш-командами:
> `claude plugin marketplace add buttrimovvv-cell/montacsh`, затем
> `claude plugin install stream-cut@stream-cut`. Потом найди папку
> установленного плагина и запусти оттуда `python skills/stream-cut/scripts/doctor.py` —
> он проверит окружение и скажет, чего не хватает. Нужны Python 3.9+, ffmpeg и
> пакеты faster-whisper и pillow. Если чего-то не окажется — покажи мне команды
> установки и спроси разрешения, прежде чем ставить. В конце напомни
> перезапустить Claude Code.

Дальше — то же самое руками.

## Шаг 1. Python

```bash
python --version
```

Нужен 3.9 или новее. Нет — поставьте с python.org (Windows: обязательно галочка
«Add python.exe to PATH») или `brew install python` на macOS.

## Шаг 2. ffmpeg

```bash
ffmpeg -version
```

Если команда не найдена:

- Windows: `winget install Gyan.FFmpeg`
- macOS: `brew install ffmpeg`
- Linux: `sudo apt install ffmpeg`

После установки на Windows перезапустите терминал, иначе PATH не обновится.

## Шаг 3. Плагин

```bash
claude plugin marketplace add buttrimovvv-cell/montacsh
claude plugin install stream-cut@stream-cut
```

Перезапустите Claude Code.

Без маркетплейса тоже можно: скачайте репозиторий и скопируйте папку
`skills/stream-cut` в `~/.claude/skills/stream-cut` (Windows:
`C:\Users\<вы>\.claude\skills\stream-cut`). Скил станет доступен после
перезапуска.

## Шаг 4. Проверка окружения

Из папки установленного плагина:

```bash
python skills/stream-cut/scripts/doctor.py
```

Он напечатает железо, выбранную модель Whisper и список того, чего не хватает,
с готовыми командами. Типично это:

```bash
pip install faster-whisper pillow
```

`pillow` нужен для плашек и «карточных» раскладок; без него остальное работает.

Ещё доктор проверит браузер на движке Chromium (Chrome, Edge, Chromium, Brave) —
им рендерятся слайды. На Windows и macOS он почти всегда уже есть; на «голом»
Linux-сервере поставьте `sudo apt install chromium-browser`.

## Шаг 4.5. DeckCraft для слайдов (рекомендуется)

Слайды эфира собирает плагин DeckCraft — одиннадцать стилевых пакетов,
библиотека раскладок, аудит вёрстки. Нужен Node.js 18+.

```bash
claude plugin marketplace add buttrimovvv-cell/pressent_caude
```
```bash
claude plugin install deckcraft@deckcraft
```

Перезапустите Claude Code. Проверить, что Stream Cut его видит:

```bash
python skills/stream-cut/scripts/slides.py where
```

Без DeckCraft монтаж работает: слайды соберутся запасным рендером — простые,
без фирменного стиля.

## Шаг 5. Видеокарта NVIDIA (необязательно, но ускоряет в 10 раз)

faster-whisper на GPU требует cuBLAS и cuDNN. Они ставятся пакетами:

```bash
pip install nvidia-cublas-cu12 nvidia-cudnn-cu12
```

PATH править не нужно — скрипты сами находят эти библиотеки. Запустите
`doctor.py` ещё раз: строка `CUDA-рантайм на месте` означает, что транскрибация
пойдёт на видеокарте. Если библиотек нет, скил спокойно работает на CPU, просто
медленнее (два часа аудио — около часа вместо нескольких минут).

Отдельная тонкость: установленный CUDA Toolkit версии 13 не подходит —
ctranslate2 собран под 12, ему нужен именно `cublas64_12`. Pip-пакеты выше
ставятся рядом и никому не мешают.

## Шаг 6. Первый монтаж

Положите папку записи Zoom (например `zoom_0.mp4` + `audio_only.m4a`) куда
удобно и скажите Claude Code:

> Смонтируй эфир из папки D:\Записи\2026-08-29 Эфир — сделай YouTube-версию.

Дальше он спросит четыре вещи (раскладки, характер монтажа, название, реклама),
покажет таблицу файлов, план монтажа — и начнёт работать только после вашего
подтверждения.

## Что скачивается при первом запуске

Модель Whisper (1–3 ГБ в зависимости от выбранной) — один раз, в кэш
HuggingFace. Дальше она берётся с диска.

## Если что-то пошло не так

| Симптом | Что делать |
|---|---|
| `config.json не найден` | Запустите `doctor.py` |
| `Library cublas64_12.dll is not found` | Шаг 5; либо просто работайте на CPU |
| `No module named 'PIL'` | `pip install pillow` |
| Кириллица в выводе выглядит мусором | Обновите скил до 1.1 — там это починено |
| Транскрибация «висит» | Так и есть: часовой файл на CPU идёт 30–60 минут, скрипт печатает прогресс каждую минуту аудио |
