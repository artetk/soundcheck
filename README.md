# 🎛 soundcheck — Linux Audio Chain Diagnostic, Auto-Fix, Denoise & Sweep Test Tool

[Русский](#русский) | [English](#english)

---

<a name="русский"></a>
## Русский

Консольный диагностический комбайн на Python с TUI-интерфейсом (`rich`), созданный для быстрого поиска и устранения хрипов, треска, гула вентиляторов и перегруза динамиков и микрофона на ноутбуках и мини-ПК в современных дистрибутивах Linux (ALT Linux, Arch, Fedora, Debian/Ubuntu с **PipeWire**, **WirePlumber 0.5+** и **KDE Plasma 6**).

### ✨ Возможности утилиты

1. **Визуализация всей звуковой цепочки (`--check` / главный экран):**
   Пошагово проверяет прохождение сигнала по четырём звеньям:
   `1. Железо / Кодек ➔ 2. Ядро / ALSA ➔ 3. PipeWire / WirePlumber ➔ 4. Уровни KDE`
   Подсвечивает типовые проблемы: неподдерживаемую частоту `44100 Гц` на новых цифровых микрофонах (`DMIC`), щелчки от энергосбережения `snd_hda_intel`, завышенный `Mic Boost`, разрывы потока (`XRUNS`) и программный перегруз громкости.
2. **Живой мониторинг (`--live` / клавиша `2`):**
   Обновление дашборда в реальном времени с VU-метром входного сигнала, детектором клиппинга, принудительным сбросом буста (`b`) и регулировкой уровня микрофона прямо с клавиатуры (`+` / `-`).
3. **Автоматическое лечение (`--fix` / клавиша `3`):**
   * жестко фиксирует частоту `48000 Гц` и буфер `1024` в `~/.config/pipewire/` (настройки не сбрасываются после обновлений системы);
   * отключает агрессивный авто-буст профиля ALSA UCM (`alsa.use-ucm = false`), переводит микшер в программный режим (`api.alsa.soft-mixer = true`) и запрещает засыпание звукового тракта в `~/.config/wireplumber/`;
   * обнуляет аппаратные регуляторы `Mic Boost` / `Internal Mic Boost` в ALSA;
   * опционально отключает энергосбережение чипа в ядре (`snd_hda_intel power_save=0`).
4. **Нейросетевой шумодав без фоновых окон (`--denoise` / клавиша `d`):**
   Поднимает в звуковой сервере PipeWire модуль цепочки фильтров (`libpipewire-module-filter-chain`) и создает виртуальный микрофон `Clean Mic` с последовательной обработкой:
   `[Встроенный микрофон] ➔ [High-pass 120 Гц (срез гула кулера)] ➔ [DeepFilterNet / RNNoise] ➔ [Clean Mic]`
   Подробная инструкция по выбору плагина под процессор и дистрибутив приведена в [DENOISE_GUIDE.md](DENOISE_GUIDE.md).
5. **Акустический частотный тест (`--sweep` / клавиша `4`):**
   Генерирует логарифмический синус `60 Гц – 8 кГц`, воспроизводит его через динамики и одновременно записывает через физический микрофон — замеряет уровень фонового шума, строит график АЧХ в терминале, выявляет резонансы корпуса и выдает рекомендации по настройке уровней.
6. **Экспорт диагностического паспорта (`-j` / клавиша `j`):**
   Сохраняет скрытый JSON-отчет с именем формата:
   `.<ОС>_<Звуковой_кодек>_<PCI/USB_ID>_<Материнская_плата>.json`

---

### ⚡ Быстрая установка

```bash
curl -L https://raw.githubusercontent.com/artetk/soundcheck/main/install.sh -o install.sh
bash install.sh
```

Установщик сам определит дистрибутив, поставит зависимости и LADSPA-плагины, скопирует скрипт в `/usr/local/bin` (или в `~/.local/bin` без прав root) и настроит команду `soundcheck`. Чтобы поставить без нейросетевых плагинов: `bash install.sh --no-plugins`.

---

### 📦 Установка зависимостей и LADSPA-фильтров

Для работы интерфейса и утилит звука требуются `python3-module-rich`, `pipewire-utils` и `alsa-utils`. Для работы нейросетевого шумодава рекомендуется установить плагин **DeepFilterNet** (`ladspa-deepfilternet-plugins`) или **RNNoise** (`ladspa-noise-suppression-for-voice`).

#### В ALT Linux (p11 / Sisyphus / Regular KDE):
```bash
su -
apt-get update
apt-get install -y python3-module-rich pipewire-utils alsa-utils ladspa-deepfilternet-plugins ladspa-noise-suppression-for-voice
exit
```

#### В Arch Linux:
```bash
sudo pacman -S python-rich pipewire wireplumber alsa-utils deepfilternet noise-suppression-for-voice
```

#### В Debian / Ubuntu:
```bash
sudo apt update
sudo apt install -y python3-rich pipewire-bin wireplumber alsa-utils
```
*(Инструкция по установке LADSPA-плагинов в Debian/Ubuntu/Fedora приведена в [DENOISE_GUIDE.md](DENOISE_GUIDE.md)).*

---

### 🚀 Ручная установка

Вместо быстрой установки выше можно установить скрипт вручную.

#### Дистрибутивы с `sudo` (Arch, Fedora, Debian/Ubuntu):
```bash
sudo install -m 755 soundcheck.py /usr/local/bin/soundcheck
```

#### ALT Linux (через `su -c`):
```bash
su -c "install -m 755 soundcheck.py /usr/local/bin/soundcheck"
```

#### Без прав root:
```bash
mkdir -p ~/.local/bin
install -m 755 soundcheck.py ~/.local/bin/soundcheck
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
source ~/.bashrc
```

Проверка после установки:
```bash
command -v soundcheck && soundcheck --check
```

---

### 🗑 Удаление

```bash
# 1. Удалить сам скрипт (смотрите, куда он был установлен)
sudo rm -f /usr/local/bin/soundcheck
rm -f ~/.local/bin/soundcheck

# 2. Убрать алиас, если добавляли в ~/.bashrc
sed -i '/alias soundcheck=/d' ~/.bashrc

# 3. Убрать конфиги, созданные --fix / --denoise (опционально)
rm -f ~/.config/pipewire/pipewire.conf.d/99-*.conf
rm -f ~/.config/wireplumber/*.conf.d/99-*.conf
systemctl --user restart pipewire.service pipewire-pulse.service wireplumber.service
```

Установленные зависимости (`pipewire`, `alsa-utils`, `rich`, LADSPA-плагины) удалять не обязательно — они безопасны и могут пригодиться другим программам.

---

### 🎮 Использование и горячие клавиши

Запуск без параметров сразу открывает интерактивный дашборд с мгновенным откликом на нажатие клавиш (нажимать `Enter` не требуется):

```bash
soundcheck
```

* **`1` / `r`** — обновить показатели дашборда (или повторить Sweep-тест)
* **`2`** — живой мониторинг с VU-метром (`+` / `-` — громкость микрофона, `b` — сброс Boost)
* **`3`** — применить автоматическое исправление (`FIX`)
* **`4`** — запустить акустический частотный тест (`SWEEP 60 Гц – 8 кГц`)
* **`d`** — включить / выключить виртуальный микрофон с шумодавом (`Clean Mic`)
* **`j`** — сохранить диагностический JSON-файл в текущую папку
* **`m` / `Enter`** — вернуться на главный экран
* **`q`** — выход

#### Запуск отдельных режимов через флаги CLI:
```bash
soundcheck --check    # Разовый вывод дашборда и выход
soundcheck --live     # Живой мониторинг с VU-метром
soundcheck --fix      # Автоматическое лечение конфигов и уровней
soundcheck --sweep    # Акустический тест динамиков и микрофона
soundcheck --denoise  # Включить/выключить шумоподавление DeepFilterNet/RNNoise
soundcheck -j         # Сформировать диагностический JSON-отчет и выйти
```

---

### 📊 Сравнение со штатными инструментами Linux

| Задача | Штатные утилиты Linux | Скрипт `soundcheck` |
| :--- | :--- | :--- |
| **Проверка цепочки** | Ручной запуск `alsa-info.sh`, `pw-top`, `wpctl status` | **Единый TUI-дашборд** с проверкой 4 звеньев за 1 секунду |
| **Замер уровня и клиппинга** | Открытие `pavucontrol` или `EasyEffects` (требует GUI) | **Встроенный VU-метр** в терминале (`--live`) + кнопки `+`/`-` |
| **Фиксация 48 кГц и Boost** | Ручное создание `.conf` файлов и правка в `alsamixer` | **Одна кнопка (`3` / `--fix`)** создает конфиги и отключает UCM |
| **Шумоподавление** | Установка сторонних инструментов (виртуальный микрофон NoiseTorch) или ручной `filter-chain` | **Одна кнопка (`d` / `--denoise`)** поднимает `DeepFilterNet`/`RNNoise` |
| **Поиск дребезга и АЧХ** | Прогон тонов через `speaker-test` на слух или тяжелый `REW` | **Автоматический Sweep-тест (`4` / `--sweep`)** с графиком АЧХ |
| **Сбор данных для форума** | Огромный лог `alsa-info.txt` на 2000+ строк | **Компактный JSON-паспорт (`j` / `-j`)** с именем из ОС, кодека и ID |

---

<a name="english"></a>
## English

A Python console TUI utility powered by `rich` to diagnose, fix, denoise, and acoustically calibrate crackling, distortion, fan noise, and volume clipping in laptop and mini-PC speakers and microphones on modern Linux distributions (ALT Linux, Arch, Fedora, Debian/Ubuntu with **PipeWire**, **WirePlumber 0.5+**, and **KDE Plasma 6**).

### ✨ Key Features
* **4-Stage Audio Chain Dashboard (`--check`):** Inspects `Hardware/Codec ➔ Kernel/ALSA ➔ PipeWire/WirePlumber ➔ KDE Levels` and highlights unsupported `44100 Hz` rates, HDA power-saving clicks, `Mic Boost` overload, and `XRUNS`.
* **Live VU Meter (`--live`):** Real-time peak level monitor with clipping detection and instant mic volume adjustment (`+` / `-`).
* **One-Click Auto-Fix (`--fix`):** Locks `48000 Hz` and `1024` quantum buffer in `~/.config/pipewire/`, disables ALSA UCM auto-boost (`alsa.use-ucm = false`) in `~/.config/wireplumber/`, resets hardware `Mic Boost` controls, and optionally disables HDA power-saving in the kernel (`snd_hda_intel power_save=0`).
* **PipeWire Filter-Chain Denoiser (`--denoise` / `d` key):** Creates a `High-pass 120 Hz ➔ DeepFilterNet / RNNoise` virtual microphone visible in KDE Plasma 6 (`node.virtual = false`, `priority.session = 2000`). See [DENOISE_GUIDE.md](DENOISE_GUIDE.md) for details.
* **Acoustic Frequency Sweep Test (`--sweep`):** Plays a `60 Hz – 8 kHz` sine sweep while recording via the physical mic to measure background noise, plot frequency response, and detect chassis resonance.
* **JSON Hardware Snapshot (`-j` / `j` key):** Exports diagnostics to `.<OS>_<Codec>_<PCI/USB_ID>_<Motherboard>.json`.

### ⚡ Quick Install
```bash
curl -L https://raw.githubusercontent.com/artetk/soundcheck/main/install.sh -o install.sh
bash install.sh
```
The installer detects your distro, installs dependencies and LADSPA plugins, and sets up the `soundcheck` command. Use `bash install.sh --no-plugins` to skip neural noise-suppression plugins.

### 🚀 Manual Install
```bash
sudo install -m 755 soundcheck.py /usr/local/bin/soundcheck
# ALT Linux (no sudo by default):
su -c "install -m 755 soundcheck.py /usr/local/bin/soundcheck"
```

### 🗑 Uninstall
```bash
sudo rm -f /usr/local/bin/soundcheck
rm -f ~/.local/bin/soundcheck
sed -i '/alias soundcheck=/d' ~/.bashrc
rm -f ~/.config/pipewire/pipewire.conf.d/99-*.conf
rm -f ~/.config/wireplumber/*.conf.d/99-*.conf
systemctl --user restart pipewire.service pipewire-pulse.service wireplumber.service
```

### 📄 License
MIT License — see [LICENSE](LICENSE) for details.
