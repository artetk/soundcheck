# 🎙 Руководство по настройке системного шумоподавления в PipeWire (DeepFilterNet и RNNoise)

Чтобы убрать гул вентиляторов, шипение встроенного микрофона и стук клавиш без запуска фоновых графических окон, используется встроенный в PipeWire модуль цепочки фильтров (`libpipewire-module-filter-chain`) в связке с LADSPA-плагинами нейросетей.

Этот метод создает полноценный виртуальный микрофон на уровне звукового сервера, который автоматически отображается в **KDE Plasma 6**, **GNOME**, **Telegram**, браузерах и **OBS**.

---

## 1. Выбор нейросети под ваш процессор

Выбор движка зависит от мощности и архитектуры CPU:

| Плагин | Нагрузка на CPU | Качество очистки | Для каких процессоров подходит |
| :--- | :--- | :--- | :--- |
| **DeepFilterNet** (`libdeep_filter_ladspa.so`) | ~3–6% одного ядра | **Максимальное** (убирает сильный гул кулеров и стук клавиш, сохраняя естественный тембр голоса) | Современные x86_64 с поддержкой AVX2 (Intel Core от 4-го поколения, Intel N100/N200, AMD Ryzen) |
| **RNNoise** (`librnnoise_ladspa.so`) | **< 1% одного ядра** | **Высокое** (отлично режет постоянный шум вентиляторов и шипение АЦП) | Старые ноутбуки (Core 2 Duo, 1–3 поколение Intel, старые AMD, Celeron/Pentium) и **ARM64** |

---

## 2. Установка LADSPA-плагинов в разных дистрибутивах

### ALT Linux (p11 / Sisyphus / Regular KDE)
Оба плагина доступны из официальных репозиториев (библиотеки устанавливаются в `/usr/lib64/ladspa/`):
```bash
su -c "apt-get update && apt-get install -y ladspa-deepfilternet-plugins ladspa-noise-suppression-for-voice"
```

### Arch Linux / Manjaro / EndeavourOS
Пакеты находятся в официальных репозиториях (путь — `/usr/lib/ladspa/`):
```bash
sudo pacman -S deepfilternet noise-suppression-for-voice
```

### Fedora
Плагины устанавливаются из стандартных репозиториев или COPR (путь — `/usr/lib64/ladspa/`):
```bash
# RNNoise из стандартного репозитория:
sudo dnf install -y ladspa-noise-suppression-for-voice

# DeepFilterNet (через репозиторий ycollet/audinux):
sudo dnf copr enable -y ycollet/audinux
sudo dnf install -y ladspa-deepfilternet
```

### Debian 12/13 / Ubuntu 22.04/24.04 / Linux Mint (x86_64 и ARM64)
В стандартных репозиториях этих пакетов нет, поэтому готовые `.so`-библиотеки (без внешних зависимостей) копируются в `/usr/local/lib/ladspa/`:

```bash
sudo apt update && sudo apt install -y wget unzip
sudo mkdir -p /usr/local/lib/ladspa
cd /tmp

# Вариант А: Установка RNNoise (подходит для x86_64 и слабых CPU)
wget -q https://github.com
unzip -q linux-rnnoise.zip
sudo cp linux-rnnoise/ladspa/librnnoise_ladspa.so /usr/local/lib/ladspa/

# Вариант Б: Установка DeepFilterNet (только x86_64)
wget -q https://github.com -O /tmp/libdeep_filter_ladspa.so
sudo cp /tmp/libdeep_filter_ladspa.so /usr/local/lib/ladspa/

rm -rf /tmp/linux-rnnoise* /tmp/libdeep_filter_ladspa.so
```

---

## 3. Создание цепочки фильтров в PipeWire

Перед тем как голос попадёт в нейросеть, его нужно пропустить через **фильтр высоких частот (`High-pass 120 Гц`)** — это отрежет низкочастотный гул кулера и вибрацию корпуса ноутбука.

Создайте конфигурационный файл `~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf` от имени **обычного пользователя** (не `root` и не `sudo`):

```bash
mkdir -p ~/.config/pipewire/pipewire.conf.d/
```

### Вариант 1: Конфиг для DeepFilterNet (современные x86_64 CPU)
*Проверьте путь в строке `plugin = ...`: `/usr/lib64/ladspa/` для ALT/Fedora, `/usr/lib/ladspa/` для Arch, `/usr/local/lib/ladspa/` для Debian/Ubuntu.*

```bash
cat << 'EOF' > ~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf
context.modules = [
    {   name = libpipewire-module-filter-chain
        args = {
            node.description = "Clean Mic (DeepFilterNet)"
            media.name       = "Clean Mic (DeepFilterNet)"
            filter.graph = {
                nodes = [
                    {
                        type   = builtin
                        name   = hp_filter
                        label  = bq_highpass
                        control = { "Freq" = 120.0 "Q" = 0.7 }
                    }
                    {
                        type   = ladspa
                        name   = deepfilter
                        plugin = /usr/lib64/ladspa/libdeep_filter_ladspa.so
                        label  = deep_filter_mono
                        control = {
                            "Attenuation Limit (dB)" = 80.0
                            "Post Filter Beta"       = 0.02
                        }
                    }
                ]
                links = [
                    { output = "hp_filter:Out" input = "deepfilter:Audio In" }
                ]
                inputs  = [ "hp_filter:In" ]
                outputs = [ "deepfilter:Audio Out" ]
            }
            capture.props = {
                node.name      = "capture.voice_filter_in"
                node.passive   = true
                audio.rate     = 48000
                audio.channels = 1
            }
            playback.props = {
                node.name          = "Clean_Mic_Source"
                node.description   = "Clean Mic (DeepFilterNet)"
                media.class        = "Audio/Source"
                node.virtual       = false
                device.icon-name   = "audio-input-microphone"
                priority.session   = 2000
                audio.rate         = 48000
                audio.channels     = 1
            }
        }
    }
]
EOF
```

### Вариант 2: Конфиг для RNNoise (слабые ноутбуки, старые Intel/AMD, ARM64)
*(Аналогично укажите актуальный путь к `librnnoise_ladspa.so` в строке `plugin = ...`).*

```bash
cat << 'EOF' > ~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf
context.modules = [
    {   name = libpipewire-module-filter-chain
        args = {
            node.description = "Clean Mic (RNNoise)"
            media.name       = "Clean Mic (RNNoise)"
            filter.graph = {
                nodes = [
                    {
                        type   = builtin
                        name   = hp_filter
                        label  = bq_highpass
                        control = { "Freq" = 120.0 "Q" = 0.7 }
                    }
                    {
                        type   = ladspa
                        name   = rnnoise
                        plugin = /usr/local/lib/ladspa/librnnoise_ladspa.so
                        label  = noise_suppressor_mono
                        control = {
                            "VAD Threshold (%)" = 50.0
                        }
                    }
                ]
                links = [
                    { output = "hp_filter:Out" input = "rnnoise:Input" }
                ]
                inputs  = [ "hp_filter:In" ]
                outputs = [ "rnnoise:Output" ]
            }
            capture.props = {
                node.name      = "capture.voice_filter_in"
                node.passive   = true
                audio.rate     = 48000
                audio.channels = 1
            }
            playback.props = {
                node.name          = "Clean_Mic_Source"
                node.description   = "Clean Mic (RNNoise)"
                media.class        = "Audio/Source"
                node.virtual       = false
                device.icon-name   = "audio-input-microphone"
                priority.session   = 2000
                audio.rate         = 48000
                audio.channels     = 1
            }
        }
    }
]
EOF
```

---

## 4. Запуск и проверка в системе

Перезапустите пользовательские службы звука (от **обычного пользователя**):
```bash
systemctl --user restart pipewire.service pipewire-pulse.service wireplumber.service
```

* **Видимость в KDE Plasma 6 / GNOME:** параметр `node.virtual = false` заставляет виджет трея воспринимать виртуальный микрофон как настоящее физическое устройство, а `priority.session = 2000` автоматически назначает его микрофоном по умолчанию.
* **Уровни громкости:** виртуальный микрофон `Clean Mic` можно смело ставить на **100%**, при этом сам физический вход звуковой карты перед фильтром рекомендуется держать на уровне **30–55%** с обнулённым `Mic Boost`.
