# Транскрибация: выбор Whisper, установка, CUDA

## Что решает doctor.py

| Железо | Бэкенд | Модель | Скорость (час русской речи) |
|---|---|---|---|
| NVIDIA, VRAM ≥9 ГБ | faster-whisper (CUDA) | `large-v3` | ~6 мин |
| NVIDIA, VRAM 4–8 ГБ | faster-whisper (CUDA) | `large-v3-turbo` | ~3 мин |
| NVIDIA, VRAM <4 ГБ | faster-whisper (CUDA) | `small` | ~2 мин, качество ниже |
| Apple Silicon, RAM ≥8 ГБ | whisper.cpp (Metal/Core ML) | `large-v3-turbo` | ~12 мин |
| CPU, RAM ≥10 ГБ | faster-whisper (int8) | `large-v3-turbo` | ~35 мин |
| CPU, RAM 6–10 ГБ | faster-whisper (int8) | `small` | ~20 мин, качество ниже |

`large-v3-turbo` — рабочая лошадка: 4 слоя декодера вместо 24 у large-v3, поэтому
в разы быстрее при почти том же качестве. `medium` в таблице намеренно нет: он
и медленнее turbo, и хуже на русском при сопоставимой памяти. `small` путает
термины и имена — только если иначе никак.

Тип вычислений на GPU doctor спрашивает у самой ctranslate2
(`get_supported_compute_types`): float16 на картах, которые его умеют, int8 на
Pascal (GTX 10xx) — там float16 нет, и молчаливый откат в float32 не влезает
в 4 ГБ VRAM.

## Установка (команды печатает doctor.py; спрашивай разрешение)

- faster-whisper: `pip install faster-whisper` (Python 3.9+).
- Pillow: `pip install pillow` — нужен для плашек и карточных раскладок.
- whisper.cpp: `brew install whisper-cpp` (macOS) или сборка из
  github.com/ggml-org/whisper.cpp. Модель:
  `whisper-cpp-download-model ggml-large-v3-turbo`, путь можно задать через
  переменную `WHISPER_MODEL`.
- ffmpeg: `winget install Gyan.FFmpeg` / `brew install ffmpeg` / `apt install ffmpeg`.

## CUDA на Windows — где обычно ломается

faster-whisper импортируется без CUDA-библиотек и падает только на **первой
транскрибации** («Library cublas64_12.dll is not found», «cudnn_ops64_9.dll»).
Поэтому doctor проверяет, что реально грузятся обе: cuBLAS и cuDNN.

Три типовые ситуации:

1. **Нет ни того, ни другого.** `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`.
   На Windows эти пакеты кладут DLL в `site-packages/nvidia/*/bin`, которых нет
   в PATH — `transcribe.py` и `doctor.py` добавляют эти папки сами
   (`os.add_dll_directory`), править PATH руками не нужно.
2. **Стоит CUDA Toolkit другой мажорной версии** (например 13, а ctranslate2
   собран под 12). Имена библиотек не совпадут: нужен именно `cublas64_12`.
   Решение — pip-пакеты из пункта 1, они ставятся рядом и никому не мешают.
3. **NVML сломан** («Failed to initialize NVML»), хотя CUDA работает. doctor это
   переживает: если `nvidia-smi` не отвечает, наличие GPU проверяется через
   `ctranslate2.get_cuda_device_count()`, а модель берётся безопасная (turbo).

Если после установки CUDA всё равно падает — `transcribe.py` сам откатится на
CPU int8 и скажет об этом, монтаж не встанет.

## Правила транскрибации

1. **Word-level обязателен** (`word_timestamps=True` / `--token-timestamps`).
   Фразы и SRT теряют паузы — а паузы это точки склеек (Hard Rule 6).
2. `language="ru"` задавать явно — автоопределение на английских вставках съезжает.
3. VAD включён (`vad_filter=True`) — режет тишину и галлюцинации на паузах.
4. Отдельные аудиодорожки участников транскрибируются по одной с `--speaker "Имя"` —
   точная разметка без диаризации. Общую дорожку транскрибируй, только если
   отдельных нет; тогда спикеров различаем по видео-активности и VTT из облака.
5. Кэш — Hard Rule 7. Кэш инвалидируется сам, если поменялись файл ИЛИ модель;
   принудительно — `--force`.
6. Для видеофайлов Whisper извлечёт аудио сам, но быстрее и надёжнее заранее:
   `ffmpeg -i cam.mp4 -vn -ac 1 -ar 16000 audio.wav`.
7. Типовые галлюцинации Whisper на паузах («Спасибо за внимание», «Субтитры
   делал...») — фильтруй при чтении packed.md, в монтаж не тащи.
8. Двухчасовой эфир на CPU — это больше часа ожидания. Запускай транскрибацию
   в фоне и параллельно готовь views.json и структуру плана.
