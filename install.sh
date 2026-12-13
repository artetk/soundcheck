#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# soundcheck — быстрый установщик
# Использование:  bash install.sh [--no-plugins]
#
# Устанавливает скрипт как команду `soundcheck`:
#   1) симлинк в /usr/local/bin (через sudo или su);
#   2) если нет прав — копию в ~/.local/bin + прописывает PATH в ~/.bashrc;
#   3) если и это недоступно — алиас в ~/.bashrc (работает только в терминале).

set -u

REPO_URL="https://github.com/artetk/soundcheck.git"
RAW_URL="https://raw.githubusercontent.com/artetk/soundcheck/main/soundcheck.py"

NO_PLUGINS=0
for arg in "$@"; do
    case "$arg" in
        --no-plugins) NO_PLUGINS=1 ;;
    esac
done

# --- вспомогательные ------------------------------------------------------

run_root() {
    # выполняет команду с root-правами, если они нужны
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    else
        su - -c "$*"
    fi
}

have_root() {
    [ "$(id -u)" -eq 0 ] || command -v sudo >/dev/null 2>&1 || command -v su >/dev/null 2>&1
}

# --- определение дистрибутива ---------------------------------------------

PKG=""
if [ -r /etc/os-release ]; then
    . /etc/os-release
fi
ID="${ID:-}"
ID_LIKE="${ID_LIKE:-}"

if command -v apt-get >/dev/null 2>&1; then
    PKG="apt"
elif command -v dnf >/dev/null 2>&1; then
    PKG="dnf"
elif command -v zypper >/dev/null 2>&1; then
    PKG="zypper"
elif command -v pacman >/dev/null 2>&1; then
    PKG="pacman"
fi

echo "==> Дистрибутив: ${PRETTY_NAME:-$ID} (менеджер пакетов: ${PKG:-не найден})"

# --- зависимости ----------------------------------------------------------

echo "==> Установка зависимостей..."
case "$PKG" in
    apt)
        # ALT Linux: python3-module-rich; Debian/Ubuntu: python3-rich
        BASE_PKGS="python3 curl alsa-utils"
        if [ "$ID" = "altlinux" ]; then
            run_root apt-get update
            run_root apt-get install -y python3-module-rich pipewire-utils alsa-utils || true
        else
            run_root apt-get update
            run_root apt-get install -y $BASE_PKGS python3-rich pipewire-bin wireplumber || true
        fi
        ;;
    dnf)
        run_root dnf install -y python3-rich pipewire pipewire-utils alsa-utils || true
        ;;
    zypper)
        run_root zypper install -y python3-rich pipewire alsa-utils || true
        ;;
    pacman)
        run_root pacman -S --noconfirm python-rich pipewire wireplumber alsa-utils || true
        ;;
    "")
        echo "!! Не найден менеджер пакетов — установите вручную: python3, rich, pipewire-utils, alsa-utils"
        ;;
esac

# контрольный тест модуля rich
if ! python3 -c "import rich" >/dev/null 2>&1; then
    echo "==> Модуль rich не найден через системный пакет, ставим через pip..."
    if command -v pip3 >/dev/null 2>&1; then
        pip3 install --user rich || pip3 install --break-system-packages --user rich || true
    fi
fi

# --- LADSPA-плагины (шумодав) ---------------------------------------------

if [ "$NO_PLUGINS" -eq 0 ]; then
    echo "==> Установка LADSPA-плагинов шумоподавления..."
    case "$PKG" in
        apt)
            if [ "$ID" = "altlinux" ]; then
                run_root apt-get install -y ladspa-deepfilternet-plugins ladspa-noise-suppression-for-voice || true
            else
                # Debian/Ubuntu/Mint: скачиваем .so с GitHub
                run_root apt-get install -y wget unzip || true
                run_root mkdir -p /usr/local/lib/ladspa
                tmp="$(mktemp -d)"
                if wget -q https://github.com/werman/noise-suppression-for-voice/releases/latest/download/linux-rnnoise.zip -O "$tmp/rnnoise.zip"; then
                    unzip -q "$tmp/rnnoise.zip" -d "$tmp/rnnoise"
                    run_root cp "$tmp"/rnnoise/ladspa/librnnoise_ladspa.so /usr/local/lib/ladspa/ 2>/dev/null || true
                fi
                if wget -q https://github.com/Rikorose/DeepFilterNet/releases/latest/download/libdeep_filter_ladspa.so -O "$tmp/libdeep_filter_ladspa.so"; then
                    run_root cp "$tmp/libdeep_filter_ladspa.so" /usr/local/lib/ladspa/ 2>/dev/null || true
                fi
                rm -rf "$tmp"
            fi
            ;;
        dnf)
            run_root dnf copr enable -y lkiesow/noise-suppression-for-voice 2>/dev/null && \
                run_root dnf install -y ladspa-realtime-noise-suppression-plugin || true
            run_root dnf copr enable -y ycollet/audinux 2>/dev/null && \
                run_root dnf install -y ladspa-deepfilternet || true
            ;;
        pacman)
            run_root pacman -S --noconfirm noise-suppression-for-voice || true
            ;;
        zypper)
            echo "!! Для openSUSE соберите плагин из исходников или используйте OBS-пакеты."
            ;;
        *)
            echo "!! Пропускаю установку плагинов (менеджер пакетов не определён)."
            ;;
    esac
else
    echo "==> Пропуск установки LADSPA-плагинов (--no-plugins)."
fi

# --- получение скрипта ------------------------------------------------------

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARGET="/tmp/soundcheck.py"

if [ -f "$SCRIPT_DIR/soundcheck.py" ]; then
    echo "==> Найден локальный soundcheck.py рядом с установщиком — использую его."
    cp "$SCRIPT_DIR/soundcheck.py" "$TARGET"
elif command -v curl >/dev/null 2>&1 || command -v wget >/dev/null 2>&1; then
    echo "==> Скачиваю soundcheck.py из репозитория..."
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL "$RAW_URL" -o "$TARGET" || true
    else
        wget -q "$RAW_URL" -O "$TARGET" || true
    fi
fi

if [ ! -s "$TARGET" ]; then
    echo "!! Не удалось получить soundcheck.py (нет сети и локального файла)."
    echo "!! Скачайте его вручную из $REPO_URL и повторите."
    exit 1
fi

chmod +x "$TARGET"

# --- установка команды soundcheck -----------------------------------------
# Приоритет: 1) симлинк в /usr/local/bin, 2) ~/.local/bin + PATH, 3) алиас.

echo "==> Регистрация команды soundcheck..."
INSTALLED=""

if have_root; then
    if run_root ln -sf "$TARGET" /usr/local/bin/soundcheck 2>/dev/null \
        && run_root chmod 755 /usr/local/bin/soundcheck 2>/dev/null \
        && [ -x /usr/local/bin/soundcheck ]; then
        INSTALLED="/usr/local/bin/soundcheck"
    fi
fi

if [ -z "$INSTALLED" ]; then
    mkdir -p "$HOME/.local/bin"
    cp "$TARGET" "$HOME/.local/bin/soundcheck"
    chmod +x "$HOME/.local/bin/soundcheck"
    INSTALLED="$HOME/.local/bin/soundcheck"

    case ":$PATH:" in
        *":$HOME/.local/bin:"*) : ;;
        *)
            if ! grep -qs 'HOME/\.local/bin' "$HOME/.bashrc"; then
                echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.bashrc"
                echo "==> ~/.local/bin добавлен в PATH в ~/.bashrc (перезапустите терминал)."
            fi
            ;;
    esac
fi

if [ -z "$INSTALLED" ]; then
    # крайний случай: алиас (работает только в интерактивной оболочке)
    if ! grep -qs "alias soundcheck=" "$HOME/.bashrc"; then
        echo "alias soundcheck='python3 $TARGET'" >> "$HOME/.bashrc"
        echo "==> Алиас добавлен в ~/.bashrc."
    fi
    INSTALLED="alias в ~/.bashrc -> $TARGET"
fi

echo
echo "✔ Готово! Команда установлена: $INSTALLED"
echo "  Запуск: soundcheck        (или soundcheck --check / --live / --fix / --sweep / --denoise)"

# --- подсказка про шумодав --------------------------------------------------

if ! ls /usr/lib*/ladspa/librnnoise_ladspa.so /usr/lib*/ladspa/libdeep_filter_ladspa.so \
       /usr/local/lib/ladspa/librnnoise_ladspa.so /usr/local/lib/ladspa/libdeep_filter_ladspa.so >/dev/null 2>&1; then
    echo
    echo "ℹ Шумодав (Clean Mic) не установлен. Опционально:"
    echo "  запустите установщик без --no-plugins или см. DENOISE_GUIDE.md,"
    echo "  затем включите шумодав клавишей d или: soundcheck --denoise"
fi
