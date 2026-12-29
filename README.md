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

![Схема взаимодействия Soundcheck и браузера](browser-interaction.png)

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

## Полное удаление

Удаление программы, пользовательских плагинов и настроек доступно только в TUI:

1. Запустите `python3 soundcheck.py` (или установленный `soundcheck.py`).
2. Выберите пункт меню **`[15]` «Удалить программу»** и подтвердите удаление.

Что удаляется:
- установленные файлы `~/.local/bin/soundcheck.py`, `soundcheck_gui.py`,
  `soundcheck-native-host`, ярлык `soundcheck-gui.desktop`;
- systemd-служба `soundcheck-bridge.service`, расширение Firefox,
  native-messaging манифест и userscript-коннектор;
- KDE-трей, HTTP-мост, native-host и фоновый watcher автоусиления;
- конфиги PipeWire: буфер/частота, шумодав `Clean Mic` и пресет filter-chain;
- пользовательские LADSPA-плагины `RNNoise` / `DeepFilterNet` в
  `~/.local/lib/ladspa`;
- пресет EasyEffects `soundcheck.json`, состояние, профили, бэкапы, мост,
  лог и runtime-файлы GUI/трея.

При удалении отключается обработка EasyEffects, восстанавливается сохранённый
уровень микрофона и перезапускается PipeWire, если удалялись его конфиги.
Системные пакеты дистрибутива (`PipeWire`, `alsa-utils`, `tkinter`, `rich`,
EasyEffects и т. п.) автоматически не удаляются, чтобы не повредить систему;
экспортированные отчёты `~/soundcheck_*.json` и `*.txt` остаются, их можно
удалить вручную.

## Требования

- Python 3.8+
- `rich` — терминальный интерфейс
- `python3-tk` / `python3-tkinter` / `tk` — GUI
- `alsa-utils` (`aplay`, `arecord`, `amixer`)
- `pipewire` и `wireplumber` (`wpctl`, `pw-metadata`)

Для значка трея, автоусиления и браузерного коннектора дополнительно
используются `PyQt6`, EasyEffects и Tampermonkey (если установлены).
