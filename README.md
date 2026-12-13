# 🎛 soundcheck — Linux Audio Chain Diagnostic, Auto-Fix & Sweep Test Tool

[English](#english) | [Русский](#русский)

---

<a name="english"></a>
## 🇬🇧 English

A Python console TUI utility powered by `rich`, designed to quickly diagnose, fix, and acoustically calibrate crackling, distortion, and clipping issues in laptop and mini-PC speakers and microphones on modern Linux distributions (ALT Linux, Arch, Fedora, Debian/Ubuntu with **PipeWire**, **WirePlumber 0.5+**, and **KDE Plasma 6**).

### ✨ Features

* **End-to-End Audio Chain Visualization:** Inspects the entire signal path step by step:
  `1. Hardware / Codec ➔ 2. Kernel / ALSA ➔ 3. PipeWire / WirePlumber ➔ 4. KDE Levels`
  Highlights bottlenecks such as unsupported `44100 Hz` rates on modern DMICs, `snd_hda_intel` power-saving clicks, excessive `Mic Boost`, `XRUNS`, and software volume clipping.
* **Live Monitoring (`--live`):** Real-time dashboard with a live microphone VU meter, clipping detector, and instant keyboard volume adjustment (`+` / `-`).
* **Automated Fixes (`--fix`):**
  * Locks sample rate to `48000 Hz` and quantum buffer to `1024` in `~/.config/pipewire/` (persists across system updates).
  * Disables aggressive ALSA UCM auto-boost (`alsa.use-ucm = false`) and idle suspend in `~/.config/wireplumber/`.
  * Resets hardware `Mic Boost` / `Internal Mic Boost` controls to `0` and normalizes input/output levels.
  * Optionally disables kernel HDA power saving (`snd_hda_intel power_save=0`).
* **Acoustic Frequency Sweep Test (`--sweep`):** Generates a `60 Hz – 8 kHz` logarithmic sine sweep, plays it through the speakers while simultaneously recording via the microphone, plots an ASCII/TUI frequency response chart, measures background fan noise, detects chassis rattle/resonance, and provides EQ/EasyEffects recommendations.
* **Hardware & Diagnostic JSON Export (`-j` / `j` key):** Saves a detailed diagnostic snapshot named after your environment:
  `.<OS>_<Audio_Hardware>_<PCI/USB_ID>_<Motherboard>.json`

### 📦 Dependencies

* Python 3.8+
* `rich` library (`python3-module-rich` / `python-rich`)
* Audio CLI tools: `pipewire-utils` (`pw-record`, `pw-play`, `pw-metadata`, `wpctl`) and `alsa-utils` (`amixer`, `arecord`).

```bash
# ALT Linux
su -c "apt-get update && apt-get install -y python3-module-rich pipewire-utils alsa-utils"

# Arch Linux
sudo pacman -S python-rich pipewire alsa-utils

# Debian / Ubuntu
sudo apt update && sudo apt install -y python3-rich pipewire-bin alsa-utils
```

### 🚀 Installation

```bash
chmod +x soundcheck
sudo mv soundcheck /usr/local/bin/soundcheck
```

### 🎮 Usage

Running `soundcheck` without arguments opens the live diagnostic dashboard immediately with single-key navigation (no `Enter` required):

```bash
soundcheck
```

#### Interactive Hotkeys
* **`1` / `r`** — Refresh dashboard (or repeat Sweep test)
* **`2`** — Live monitoring with VU meter (`+` / `-` to adjust mic volume, `b` to reset ALSA Boost)
* **`3`** — Apply automated fixes (`FIX`)
* **`4`** — Run acoustic frequency sweep test (`SWEEP 60 Hz – 8 kHz`)
* **`j`** — Export JSON diagnostic report
* **`m` / `Enter`** — Return to main dashboard
* **`q`** — Quit

#### CLI Flags
```bash
soundcheck --check   # Print one-shot diagnostic dashboard and exit
soundcheck --live    # Launch live monitoring with VU meter directly
soundcheck --fix     # Apply automated fixes without interactive UI
soundcheck --sweep   # Run acoustic frequency sweep test directly
soundcheck -j        # Export hidden diagnostic JSON file and exit
```

### ⚖️ Comparison with Standard Linux Audio Tools

| Task | Standard Linux Utilities | `soundcheck` |
|---|---|---|
| **Full Chain Inspection** | Manually running `alsa-info.sh`, `pw-top`, `wpctl status` and parsing logs | **Single TUI dashboard** with color-coded status for all 4 stages in 1 second |
| **Input Level & Clipping Check** | Opening GUI mixers (`pavucontrol`, `EasyEffects`) | **Built-in TUI VU meter** in terminal (`--live`) + live `+`/`-` gain control |
| **Fixing 48 kHz & Mic Boost** | Manually writing `.conf` files for PipeWire/WirePlumber + tweaking `alsamixer` | **One-key fix (`3` / `--fix`)** writes configs & disables UCM auto-boost |
| **Rattle & Frequency Response** | Playing manual tones via `speaker-test` by ear or installing heavy `REW` | **Automated Sweep test (`4` / `--sweep`)** with frequency chart & EQ tips |
| **System Report for Debugging** | Huge 2000+ line `alsa-info.txt` text dump | **Compact JSON snapshot (`j` / `-j`)** named with OS, codec, ID & board |

### 🔍 Tested Hardware
* **CHUWI Hi10 X1** (Intel Alder Lake-N PCH `[8086:54c8]`, Realtek ALC269VC)
* **ASUS X550LB** (Intel Haswell, Realtek ALC3236)
* **Xiaomi RedmiBook 2022** (AMD acp6x DMIC + Conexant CX11880)
* **Minisforum UM773** (Realtek ALC269VB)

---

<a name="русский"></a>
## 🇷🇺 Русский

Консольный диагностический комбайн на Python с TUI-интерфейсом (`rich`), созданный для быстрого поиска и устранения хрипов, треска и перегруза динамиков и микрофона на ноутбуках и мини-ПК в современных дистрибутивах Linux (ALT Linux, Arch, Fedora, Debian/Ubuntu с **PipeWire**, **WirePlumber 0.5+** и **KDE Plasma 6**).

### ✨ Возможности

* **Визуализация всей звуковой цепочки:** пошагово проверяет прохождение сигнала по звеньям:
  `1. Железо / Кодек ➔ 2. Ядро / ALSA ➔ 3. PipeWire / WirePlumber ➔ 4. Уровни KDE`
  и подсвечивает узкие места (неподдерживаемая частота `44100 Гц` на новых чипах, энергосбережение `power_save`, завышенный `Mic Boost`, `XRUNS`, программный перегруз).
* **Живой мониторинг (`--live`):** обновление дашборда в реальном времени с VU-метром входного сигнала, детектором клиппинга и регулировкой уровня микрофона прямо с клавиатуры (`+` / `-`).
* **Автоматическое лечение (`--fix`):**
  * жестко фиксирует частоту `48000 Гц` и буфер `1024` в `~/.config/pipewire/` (настройки не сбрасываются после обновлений системы);
  * отключает агрессивный авто-буст профиля ALSA UCM (`alsa.use-ucm = false`) и запрещает засыпание звукового тракта в `~/.config/wireplumber/`;
  * обнуляет аппаратные регуляторы `Mic Boost` / `Internal Mic Boost` и нормализует уровни входа/выхода;
  * опционально отключает энергосбережение чипа ядра (`snd_hda_intel power_save=0`).
* **Акустический частотный тест (`--sweep`):** генерирует скользящий синус от `60 Гц` до `8 кГц`, воспроизводит его через динамики и одновременно записывает через микрофон — строит график АЧХ в терминале, замеряет фоновый шум, выявляет резонансы корпуса и выдает рекомендации по настройке эквалайзера (EasyEffects).
* **Экспорт диагностического паспорта (`-j` / клавиша `j`):** сохраняет подробный JSON-отчет со специальным именем формата:
  `.<ОС>_<Звуковое_оборудование>_<PCI/USB_ID>_<Материнская_плата>.json`

### 📦 Зависимости

* Python 3.8+
* Библиотека `rich` (`python3-module-rich` / `python-rich`)
* Системные утилиты звука: `pipewire-utils` (`pw-record`, `pw-play`, `pw-metadata`, `wpctl`) и `alsa-utils` (`amixer`, `arecord`).

```bash
# ALT Linux
su -c "apt-get update && apt-get install -y python3-module-rich pipewire-utils alsa-utils"

# Arch Linux
sudo pacman -S python-rich pipewire alsa-utils

# Debian / Ubuntu
sudo apt update && sudo apt install -y python3-rich pipewire-bin alsa-utils
```

### 🚀 Установка

```bash
chmod +x soundcheck
sudo mv soundcheck /usr/local/bin/soundcheck
```
*(В ALT Linux используйте `su -c "mv soundcheck /usr/local/bin/soundcheck && chmod +x /usr/local/bin/soundcheck"`).*

### 🎮 Использование

Запуск без параметров сразу открывает главный дашборд с мгновенным управлением с клавиатуры (без необходимости нажимать `Enter`):

```bash
soundcheck
```

#### Горячие клавиши в интерфейсе
* **`1` / `r`** — обновить показатели дашборда (или повторить Sweep-тест)
* **`2`** — запустить живой мониторинг с VU-метром (`+` / `-` — громкость микрофона, `b` — принудительный сброс Boost)
* **`3`** — применить автоматическое исправление (`FIX`)
* **`4`** — запустить акустический частотный тест (`SWEEP 60 Гц – 8 кГц`)
* **`j`** — сохранить JSON-отчет об оборудовании и состоянии тракта
* **`m` / `Enter`** — вернуться на главный экран
* **`q`** — выход

#### Флаги командной строки
```bash
soundcheck --check   # Разовый вывод дашборда в терминал и выход
soundcheck --live    # Сразу открыть живой мониторинг с VU-метром
soundcheck --fix     # Применить автоисправления без запуска меню
soundcheck --sweep   # Запустить акустический частотный тест
soundcheck -j        # Сформировать диагностический JSON-файл и выйти
```

### 🛠️ Ручная диагностика штатными утилитами и сравнение с `soundcheck`

Если нужно проверить конкретный участок звуковой цепи без запуска скрипта, в Linux используются следующие стандартные утилиты:

1. **Ядро и драйвер ALSA (`alsa-info.sh`, `alsamixer`, `arecord`):**
   * `alsa-info.sh --no-upload` — собирает полный текстовый дамп драйверов и кодеков в `/tmp/alsa-info.txt.*`.
   * `arecord -D hw:0,0 --dump-hw-params -d 1 /dev/null` — показывает реальные частоты дискретизации, поддерживаемые АЦП микрофона.
   * `alsamixer` (клавиши `F6` ➔ выбор карты, `F4` ➔ запись) — ручной сброс `Mic Boost` в `0` с сохранением через `sudo alsactl store`.
2. **Звуковой сервер PipeWire (`pw-top`, `pw-metadata`):**
   * `pw-top` — монитор реального времени: позволяет отследить текущую частоту (`RATE`), размер буфера (`QUANT`) и счетчик разрывов потока (`ERR` / xruns).
   * `pw-metadata -n settings 0 clock.force-rate 48000` — временная фиксация частоты до перезагрузки.
3. **Проверка динамиков и эквализация (`speaker-test`, `EasyEffects`):**
   * `speaker-test -c 2 -t sine -f 150 -l 2` — подача синуса `150 Гц` по каналам для поиска дребезга корпуса на слух.
   * `EasyEffects` — графический процессор для финального среза низких частот (`High-pass 120–130 Гц`), шумоподавления и лимитера.

#### Сравнительная таблица

| Задача | Штатные инструменты Linux | Скрипт `soundcheck` |
|---|---|---|
| **Проверка всей цепочки** | Ручной запуск `alsa-info.sh`, `pw-top`, `wpctl status` и чтение логов | **Единый дашборд** с цветовой индикацией 4 звеньев за 1 секунду |
| **Замер уровня и клиппинга** | Открытие `pavucontrol` или `EasyEffects` (требует GUI) | **Встроенный TUI VU-метр** прямо в терминале (`--live`) + регулировка `+`/`-` |
| **Исправление 48 кГц и Mic Boost** | Ручное создание `.conf` файлов для PipeWire/WirePlumber + правки в `alsamixer` | **Одна кнопка (`3` / `--fix`)** создает все конфиги и отключает авто-буст UCM |
| **Поиск дребезга и АЧХ** | Генерация тонов через `speaker-test` на слух или установка тяжелого `REW` | **Автоматический Sweep-тест (`4` / `--sweep`)** с графиком АЧХ и советами по EQ |
| **Сбор данных для форума/баг-репорта** | Огромный текстовый файл `alsa-info.txt` на 2000+ строк | **Компактный JSON-паспорт (`j` / `-j`)** с именем из ОС, кодека, ID и мат. платы |

### 🔍 Проверено на оборудовании
* **CHUWI Hi10 X1** (Intel Alder Lake-N PCH `[8086:54c8]`, Realtek ALC269VC)
* **ASUS X550LB** (Intel Haswell, Realtek ALC3236)
* **Xiaomi RedmiBook 2022** (AMD acp6x DMIC + Conexant CX11880)
* **Minisforum UM773** (Realtek ALC269VB)
