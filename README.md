# Soundcheck

Утилита для диагностики, калибровки и настройки звуковой цепочки Linux
(PipeWire / WirePlumber / ALSA / KDE Plasma 6). Включает консольный TUI/CLI
(`soundcheck.py`) и графическую оболочку (`soundcheck_gui.py`).

![Окно Soundcheck GUI](screenshot.png)

## Где применяется

- **Ноутбуки, мини-ПК и настольные Linux-системы** на PipeWire/WirePlumber
  и KDE Plasma 6 со встроенными HDA/ALC-кодеками или USB-микрофонами.
- **Онлайн-встречи, вебинары, подкасты и запись голоса** — диагностика хрипов
  и треска, калибровка уровня микрофона, шумодав `Clean Mic`, подбор буфера.
- **Браузерное аудио** (YouTube, лекции, стримы, вебинары) — кнопка или клавиша
  **N** на странице быстро включает/выключает автоусиление через локальный мост.
- **После обновлений системы или PipeWire** — проверка коллизий конфигов,
  частоты дискретизации, ALSA Boost и быстрое исправление звука.
- **Повседневная настройка без root** — установка в домашний каталог, ярлык в
  системном трее KDE6 и экспорт диагностического отчёта.

## Взаимодействие программы и браузера

```mermaid
flowchart LR
    subgraph B["Браузер: страница, видео или вебинар"]
        U["Userscript Soundcheck<br/>кнопка N / клавиша N"]
        T["Tampermonkey<br/>GM_xmlhttpRequest"]
        U --> T
    end

    subgraph S["Soundcheck: локально на ПК"]
        BR["soundcheck.py --bridge --bridge-http<br/>127.0.0.1:8765–8770<br/>POST /cmd"]
        CORE["Команды:<br/>status / now / toggle /<br/>enable / disable / set_target"]
        GUI["GUI / TUI / KDE-трей"]
        BR --> CORE
        GUI --> CORE
    end

    subgraph A["Аудиотракт Linux"]
        EE["EasyEffects<br/>Autogain → Compressor → Limiter"]
        PW["PipeWire / WirePlumber / ALSA"]
        OUT["Динамики / наушники"]
        CORE --> EE --> PW --> OUT
        CORE --> PW
    end

    T -->|HTTP POST на localhost| BR
    T -.->|резерв: файлы / FSA| BR
```

Userscript в Tampermonkey показывает кнопку-подсказку на странице и реагирует
на клавишу **N**. Он отправляет команду на локальный HTTP-мост Soundcheck
(`127.0.0.1`), а ядро `soundcheck.py` управляет EasyEffects/PipeWire — звук
вывода нормализуется без ручной регулировки громкости. HTTP-мост не выходит
в сеть за пределы компьютера; предусмотрен резервный файловый транспорт.

### Быстрая установка userscript в Tampermonkey

**[Установить Soundcheck-коннектор в Tampermonkey](https://raw.githubusercontent.com/artetk/soundcheck/main/soundcheck-connector.user.js)**

Перед установкой запустите мост:

```bash
systemctl --user enable --now soundcheck-bridge.service
# или вручную:
soundcheck.py --bridge --bridge-http
```

После `python3 soundcheck.py --install` локальная копия скрипта также лежит в
`~/.local/share/soundcheck/soundcheck-connector.user.js`.

## Возможности

- **Диагностика звуковой цепочки** — оборудование, ALSA, PipeWire/WirePlumber,
  уровни KDE, коллизии конфигов, буфер и частота дискретизации.
- **Графический интерфейс** — статусы узлов цепочки, живые индикаторы,
  управление шумодавом, громкостью и профилями задержек.
- **Нейросетевой шумодав** — виртуальный микрофон `Clean Mic` на базе
  DeepFilterNet / RNNoise через `libpipewire-module-filter-chain`.
- **Sweep-тест и автокалибровка микрофона** — поиск порога клиппинга
  бисекцией, сброс ALSA Boost, оценка АЧХ, детектор дребезга и рекомендации EQ.
- **Профили буфера и частоты** — `econom` 2048, `balanced` 1024,
  `lowlat` 512, `gaming` 256.
- **Автоусиление (EasyEffects)** — Autogain + Compressor + Limiter.
- **Значок в системном трее KDE6** — при запуске GUI в KDE добавляется
  значок трея для быстрого открытия окна.
- **Мост для браузера** — HTTP-мост и файловый транспорт, userscript для
  Tampermonkey и расширение Firefox.
- **Отчёт** — экспорт диагностики и результатов sweep-теста.

## Установка

Установка в домашний каталог пользователя, без root:

```bash
python3 soundcheck.py --install
```

После установки:

- `~/.local/bin/soundcheck.py` — TUI/CLI;
- `~/.local/bin/soundcheck_gui.py` — графическая оболочка;
- `~/.local/share/applications/soundcheck-gui.desktop` — ярлык в меню приложений;
- `~/.local/share/soundcheck/` — коннектор браузера и расширение Firefox.

## Запуск

```bash
python3 soundcheck.py         # консольный интерфейс
python3 soundcheck_gui.py     # графическая оболочка
```

В KDE Plasma 6 после запуска GUI появляется значок в системном трее.
Клик по нему открывает или поднимает окно Soundcheck; пункт меню
«Выход (убрать значок)» закрывает GUI и убирает значок.

## Требования

- Python 3.8+
- `rich` — терминальный интерфейс
- `python3-tk` / `python3-tkinter` / `tk` — GUI
- `alsa-utils` (`aplay`, `arecord`, `amixer`)
- `pipewire` и `wireplumber` (`wpctl`, `pw-metadata`)

Для значка трея, автоусиления и браузерного коннектора дополнительно
используются `PyQt6`, EasyEffects и Tampermonkey (если установлены).
