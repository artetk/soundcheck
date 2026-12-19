#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# soundcheck.py — диагностика и настройка звуковой цепочки Linux
# (PipeWire / WirePlumber / ALSA / KDE). Совместим с Debian, ALT Linux,
# Fedora, openSUSE, Arch и другими дистрибутивами.
#
# Ключевые исправления совместимости (v2):
#   * sudo-группа определяется через getent (sudo/wheel), а не по наличию apt-get
#   * фикс энергосбережения не пишет параметры, которые не подтверждает
#     `modinfo -F parm` (раньше из-за неизвестного параметра power_save_controller=N
#     модуль целиком отказывался загружаться — звук пропадал после перезагрузки)
#   * при --fix скрипт ищет и предлагает удалить сломанные конфиги /etc/modprobe.d
#   * разбор RATE из dump-hw-params корректно работает с диапазонами (8000-96000)
#     и списками ([44100, 48000])
#   * энергосбережение проверяется и у snd_usb_audio
#   * LADSPA-плагины ищутся в multiarch-каталогах (/usr/lib/x86_64-linux-gnu/ladspa)
#   * шумодав ставится как noise-suppression-for-voice (реальное имя пакета)
#   * fallback'и для старых pactl, pw-top без -b; пустой вывод wpctl inspect не ошибка
#   * WirePlumber-конфиг: audio.allowed-rates = [ 48000 ] (массив)
#   * рестарт PipeWire безопасен на системах без systemctl
#   * отсутствие модуля rich не роняет скрипт — печатается команда установки

import os
import re
import sys
import tty
import time
import glob
import json
import math
import wave
import signal
import shutil
import struct
import select
import termios
import tempfile
import argparse
import shlex
import threading
import subprocess
from datetime import datetime

try:
    from rich.console import Console, Group
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    from rich.live import Live
    from rich import box
    console = Console()
except ImportError:
    print("Модуль 'rich' не установлен. Установите его одной из команд:")
    print("  Debian/Ubuntu/ALT:  sudo apt-get install python3-rich")
    print("  Fedora:             sudo dnf install python3-rich")
    print("  openSUSE:           sudo zypper install python3-rich")
    print("  Arch:               sudo pacman -S python-rich")
    sys.exit(1)

mic_peak_pct = 0
stop_audio_thread = False
last_sweep_report = None

SAMPLE_RATE = 48000
SWEEP_DURATION = 5.0
BANDS = [
    ("60–120 Гц (Саб-бас / гул кулера)", 60, 120),
    ("120–250 Гц (Нижний бас / дребезг корпуса)", 120, 250),
    ("250–1000 Гц (Середина / голос)", 250, 1000),
    ("1–4 кГц (Разборчивость / презенс)", 1000, 4000),
    ("4–8 кГц (Высокие / шипение АЦП)", 4000, 8000),
]

VOICE_FILTER_CONF = os.path.expanduser("~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf")

def handle_sigint(signum, frame):
    global stop_audio_thread
    stop_audio_thread = True
    console.print("\n[cyan]Завершение работы.[/cyan]")
    sys.exit(0)

signal.signal(signal.SIGINT, handle_sigint)

def run_cmd(cmd, timeout=3):
    try:
        res = subprocess.run(cmd, shell=True, text=True, capture_output=True, timeout=timeout)
        return res.stdout.strip()
    except Exception:
        return ""

def has_tool(name):
    return shutil.which(name) is not None

_PRIV = {"method": None, "sudo_nopass": None}

def privilege_method():
    """Определяет доступный способ повышения прав (результат кэшируется).

    Универсальный порядок: root -> sudo -> pkexec -> su. None — не найдено.
    """
    if _PRIV["method"] is None:
        if os.geteuid() == 0:
            _PRIV["method"] = "root"
        elif has_tool("sudo"):
            _PRIV["method"] = "sudo"
        elif has_tool("pkexec"):
            _PRIV["method"] = "pkexec"
        elif has_tool("su"):
            _PRIV["method"] = "su"
    return _PRIV["method"]

def privilege_label():
    return privilege_method() or "с правами root"

def sudo_group_name():
    """Рабочая sudo-группа дистрибутива: sudo или wheel (ALT, Fedora, Arch).

    Наличие apt-get НЕ означает наличие группы sudo (на ALT Linux группа
    называется wheel), поэтому проверяем через getent, а не по пакетному
    менеджеру.
    """
    for grp in ("sudo", "wheel"):
        if run_cmd(f"getent group {grp}"):
            return grp
    return "wheel"

def distro_pkg_cmd(pkg):
    """Универсальная команда установки пакета для текущего дистрибутива."""
    if has_tool("apt-get"):
        return f"apt-get install -y {pkg}"
    if has_tool("dnf"):
        return f"dnf install -y {pkg}"
    if has_tool("zypper"):
        return f"zypper install -y {pkg}"
    if has_tool("pacman"):
        return f"pacman -S --noconfirm {pkg}"
    return None

def distro_pkg_manager():
    return ("apt-get" if has_tool("apt-get") else
            "dnf" if has_tool("dnf") else
            "zypper" if has_tool("zypper") else
            "pacman" if has_tool("pacman") else None)

def distro_python_rich_pkg():
    return "python-rich" if distro_pkg_manager() == "pacman" else "python3-rich"

def privilege_setup_hint():
    """Одноразовая подсказка, как настроить sudo для текущего пользователя."""
    group = sudo_group_name()
    pkg_cmd = distro_pkg_cmd("sudo") or "установите пакет sudo вручную"
    console.print("[yellow]Подсказка (настройка один раз): разрешите текущему пользователю sudo:[/yellow]")
    console.print("[dim]  su -[/dim]")
    console.print(f"[dim]  {pkg_cmd}   # если пакет sudo ещё не установлен[/dim]")
    console.print(f"[dim]  usermod -aG {group} <ваш_логин>[/dim]")
    console.print("[dim]  затем перезапустите сессию (выйдите и войдите заново)[/dim]")

def manual_privileged_cmd(cmd):
    m = privilege_method()
    if m == "pkexec":
        return f"pkexec sh -c {shlex.quote(cmd)}"
    if m == "su":
        return f"su -c {shlex.quote(cmd)}"
    return f"sudo sh -c {shlex.quote(cmd)}"

def run_root(cmd, timeout=None):
    """Выполняет команду с правами root.

    Порядок: root -> sudo ('sudo -n' без пароля, затем с паролем) ->
    pkexec (графический диалог, KDE Plasma 6) -> su (крайний резерв).
    Возвращает код возврата (0 — успех).
    """
    method = privilege_method()
    if method == "root":
        argv, use_shell = [cmd], True
    elif method == "sudo":
        if _PRIV["sudo_nopass"] is None:
            try:
                probe = subprocess.run(["sudo", "-n", "true"], text=True,
                                       capture_output=True, timeout=5)
                _PRIV["sudo_nopass"] = (probe.returncode == 0)
            except Exception:
                _PRIV["sudo_nopass"] = False
        if _PRIV["sudo_nopass"]:
            argv, use_shell = ["sudo", "-n", "sh", "-c", cmd], False
        else:
            argv, use_shell = ["sudo", "sh", "-c", cmd], False
    elif method == "pkexec":
        argv, use_shell = ["pkexec", "sh", "-c", cmd], False
    elif method == "su":
        argv, use_shell = ["su", "-c", shlex.quote(cmd)], False
    else:
        console.print("[bold red]Не найден ни sudo, ни pkexec, ни su — команда выполнена не будет.[/bold red]")
        privilege_setup_hint()
        return 1
    try:
        res = subprocess.run(argv, shell=use_shell, text=True, timeout=timeout)
        return res.returncode if res.returncode is not None else 1
    except subprocess.TimeoutExpired:
        console.print("[red]Команда с повышением прав превысила таймаут.[/red]")
        return 1
    except Exception as e:
        console.print(f"[red]Ошибка запуска с повышением прав: {e}[/red]")
        return 1

def restart_pipewire_stack():
    if has_tool("systemctl"):
        run_cmd("systemctl --user reset-failed pipewire.service pipewire-pulse.service wireplumber.service 2>/dev/null")
        run_cmd("systemctl --user restart pipewire.service pipewire-pulse.service wireplumber.service")
    else:
        # Минимальный fallback для систем без systemd (runit/openrc).
        run_cmd("pkill -x wireplumber 2>/dev/null; pkill -x pipewire 2>/dev/null; pkill -x pipewire-pulse 2>/dev/null; sleep 1; "
                "(pipewire >/dev/null 2>&1 &) ; (pipewire-pulse >/dev/null 2>&1 &) ; (wireplumber >/dev/null 2>&1 &)")

def read_single_key(prompt_text="", allowed=None):
    if prompt_text:
        console.print(prompt_text, end="")
        sys.stdout.flush()

    if not sys.stdin.isatty():
        line = sys.stdin.readline()
        console.print()
        return line.strip().lower()[:1] if line else "q"

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        while True:
            ch = sys.stdin.read(1)
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch == "\x1b":
                continue
            ch_low = ch.lower()
            if allowed is None or ch_low in allowed:
                if ch not in ("\r", "\n"):
                    console.print(ch)
                else:
                    console.print()
                return ch_low
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)

def wait_action(prompt_text=None, allow_repeat=False):
    if prompt_text is None:
        prompt_text = (
            r"\n[bold cyan]\[m / Enter][/bold cyan] На главный экран  |  "
            r"[bold cyan]\[j][/bold cyan] Сохранить отчет  |  "
            r"[bold cyan]\[q][/bold cyan] Выход: "
        )
    allowed = {"m", "ь", "q", "й", "j", "о", "\r", "\n"}
    if allow_repeat:
        allowed.update({"r", "к"})
    ch = read_single_key(prompt_text, allowed=allowed)
    if ch in ("q", "й"):
        return "quit"
    if allow_repeat and ch in ("r", "к"):
        return "repeat"
    if ch in ("j", "о"):
        return "json"
    return "menu"

def pactl_default_source():
    return run_cmd("pactl get-default-source 2>/dev/null")

def pactl_block_volume(blocks, obj_kind, obj_name):
    """Громкость из разбора `pactl list sources/sinks` для старых версий."""
    for b in blocks.split(obj_kind + " #")[1:]:
        if f"Name: {obj_name}" in b:
            vm = re.search(r"Volume:.*?(\d+)%", b)
            if vm:
                return vm.group(1)
    return None

def get_mic_volume_pct():
    if has_tool("wpctl"):
        out = run_cmd("wpctl get-volume @DEFAULT_AUDIO_SOURCE@")
        m = re.search(r"Volume:\s*([\d.]+)", out)
        if m:
            return int(round(float(m.group(1)) * 100))
    if has_tool("pactl"):
        out = run_cmd("pactl get-source-volume @DEFAULT_SOURCE@ 2>/dev/null")
        m = re.search(r"(\d+)%", out)
        if m:
            return int(m.group(1))
        # PulseAudio < 15: get-source-volume отсутствует — парсим список.
        src = pactl_default_source()
        if src:
            val = pactl_block_volume(run_cmd("pactl list sources"), "Source", src)
            if val:
                return int(val)
    return None

def set_mic_volume_pct(pct):
    pct = max(5, min(100, int(pct)))
    if has_tool("wpctl"):
        run_cmd(f"wpctl set-volume @DEFAULT_AUDIO_SOURCE@ {pct / 100.0:.2f}")
    elif has_tool("pactl"):
        run_cmd(f"pactl set-source-volume @DEFAULT_SOURCE@ {pct}% 2>/dev/null")
        # Fallback для PulseAudio < 15.
        src = pactl_default_source()
        if src:
            run_cmd(f"pactl set-source-volume {shlex.quote(src)} {pct}%")
    return pct

def get_boost_controls():
    """Возвращает [(card_id, name, values_str)] для всех ALSA-регуляторов Boost.

    Читает РЕАЛЬНУЮ строку значений (': values=...'), а не счётчик каналов
    из строки типа ('; type=INTEGER,...,values=2,...') — иначе вместо уровня
    буста показывается число каналов (классическая ловушка на Debian).
    """
    result = []
    cards_out = run_cmd("cat /proc/asound/cards")
    card_ids = re.findall(r"^\s*(\d+)\s+\[", cards_out, re.M)
    for cid in card_ids:
        amixer_out = run_cmd(f"amixer -c {cid} contents")
        for block in re.split(r"\n(?=numid=)", amixer_out):
            m_name = re.search(r"name='([^']*Boost[^']*)'", block)
            if not m_name:
                continue
            m_vals = re.search(r"^\s*:\s*values=(.+)$", block, re.M)
            if not m_vals:
                continue
            result.append((cid, m_name.group(1), m_vals.group(1).strip().strip(",")))
    return result

def wait_wp_ready(timeout=6.0):
    """Ждёт, пока WirePlumber после рестарта прогрузит карты."""
    if not has_tool("wpctl"):
        time.sleep(2.0)
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = run_cmd("wpctl status", timeout=4)
        if "Audio" in st and re.search(r"alsa_(input|output)", st):
            time.sleep(1.2)
            return
        time.sleep(0.4)
    time.sleep(1.0)

def wireplumber_major_minor():
    out = run_cmd("wpctl --version 2>/dev/null; wireplumber --version 2>/dev/null")
    m = re.search(r"(\d+)\.(\d+)", out)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    return None

def boost_is_raised(vals):
    v_list = [int(x) for x in vals.split(",") if x.strip().lstrip("-").isdigit()]
    return any(v != 0 for v in v_list)

def reset_all_alsa_boosts(preserve_mic_vol=True):
    """Сбрасывает все ALSA-регуляторы Boost в 0 (по реальным значениям)."""
    saved_vol = get_mic_volume_pct() if preserve_mic_vol else None
    reset_count = 0
    for cid, name, vals in get_boost_controls():
        if not boost_is_raised(vals):
            continue
        n_ch = len([x for x in vals.split(",") if x.strip().lstrip("-").isdigit()]) or 1
        zero_str = ",".join(["0"] * n_ch)
        run_cmd(f"amixer -c {cid} cset name='{name}' {zero_str}")
        reset_count += 1
    if preserve_mic_vol and saved_vol is not None:
        set_mic_volume_pct(saved_vol)
    return reset_count

def detect_internal_mic():
    if has_tool("wpctl"):
        out = run_cmd("wpctl inspect @DEFAULT_AUDIO_SOURCE@")
        # Старые версии wpctl могут вернуть пустоту — это НЕ признак
        # внешнего микрофона, переходим к pactl.
        if out.strip():
            if re.search(r"(internal|dmic|Built-in|Встроенное|pci)", out, re.I):
                return True
            return False
    if has_tool("pactl"):
        default_src = pactl_default_source()
        if re.search(r"(internal|dmic|pci|analog-stereo)", default_src, re.I):
            return True
    return False

def find_ladspa_plugins():
    """Ищет LADSPA-плагины, включая multiarch-каталоги Debian/Ubuntu.

    На Debian/Ubuntu плагины живут в /usr/lib/<triple>/ladspa — без этих
    путей установленный RNNoise «не находился».
    """
    search_dirs = [
        "/usr/lib64/ladspa", "/usr/lib/ladspa",
        "/usr/local/lib64/ladspa", "/usr/local/lib/ladspa",
    ]
    for extra in sorted(glob.glob("/usr/lib/*-linux-*/ladspa")) + \
                 sorted(glob.glob("/usr/local/lib/*-linux-*/ladspa")):
        if os.path.isdir(extra):
            search_dirs.append(extra)
    found = {"deepfilter": None, "rnnoise": None}
    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        df = os.path.join(d, "libdeep_filter_ladspa.so")
        rn = os.path.join(d, "librnnoise_ladspa.so")
        if os.path.isfile(df) and not found["deepfilter"]:
            found["deepfilter"] = df
        if os.path.isfile(rn) and not found["rnnoise"]:
            found["rnnoise"] = rn
    return found

def is_denoise_enabled():
    return os.path.isfile(VOICE_FILTER_CONF)

def get_denoise_status_label():
    if not is_denoise_enabled():
        return "[dim]Выкл[/dim]"
    try:
        with open(VOICE_FILTER_CONF, "r") as f:
            txt = f.read()
        if "DeepFilterNet" in txt:
            return "[bold green]Вкл (DeepFilterNet)[/bold green]"
        if "RNNoise" in txt:
            return "[bold green]Вкл (RNNoise)[/bold green]"
        return "[bold green]Вкл (Builtin EQ)[/bold green]"
    except Exception:
        return "[green]Вкл[/green]"

def toggle_denoise(interactive=True):
    if interactive:
        console.clear()

    if is_denoise_enabled():
        os.remove(VOICE_FILTER_CONF)
        restart_pipewire_stack()
        time.sleep(0.5)
        console.print(Panel(
            "[bold yellow]Шумоподавление (Clean Mic) отключено.[/bold yellow]\n"
            "Конфиг [cyan]99-voice-filter.conf[/cyan] удален, активен стандартный микрофон.",
            border_style="yellow"
        ))
        return

    plugins = find_ladspa_plugins()
    if not plugins["deepfilter"] and not plugins["rnnoise"] and interactive:
        console.print("[yellow]Нейросетевые LADSPA-плагины (DeepFilterNet / RNNoise) не найдены в системе.[/yellow]")
        # Реальное имя пакета с LADSPA-плагином RNNoise — noise-suppression-for-voice.
        pkg = "noise-suppression-for-voice"
        cmd = distro_pkg_cmd(pkg)
        if cmd:
            ch = read_single_key(
                rf"Установить [cyan]{pkg}[/cyan] через '{privilege_label()}'? [bold cyan]\[y / n][/bold cyan]: ",
                allowed={"y", "н", "n", "т", "\r", "\n"}
            )
            if ch in ("y", "н"):
                run_root(cmd)
                plugins = find_ladspa_plugins()
                if not plugins["rnnoise"]:
                    console.print(f"[yellow]Плагин RNNoise не найден даже после установки ({pkg}). "
                                  f"Проверьте имя пакета в вашем дистрибутиве и выполните вручную:[/yellow]")
                    console.print(f"[dim]{manual_privileged_cmd(cmd)}[/dim]")
                    privilege_setup_hint()
        else:
            console.print("[yellow]Пакетный менеджер не найден — установите noise-suppression-for-voice вручную.[/yellow]")

    os.makedirs(os.path.dirname(VOICE_FILTER_CONF), exist_ok=True)

    if plugins["deepfilter"]:
        engine_name = "DeepFilterNet"
        plugin_node = f"""                    {{
                        type   = ladspa
                        name   = deepfilter
                        plugin = {plugins["deepfilter"]}
                        label  = deep_filter_mono
                        control = {{
                            "Attenuation Limit (dB)" = 80.0
                            "Post Filter Beta"       = 0.02
                        }}
                    }}"""
        link_str = '{ output = "hp_filter:Out" input = "deepfilter:Audio In" }'
        out_str = '[ "deepfilter:Audio Out" ]'
        hp_freq = "120.0"
    elif plugins["rnnoise"]:
        engine_name = "RNNoise"
        plugin_node = f"""                    {{
                        type   = ladspa
                        name   = rnnoise
                        plugin = {plugins["rnnoise"]}
                        label  = noise_suppressor_mono
                        control = {{
                            "VAD Threshold (%)" = 50.0
                        }}
                    }}"""
        link_str = '{ output = "hp_filter:Out" input = "rnnoise:Input" }'
        out_str = '[ "rnnoise:Output" ]'
        hp_freq = "120.0"
    else:
        engine_name = "Builtin EQ"
        plugin_node = """                    {
                        type   = builtin
                        name   = lp_filter
                        label  = bq_lowpass
                        control = { "Freq" = 7500.0 "Q" = 0.7 }
                    }"""
        link_str = '{ output = "hp_filter:Out" input = "lp_filter:In" }'
        out_str = '[ "lp_filter:Out" ]'
        hp_freq = "130.0"

    conf_body = f"""context.modules = [
    {{   name = libpipewire-module-filter-chain
        args = {{
            node.description = "Clean Mic ({engine_name})"
            media.name       = "Clean Mic ({engine_name})"
            filter.graph = {{
                nodes = [
                    {{
                        type   = builtin
                        name   = hp_filter
                        label  = bq_highpass
                        control = {{ "Freq" = {hp_freq} "Q" = 0.7 }}
                    }}
{plugin_node}
                ]
                links = [
                    {link_str}
                ]
                inputs  = [ "hp_filter:In" ]
                outputs = {out_str}
            }}
            capture.props = {{
                node.name      = "capture.voice_filter_in"
                node.passive   = true
                audio.rate     = 48000
                audio.channels = 1
            }}
            playback.props = {{
                node.name          = "Clean_Mic_Source"
                node.description   = "Clean Mic ({engine_name})"
                media.class        = "Audio/Source"
                node.virtual       = false
                device.icon-name   = "audio-input-microphone"
                priority.session   = 2000
                audio.rate         = 48000
                audio.channels     = 1
            }}
        }}
    }}
]
"""
    with open(VOICE_FILTER_CONF, "w") as f:
        f.write(conf_body)

    restart_pipewire_stack()
    time.sleep(1.0)
    set_mic_volume_pct(65)

    console.print(Panel(
        f"[bold green]✔ Шумоподавление активировано ({engine_name})![/bold green]\n"
        f"• Создан виртуальный микрофон: [cyan]Clean Mic ({engine_name})[/cyan]\n"
        f"• Приоритет сессии установлен на максимум ([cyan]priority.session = 2000[/cyan]) — KDE 6 и программы выберут его автоматически.",
        border_style="green"
    ))

def get_hardware_identity():
    os_name = "linux"
    if os.path.isfile("/etc/os-release"):
        with open("/etc/os-release", "r", errors="ignore") as f:
            txt = f.read()
        m_id = re.search(r'^ID="?([^"\n]+)"?', txt, re.M)
        m_ver = re.search(r'^VERSION_ID="?([^"\n]+)"?', txt, re.M)
        if m_id:
            os_name = m_id.group(1) + (m_ver.group(1) if m_ver else "")

    mb_vendor = ""
    mb_name = ""
    for p in ("/sys/class/dmi/id/board_vendor", "/sys/class/dmi/id/sys_vendor"):
        if os.path.isfile(p):
            with open(p, "r", errors="ignore") as f:
                val = f.read().strip()
            if val and "To Be Filled" not in val and "Default string" not in val:
                mb_vendor = val
                break
    for p in ("/sys/class/dmi/id/board_name", "/sys/class/dmi/id/product_name"):
        if os.path.isfile(p):
            with open(p, "r", errors="ignore") as f:
                val = f.read().strip()
            if val and "To Be Filled" not in val and "Default string" not in val:
                mb_name = val
                break
    motherboard = f"{mb_vendor} {mb_name}".strip() or "unknown_board"

    codecs = []
    for c in glob.glob("/proc/asound/card*/codec*"):
        if os.path.isfile(c):
            try:
                with open(c, "r", errors="ignore") as f:
                    line = f.readline().strip()
                if "Codec:" in line:
                    codecs.append(line.replace("Codec:", "").strip())
            except Exception:
                pass
    codecs = list(dict.fromkeys(codecs))

    pci_audio = []
    if has_tool("lspci"):
        lspci_out = run_cmd("lspci -nn")
        for line in lspci_out.splitlines():
            if re.search(r"\[(0401|0403)\]", line) or re.search(r"(Audio|Sound)", line, re.I):
                if re.search(r"(Camera|IPU6|Imaging|Video)", line, re.I):
                    continue
                id_m = re.search(r"\[([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\]", line)
                dev_id = id_m.group(1) if id_m else "unknown_id"
                desc_m = re.sub(r"^[0-9a-fA-F:.]+\s+[^:]+:\s*", "", line)
                desc_m = re.sub(r"\s*\[[0-9a-fA-F]{4}:[0-9a-fA-F]{4}\].*$", "", desc_m).strip()
                pci_audio.append({"bus": "PCI", "id": dev_id, "name": desc_m})

    usb_audio = []
    if has_tool("lsusb"):
        lsusb_out = run_cmd("lsusb")
        for line in lsusb_out.splitlines():
            if re.search(r"(Audio|Headset|Microphone|Sound|DAC|Realtek|C-Media)", line, re.I):
                id_m = re.search(r"ID\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\s+(.+)", line)
                if id_m:
                    usb_audio.append({"bus": "USB", "id": id_m.group(1), "name": id_m.group(2).strip()})

    alsa_cards = []
    for card_dir in sorted(glob.glob("/sys/class/sound/card*")):
        cname = os.path.basename(card_dir)
        id_file = os.path.join(card_dir, "id")
        card_id_str = ""
        if os.path.isfile(id_file):
            with open(id_file, "r", errors="ignore") as f:
                card_id_str = f.read().strip()
        dev_path = os.path.join(card_dir, "device")
        modalias = ""
        hw_id = ""
        if os.path.isfile(os.path.join(dev_path, "modalias")):
            with open(os.path.join(dev_path, "modalias"), "r", errors="ignore") as f:
                modalias = f.read().strip()
            m_pci = re.search(r"v0000([0-9A-Fa-f]{4})d0000([0-9A-Fa-f]{4})", modalias)
            m_usb = re.search(r"v([0-9A-Fa-f]{4})p([0-9A-Fa-f]{4})", modalias)
            if m_pci:
                hw_id = f"{m_pci.group(1).lower()}:{m_pci.group(2).lower()}"
            elif m_usb:
                hw_id = f"{m_usb.group(1).lower()}:{m_usb.group(2).lower()}"
        alsa_cards.append({
            "card": cname,
            "alsa_id": card_id_str,
            "device_id": hw_id,
            "modalias": modalias
        })

    primary_codec = next((c for c in codecs if "HDMI" not in c.upper()), codecs[0] if codecs else "")
    if not primary_codec:
        primary_codec = pci_audio[0]["name"] if pci_audio else (usb_audio[0]["name"] if usb_audio else "unknown_audio")

    primary_dev_id = (
        (alsa_cards[0]["device_id"] if alsa_cards and alsa_cards[0]["device_id"] else "")
        or (pci_audio[0]["id"] if pci_audio else "")
        or (usb_audio[0]["id"] if usb_audio else "no_id")
    )

    return {
        "os": os_name,
        "motherboard": motherboard,
        "codecs": codecs,
        "controllers": pci_audio + usb_audio,
        "alsa_cards": alsa_cards,
        "primary_audio": primary_codec,
        "primary_id": primary_dev_id,
    }

def sanitize_filename_part(text):
    cleaned = re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁ._-]+", "_", text.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_.")
    return cleaned or "unknown"

def export_json_report():
    ident = get_hardware_identity()
    hw_st, hw_info, hw_iss = check_hardware()
    alsa_st, alsa_info, alsa_iss = check_alsa()
    pw_st, pw_info, pw_iss = check_pipewire()
    kde_st, kde_info, kde_iss = check_kde_levels()

    os_part = sanitize_filename_part(ident["os"])
    audio_part = sanitize_filename_part(ident["primary_audio"])
    id_part = sanitize_filename_part(ident["primary_id"].replace(":", "-"))
    board_part = sanitize_filename_part(ident["motherboard"])

    filename = f".{os_part}_{audio_part}_{id_part}_{board_part}.json"
    filepath = os.path.join(os.getcwd(), filename)

    report = {
        "timestamp": datetime.now().isoformat(),
        "system": {
            "os": run_cmd("grep '^PRETTY_NAME=' /etc/os-release | cut -d= -f2 | tr -d '\"'") or ident["os"],
            "kernel": run_cmd("uname -r"),
            "motherboard": ident["motherboard"],
            "audio_codecs": ident["codecs"],
            "audio_controllers": ident["controllers"],
            "alsa_cards": ident["alsa_cards"],
            "denoise_enabled": is_denoise_enabled(),
        },
        "diagnostic_chain": {
            "1_hardware": {"status": hw_st, "info": hw_info, "issues": hw_iss},
            "2_alsa_kernel": {"status": alsa_st, "info": alsa_info, "issues": alsa_iss},
            "3_pipewire_wp": {"status": pw_st, "info": pw_info, "issues": pw_iss},
            "4_kde_levels": {"status": kde_st, "info": kde_info, "issues": kde_iss},
        },
        "acoustic_sweep_test": last_sweep_report,
        "raw_outputs": {
            "aplay_l": run_cmd("aplay -l"),
            "arecord_l": run_cmd("arecord -l"),
            "pw_metadata": run_cmd("pw-metadata -n settings"),
            "wpctl_status": run_cmd("wpctl status"),
        },
    }

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    return filepath

def get_physical_mic_target():
    if has_tool("pw-dump"):
        out = run_cmd("pw-dump Node")
        names = re.findall(r"\"node\.name\":\s*\"(alsa_input\.[^\"]+)\"", out)
        if names:
            return names[0]
    if has_tool("pw-cli"):
        out = run_cmd("pw-cli list-objects Node")
        names = re.findall(r"node\.name\s*=\s*\"(alsa_input\.[^\"]+)\"", out)
        if names:
            return names[0]
    return None

def get_rec_cmd(output_target="-", raw_stream=False):
    if has_tool("pw-record"):
        cmd = ["pw-record", "--rate=48000", "--channels=1", "--format=s16"]
        if raw_stream:
            cmd.append("--raw")
        cmd.append(output_target)
        return cmd
    if has_tool("parec"):
        cmd = ["parec", "--format=s16le", "--rate=48000", "--channels=1", "--latency-msec=40"]
        if raw_stream:
            cmd.append("--raw")
        else:
            cmd.extend(["--file-format=wav", output_target])
        return cmd
    if has_tool("arecord"):
        fmt_type = "raw" if raw_stream else "wav"
        return ["arecord", "-f", "S16_LE", "-r", "48000", "-c", "1", "-t", fmt_type, "-q", output_target]
    return None

def get_play_cmd(input_file):
    if has_tool("pw-play"):
        return ["pw-play", input_file]
    if has_tool("paplay"):
        return ["paplay", input_file]
    if has_tool("aplay"):
        return ["aplay", "-q", input_file]
    return None

def mic_level_worker():
    global mic_peak_pct, stop_audio_thread
    cmd = get_rec_cmd("-", raw_stream=True)
    if not cmd:
        mic_peak_pct = -1
        return
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if proc.poll() is not None:
            mic_peak_pct = -1
            return
        time.sleep(0.35)
        reset_all_alsa_boosts(preserve_mic_vol=True)
        chunk_size = 2048
        for _ in range(4):
            proc.stdout.read(chunk_size)

        while not stop_audio_thread and proc.poll() is None:
            data = proc.stdout.read(chunk_size)
            if not data or len(data) < 2:
                break
            count = len(data) // 2
            samples = struct.unpack(f"<{count}h", data[:count * 2])
            if samples:
                mean_val = sum(samples) / count
                peak = max(abs(s - mean_val) for s in samples)
            else:
                peak = 0
            mic_peak_pct = min(100, int((peak / 32767.0) * 100))
        proc.terminate()
    except Exception:
        mic_peak_pct = -1

def rate_line_supports_44k(rate_line):
    """Проверяет поддержку 44100 Гц по строке RATE из dump-hw-params.

    Корректно разбирает одиночное значение (48000), список
    ([44100, 48000]), непрерывный диапазон (8000-96000) и CLOSED.
    Старый разбор ловил только первое число и на диапазонах ложно
    сообщал «НЕ умеет 44100».
    """
    line = rate_line.strip()
    if not line or "CLOSED" in line.upper():
        return True
    m_range = re.match(r"^\[?\s*(\d+)\s*-\s*(\d+)", line)
    if m_range:
        lo, hi = int(m_range.group(1)), int(m_range.group(2))
        return lo <= 44100 <= hi
    nums = [int(x) for x in re.findall(r"\d+", line)]
    return 44100 in nums

def check_hardware(cached_hw=None):
    if cached_hw:
        return cached_hw
    issues = []
    info = []
    codecs = glob.glob("/proc/asound/card*/codec*")
    found_codecs = []
    for c in codecs:
        if os.path.isfile(c):
            try:
                with open(c, "r", errors="ignore") as f:
                    first_line = f.readline().strip()
                    if "Codec:" in first_line:
                        found_codecs.append(first_line.replace("Codec:", "").strip())
            except Exception:
                pass
    if found_codecs:
        info.append(f"Кодеки: {', '.join(set(found_codecs))}")
    else:
        info.append("Кодеки HDA не найдены (USB / SOF / acp6x)")

    arecord_out = run_cmd("arecord -l")
    cards = re.findall(r"card (\d+):.*device (\d+):", arecord_out)
    for card, dev in cards:
        hw_info = run_cmd(f"arecord -D hw:{card},{dev} --dump-hw-params -d 1 /dev/null 2>&1")
        rate_line = ""
        for line in hw_info.splitlines():
            if line.strip().startswith("RATE:"):
                rate_line = line.split(":", 1)[1].strip()
                break
        if rate_line:
            info.append(f"hw:{card},{dev} частоты: {rate_line}")
            if not rate_line_supports_44k(rate_line):
                issues.append(f"hw:{card},{dev} НЕ умеет 44100 Гц (нужен фикс 48000 Гц)")
        else:
            info.append(f"hw:{card},{dev}: список частот недоступен")

    status = "OK" if not issues else "WARN"
    return status, info, issues

def known_module_params(module):
    """Словарь реально существующих параметров модуля ядра: {name: type}.

    Источник истины — modinfo. Если modinfo недоступен, возвращается пустой
    словарь: проверки «неизвестного параметра» отключаются, чтобы не ругаться
    на незнакомые системы.
    """
    out = run_cmd(f"modinfo -F parm {module} 2>/dev/null")
    params = {}
    for line in out.splitlines():
        m = re.match(r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*:", line)
        if m:
            desc = line.split(":", 1)[1].lower()
            ptype = "bool" if re.search(r"\(bool\)|\by\b|\bn\b", desc) else "int"
            params[m.group(1)] = ptype
    return params

_MODINFO_CACHE = {}

def module_params_cached(module):
    if module not in _MODINFO_CACHE:
        _MODINFO_CACHE[module] = known_module_params(module)
    return _MODINFO_CACHE[module]

AUDIO_MODULES = ("snd_hda_intel", "snd_usb_audio")

def scan_modprobe_broken():
    """Ищет конфиги /etc/modprobe.d, мешающие загрузке звуковых модулей.

    kmod отказывается загружать модуль целиком, если в options указан
    неизвестный или несовместимый параметр (например, power_save_controller=N
    из старых рецептов — в свежих ядрах его нет). Результат: карта не
    поднимается, звука нет. Возвращает список (путь, описание).
    """
    broken = []
    paths = sorted(glob.glob("/etc/modprobe.d/*.conf"))
    for extra in ("/etc/modprobe.conf", "/etc/modprobe.d/modprobe.conf"):
        if os.path.isfile(extra) and extra not in paths:
            paths.append(extra)
    for path in paths:
        try:
            with open(path, "r", errors="ignore") as f:
                content = f.read()
        except Exception:
            continue
        for line in content.splitlines():
            m = re.match(r"^\s*options\s+([a-zA-Z0-9_-]+)\s+(.+)", line)
            if not m:
                continue
            mod = m.group(1).replace("-", "_")
            if mod not in AUDIO_MODULES:
                continue
            params = module_params_cached(mod)
            if not params:
                # modinfo недоступен — не проверяем, чтобы не давать ложных срабатываний
                continue
            for tok in re.findall(r"([a-zA-Z_][a-zA-Z0-9_]*)=\S*", m.group(2)):
                pname = tok.replace("-", "_")
                if pname not in params:
                    broken.append((path, f"неизвестный параметр '{pname}' для {mod} — модуль не загрузится"))
    return broken

def build_powersave_root_cmd():
    """Собирает команду отключения энергосбережения.

    В modprobe.d пишутся ТОЛЬКО параметры, подтверждённые modinfo данного
    ядра. power_save_controller=N больше не пишется никогда: в свежих ядрах
    такого параметра нет, а при выключенном power_save он и так неактивен.
    """
    runtime_paths = [p for p in ("/sys/module/snd_hda_intel/parameters/power_save",
                                 "/sys/module/snd_usb_audio/parameters/power_save")
                     if os.path.exists(p)]
    runtime_parts = " ".join(f"echo 0 > {p};" for p in runtime_paths) or "true;"

    persist_lines = []
    if "power_save" in module_params_cached("snd_hda_intel"):
        persist_lines.append("options snd_hda_intel power_save=0")
    if "power_save" in module_params_cached("snd_usb_audio"):
        persist_lines.append("options snd_usb_audio power_save=0")

    conf_path = "/etc/modprobe.d/audio_powersave.conf"
    root_cmd = runtime_parts
    if persist_lines:
        content = "\n".join(persist_lines) + "\n"
        root_cmd += f"printf {shlex.quote(content)} > {conf_path}"
    if has_tool("alsactl"):
        root_cmd += " && alsactl store"
    return root_cmd, runtime_paths, bool(persist_lines), conf_path

def initramfs_rebuild_hint():
    if has_tool("update-initramfs"):
        return "update-initramfs -u"
    if has_tool("dracut"):
        return "dracut -f"
    if has_tool("mkinitcpio"):
        return "mkinitcpio -P"
    return None

def check_alsa():
    issues = []
    info = []

    for mod, label in (("snd_hda_intel", "HDA"), ("snd_usb_audio", "USB")):
        ps_path = f"/sys/module/{mod}/parameters/power_save"
        if os.path.exists(ps_path):
            try:
                with open(ps_path, "r") as f:
                    val = f.read().strip()
            except Exception:
                val = "?"
            info.append(f"{label} Power Save: {val}")
            if val not in ("0", "?"):
                issues.append(f"Включено энергосбережение {label}-чипа ({mod}: power_save={val} — чип засыпает и щёлкает)")

    for path, why in scan_modprobe_broken():
        issues.append(f"Сломанный конфиг {path}: {why} (удалите или перепишите файл)")

    for cid, name, vals in get_boost_controls():
        v_list = [int(x) for x in vals.split(",") if x.strip().lstrip("-").isdigit()]
        if any(v > 2 for v in v_list):
            issues.append(f"Карта {cid}: '{name}' = {vals} (критический перегруз!)")
        elif any(v > 0 for v in v_list):
            info.append(f"Карта {cid}: {name} = {vals} (компенсировано микшером)")
        else:
            info.append(f"Карта {cid}: {name} = {vals} (OK)")

    status = "OK" if not issues else "ERR"
    return status, info, issues

def check_pipewire():
    issues = []
    info = []

    srv = "Не определен"
    if has_tool("wpctl"):
        wp_out = run_cmd("wpctl status")
        m = re.search(r"PipeWire\s+'([^']+)'\s+\[([^\]]+)\]", wp_out)
        if m:
            srv = f"PipeWire {m.group(2).split(',')[0]}"
    if srv == "Не определен" and has_tool("pactl"):
        pactl = run_cmd("pactl info")
        srv_match = re.search(r"Server Name:\s*(.+)", pactl)
        if srv_match:
            srv = srv_match.group(1)

    info.append(f"Сервер: {srv} | Шумодав: {get_denoise_status_label()}")
    if "PipeWire" not in srv:
        issues.append("Используется не PipeWire")

    meta = run_cmd("pw-metadata -n settings")
    rate_m = re.search(r"clock\.rate.*?value:'(\d+)'", meta)
    force_rate_m = re.search(r"clock\.force-rate.*?value:'(\d+)'", meta)
    quant_m = re.search(r"clock\.quantum.*?value:'(\d+)'", meta)

    cur_rate = force_rate_m.group(1) if (force_rate_m and force_rate_m.group(1) != "0") else (rate_m.group(1) if rate_m else "?")
    cur_quant = quant_m.group(1) if quant_m else "?"
    info.append(f"Частота: {cur_rate} Гц | Буфер (Quantum): {cur_quant}")

    if cur_rate == "44100":
        issues.append("Текущая частота 44100 Гц (риск хрипов)")
    if cur_quant.isdigit() and int(cur_quant) < 512:
        issues.append(f"Малый буфер ({cur_quant}) -> возможны xruns")

    pw_top = run_cmd("timeout 0.5 pw-top -b 2>/dev/null | head -n 15")
    if not pw_top:
        # Старые версии pw-top не поддерживают ключ -b — пробуем без него.
        pw_top = run_cmd("timeout 0.5 pw-top 2>/dev/null | head -n 15")
    xruns = re.findall(r"\s+(\d+)\s+[A-Z]+\s+alsa_", pw_top)
    total_xruns = sum(int(x) for x in xruns)
    info.append(f"Счетчик XRUNS (разрывы): {total_xruns}")
    if total_xruns > 0:
        issues.append(f"Обнаружены XRUNS ({total_xruns}) на ALSA-устройствах!")

    status = "OK" if not issues else "WARN"
    return status, info, issues

def check_kde_levels():
    issues = []
    info = []

    if has_tool("wpctl"):
        src_out = run_cmd("wpctl get-volume @DEFAULT_AUDIO_SOURCE@")
        m_src = re.search(r"Volume:\s*([\d.]+)", src_out)
        if m_src:
            vol = int(round(float(m_src.group(1)) * 100))
            muted = "MUTED" in src_out
            info.append(f"Микрофон (Default): {vol}%{' [MUTE]' if muted else ''}")
            if vol > 85 and not is_denoise_enabled():
                issues.append(f"Перегруз микрофона ({vol}% > 85%) в KDE!")
            elif vol > 100:
                issues.append(f"Программный перегруз микрофона ({vol}% > 100%)!")

        sink_out = run_cmd("wpctl get-volume @DEFAULT_AUDIO_SINK@")
        m_sink = re.search(r"Volume:\s*([\d.]+)", sink_out)
        if m_sink:
            vol = int(round(float(m_sink.group(1)) * 100))
            muted = "MUTED" in sink_out
            info.append(f"Выход (Default): {vol}%{' [MUTE]' if muted else ''}")
            if vol > 100:
                issues.append(f"Перегруз динамиков ({vol}% > 100%)!")

    if not info and has_tool("pactl"):
        sources = run_cmd("pactl list sources")
        for b in sources.split("Source #")[1:]:
            name_m = re.search(r"Description:\s*(.+)", b)
            vol_m = re.search(r"Volume:.*?(\d+)%", b)
            if name_m and vol_m:
                desc = name_m.group(1).strip()
                if "Monitor" in desc:
                    continue
                vol = int(vol_m.group(1))
                info.append(f"Микрофон [{desc[:20]}]: {vol}%")
                if vol > 85:
                    issues.append(f"Перегруз микрофона ({vol}% > 85%) в KDE!")

        sinks = run_cmd("pactl list sinks")
        for b in sinks.split("Sink #")[1:]:
            name_m = re.search(r"Description:\s*(.+)", b)
            vol_m = re.search(r"Volume:.*?(\d+)%", b)
            if name_m and vol_m:
                desc = name_m.group(1).strip()
                vol = int(vol_m.group(1))
                info.append(f"Выход [{desc[:20]}]: {vol}%")
                if vol > 100:
                    issues.append(f"Перегруз динамиков ({vol}% > 100%)!")

    status = "OK" if not issues else "ERR"
    return status, info, issues

def build_dashboard(cached_hw=None, is_live=False, standalone_live=True):
    stages = [
        ("1. ЖЕЛЕЗО / КОДЕК", check_hardware(cached_hw)),
        ("2. ЯДРО / ALSA", check_alsa()),
        ("3. PIPEWIRE / WP", check_pipewire()),
        ("4. KDE / УРОВНИ", check_kde_levels()),
    ]

    if is_live:
        if standalone_live:
            mode_tag = (
                r"[bold green]● LIVE МОНИТОРИНГ[/bold green]  |  "
                r"[cyan]\[+/-] Громкость мик.[/cyan]  |  "
                r"[cyan]\[b] Сброс Boost[/cyan]  |  "
                r"[cyan]\[q] Выход[/cyan]"
            )
        else:
            mode_tag = (
                r"[bold green]● LIVE МОНИТОРИНГ[/bold green]  |  "
                r"[cyan]\[+/-] Громкость мик.[/cyan]  |  "
                r"[cyan]\[b] Сброс Boost[/cyan]  |  "
                r"[cyan]\[m / Enter] На главный экран[/cyan]  |  "
                r"[cyan]\[q] Выход[/cyan]"
            )
    else:
        mode_tag = "[dim]Диагностика прохождения аудиосигнала в реальном времени[/dim]"

    header = Panel.fit(
        f"[bold cyan]LINUX AUDIO CHAIN DIAGNOSTIC DASHBOARD[/bold cyan]\n{mode_tag}",
        border_style="cyan"
    )

    chain_text = Text()
    for idx, (title, (status, _, _)) in enumerate(stages):
        color = "green" if status == "OK" else ("yellow" if status == "WARN" else "red")
        icon = "✔" if status == "OK" else ("⚠" if status == "WARN" else "✖")
        chain_text.append(f" [{icon} {title}] ", style=f"bold {color} reverse")
        if idx < len(stages) - 1:
            chain_text.append(" ➔ ", style="bold white")

    table = Table(box=box.ROUNDED, expand=True, show_lines=True)
    table.add_column("Звено цепочки", style="bold", width=20)
    table.add_column("Статус", justify="center", width=10)
    table.add_column("Текущие параметры", width=44)
    table.add_column("Выявленные проблемы / Рекомендации", width=45)

    all_issues = []
    for title, (status, info, issues) in stages:
        color = "green" if status == "OK" else ("yellow" if status == "WARN" else "red")
        st_badge = f"[bold {color}]{status}[/bold {color}]"
        info_str = "\n".join(info) if info else "[dim]Нет данных[/dim]"
        iss_str = "\n".join([f"[bold {color}]• {i}[/bold {color}]" for i in issues]) if issues else "[green]Проблем не обнаружено[/green]"
        table.add_row(title, st_badge, info_str, iss_str)
        all_issues.extend(issues)

    elements = [header, Text("\n"), chain_text, Text("\n"), table]

    if is_live:
        cur_vol = get_mic_volume_pct()
        vol_label = f" (Уровень мик.: [bold cyan]{cur_vol}%[/bold cyan])" if cur_vol is not None else ""
        if mic_peak_pct >= 0:
            bar_len = 40
            filled = int((mic_peak_pct / 100.0) * bar_len)
            bar_color = "green" if mic_peak_pct < 75 else ("yellow" if mic_peak_pct < 92 else "red")
            clip_warn = " [bold red blink]CLIPPING / ПЕРЕГРУЗ![/bold red blink]" if mic_peak_pct >= 92 else ""
            bar_str = f"[{bar_color}]{'█' * filled}[/{bar_color}][dim]{'░' * (bar_len - filled)}[/dim] {mic_peak_pct:3d}%{clip_warn}"
        else:
            bar_str = "[dim]Утилиты записи (pw-record / parec / arecord) не найдены[/dim]"
        elements.append(Panel(f"[bold]Входной сигнал микрофона (VU-метр){vol_label}:[/bold]  {bar_str}", border_style="blue"))

    if not all_issues:
        elements.append(Panel("[bold green]✔ Вся звуковая цепочка настроена оптимально! Хрипов быть не должно.[/bold green]", border_style="green"))
    else:
        summary = "\n".join([f"  {idx+1}. {iss}" for idx, iss in enumerate(all_issues)])
        elements.append(Panel(f"[bold red]Обнаружены узкие места ({len(all_issues)}):[/bold red]\n{summary}", border_style="red"))

    return Group(*elements)

def run_live_monitor(standalone=True):
    global stop_audio_thread
    stop_audio_thread = False
    hw_data = check_hardware()
    t = threading.Thread(target=mic_level_worker, daemon=True)
    t.start()

    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old_settings = termios.tcgetattr(fd) if fd is not None else None
    exit_action = "menu"
    try:
        if fd is not None:
            tty.setcbreak(fd)
        with Live(build_dashboard(hw_data, is_live=True, standalone_live=standalone), refresh_per_second=4, screen=True) as live:
            while True:
                time.sleep(0.15)
                live.update(build_dashboard(hw_data, is_live=True, standalone_live=standalone))
                if fd is not None:
                    rlist, _, _ = select.select([sys.stdin], [], [], 0.05)
                    if rlist:
                        ch = sys.stdin.read(1).lower()
                        if ch in ("q", "й", "\x03"):
                            exit_action = "quit"
                            break
                        if ch in ("m", "ь", "\r", "\n") and not standalone:
                            exit_action = "menu"
                            break
                        if ch in ("b", "и"):
                            reset_all_alsa_boosts(preserve_mic_vol=True)
                        if ch in ("+", "="):
                            cur = get_mic_volume_pct()
                            if cur is not None:
                                set_mic_volume_pct(cur + 5)
                        if ch in ("-", "_"):
                            cur = get_mic_volume_pct()
                            if cur is not None:
                                set_mic_volume_pct(cur - 5)
    except KeyboardInterrupt:
        exit_action = "quit"
    finally:
        stop_audio_thread = True
        if old_settings is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return exit_action

def apply_fixes():
    console.clear()
    console.print(Panel("[bold yellow]Запуск автоматического исправления звуковой цепочки...[/bold yellow]", border_style="yellow"))

    pw_dir = os.path.expanduser("~/.config/pipewire/pipewire.conf.d")
    os.makedirs(pw_dir, exist_ok=True)
    pw_conf = os.path.join(pw_dir, "99-fix-audio.conf")
    with open(pw_conf, "w") as f:
        f.write("""context.properties = {
    default.clock.rate          = 48000
    default.clock.allowed-rates = [ 48000 ]
    default.clock.quantum       = 1024
    default.clock.min-quantum   = 1024
    default.clock.max-quantum   = 2048
}
""")
    console.print(f"[green]✔[/green] Создан конфиг PipeWire: [cyan]{pw_conf}[/cyan]")

    wp_dir = os.path.expanduser("~/.config/wireplumber/wireplumber.conf.d")
    os.makedirs(wp_dir, exist_ok=True)
    wp_conf = os.path.join(wp_dir, "99-alsa-fix.conf")
    # audio.allowed-rates задаётся массивом — строка "48000" правилами
    # может игнорироваться.
    with open(wp_conf, "w") as f:
        f.write("""monitor.alsa.properties = {
    alsa.use-ucm = false
}

monitor.alsa.rules = [
  {
    matches = [
      { node.name = "~alsa_input.*" }
    ]
    actions = {
      update-props = {
        audio.rate                      = 48000
        audio.allowed-rates             = [ 48000 ]
        api.alsa.period-size            = 1024
        api.alsa.headroom               = 1024
        api.alsa.soft-mixer             = true
        session.suspend-timeout-seconds = 0
      }
    }
  }
  {
    matches = [
      { node.name = "~alsa_output.*" }
    ]
    actions = {
      update-props = {
        audio.rate                      = 48000
        audio.allowed-rates             = [ 48000 ]
        api.alsa.period-size            = 1024
        api.alsa.headroom               = 1024
        session.suspend-timeout-seconds = 0
      }
    }
  }
]
""")
    console.print(f"[green]✔[/green] Создан конфиг WirePlumber (48 кГц + запрет авто-буста UCM): [cyan]{wp_conf}[/cyan]")
    wpv = wireplumber_major_minor()
    if wpv and wpv < (0, 5):
        console.print(f"[yellow]⚠ Обнаружен WirePlumber {wpv[0]}.{wpv[1]}: он НЕ читает wireplumber.conf.d (нужен 0.5+). Правила alsa.use-ucm / soft-mixer применятся только после обновления WirePlumber.[/yellow]")

    reset_all_alsa_boosts(preserve_mic_vol=False)
    console.print("[green]✔[/green] Аппаратные регуляторы Mic Boost сброшены в 0")

    set_mic_volume_pct(55)
    if has_tool("wpctl"):
        sink_out = run_cmd("wpctl get-volume @DEFAULT_AUDIO_SINK@")
        m_sink = re.search(r"Volume:\s*([\d.]+)", sink_out)
        if m_sink and float(m_sink.group(1)) > 1.0:
            run_cmd("wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.00")
    elif has_tool("pactl"):
        sinks = run_cmd("pactl list short sinks | awk '{print $1}'")
        for s_id in sinks.splitlines():
            vol_out = run_cmd(f"pactl get-sink-volume {s_id}")
            m = re.search(r"(\d+)%", vol_out)
            if m and int(m.group(1)) > 100:
                run_cmd(f"pactl set-sink-volume {s_id} 100%")
    console.print("[green]✔[/green] Уровень микрофона установлен на 55%, программный перегруз динамиков (>100%) снят")

    restart_pipewire_stack()
    wait_wp_ready()
    reset_all_alsa_boosts(preserve_mic_vol=False)
    set_mic_volume_pct(55)
    console.print("[green]✔[/green] Службы PipeWire и WirePlumber перезапущены, Boost перепроверен")

    leftover_boosts = [(cid, name, vals) for cid, name, vals in get_boost_controls() if boost_is_raised(vals)]
    if leftover_boosts:
        console.print("[yellow]⚠ Часть Boost-регуляторов WirePlumber вернул после рестарта — сбрасываем повторно:[/yellow]")
        for cid, name, vals in leftover_boosts:
            n_ch = len([x for x in vals.split(",") if x.strip().lstrip("-").isdigit()]) or 1
            run_cmd(f"amixer -c {cid} cset name='{name}' " + ",".join(["0"] * n_ch))
        re_left = [(cid, name, vals) for cid, name, vals in get_boost_controls() if boost_is_raised(vals)]
        if re_left:
            for cid, name, vals in re_left:
                console.print(f"[red]  ✘ Карта {cid}: {name} = {vals} — выполните вручную: amixer -c {cid} cset name='{name}' 0[/red]")
        else:
            console.print("[green]✔[/green] Повторный сброс Boost прошёл успешно")

    # --- Сломанные конфиги /etc/modprobe.d: частая причина «звук пропал
    # после применения фикса» (неизвестный параметр блокирует загрузку модуля) ---
    broken_cfgs = scan_modprobe_broken()
    if broken_cfgs:
        console.print("\n[bold red]⚠ В /etc/modprobe.d найдены нерабочие конфиги — из-за них звуковой модуль может не загрузиться:[/bold red]")
        for path, why in broken_cfgs:
            console.print(f"  • [cyan]{path}[/cyan]: {why}")
        rm_cmd = "rm -f " + " ".join(shlex.quote(path) for path, _ in broken_cfgs)
        ch = read_single_key(
            rf"Удалить сломанные конфиги через '{privilege_label()}'? [bold cyan]\[y / n][/bold cyan]: ",
            allowed={"y", "н", "n", "т", "\r", "\n"}
        )
        if ch in ("y", "н"):
            run_root(rm_cmd)
            console.print("[green]✔[/green] Сломанные конфиги удалены. Модуль загрузится при следующем рестарте звука/перезагрузке.")
        else:
            console.print("[yellow]Пропущено. Команда для ручного удаления:[/yellow]")
            console.print(f"[dim]{manual_privileged_cmd(rm_cmd)}[/dim]")

    # --- Энергосбережение: runtime + закрепление в modprobe.d ---
    ps_paths = [p for p in ("/sys/module/snd_hda_intel/parameters/power_save",
                            "/sys/module/snd_usb_audio/parameters/power_save")
                if os.path.exists(p)]
    enabled_ps = []
    for p in ps_paths:
        try:
            with open(p, "r") as f:
                if f.read().strip() not in ("0", ""):
                    enabled_ps.append(p)
        except Exception:
            pass
    if enabled_ps:
        console.print("\n[bold yellow]⚠ Звуковой чип засыпает (power_save ≠ 0) — источник щелчков. Нужны права root: отключим прямо сейчас (runtime) и закрепим навсегда (modprobe.d).[/bold yellow]")
        ch = read_single_key(
            rf"Применить системный фикс через '{privilege_label()}' прямо сейчас? [bold cyan]\[y / n][/bold cyan]: ",
            allowed={"y", "н", "n", "т", "\r", "\n"}
        )
        root_cmd, runtime_paths, persist_ok, conf_path = build_powersave_root_cmd()
        if ch in ("y", "н"):
            if run_root(root_cmd) == 0:
                still_on = []
                for p in ps_paths:
                    try:
                        with open(p, "r") as f:
                            if f.read().strip() != "0":
                                still_on.append(p)
                    except Exception:
                        pass
                if still_on:
                    console.print("[yellow]⚠ Runtime-запись не применилась. Выполните вручную:[/yellow]")
                    console.print(f"[dim]{manual_privileged_cmd(root_cmd)}[/dim]")
                else:
                    if persist_ok:
                        console.print(f"[green]✔[/green] Энергосбережение отключено СРАЗУ (без перезагрузки) и закреплено в [cyan]{conf_path}[/cyan] (сохранится после перезагрузки).")
                    else:
                        console.print(f"[green]✔[/green] Энергосбережение отключено на лету (runtime). Постоянный конфиг НЕ записан: modinfo не подтвердил параметры ядра — проверьте вручную.")
                rebuild = initramfs_rebuild_hint()
                if rebuild:
                    console.print(f"[dim]Подсказка: если модуль загружается из initramfs — пересоберите его: {rebuild}[/dim]")
            else:
                console.print("[yellow]Не удалось применить. Выполните вручную:[/yellow]")
                console.print(f"[dim]{manual_privileged_cmd(root_cmd)}[/dim]")
                privilege_setup_hint()
        else:
            console.print("[yellow]Пропущено. Команда для ручного запуска:[/yellow]")
            console.print(f"[dim]{manual_privileged_cmd(root_cmd)}[/dim]")

    console.print("\n[bold green]✔ Все исправления применены![/bold green]")

def generate_sweep_wav(filepath, f_start=60.0, f_end=8000.0, duration=5.0, amplitude=0.55):
    num_samples = int(SAMPLE_RATE * duration)
    with wave.open(filepath, "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)

        frames = bytearray()
        k = math.log(f_end / f_start) / duration
        for i in range(num_samples):
            t = i / SAMPLE_RATE
            env = 1.0
            if t < 0.1:
                env = t / 0.1
            elif t > duration - 0.1:
                env = (duration - t) / 0.1

            phase = 2.0 * math.pi * f_start * ((math.exp(k * t) - 1.0) / k)
            val = int(32767 * amplitude * env * math.sin(phase))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(frames)

def analyze_recording(filepath, f_start=60.0, f_end=8000.0):
    with wave.open(filepath, "r") as wf:
        raw = wf.readframes(wf.getnframes())
    samples = struct.unpack(f"<{len(raw)//2}h", raw)
    total_samples = len(samples)
    if total_samples == 0:
        return {}, {}, 0, 0.0

    noise_samples = samples[:int(SAMPLE_RATE * 0.25)]
    noise_rms = math.sqrt(sum((s / 32767.0) ** 2 for s in noise_samples) / max(1, len(noise_samples)))

    sweep_samples = samples[int(SAMPLE_RATE * 0.3):]
    duration = SWEEP_DURATION

    k = math.log(f_end / f_start) / duration
    band_peaks = {b[0]: [] for b in BANDS}
    band_rms = {b[0]: [] for b in BANDS}
    clipping_count = 0

    window_size = int(SAMPLE_RATE * 0.05)
    for start in range(0, len(sweep_samples) - window_size, window_size):
        chunk = sweep_samples[start:start + window_size]
        t_mid = (start + window_size / 2) / SAMPLE_RATE
        cur_freq = f_start * math.exp(k * t_mid)

        peak = max(abs(s) for s in chunk) / 32767.0
        rms = math.sqrt(sum((s / 32767.0) ** 2 for s in chunk) / len(chunk))

        if peak >= 0.95:
            clipping_count += 1

        for name, f_lo, f_hi in BANDS:
            if f_lo <= cur_freq < f_hi:
                band_peaks[name].append(peak)
                band_rms[name].append(rms)

    return band_peaks, band_rms, clipping_count, noise_rms

def run_acoustic_test(from_menu=False):
    global last_sweep_report
    while True:
        console.clear()
        cur_mic = get_mic_volume_pct()
        mic_str = f" (Уровень микрофона: [bold cyan]{cur_mic}%[/bold cyan])" if cur_mic is not None else ""
        console.print(Panel.fit(
            f"[bold cyan]АВТОМАТИЧЕСКИЙ АКУСТИЧЕСКИЙ САУНДЧЕК (SWEEP TEST 60 Гц ➔ 8 кГц)[/bold cyan]\n"
            f"[dim]Проверка связки: Динамики ➔ Воздух/Корпус ➔ Микрофон{mic_str}[/dim]",
            border_style="cyan"
        ))
        console.print("\n[yellow]1. Соблюдайте тишину в комнате в течение 5 секунд.[/yellow]")
        console.print("[yellow]2. Убедитесь, что громкость динамиков стоит на 60–80%, а микрофон не замьючен.[/yellow]")
        if from_menu:
            start_prompt = r"\n[bold cyan]\[Enter][/bold cyan] Старт  |  [bold cyan]\[m][/bold cyan] На главный экран  |  [bold cyan]\[q][/bold cyan] Выход: "
            allowed_start = {"\r", "\n", "m", "ь", "q", "й"}
        else:
            start_prompt = r"\n[bold cyan]\[Enter][/bold cyan] Старт  |  [bold cyan]\[q][/bold cyan] Выход: "
            allowed_start = {"\r", "\n", "q", "й"}
        ch = read_single_key(start_prompt, allowed=allowed_start)
        if ch in ("q", "й"):
            return "quit"
        if ch in ("m", "ь") and from_menu:
            return "menu"
        reset_all_alsa_boosts(preserve_mic_vol=True)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_play, tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp_rec:
            play_path, rec_path = tmp_play.name, tmp_rec.name
        phys_mic = get_physical_mic_target() if is_denoise_enabled() else None
        if phys_mic and has_tool("pw-record"):
            rec_cmd = ["pw-record", "--rate=48000", "--channels=1", "--format=s16", "--target", phys_mic, rec_path]
        else:
            rec_cmd = get_rec_cmd(rec_path, raw_stream=False)
        play_cmd = get_play_cmd(play_path)

        if not rec_cmd or not play_cmd:
            console.print("[bold red]Ошибка: не найдены утилиты воспроизведения/записи.[/bold red]")
            return "quit"
        console.print("\n[cyan]Генерация тестового сигнала 48000 Гц...[/cyan]")
        generate_sweep_wav(play_path, duration=SWEEP_DURATION)
        console.print("[bold green]▶ Идет замер фона (0.3 сек) и частотный прогон (5 сек)...[/bold green]")
        rec_proc = subprocess.Popen(rec_cmd, stderr=subprocess.DEVNULL)
        time.sleep(0.35)
        if rec_proc.poll() is not None:
            console.print("[bold red]Не удалось начать запись: микрофон занят или недоступен.[/bold red]")
            os.remove(play_path); os.remove(rec_path)
            continue
        subprocess.run(play_cmd, stderr=subprocess.DEVNULL)
        time.sleep(0.2)
        rec_proc.terminate()
        rec_proc.wait()
        try:
            peaks, rms_vals, clips, noise_rms = analyze_recording(rec_path)
        except (EOFError, wave.Error):
            console.print("[bold red]Запись не удалась (пустой файл) — проверьте, не занят ли микрофон.[/bold red]")
            os.remove(play_path); os.remove(rec_path)
            continue
        os.remove(play_path)
        os.remove(rec_path)
        noise_pct = min(100, int(noise_rms * 100 * 3))
        noise_color = "green" if noise_pct < 12 else ("yellow" if noise_pct < 28 else "red")
        console.print(f"\n[bold]Фоновый шум (кулер / комната):[/bold] [{noise_color}]{noise_pct}%[/{noise_color}]\n")
        table = Table(box=box.ROUNDED, expand=True)
        table.add_column("Частотный диапазон", style="bold", width=36)
        table.add_column("График отклика", width=34)
        table.add_column("Пик", justify="right", width=8)
        table.add_column("Диагноз", width=42)
        recommendations, high_freq_overload, low_freq_rattle, bands_summary = [], False, False, {}
        for name, _, _ in BANDS:
            p_list, r_list = peaks.get(name, []), rms_vals.get(name, [])
            max_p = max(p_list) if p_list else 0.0
            avg_r = (sum(r_list) / len(r_list)) if r_list else 0.0
            crest = (max_p / avg_r) if avg_r > 0.01 else 0.0
            pct = min(100, int(max_p * 100))
            filled = int((pct / 100.0) * 25)
            is_low, is_high = ("60–120" in name or "120–250" in name), ("1–4 кГц" in name or "4–8 кГц" in name)
            if pct < 5:
                color, diag = "dim", "Тишина / микрофон не слышит"
            elif pct >= 90:
                color, diag = "red", "ПЕРЕГРУЗ / КЛИППИНГ!"
                if is_high: high_freq_overload = True
            elif is_low and pct >= 30 and crest > 3.0:
                color, diag = "red", "ДРЕБЕЗГ КОРПУСА / ДИНАМИКА!"
                low_freq_rattle = True
            elif is_low and pct < 25:
                color, diag = "green", "Норма (слабые низы динамиков)"
            elif pct >= 70:
                color, diag = "yellow", "Высокий уровень (на грани)"
            else:
                color, diag = "green", "Чистый ровный сигнал"
            bands_summary[name] = {"peak_pct": pct, "diagnosis": diag}
            table.add_row(name, f"[{color}]{'█' * filled}[/{color}][dim]{'░' * (25 - filled)}[/dim]", f"{pct}%", f"[{color}]{diag}[/{color}]")
        console.print(table)
        if clips > 0:
            recommendations.append(f"Зафиксировано {clips} зон жесткого клиппинга. Уменьшите громкость микрофона в KDE на 15–20%.")
        if high_freq_overload:
            recommendations.append("Сильный перегруз на высоких частотах (1–8 кГц): снизьте уровень записи до 40–55%.")
        if low_freq_rattle:
            recommendations.append("Обнаружен резонанс на низах (60–250 Гц): включите High-pass фильтр на 130 Гц ([d] или EasyEffects).")
        if noise_pct >= 12:
            recommendations.append(f"Повышенный фоновый шум ({noise_pct}% — слышен вентилятор): включите шумодав ([d] или --denoise).")
        if detect_internal_mic() and not is_denoise_enabled():
            recommendations.append("Используется встроенный микрофон — включите шумодав ([d]) или подключите внешнюю гарнитуру.")
        last_sweep_report = {"background_noise_pct": noise_pct, "clipping_zones": clips, "bands": bands_summary, "recommendations": recommendations}
        if not recommendations:
            console.print(Panel("[bold green]✔ Акустический тракт сбалансирован! Хрипов не выявлено.[/bold green]", border_style="green"))
        else:
            console.print(Panel("[bold yellow]Рекомендации:[/bold yellow]\n" + "\n".join([f"  • {r}" for r in recommendations]), border_style="yellow"))
        if from_menu:
            end_prompt = r"\n[bold cyan]\[r][/bold cyan] Повтор  |  [bold cyan]\[d][/bold cyan] Шумодав  |  [bold cyan]\[j][/bold cyan] Отчет  |  [bold cyan]\[m / Enter][/bold cyan] Меню  |  [bold cyan]\[q][/bold cyan] Выход: "
            allowed_end = {"r", "к", "d", "в", "j", "о", "m", "ь", "\r", "\n", "q", "й"}
        else:
            end_prompt = r"\n[bold cyan]\[r][/bold cyan] Повтор  |  [bold cyan]\[j][/bold cyan] Отчет  |  [bold cyan]\[q / Enter][/bold cyan] Выход: "
            allowed_end = {"r", "к", "j", "о", "\r", "\n", "q", "й"}
        act = read_single_key(end_prompt, allowed=allowed_end)
        if act in ("r", "к"): continue
        if act in ("d", "в") and from_menu:
            toggle_denoise(interactive=True)
            continue
        if act in ("j", "о"):
            saved_path = export_json_report()
            console.print(f"[bold green]✔ Отчет сохранен:[/bold green] [cyan]{os.path.basename(saved_path)}[/cyan]")
            time.sleep(1.2)
            continue
        if act in ("q", "й") or not from_menu: return "quit"
        return "menu"

def interactive_dashboard():
    last_saved_msg = ""
    while True:
        console.clear()
        console.print(build_dashboard(is_live=False))
        if last_saved_msg:
            console.print(last_saved_msg)
            last_saved_msg = ""
        console.print(Panel(
            r"[bold cyan]\[1 / r][/bold cyan] Обновить   [bold cyan]\[2][/bold cyan] Живой мониторинг   [bold cyan]\[3][/bold cyan] FIX   [bold cyan]\[4][/bold cyan] SWEEP   [bold cyan]\[d][/bold cyan] Шумодав   [bold cyan]\[j][/bold cyan] JSON   [bold cyan]\[q][/bold cyan] Выход",
            title="[bold]Управление[/bold]", border_style="cyan", box=box.ROUNDED
        ))
        choice = read_single_key("Выберите действие: ", allowed={"1", "r", "к", "2", "3", "4", "d", "в", "j", "о", "q", "й", "0"})
        if choice in ("1", "r", "к"): continue
        elif choice == "2":
            if run_live_monitor(standalone=False) == "quit": break
        elif choice == "3":
            apply_fixes()
            res = wait_action()
            if res == "quit": break
            elif res == "json": last_saved_msg = f"[bold green]✔ Отчет сохранен:[/bold green] [cyan]{os.path.basename(export_json_report())}[/cyan]"
        elif choice == "4":
            if run_acoustic_test(from_menu=True) == "quit": break
        elif choice in ("d", "в"):
            toggle_denoise(interactive=True)
            res = wait_action()
            if res == "quit": break
            elif res == "json": last_saved_msg = f"[bold green]✔ Отчет сохранен:[/bold green] [cyan]{os.path.basename(export_json_report())}[/cyan]"
        elif choice in ("j", "о"):
            last_saved_msg = f"[bold green]✔ Отчет сохранен:[/bold green] [cyan]{os.path.basename(export_json_report())}[/cyan]"
        elif choice in ("0", "q", "й"): break

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Диагностика, шумоподавление и настройка звука в Linux")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--fix", action="store_true")
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--denoise", action="store_true")
    parser.add_argument("-j", "--json", action="store_true")
    args = parser.parse_args()
    try:
        if args.json: console.print(f"[bold green]✔ Отчет сохранен:[/bold green] [cyan]{os.path.basename(export_json_report())}[/cyan]")
        elif args.check: console.print(build_dashboard(is_live=False))
        elif args.live: run_live_monitor(standalone=True)
        elif args.fix: apply_fixes()
        elif args.sweep: run_acoustic_test(from_menu=False)
        elif args.denoise: toggle_denoise(interactive=False)
        else: interactive_dashboard()
    except KeyboardInterrupt:
        sys.exit(0)
