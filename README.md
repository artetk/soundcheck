# Soundcheck (`soundcheck.py` + `soundcheck_gui.py`)

Консольная утилита (TUI), CLI-инструмент и графическая оболочка (Tkinter GUI) для комплексной диагностики, калибровки и настройки звукового тракта в Linux (**PipeWire / WirePlumber / ALSA / KDE Plasma**). Написана на Python без использования `shell=True`.

---

## Основные возможности

* **Графическая оболочка (`soundcheck_gui.py`):**
  * цветовая индикация статусов цепочки (`OK`, `WARN`, `КОНФЛИКТ`) и просмотр деталей двойным кликом по строке;
  * выбор активной звуковой карты вывода (`Sink`) с автоматическим сохранением выбранного устройства при смене профиля, сбросе Boost или проведении sweep-теста;
  * живой индикатор пика микрофона (VU-метр), переключение шумодава, сброс ALSA Boost, принудительный сброс конфигов и диалог выбора снапшота для отката;
  * запуск акустического sweep-теста в отдельном окне терминала с синхронизацией активной звуковой карты.
* **Единый дашборд звуковой цепочки (`[1]`):** проверка аппаратных кодеков (`HDA / USB / SOF / acp6x`), модулей ядра и ALSA-контроллеров, состояния PipeWire/WirePlumber, уровней KDE и аппаратной частоты дискретизации (без ресемплинга процессором, с приоритетом активных устройств PipeWire).
* **VU-метр микрофона в реальном времени (`[2]`):** живая индикация пикового уровня сигнала с подсветкой зоны клиппинга.
* **Поиск, исправление и быстрый сброс коллизий конфигов (`[5]`):**
  * находит дубликаты `node.name`, конфликты `clock.rate`, `allowed-rates` и `quantum` между системной (`/etc`, `/usr/share`) и пользовательской (`~/.config`) областями;
  * разделяет ошибки на **красные** (влияют на звук/работу) и **жёлтые** (безопасные системные наложения);
  * поддерживает очистку пользовательских конфигов с подтверждением (`[c]`) и **принудительный быстрый сброс** (`[f]` или флаг `--reset`) с предварительным сохранением снапшота.
* **Профили задержек и настройка буфера (`[6]`, `[7]`):** выбор пресетов (`econom` 2048, `balanced` 1024, `lowlat` 512, `gaming` 256) с учётом класса CPU (`ULV`, `DT`, `HEDT`) или ручной ввод `quantum` (32–8192) с записью в единый конфиг `50-soundcheck-clock.conf`.
* **Нейросетевое шумоподавление (`[8]`):** автоматическое создание виртуального микрофона `Clean Mic` на базе LADSPA-плагинов **DeepFilterNet** (для мощных CPU) или **RNNoise** (для энергоэффективных ULV-процессоров) с автоустановкой пакетов или загрузкой RNNoise в `~/.local/lib/ladspa` без прав root.
* **Акустический Sweep-тест и автокалибровка микрофона (`[9]`):**
  * автоматическая приостановка шумодава (`Clean Mic`) на время теста для точной калибровки железа с возвратом после завершения;
  * быстрый поиск порога клиппинга методом деления отрезка (бисекция) и установка безопасного системного уровня микрофона с запасом **-3 дБ**;
  * прогон свип-сигнала (`60–8000 Гц`) с предзаписью фонового шума, детектором дребезга корпуса и расчётом **рекомендуемой эквализации** (в дБ).
* **Снапшоты и безопасный откат (`[10]`):** автоматическое создание резервных копий всех изменяемых файлов с контрольными суммами `SHA-256` и восстановлением в один клик.
* **Быстрый фикс (`[11]`):** пакетное или выборочное отключение энергосбережения (`power_save`, с защитой для платформ `SOF/ACPI`), сброс `ALSA Boost` в `0`, установка безопасного уровня микрофона и стандартного буфера `1024` с нативной частотой (`48 кГц` или `44.1 кГц`).
* **Экспорт отчётов (`[12]`):** сохранение полной сводки (система, диагностика, коллизии, результаты sweep-теста и пресет EQ) в `.json` и человекочитаемый `.txt` в домашнюю директорию.

---

## Требования и установка зависимостей

* **Python 3.8+**
* Библиотека **`rich`** для терминального интерфейса и **`python3-tk`** (Tkinter) для графической оболочки
* Утилиты **`alsa-utils`** (`aplay`, `arecord`, `amixer`) и **`pipewire` / `wireplumber`** (`wpctl`, `pw-metadata`)

### Установка пакетов в популярных дистрибутивах

* **Debian / Ubuntu / ALT Linux / LordOS:**
  ```bash
  sudo apt-get install python3-rich python3-tk alsa-utils
  ```

Используйте код с осторожностью.

- **Fedora:**\
  bash
  ```
  sudo dnf install python3-rich python3-tkinter alsa-utils\
  ```
- **openSUSE:**\
  bash
  ```
  sudo zypper install python3-rich python3-tk alsa-utils\
  ```
- **Arch Linux:**\
  bash
  ```
  sudo pacman -S python-rich tk alsa-utils\
  ```

---

**Запуск и использование**

Сделайте скрипты исполняемыми и запустите терминальный интерфейс или графическую оболочку:

bash

```
chmod +x soundcheck.py soundcheck_gui.py
./soundcheck.py       # запуск TUI
./soundcheck_gui.py   # запуск GUI
```

Используйте код с осторожностью.

---

**Установка через curl**

**Вариант 1: Установка TUI + GUI для текущего пользователя (рекомендуется)**

Устанавливает `soundcheck.py` (с симлинком `soundcheck`) и `soundcheck-gui` в `~/.local/bin`:

bash

```
mkdir -p ~/.local/bin && \
curl -fsSL https://raw.githubusercontent.com/artetk/soundcheck/refs/heads/main/soundcheck.py -o ~/.local/bin/soundcheck.py && \
curl -fsSL https://raw.githubusercontent.com/artetk/soundcheck/refs/heads/main/soundcheck_gui.py -o ~/.local/bin/soundcheck-gui && \
chmod +x ~/.local/bin/soundcheck.py ~/.local/bin/soundcheck-gui && \
ln -sf ~/.local/bin/soundcheck.py ~/.local/bin/soundcheck
```

Используйте код с осторожностью.

Запуск после установки:

bash

```
soundcheck       # консольная версия
soundcheck-gui   # графическая оболочка
```

Используйте код с осторожностью.

*(Если команды не найдены, убедитесь, что* *`~/.local/bin`* *добавлен в* *`PATH`, либо запускайте напрямую:* *`~/.local/bin/soundcheck`* */* *`~/.local/bin/soundcheck-gui`)*

**Создание ярлыка в меню приложений (KDE Plasma / XDG)**

После установки в `~/.local/bin` выполните команду ниже, чтобы добавить графическую оболочку **Soundcheck** в меню приложений (раздел «Мультимедиа»):

bash

```
mkdir -p ~/.local/share/applications && cat > ~/.local/share/applications/soundcheck.desktop << 'EOF'
[Desktop Entry]
Type=Application
Name=Soundcheck
GenericName=Диагностика и настройка звука
Comment=Диагностика и настройка PipeWire, WirePlumber и ALSA
Exec=soundcheck-gui
Icon=audio-card
Terminal=false
Categories=AudioVideo;Audio;Settings;
Keywords=sound;audio;pipewire;alsa;microphone;noise;звук;микрофон;
EOF
chmod +x ~/.local/share/applications/soundcheck.desktop && update-desktop-database ~/.local/share/applications 2>/dev/null || true
```

Используйте код с осторожностью.

**Вариант 2: Системная установка (для всех пользователей)**

bash

```
sudo curl -fsSL https://raw.githubusercontent.com/artetk/soundcheck/refs/heads/main/soundcheck.py -o /usr/local/bin/soundcheck.py && \
sudo curl -fsSL https://raw.githubusercontent.com/artetk/soundcheck/refs/heads/main/soundcheck_gui.py -o /usr/local/bin/soundcheck-gui && \
sudo chmod +x /usr/local/bin/soundcheck.py /usr/local/bin/soundcheck-gui && \
sudo ln -sf /usr/local/bin/soundcheck.py /usr/local/bin/soundcheck
```

Используйте код с осторожностью.

**Вариант 3: Разовый запуск TUI без установки**

bash

```
curl -fsSL https://raw.githubusercontent.com/artetk/soundcheck/refs/heads/main/soundcheck.py | python3 -
```

Используйте код с осторожностью.

---

**Аргументы командной строки (CLI)**

Утилиту `soundcheck` можно запускать напрямую без входа в TUI-меню:

| **Флаг** | **Действие** |
| --- | --- |
| **`--check`** | Вывести дашборд диагностики и выйти |
| **`--live`** | Запустить VU-метр микрофона |
| **`--collisions`** | Проверить и исправить коллизии конфигов |
| **`--reset`** | Принудительный сброс конфигов пользователя (с созданием бэкапа) |
| **`--profiles NAME`** | Применить профиль задержки (`econom`, `balanced`, `lowlat`, `gaming`) |
| **`--denoise`** | Включить или выключить шумоподавление (`Clean Mic`) |
| **`--sweep`** | Запустить акустический sweep-тест и калибровку микрофона |
| **`--fix`** | Открыть меню быстрого фикса параметров |
| **`--rollback N`** | Откатить изменения к снапшоту с номером `N` |
| **`--report`** | Сгенерировать `.json` и `.txt` отчёты в домашней папке |

Аргументы командной строки (CLI)

Экспортировать в Таблицы

---

**Расположение файлов**

- `~/.config/pipewire/pipewire.conf.d/50-soundcheck-clock.conf` — единый конфиг буфера (`quantum`) и частоты дискретизации (`rate`).
- `~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf` — цепочка фильтров шумоподавления (`Clean Mic`).
- `~/.local/share/soundcheck/backups/` — снапшоты конфигурационных файлов и манифесты `SHA-256`.
- `~/.cache/soundcheck_debug.log` — отладочный журнал системных вызовов (с авторотацией при достижении 256 КБ).
- `~/soundcheck_YYYYMMDD_HHMMSS.{json,txt}` — сохранённые диагностические отчёты.

---

**Решение частых проблем (FAQ)**

**1. Платформа SOF / ACPI и энергосбережение (`power_save`)**

На современных ноутбуках (Intel 11-го поколения и новее, AMD Ryzen с `snd_sof` / `snd_pci_acp`) принудительное отключение энергосбережения через `/etc/modprobe.d/` может привести к пропаданию звуковой карты после перезагрузки.

- **Как решает скрипт:** `soundcheck.py` автоматически определяет архитектуру (`HDA` или `SOF/ACPI`). На `SOF/ACPI` скрипт **не записывает** постоянные правила в `/etc/modprobe.d/`, предлагая применить настройку только на текущую сессию через `/sys/module/snd_hda_intel/parameters/power_save`.

**2. Особенности внешних USB-звуковых карт (уровень громкости 100%)**

На многих внешних USB-аудиоинтерфейсах, ЦАПах и USB-гарнитурах аппаратный микшер ALSA либо отсутствует, либо регулирует выходной сигнал нелинейно (вплоть до потери динамического диапазона или тихого звука на промежуточных значениях).

- **Рекомендация:** для корректной работы внешних звуковых карт системный уровень громкости (`Sink` / `Source`) в Linux может и должен быть выставлен в **100%** (unity gain), а итоговую громкость прослушивания или чувствительность микрофона удобнее регулировать физическими ручками на самой карте или на усилителе/наушниках.
