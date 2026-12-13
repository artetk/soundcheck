# 🎙 Руководство по настройке системного шумоподавления в PipeWire (DeepFilterNet и RNNoise)

Чтобы убрать гул вентиляторов, шипение встроенного микрофона и стук клавиш без запуска фоновых графических окон, используется встроенный в PipeWire модуль цепочки фильтров (`libpipewire-module-filter-chain`) в связке с LADSPA-плагинами нейросетей.

Этот метод создаёт полноценный виртуальный микрофон на уровне звукового сервера, который автоматически отображается в **KDE Plasma 6**, **GNOME**, **Telegram**, браузерах и **OBS**.

---

## 1. Выбор нейросети под ваш процессор

Выбор движка зависит от мощности и архитектуры CPU:

| Плагин | Нагрузка на CPU | Качество очистки | Для каких процессоров подходит |
| :--- | :--- | :--- | :--- |
| **DeepFilterNet** (`libdeep_filter_ladspa.so`) | ~3–6% одного ядра | **Максимальное** (убирает сильный гул кулеров и стук клавиш, сохраняя естественный тембр голоса) | Современные x86_64 с поддержкой AVX2 (Intel Core от 4-го поколения, Intel N100/N200, AMD Ryzen) |
| **RNNoise** (`librnnoise_ladspa.so`) | **< 1% одного ядра** | **Высокое** (отлично режет постоянный шум вентиляторов и шипение АЦП) | Старые ноутбуки (Core 2 Duo, 1–3 поколение Intel, старые AMD, Celeron/Pentium) и **ARM64** |

---

## 2. Установка LADSPA-плагинов в разных дистрибутивах

После установки плагины должны оказаться в поисковом пути LADSPA: `/usr/lib/ladspa` (Arch), `/usr/lib64/ladspa` (ALT/Fedora) или `/usr/local/lib/ladspa` (Debian/Ubuntu при ручной установке). Проверить можно так:

```bash
ls /usr/lib*/ladspa/ /usr/local/lib/ladspa/ 2>/dev/null | grep -E "rnnoise|deep_filter"
```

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

Плагины ставятся из COPR (в официальных репозиториях их нет):

```bash
# RNNoise (репозиторий lkiesow, пакет называется именно так):
sudo dnf copr enable -y lkiesow/noise-suppression-for-voice
sudo dnf install -y ladspa-realtime-noise-suppression-plugin

# DeepFilterNet (репозиторий ycollet/audinux):
sudo dnf copr enable -y ycollet/audinux
sudo dnf install -y ladspa-deepfilternet
```

### Debian 12/13 / Ubuntu 22.04/24.04 / Linux Mint (x86_64)

В стандартных репозиториях этих пакетов нет, поэтому готовые `.so`-библиотеки (без внешних зависимостей) скачиваются с GitHub и копируются в `/usr/local/lib/ladspa/`:

```bash
sudo apt update && sudo apt install -y wget unzip
sudo mkdir -p /usr/local/lib/ladspa
cd /tmp

# Вариант А: RNNoise (x86_64):
wget -q https://github.com/werman/noise-suppression-for-voice/releases/latest/download/linux-rnnoise.zip
unzip -q linux-rnnoise.zip
sudo cp linux-rnnoise/ladspa/librnnoise_ladspa.so /usr/local/lib/ladspa/

# Вариант Б: DeepFilterNet (x86_64):
wget -q https://github.com/Rikorose/DeepFilterNet/releases/latest/download/libdeep_filter_ladspa.so -O /tmp/libdeep_filter_ladspa.so
sudo cp /tmp/libdeep_filter_ladspa.so /usr/local/lib/ladspa/

rm -rf /tmp/linux-rnnoise* /tmp/libdeep_filter_ladspa.so
```

> Если ссылка на `libdeep_filter_ladspa.so` отдаёт 404, возьмите файл вручную со страницы релизов: https://github.com/Rikorose/DeepFilterNet/releases (состав файлов менялся между версиями).

---

## 3. Создание цепочки фильтров в PipeWire

Перед тем как голос попадёт в нейросеть, его нужно пропустить через **фильтр высоких частот (High-pass 120 Гц)** — это отрежет низкочастотный гул кулера и вибрацию корпуса ноутбука.

Создайте конфигурационный файл `~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf` от имени **обычного пользователя** (не `root` и не `sudo`):

```bash
mkdir -p ~/.config/pipewire/pipewire.conf.d/
```

В конфигах ниже плагины указаны **по имени** (`plugin = librnnoise_ladspa`), без абсолютного пути: PipeWire ≥ 1.6.3 ищет LADSPA-плагины в стандартных путях и может не принять произвольный абсолютный путь к `.so`. Если у вас **старый PipeWire** (например, Ubuntu 22.04) и плагин не подхватывается по имени — верните полный путь: `/usr/local/lib/ladspa/librnnoise_ladspa.so` (Debian/Ubuntu) или `/usr/lib64/ladspa/...` (ALT/Fedora), `/usr/lib/ladspa/...` (Arch).

> Важно: в **обоих** блоках (`capture.props` и `playback.props`) должны стоять и `audio.channels = 1`, и `audio.position = [ MONO ]`. Без `audio.position` стереомикрофон часто заглушается на 6 дБ или вовсе не подключается к фильтру.

### Вариант 1: Конфиг для DeepFilterNet (современные x86_64 CPU)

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
                        plugin = libdeep_filter_ladspa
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
                audio.position = [ MONO ]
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
                audio.position     = [ MONO ]
            }
        }
    }
]
EOF
```

### Вариант 2: Конфиг для RNNoise (слабые ноутбуки, старые Intel/AMD, ARM64)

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
                        plugin = librnnoise_ladspa
                        label  = noise_suppressor_mono
                        control = {
                            "VAD Threshold (%)" = 85.0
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
                audio.position = [ MONO ]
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
                audio.position     = [ MONO ]
            }
        }
    }
]
EOF
```

> **VAD Threshold (%) = 85.0** — рекомендуемое значение. Дефолт 50% слабее давит шум между словами; 85–95% даёт заметно более чистый звук (при очень тихом голосе можно снизить до 70–75).

---

## 4. Запуск и проверка в системе

Перезапустите пользовательские службы звука (от **обычного пользователя**):

```bash
systemctl --user restart pipewire.service pipewire-pulse.service wireplumber.service
```

### Проверка после перезапуска

1. Убедитесь, что появился виртуальный микрофон и модуль загрузился без ошибок:

```bash
wpctl status | grep -A 5 "Sources:"
journalctl --user -u pipewire -e --no-pager | tail -20
```

Если в журнале PipeWire есть строка вроде `can't load LADSPA plugin` или `filter-chain: ... failed` — плагин не найден: проверьте его наличие в путях из раздела 2 и имя в строке `plugin = ...`.

2. Скажите что-нибудь в микрофон и посмотрите уровень:

```bash
wpctl status | grep -i clean
# или напрямую через PipeWire:
pw-cli ls Node | grep -i "Clean Mic"
```

> Примечание: опции `--list-targets` у `pw-record`/`pw-cat` больше нет — она существовала только до libpipewire 0.3.50 и была удалена в 0.3.51. Для проверки устройств используйте `wpctl` или `pw-cli` из команд выше.

Либо откройте **KDE Plasma → Параметры системы → Звук** (или `pavucontrol`) и проследите полосу «Clean Mic» во время речи — она должна двигаться только когда вы говорите.

* **Видимость в KDE Plasma 6 / GNOME:** параметр `node.virtual = false` заставляет виджет трея воспринимать виртуальный микрофон как настоящее физическое устройство, а `priority.session = 2000` автоматически назначает его микрофоном по умолчанию.
* **Уровни громкости:** виртуальный микрофон `Clean Mic` можно смело ставить на **100%**, при этом сам физический вход звуковой карты перед фильтром рекомендуется держать на уровне **30–55%** с обнулённым `Mic Boost`.

---

## 5. Откат изменений

Если что-то пошло не так — просто удалите конфиг и перезапустите службы:

```bash
rm ~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf
systemctl --user restart pipewire.service pipewire-pulse.service wireplumber.service
```
