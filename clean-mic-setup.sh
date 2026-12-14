#!/usr/bin/env bash
# clean-mic-setup.sh — установка и проверка фильтра Clean Mic для PipeWire.
# Итоговая версия с учётом отладки 2026-12-14 (см. комментарии "УРОК:").
#
# Использование:
#   ./clean-mic-setup.sh              — установить/обновить фильтр и проверить граф
#   ./clean-mic-setup.sh --test       — записать 6 с с Clean Mic и измерить пик (dBFS)
#   ./clean-mic-setup.sh --uninstall  — вернуть бэкап конфига и перезапустить PipeWire
#
# Цель калибровки: пик Clean Mic в -6...-12 dBFS.

set -euo pipefail

CONF_DIR="$HOME/.config/pipewire/pipewire.conf.d"
CONF_FILE="$CONF_DIR/99-voice-filter.conf"
NODE_NAME="Clean_Mic_Source"

# --- УРОК: путь к устройству не хардкодим на 0000_00_1b.0 — находим реальный
# --- аналоговый микрофон, иначе скрипт сломается на другой машине.
RAW_SRC=$(pactl list sources short | awk '/\.analog-stereo/ && !/monitor/ {print $2; exit}')

die() { echo "ОШИБКА: $*" >&2; exit 1; }
[ -n "${RAW_SRC:-}" ] || die "аналоговый вход не найден (pactl list sources short)"
command -v wpctl    >/dev/null || die "нет wpctl (WirePlumber)"
command -v pw-record >/dev/null || die "нет pw-record (pipewire-audio)"
command -v python3  >/dev/null || die "нет python3"

write_config() {
    # УРОК: перед записью — бэкап; повторный запуск не плодит бэкапы (cp -n).
    mkdir -p "$CONF_DIR"
    [ -f "$CONF_FILE" ] && cp -n "$CONF_FILE" "$CONF_FILE.bak" || true
    cat > "$CONF_FILE" <<'EOF'
context.modules = [
    {   name = libpipewire-module-filter-chain
        args = {
            node.description = "Clean Mic (Builtin EQ)"
            media.name       = "Clean Mic (Builtin EQ)"
            filter.graph = {
                nodes = [
                    {
                        type   = builtin
                        name   = hp_filter
                        label  = bq_highpass
                        control = { "Freq" = 130.0 "Q" = 0.7 }
                    }
                    {
                        # УРОК: усиление — highshelf с Freq=1.0 (вся полоса), Gain в дБ.
                        # Узла "gain" в builtin нет — его имя роняет весь PipeWire.
                        type   = builtin
                        name   = gain_stage
                        label  = bq_highshelf
                        control = { "Freq" = 1.0 "Q" = 0.7 "Gain" = 4.0 }
                    }
                    {
                        type   = builtin
                        name   = lp_filter
                        label  = bq_lowpass
                        control = { "Freq" = 7500.0 "Q" = 0.7 }
                    }
                ]
                links = [
                    { output = "hp_filter:Out" input = "gain_stage:In" }
                    { output = "gain_stage:Out" input = "lp_filter:In" }
                ]
                inputs  = [ "hp_filter:In" ]
                outputs = [ "lp_filter:Out" ]
            }
            capture.props = {
                node.name      = "capture.voice_filter_in"
                node.passive   = true
                node.target    = "RAW_SRC_PLACEHOLDER"
                audio.rate     = 48000
                audio.channels = 1
            }
            playback.props = {
                node.name          = "Clean_Mic_Source"
                node.description   = "Clean Mic (Builtin EQ)"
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
    sed -i "s|RAW_SRC_PLACEHOLDER|$RAW_SRC|" "$CONF_FILE"
}

restart_pw() {
    # УРОК: после серии сбоев systemd банит юнит ("Start request repeated too
    # quickly") — сбрасываем счётчик отказов ДО рестарта.
    systemctl --user reset-failed pipewire 2>/dev/null || true
    systemctl --user restart pipewire
    sleep 2
}

verify() {
    # УРОК: проверяем лог на "error in config" и откатываемся на бэкап.
    if journalctl --user -u pipewire --since "-10 seconds" --no-pager 2>/dev/null | grep -q "error in config"; then
        if [ -f "$CONF_FILE.bak" ]; then
            echo "Конфиг не разобрался — восстанавливаю бэкап."
            cp "$CONF_FILE.bak" "$CONF_FILE"
            restart_pw
            die "конфиг $CONF_FILE был бит; прежний вариант возвращён"
        fi
        die "конфиг $CONF_FILE не разобрался (см. journalctl --user -u pipewire)"
    fi
    # Ждём узел в графе (до 10 с).
    local id=""
    for _ in $(seq 1 20); do
        id=$(wpctl status | awk -v n="$NODE_NAME" '$0 ~ n {print $1}' | head -1)
        [ -n "$id" ] && break
        sleep 0.5
    done
    [ -n "$id" ] || die "узел $NODE_NAME не появился в графе (см. journalctl --user -u pipewire -n 20)"
    echo "OK: $NODE_NAME запущен, ID=$id"
    # УРОК: громкость виртуального источника после рестартов может уехать —
    # держим её ровно 1.0 (усиление делаем только Gain'ом фильтра).
    wpctl set-volume "$id" 1.0
    wpctl get-volume "$id"
    echo "$id"
}

measure_peak() {
    # Встроенный пикомер: 6 с записи, пик в dBFS. Отдельный peakcheck.py не нужен.
    local id="$1" out="${2:-/tmp/clean_test.wav}"
    echo "Говорите фразы обычным голосом 6 секунд..."
    timeout 6 pw-record --target "$id" "$out" || true
    python3 - "$out" <<'PYEOF'
import sys, wave, struct, math
w = wave.open(sys.argv[1], 'rb')
n, ch, sw = w.getnframes(), w.getnchannels(), w.getsampwidth()
data = w.readframes(n); w.close()
if sw != 2: sys.exit("ожидался 16-бит WAV")
vals = struct.unpack(f"<{len(data)//2}h", data)
peak = max(abs(v) for v in vals) or 1
db = 20 * math.log10(peak / 32768)
print(f"Пик: {db:.1f} dBFS")
if -12 <= db <= -6:
    print("Цель достигнута (-6...-12 dBFS).")
elif db > -6:
    print("Слишком громко: снизьте Gain в 99-voice-filter.conf на",
          f"~{db + 9:.0f} дБ (шаг по 1-2) и сделайте systemctl --user restart pipewire.")
else:
    print("Слишком тихо: поднимите Gain на", f"~{-9 - db:.0f} дБ и перезапустите.")
PYEOF
}

case "${1:-install}" in
    install)
        write_config
        restart_pw
        id=$(verify)
        echo "Замер для контроля (Ctrl+C не нужен, запись 6 с):"
        measure_peak "$id" /tmp/clean_test.wav || true
        # УРОК: lordos_* — системные службы ОС, их НЕ трогаем и не гасим.
        ;;
    --test)
        id=$(wpctl status | awk -v n="$NODE_NAME" '$0 ~ n {print $1}' | head -1)
        [ -n "$id" ] || die "$NODE_NAME не найден в графе — выполните install"
        measure_peak "$id"
        ;;
    --uninstall)
        if [ -f "$CONF_FILE.bak" ]; then
            mv "$CONF_FILE.bak" "$CONF_FILE"
        else
            rm -f "$CONF_FILE"
        fi
        restart_pw
        echo "Фильтр убран, прежний конфиг восстановлен."
        ;;
    *)
        echo "Использование: $0 [--test | --uninstall]"; exit 1 ;;
esac
