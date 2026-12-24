#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# soundcheck.py v0.0.1 — диагностика и настройка звука Linux (PipeWire/WirePlumber/ALSA/KDE)
# Один файл, Python 3.8+, фреймворк rich для TUI.
#
# Возможности:
#   * единая нумерация: строка дашборда = пункт меню [1]..[12]
#   * коллизии конфигов системной/пользовательской области (красные/жёлтые);
#     отсеивание системных шаблонов/примеров и повторов внутри одного файла
#   * бэкап снапшотами с SHA-256 и откатом (восстановление + удаление созданного)
#   * профили по задержкам с ограничением по классу CPU; выбор клавишей 1..4
#   * быстрый фикс: энергосбережение (modinfo + SOF/ACPI), Boost, буфер,
#     частота только АППАРАТНАЯ (без ресемплинга процессором): 48 кГц если
#     карта умеет, иначе 44.1 кГц
#   * VU-метр, sweep-тест с поиском порога клиппинга методом деления отрезка
#     (4 итерации бисекции, 3 замера на шаг с учётом медианного разброса),
#     предзапись тишины и проверка дребезга корпуса
#   * шумоподавление (DeepFilterNet / RNNoise) с учётом CPU, версии PipeWire и MONO
#   * отчёт JSON + человекочитаемый текст в домашней папке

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
import hashlib
import argparse
import shlex
import threading
import subprocess
from datetime import datetime

def _detect_pkg_cmd(pkgs):
    if shutil.which("apt-get"):
        return ["apt-get", "install", "-y", *pkgs]
    if shutil.which("dnf"):
        return ["dnf", "install", "-y", *pkgs]
    if shutil.which("zypper"):
        return ["zypper", "install", "-y", *pkgs]
    if shutil.which("pacman"):
        return ["pacman", "-S", "--noconfirm", *pkgs]
    return None

def _run_as_root(argv):
    if os.geteuid() == 0:
        full_argv = argv
    elif shutil.which("sudo"):
        full_argv = ["sudo", *argv]
    elif shutil.which("pkexec"):
        full_argv = ["pkexec", *argv]
    elif shutil.which("su"):
        full_argv = ["su", "-c", shlex.join(argv)]
    else:
        print("Не найден ни sudo, ни pkexec, ни su. Установите вручную: " + " ".join(argv))
        return False
    return subprocess.run(full_argv, check=False).returncode == 0

def ensure_dependencies(need_gui=False):
    missing = []
    try:
        import rich  # noqa: F401
    except ImportError:
        missing.append("python-rich" if shutil.which("pacman") else "python3-rich")
    if not all(shutil.which(t) for t in ("aplay", "arecord", "amixer")):
        missing.append("alsa-utils")
    if need_gui:
        try:
            import tkinter  # noqa: F401
        except ImportError:
            missing.append("python3-tkinter" if shutil.which("dnf") else ("tk" if shutil.which("pacman") else "python3-tk"))
    if not missing:
        return True
    print(f"Отсутствуют необходимые пакеты: {', '.join(missing)}")
    cmd = _detect_pkg_cmd(missing)
    if not cmd or not sys.stdin.isatty():
        print("Установите пакеты вручную: " + (" ".join(cmd) if cmd else ", ".join(missing)))
        return False
    try:
        ans = input(f"Установить автоматически ({' '.join(cmd)})? [y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if ans not in ("y", "д", "н", "yes", "да"):
        return False
    if shutil.which("apt-get"):
        _run_as_root(["apt-get", "update"])
    return _run_as_root(cmd)

if not ensure_dependencies(need_gui=False):
    sys.exit(1)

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

PW_CLOCK_CONF = os.path.expanduser(
    "~/.config/pipewire/pipewire.conf.d/50-soundcheck-clock.conf")
LEGACY_CLOCK_CONFS = [
    os.path.expanduser("~/.config/pipewire/pipewire.conf.d/51-soundcheck-profile.conf"),
    os.path.expanduser("~/.config/pipewire/pipewire.conf.d/99-soundcheck-fix.conf"),
]

SAMPLE_RATE = 48000
SWEEP_DURATION = 3.0
SWEEP_F0, SWEEP_F1 = 60.0, 8000.0
BISECT_ITERS = 3
MAX_SWEEP_RUNS = 2
MEAS_PER_ITER = 3
RATTLE_RATIO = 3.0
SPEAKER_LEVEL = 60
SILENCE_SEC = 0.8
CLIP_LEVEL = 92.0
DEFAULT_SAFE_MIC_PCT = 25

BASE_DIR = os.path.expanduser("~/.local/share/soundcheck")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")
REPORT_DIR = os.path.expanduser("~")
PROFILE_STATE = os.path.join(BASE_DIR, "profile.json")
VOICE_FILTER_CONF = os.path.expanduser(
    "~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf")
MAX_BACKUPS = 20

BANDS = [
    ("60-120 Гц (Саб-бас / гул кулера)", 60, 120),
    ("120-250 Гц (Нижний бас / дребезг корпуса)", 120, 250),
    ("250-1000 Гц (Середина / голос)", 250, 1000),
    ("1-4 кГц (Разборчивость / презенс)", 1000, 4000),
    ("4-8 кГц (Высокие / шипение АЦП)", 4000, 8000),
]

mic_peak_pct = 0
stop_audio_thread = False
last_sweep_report = None

# === ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ===
DENOISE_STATE = os.path.join(BASE_DIR, "denoise_state.json")

def save_denoise_prev_vol(vol):
    if vol is None:
        return
    os.makedirs(BASE_DIR, exist_ok=True)
    with open(DENOISE_STATE, "w", encoding="utf-8") as f:
        json.dump({"prev_mic_vol": int(vol), "ts": datetime.now().isoformat()}, f)

def pop_denoise_prev_vol():
    if not os.path.isfile(DENOISE_STATE):
        return None
    try:
        with open(DENOISE_STATE, "r", encoding="utf-8") as f:
            vol = json.load(f).get("prev_mic_vol")
        os.remove(DENOISE_STATE)
        return int(vol) if vol is not None else None
    except Exception:
        return None

def recommended_mic_pct():
    """Возвращает уровень из последнего sweep-теста или безопасные 25%."""
    if last_sweep_report:
        for run in reversed(last_sweep_report):
            if run.get("clip_threshold"):
                return int(run["clip_threshold"])
    return DEFAULT_SAFE_MIC_PCT

def handle_sigint(signum, frame):
    global stop_audio_thread
    stop_audio_thread = True
    console.print("\n[cyan]Завершение работы.[/cyan]")
    sys.exit(0)

signal.signal(signal.SIGINT, handle_sigint)

DEBUG_LOG = os.path.join(os.path.expanduser("~/.cache"), "soundcheck_debug.log")

def _log_debug(msg):
    """Аппенд в debug-файл с ограничением размера до 256 КБ."""
    try:
        os.makedirs(os.path.dirname(DEBUG_LOG), exist_ok=True)
        if os.path.isfile(DEBUG_LOG) and os.path.getsize(DEBUG_LOG) > 262144:
            with open(DEBUG_LOG, "w", encoding="utf-8") as f:
                f.write("--- log rotated ---\n")
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write(msg + "\n")
    except Exception:
        pass


def run_cmd_full(cmd, timeout=3, env=None):
    """Безопасный запуск команды через argv (строго без shell=True)."""
    argv = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
    cmd_str = shlex.join(argv)
    run_env = None
    if env:
        run_env = os.environ.copy()
        run_env.update(env)
    try:
        res = subprocess.run(argv, shell=False, text=True,
                             capture_output=True, timeout=timeout, env=run_env)
        rc, out, err = res.returncode, res.stdout.strip(), res.stderr.strip()
        if rc != 0 or err:
            _log_debug(f"[rc={rc}] {cmd_str}" + (f"\n  stderr: {err}" if err else ""))
        return rc, out, err
    except subprocess.TimeoutExpired:
        _log_debug(f"[timeout>{timeout}s] {cmd_str}")
        return 124, "", "timeout"
    except Exception as e:
        _log_debug(f"[error] {cmd_str}: {e}")
        return 127, "", str(e)


def run_cmd(cmd, timeout=3, env=None):
    """Обёртка совместимости: возвращает только stdout."""
    return run_cmd_full(cmd, timeout=timeout, env=env)[1]

def has_tool(name):
    return shutil.which(name) is not None

_PRIV = {"method": None, "sudo_nopass": None}

def privilege_method():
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
    for grp in ("sudo", "wheel"):
        if run_cmd(["getent", "group", grp]):
            return grp
    return "wheel"

def distro_pkg_cmd(pkgs):
    pkg_list = pkgs if isinstance(pkgs, list) else shlex.split(pkgs)
    if has_tool("apt-get"):
        return ["apt-get", "install", "-y", *pkg_list]
    if has_tool("dnf"):
        return ["dnf", "install", "-y", *pkg_list]
    if has_tool("zypper"):
        return ["zypper", "install", "-y", *pkg_list]
    if has_tool("pacman"):
        return ["pacman", "-S", "--noconfirm", *pkg_list]
    return None

def distro_pkg_manager():
    return ("apt-get" if has_tool("apt-get") else
            "dnf" if has_tool("dnf") else
            "zypper" if has_tool("zypper") else
            "pacman" if has_tool("pacman") else None)

def _elevate_argv(cmd_argv):
    method = privilege_method()
    if method == "root":
        return list(cmd_argv)
    if method == "sudo":
        if _PRIV["sudo_nopass"] is None:
            try:
                probe = subprocess.run(["sudo", "-n", "true"], text=True,
                                       capture_output=True, timeout=5)
                _PRIV["sudo_nopass"] = (probe.returncode == 0)
            except Exception:
                _PRIV["sudo_nopass"] = False
        return (["sudo", "-n", *cmd_argv] if _PRIV["sudo_nopass"]
                else ["sudo", *cmd_argv])
    if method == "pkexec":
        return ["pkexec", *cmd_argv]
    if method == "su":
        return ["su", "-c", shlex.join(cmd_argv)]
    return None

def run_root(cmd, timeout=None):
    cmd_argv = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
    argv = _elevate_argv(cmd_argv)
    if not argv:
        console.print("[bold red]Не найден ни sudo, ни pkexec, ни su — команда не выполнена.[/bold red]")
        return 1
    try:
        res = subprocess.run(argv, shell=False, text=True, timeout=timeout)
        return res.returncode if res.returncode is not None else 1
    except Exception:
        return 1

def write_root_file(path, content, append=False):
    tee_argv = ["tee", "-a", path] if append else ["tee", path]
    argv = _elevate_argv(tee_argv)
    if not argv:
        console.print("[bold red]Нет прав root для записи файла.[/bold red]")
        return 1
    try:
        res = subprocess.run(argv, input=content, text=True,
                             stdout=subprocess.DEVNULL, timeout=15)
        return res.returncode if res.returncode is not None else 1
    except Exception:
        return 1

def restart_pipewire_stack():
    if has_tool("systemctl"):
        run_cmd_full(["systemctl", "--user", "reset-failed",
                      "pipewire.service", "pipewire-pulse.service", "wireplumber.service"])
        rc, _, err = run_cmd_full(["systemctl", "--user", "restart",
                                   "pipewire.service", "pipewire-pulse.service", "wireplumber.service"], timeout=8)
        if rc != 0:
            console.print(f"[bold red]Ошибка перезапуска PipeWire (код {rc}): {err or 'см. ' + DEBUG_LOG}[/bold red]")
    else:
        for proc in ("wireplumber", "pipewire", "pipewire-pulse"):
            run_cmd_full(["pkill", "-x", proc])
        time.sleep(1.0)
        for daemon in ("pipewire", "pipewire-pulse", "wireplumber"):
            if has_tool(daemon):
                subprocess.Popen([daemon], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)

def _get_default_nodes():
    if not has_tool("pactl"):
        return "", ""
    return run_cmd(["pactl", "get-default-sink"]), run_cmd(["pactl", "get-default-source"])

def _wait_and_set_sink(sink, timeout=6.0):
    if not sink or not has_tool("pactl"):
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        sinks_out = run_cmd(["pactl", "list", "short", "sinks"])
        if any(sink in line for line in sinks_out.splitlines()):
            run_cmd_full(["pactl", "set-default-sink", sink])
            time.sleep(0.6)
            run_cmd_full(["pactl", "set-default-sink", sink])
            return
        time.sleep(0.3)
    run_cmd_full(["pactl", "set-default-sink", sink])

def _restore_default_nodes(sink, source):
    if not has_tool("pactl"):
        return
    if sink:
        _wait_and_set_sink(sink)
    if source and not is_denoise_enabled():
        run_cmd_full(["pactl", "set-default-source", source])

def wait_wp_ready(timeout=6.0):
    if not has_tool("wpctl"):
        time.sleep(2.0)
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = run_cmd(["wpctl", "status"], timeout=4)
        if "Audio" in st and re.search(r"alsa_(input|output)", st):
            time.sleep(1.2)
            return
        time.sleep(0.4)
    time.sleep(1.0)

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

def read_line_choice(prompt_text):
    console.print(prompt_text, end="")
    sys.stdout.flush()
    try:
        line = sys.stdin.readline()
        console.print()
        return line.strip()
    except Exception:
        return ""

# === РАЗБОР ЧАСТОТ (RATE) И АППАРАТНАЯ ПРОВЕРКА ===
def parse_rate_line(line):
    """Разбирает строку RATE из --dump-hw-params.

    Поддерживает одиночное значение (48000), список ([44100, 48000]),
    непрерывный диапазон (8000-96000) и CLOSED (ограничений нет).
    Возвращает (supports_44100, supports_48000, values_or_None).
    """
    line = (line or "").strip()
    if not line or "CLOSED" in line.upper():
        return True, True, None
    m = re.match(r"^\[?\s*(\d+)\s*-\s*(\d+)", line)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return (lo <= 44100 <= hi), (lo <= 48000 <= hi), None
    nums = [int(x) for x in re.findall(r"\d+", line)]
    return 44100 in nums, 48000 in nums, nums

def dump_hw_params(argv):
    """Запускает aplay/arecord --dump-hw-params и возвращает строку RATE."""
    _, out, err = run_cmd_full(argv, timeout=4)
    for line in (out + "\n" + err).splitlines():
        if line.strip().startswith("RATE:"):
            return line.split(":", 1)[1].strip()
    return ""

def device_rates(tool, card, dev):
    rate_line = dump_hw_params(
        [tool, "-D", f"hw:{card},{dev}", "--dump-hw-params", "-d", "1", "/dev/null"])
    return parse_rate_line(rate_line)

_RATES_CACHE = {"ts": 0.0, "val": None}

def scan_native_rates():
    """Аппаратные частоты всех устройств захвата и воспроизведения."""
    if _RATES_CACHE["val"] is not None and (time.time() - _RATES_CACHE["ts"]) < 5.0:
        return _RATES_CACHE["val"]
    info, data = [], {"playback": [], "capture": []}
    for tool, key in (("aplay", "playback"), ("arecord", "capture")):
        if not has_tool(tool):
            continue
        listing = run_cmd([tool, "-l"])
        pairs = re.findall(r"card (\d+):.*?device (\d+):", listing)
        for card, dev in pairs:
            r44, r48, values = device_rates(tool, card, dev)
            if values is None and r44 and r48:
                continue
            if not values and not (r44 or r48):
                continue
            data[key].append({"hw": f"hw:{card},{dev}", "r44": r44,
                              "r48": r48, "values": values})
            if values:
                info.append(f"{tool} hw:{card},{dev}: {values}")
            else:
                rng = dump_hw_params([tool, "-D", f"hw:{card},{dev}", "--dump-hw-params", "-d", "1", "/dev/null"])
                info.append(f"{tool} hw:{card},{dev}: {rng or 'диапазон'}")
    _RATES_CACHE["ts"] = time.time()
    _RATES_CACHE["val"] = (info, data)
    return info, data

def get_active_hw_devices():
    """Возвращает множество hw:X,Y для текущих устройств по умолчанию в PipeWire."""
    active = set()
    if not has_tool("wpctl"):
        return active
    for target in ("@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@"):
        out = run_cmd(["wpctl", "inspect", target])
        m_path = re.search(r'api\.alsa\.path\s*=\s*"?(hw:\d+,\d+)"?', out)
        if m_path:
            active.add(m_path.group(1))
            continue
        m_card = re.search(r'alsa\.card\s*=\s*"?(\d+)"?', out)
        m_dev = re.search(r'alsa\.device\s*=\s*"?(\d+)"?', out)
        if m_card:
            active.add(f"hw:{m_card.group(1)},{m_dev.group(1) if m_dev else '0'}")
    return active

def _target_devices(data):
    """Возвращает активные ALSA-устройства (если найдены в PipeWire), иначе все."""
    all_devs = data["playback"] + data["capture"]
    active_hw = get_active_hw_devices()
    if active_hw:
        matched = [d for d in all_devs if d["hw"] in active_hw]
        if matched:
            return matched, True
    return all_devs, False

def rate_is_native(rate):
    """Проверяет, поддерживает ли активное (или каждое) устройство частоту без ресемплинга."""
    _, data = scan_native_rates()
    devices, only_active = _target_devices(data)
    if not devices:
        return True, "аппаратные частоты не определены"
    bad = sorted({d["hw"] for d in devices if not d[f"r{'44' if rate == 44100 else '48'}"]})
    scope = "активных устройств" if only_active else "всех устройств"
    if not bad:
        return True, f"{rate} Гц — аппаратная частота {scope} (без ресемплинга)"
    return False, f"{rate} Гц НЕ аппаратная для: {', '.join(bad)} (ресемплинг процессором)"

def best_native_rate():
    """Выбирает частоту под активные устройства PipeWire (или под все карты)."""
    _, data = scan_native_rates()
    devices, only_active = _target_devices(data)
    if not devices:
        return 48000, "частоты не определены — безопасное значение 48000"
    scope = "активные устройства" if only_active else "все устройства"
    if all(d["r48"] for d in devices):
        return 48000, f"аппаратная ({scope} поддерживают 48000)"
    if all(d["r44"] for d in devices):
        return 44100, f"аппаратная ({scope} работают на 44100)"
    return 48000, "частоты устройств различаются — безопасное значение 48000"

# === ДИАГНОСТИКА ===
def check_hardware():
    issues, info = [], []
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
    if codecs:
        info.append("Кодеки: " + ", ".join(sorted(set(codecs))))
    else:
        info.append("Кодеки HDA не найдены (USB / SOF / acp6x)")
    _, data = scan_native_rates()
    devs = data["playback"] + data["capture"]
    if devs:
        for d in devs:
            if d["values"]:
                info.append(f"{d['hw']} частоты: {d['values']}")
    else:
        info.append("Аппаратные частоты не определены (нет aplay/arecord)")
    return "OK" if not issues else "WARN", info, issues

def check_alsa():
    issues, info = [], []
    amixer_out = run_cmd("amixer controls")
    if amixer_out:
        info.append(f"ALSA-контроллеров: {len(amixer_out.splitlines())}")
    else:
        issues.append("ALSA-контроллеров не найдено")
    modules = [l for l in run_cmd(["lsmod"]).splitlines() if re.search(r"\b(snd_hda_intel|snd_usb_audio|snd_sof)\b", l)]
    if not modules:
        issues.append("Модули звука не загружены")
    else:
        info.append("Загруженные модули: " + ", ".join(
            m.split()[0] for m in modules))
    boosts = get_boost_controls()
    if boosts:
        raised = [n for _, n, v in boosts if boost_is_raised(v)]
        info.append(f"Boost-регуляторов: {len(boosts)}"
                    + (f", подняты: {', '.join(raised)}" if raised else ""))
    return "OK" if not issues else "WARN", info, issues

def check_kde_levels():
    env = os.environ.get("KDE_SESSION_VERSION", "")
    if env == "6":
        return "OK", ["KDE Plasma 6 (активная поддержка)"], []
    if env == "5":
        return "OK", ["KDE Plasma 5"], []
    return "OK", ["Не KDE или версия не определена"], []

def list_user_confs():
    out = []
    for base in ("pipewire", "wireplumber"):
        d = os.path.expanduser(f"~/.config/{base}")
        for p in glob.glob(os.path.join(d, "**", "*.conf"), recursive=True):
            if os.path.isfile(p):
                out.append(p)
    return out

def list_system_confs():
    out = []
    skip_tokens = ("/examples/", "/avail/", "minimal.conf")
    for base in ("/etc/pipewire", "/etc/wireplumber", "/usr/share/pipewire",
                 "/usr/share/wireplumber"):
        for p in glob.glob(os.path.join(base, "**", "*.conf"), recursive=True):
            if os.path.isfile(p) and not any(tok in p for tok in skip_tokens):
                out.append(p)
    return out

def check_pipewire():
    issues, info = [], []
    if has_tool("wpctl"):
        st = run_cmd("wpctl status")
        if "Audio" in st:
            info.append("PipeWire/WirePlumber работает")
        else:
            issues.append("PipeWire/WirePlumber не отвечает")
    else:
        issues.append("Не найден wpctl — PipeWire не установлен")
    info.append(f"Конфигов пользователя: {len(list_user_confs())}")
    return "OK" if not issues else "WARN", info, issues

def get_pw_settings():
    """Текущие rate/quantum: сначала pw-metadata (живые значения),
    затем конфиги пользователя, затем системные."""
    rate = quantum = None
    if has_tool("pw-metadata"):
        out = run_cmd("pw-metadata -n settings", timeout=3)
        for line in out.splitlines():
            m = re.search(r"clock\.force-rate\s+[^\d]*(\d+)", line)
            if m and int(m.group(1)) > 0:
                rate = int(m.group(1))
            m = re.search(r"clock\.force-quantum\s+[^\d]*(\d+)", line)
            if m and int(m.group(1)) > 0:
                quantum = int(m.group(1))
    if rate is None or quantum is None:
        for path in list_user_confs() + list_system_confs():
            vals = parse_conf_keys(path)
            if rate is None and vals["rates"]:
                rate = max(vals["rates"])
            if quantum is None and vals["quanta"]:
                quantum = max(vals["quanta"])
            if rate is not None and quantum is not None:
                break
    if rate is None:
        rate = SAMPLE_RATE
    if quantum is None:
        quantum = 1024
    return rate, quantum

def config_source_label():
    n_user = len(list_user_confs())
    if n_user:
        return f"пользовательский ({n_user} файл(ов), перекрывает системный)"
    return "системный"

def get_cpu_category():
    cores = os.cpu_count() or 0
    if not cores and has_tool("nproc"):
        try:
            cores = int(run_cmd(["nproc"]) or 0)
        except ValueError:
            cores = 0
    model = ""
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.lower().startswith("model name"):
                    model = line.lower()
                    break
    except Exception:
        pass
    if cores and cores < 4:
        return "ULV"
    if re.search(r"(atom|celeron|pentium|c50|n100)", model):
        return "ULV"
    if cores and cores >= 8:
        return "HEDT"
    return "DT"

# === ПРОФИЛИ ===
PROFILES = [
    ("econom",   2048, "Экономный: буфер 2048, минимальная нагрузка CPU", 0),
    ("balanced", 1024, "Сбалансированный: буфер 1024 (стандарт)",         0),
    ("lowlat",    512, "Низкая задержка: буфер 512",                      4),
    ("gaming",    256, "Игровой: буфер 256, минимальная задержка",        4),
]

def load_current_profile():
    try:
        with open(PROFILE_STATE, "r", encoding="utf-8") as f:
            return json.load(f).get("name")
    except Exception:
        return None
def save_current_profile(name):
    os.makedirs(BASE_DIR, exist_ok=True)
    with open(PROFILE_STATE, "w", encoding="utf-8") as f:
        json.dump({"name": name, "ts": datetime.now().isoformat()}, f)

def profile_available(min_cores):
    return get_cpu_category() != "ULV" or min_cores == 0

def profile_apply_file(quantum, rate=None):
    """Пишет квант (и опционально частоту) в пользовательский конфиг."""
    os.makedirs(os.path.dirname(PW_CLOCK_CONF), exist_ok=True)
    path = PW_CLOCK_CONF
    if rate:
        body = (f"context.properties = {{\n"
                f"    default.clock.rate = {rate}\n"
                f"    default.clock.allowed-rates = [ 44100 48000 ]\n"
                f"    default.clock.quantum = {quantum}\n"
                f"    default.clock.min-quantum = {quantum}\n"
                f"    default.clock.max-quantum = {quantum}\n"
                f"}}\n")
    else:
        body = (f"context.properties = {{\n"
                f"    default.clock.allowed-rates = [ 44100 48000 ]\n"
                f"    default.clock.quantum = {quantum}\n"
                f"    default.clock.min-quantum = {quantum}\n"
                f"    default.clock.max-quantum = {quantum}\n"
                f"}}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    return path

def select_profile():
    """Выбор профиля КЛАВИШЕЙ 1..N (доступные) или вводом имени."""
    console.clear()
    cat = get_cpu_category()
    table = Table(title=f"Профили задержек (класс CPU: {cat})", box=box.ROUNDED)
    table.add_column("Ключ", style="bold cyan")
    table.add_column("Quantum")
    table.add_column("Задержка, мс")
    table.add_column("Мин. ядер")
    table.add_column("Статус")
    table.add_column("Описание")
    avail = []
    for i, (name, q, desc, minc) in enumerate(PROFILES, 1):
        ok = profile_available(minc)
        if ok:
            avail.append((i, name, q))
        table.add_row(f"[{i}] {name}", str(q),
                      f"{q / 48000 * 1000:.1f}", str(minc),
                      "[green]доступен[/green]" if ok else "[dim]недоступен[/dim]",
                      desc)
    console.print(table)
    nums = {str(i): (name, q) for i, name, q in avail}
    ch = read_single_key(
     f"Выберите профиль клавишей {[k for k in nums]} или \\[m] — меню: ",
        allowed=set(list(nums) + ["m", "ь", "\r", "\n"]))
    if ch in nums:
        name, q = nums[ch]
        apply_profile(name, q)
        return
    if ch == "m":
        return
    console.print("[yellow]Профиль не выбран — вернитесь и нажмите номер.[/yellow]")
    time.sleep(1.0)

def apply_profile(name, quantum):
    rate, rate_desc = best_native_rate()
    files = [f for f in [PW_CLOCK_CONF] + LEGACY_CLOCK_CONFS if os.path.isfile(f)]
    bk = make_backup(files, f"профиль {name} (quantum {quantum})")

    for old_path in LEGACY_CLOCK_CONFS:
        if os.path.isfile(old_path):
            try:
                os.remove(old_path)
            except OSError:
                pass

    path = profile_apply_file(quantum, rate)
    if not any(f == PW_CLOCK_CONF for f in files):
        register_created(bk, path)
    saved_sink, saved_src = _get_default_nodes()
    save_current_profile(name)
    restart_pipewire_stack()
    wait_wp_ready()
    _restore_default_nodes(saved_sink, saved_src)
    r_native, _ = rate_is_native(rate)
    note = f"частота {rate} Гц ({rate_desc})" if r_native else \
           f"частота {rate} Гц — НЕ аппаратная, будет ресемплинг"
    console.print(Panel(
        f"[bold green]Профиль [cyan]{name}[/cyan] применён: quantum {quantum}, {note}[/bold green]",
        border_style="green"))

# === РАЗБОР КОНФИГОВ ===
def parse_conf_keys(path):
    """Извлекает ключевые значения из pipewire/wireplumber-конфига."""
    res = {"node_names": [], "rates": [], "quanta": [], "min_quanta": [],
           "max_quanta": [], "audio_rates": [], "allowed": []}
    try:
        with open(path, "r", errors="ignore") as f:
            txt = f.read()
    except Exception:
        return res
    # Игнорируем закомментированные строки и берем уникальные имена узлов в файле
    clean_lines = [line.split("#", 1)[0] for line in txt.splitlines()]
    clean_txt = "\n".join(clean_lines)
    res["node_names"] = sorted(set(re.findall(r'node\.name\s*=\s*"?([\w\-.:]+)"?', clean_txt)))
    for m in re.finditer(r"(?:default\.)?clock\.rate\s*=\s*(\d+)", clean_txt):
        res["rates"].append(int(m.group(1)))
    for m in re.finditer(r"(?:default\.)?clock\.quantum\s*=\s*(\d+)", clean_txt):
        res["quanta"].append(int(m.group(1)))
    for m in re.finditer(r"(?:default\.)?clock\.min-quantum\s*=\s*(\d+)", clean_txt):
        res["min_quanta"].append(int(m.group(1)))
    for m in re.finditer(r"(?:default\.)?clock\.max-quantum\s*=\s*(\d+)", clean_txt):
        res["max_quanta"].append(int(m.group(1)))
    for m in re.finditer(r"\baudio\.rate\s*=\s*(\d+)", clean_txt):
        res["audio_rates"].append(int(m.group(1)))
    for m in re.finditer(r"(?:(?:default\.)?clock|audio)\.allowed-rates\s*=\s*\[([^\]]*)\]", clean_txt):
        res["allowed"].extend(int(x) for x in re.findall(r"\d+", m.group(1)))
    return res

def file_sha(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except Exception:
        return None

# === КОЛЛИЗИИ КОНФИГОВ ===
def collect_collisions():
    """Возвращает список словарей: level(red/yellow), type, details,
    recommendation, fix(имя действия или None), files, all_files."""
    collisions = []
    sys_files = [(p, "system") for p in list_system_confs()]
    usr_files = [(p, "user") for p in list_user_confs()]
    all_files = sys_files + usr_files

    # --- 1. Дубликаты node.name ---
    by_name = {}
    for path, area in all_files:
        for nm in parse_conf_keys(path)["node_names"]:
            by_name.setdefault(nm, []).append((area, path))
    for nm, occ in sorted(by_name.items()):
        if len(occ) < 2:
            continue
        areas = {a for a, _ in occ}
        paths = sorted({p for _, p in occ})
        # Игнорируем чисто системные совпадения между разными профилями (jack/pipewire)
        if areas == {"system"}:
            continue
        if areas == {"user", "system"}:
            sys_paths = [p for a, p in occ if a == "system"]
            usr_paths = [p for a, p in occ if a == "user"]
            identical = any(file_sha(u) == file_sha(s)
                            for u in usr_paths for s in sys_paths)
            if identical:
                collisions.append({
                    "level": "yellow", "type": "node.name",
                    "details": f"Пользовательский файл — идентичная копия системного "
                               f"(node.name = '{nm}'); настройку можно не применять",
                    "recommendation": "Работает системный конфиг; удалить "
                                      "пользовательскую копию не обязательно",
                    "fix": None, "files": usr_paths, "all_files": paths})
            else:
                collisions.append({
                    "level": "red", "type": "node.name",
                    "details": f"Дубликат node.name = '{nm}' в системной и "
                               f"пользовательской областях",
                    "recommendation": "Оставьте один источник определения узла — "
                                      "уберите или переименуйте в пользовательском файле",
                    "fix": "remove_user_dup", "files": usr_paths, "all_files": paths})
        else:
            collisions.append({
                "level": "red", "type": "node.name",
                "details": f"Дубликат node.name = '{nm}' в {len(paths)} "
                           f"пользовательских файлах",
                "recommendation": "Оставьте один пользовательский конфиг — "
                                  "уберите дубликат во втором файле",
                "fix": "remove_user_dup",
                "files": paths,
                "all_files": paths})

    # --- 2. Частота: пользователь vs система и аппаратная совместимость ---
    sys_rates, usr_rates = [], []
    sys_rate_files, usr_rate_files = set(), set()
    sys_allowed, usr_allowed = [], []
    usr_allowed_files = set()
    for path, area in all_files:
        v = parse_conf_keys(path)
        if area == "system":
            if v["rates"]:
                sys_rates.extend(v["rates"])
                sys_rate_files.add(path)
            sys_allowed.extend(v["allowed"])
        else:
            if v["rates"]:
                usr_rates.extend(v["rates"])
                usr_rate_files.add(path)
            if v["allowed"]:
                usr_allowed.extend(v["allowed"])
                usr_allowed_files.add(path)
    if usr_rates:
        for r in sorted(set(usr_rates)):
            ok_hw, hw_msg = rate_is_native(r)
            if not ok_hw:
                collisions.append({
                    "level": "red", "type": "clock.rate",
                    "details": f"Несовместимая частота в конфиге: {hw_msg}",
                    "recommendation": "Примените аппаратную частоту (пункт [11] или исправление)",
                    "fix": "set_native_rate", "files": sorted(usr_rate_files),
                    "all_files": sorted(usr_rate_files)})
    if usr_rates and sys_rates:
        involved_rate_files = sorted(sys_rate_files | usr_rate_files)
        if set(usr_rates) == set(sys_rates):
            collisions.append({
                "level": "yellow", "type": "clock.rate",
                "details": f"Пользовательский конфиг повторяет системную частоту "
                           f"({sorted(set(usr_rates))}) — наложение без влияния",
                "recommendation": "Можно оставить или удалить пользовательское значение",
                "fix": None, "files": sorted(usr_rate_files),
                "all_files": involved_rate_files})
        elif not set(usr_rates) <= set(sys_allowed or sys_rates):
            collisions.append({
                "level": "red", "type": "clock.rate",
                "details": f"Пользовательская частота {sorted(set(usr_rates))} "
                           f"отличается от системной {sorted(set(sys_rates))}",
                "recommendation": "Согласуйте частоту с аппаратной (строка [1])",
                "fix": "set_native_rate", "files": sorted(usr_rate_files),
                "all_files": involved_rate_files})
    if usr_allowed and not any(r in usr_allowed for r in usr_rates + sys_rates):
        collisions.append({
            "level": "red", "type": "allowed-rates",
            "details": f"audio.allowed-rates пользователя {usr_allowed} не "
                       f"содержит рабочую частоту",
            "recommendation": "Добавьте аппаратную частоту в allowed-rates",
            "fix": "set_native_rate", "files": sorted(usr_allowed_files),
            "all_files": sorted(usr_allowed_files | usr_rate_files | sys_rate_files)})

    # --- 3. Несколько разных clock.rate в пользовательской области ---
    if len(set(usr_rates)) > 1:
        collisions.append({
            "level": "red", "type": "clock.rate",
            "details": f"Конфликт разных clock.rate в пользовательской области: "
                       f"{sorted(set(usr_rates))}",
            "recommendation": "Оставьте один профиль/конфиг в ~/.config/pipewire/",
            "fix": "set_native_rate", "files": sorted(usr_rate_files),
            "all_files": sorted(usr_rate_files)})

    # --- 4. Quantum: расхождение между областями ---
    sys_q, usr_q = [], []
    sys_q_files, usr_q_files = set(), set()
    for path, area in all_files:
        v = parse_conf_keys(path)
        if v["quanta"]:
            if area == "system":
                sys_q.extend(v["quanta"])
                sys_q_files.add(path)
            else:
                usr_q.extend(v["quanta"])
                usr_q_files.add(path)
    if len(set(usr_q)) > 1:
        collisions.append({
            "level": "red", "type": "quantum",
            "details": f"Несколько разных quantum в пользовательской области: "
                       f"{sorted(set(usr_q))}",
            "recommendation": "Удалите лишний пользовательский конфиг или выберите профиль [7]",
            "fix": None, "files": sorted(usr_q_files),
            "all_files": sorted(usr_q_files)})
    elif sys_q and usr_q and set(sys_q) != set(usr_q):
        collisions.append({
            "level": "yellow", "type": "quantum",
            "details": f"Пользовательский quantum {sorted(set(usr_q))} перекрывает "
                       f"системный {sorted(set(sys_q))}",
            "recommendation": "Штатное переопределение (см. строку [6])",
            "fix": None, "files": [], "all_files": sorted(sys_q_files | usr_q_files)})

    return collisions

def fix_collisions(col):
    """Исправление красных коллизий с выбором пользователя."""
    fixable = [c for c in col if c["level"] == "red" and c["fix"]]
    if not fixable:
        console.print("[green]Красных коллизий, требующих исправления, нет.[/green]")
        return
    console.print("\n[bold]Исправление красных коллизий:[/bold]")
    for i, c in enumerate(fixable, 1):
        console.print(f"  [{i}] {c['type']}: {c['details']}")
    ch = read_line_choice("Исправить \\[номер], \\[a] — все, \\[c] — очистить папку пользователя, \\[q] — отмена: ")
    if ch == "q" or not ch:
        return
    chosen = fixable if ch == "a" else (
        fixable[int(ch) - 1:][0] if ch.isdigit() and 0 < int(ch) <= len(fixable) else None)
    if chosen is None:
        return
    items = chosen if isinstance(chosen, list) else [chosen]
    all_files = sorted({f for c in items for f in c["files"]})
    make_backup(all_files, "исправление коллизий")
    for c in items:
        if c["fix"] == "remove_user_dup":
            for p in c["files"]:
                try:
                    os.remove(p)
                    console.print(f"[green]Удалён конфликтующий файл: {p}[/green]")
                except Exception as e:
                    console.print(f"[red]Не удалось удалить {p}: {e}[/red]")
        elif c["fix"] == "set_native_rate":
            rate, desc = best_native_rate()
            for p in c["files"]:
                try:
                    with open(p, "r", errors="ignore") as f:
                        txt = f.read()
                    txt = re.sub(r"(default\.)?clock\.rate\s*=\s*\d+",
                                 f"default.clock.rate = {rate}\n    default.clock.allowed-rates = [ 44100 48000 ]", txt)
                    txt = re.sub(r"((?:default\.)?clock\.allowed-rates\s*=\s*\[[^\]]*\])(?:\s*(?:default\.)?clock\.allowed-rates\s*=\s*\[[^\]]*\])+",
                                 r"\1", txt)
                    txt = re.sub(r"\baudio\.rate\s*=\s*\d+",
                                 f"audio.rate = {rate}", txt)
                    with open(p, "w", encoding="utf-8") as f:
                        f.write(txt)
                    console.print(f"[green]Частота в {p} установлена: {rate} Гц ({desc})[/green]")
                except Exception as e:
                    console.print(f"[red]Ошибка записи {p}: {e}[/red]")
    restart_pipewire_stack()
    wait_wp_ready()

def clean_user_confs_flow(force=False):
    """Полная очистка пользовательских конфигов PipeWire/WirePlumber с бэкапом."""
    user_files = sorted(list_user_confs())
    if not user_files:
        console.print("[yellow]Пользовательских конфигов в ~/.config не найдено.[/yellow]")
        return

    if not force:
        console.print("\n[bold yellow]Будут удалены следующие файлы пользователя:[/bold yellow]")
        for p in user_files:
            console.print(f"  • {p}")

        ch = read_single_key("Подтвердить очистку (будет создан бэкап)? [y/n]: ",
                             allowed={"y", "н", "n", "т", "\r", "\n"})
        if ch not in ("y", "н"):
            console.print("[dim]Очистка отменена.[/dim]")
            return

    # 1. Сохраняем снапшот перед удалением
    make_backup(user_files, "очистка всех пользовательских конфигов")

    # 2. Удаляем файлы
    removed = 0
    for p in user_files:
        try:
            os.remove(p)
            removed += 1
        except Exception as e:
            console.print(f"[red]Не удалось удалить {p}: {e}[/red]")

    # 3. Удаляем опустевшие поддиректории в ~/.config/pipewire и ~/.config/wireplumber
    for base in ("pipewire", "wireplumber"):
        root_dir = os.path.expanduser(f"~/.config/{base}")
        if os.path.isdir(root_dir):
            for dirpath, _, _ in os.walk(root_dir, topdown=False):
                try:
                    if not os.listdir(dirpath):
                        os.rmdir(dirpath)
                except OSError:
                    pass

    # 4. Сбрасываем сохранённый профиль, так как его конфиг удалён
    if os.path.isfile(PROFILE_STATE):
        try:
            os.remove(PROFILE_STATE)
        except OSError:
            pass

    # 5. Перезапускаем стек
    restart_pipewire_stack()
    wait_wp_ready()
    console.print(Panel(
        f"[bold green]Удалено пользовательских конфигов: {removed}.[/bold green]\n"
        f"Вернуть их можно в любой момент через пункт [cyan][10] Бэкапы[/cyan].",
        border_style="green"
    ))

# === БЭКАПЫ И ОТКАТ ===
def make_backup(files, description):
    """Снапшот затрагиваемых файлов: копия + манифест с SHA-256.
    Если файл не существует, в манифесте существование помечено False —
    при откате он будет удалён."""
    if not files:
        return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    snap = os.path.join(BACKUP_DIR, ts)
    os.makedirs(snap, exist_ok=True)
    entries = []
    for p in files:
        p = os.path.abspath(p)
        existed = os.path.isfile(p)
        ent = {"path": p, "existed": existed,
               "sha256": file_sha(p) if existed else None}
        if existed:
            dst = os.path.join(snap, hashlib.sha1(p.encode()).hexdigest() + ".bak")
            try:
                shutil.copy2(p, dst)
                ent["backup"] = dst
            except Exception:
                ent["backup"] = None
        entries.append(ent)
    manifest = {"ts": ts, "description": description, "entries": entries}
    with open(os.path.join(snap, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    # храним последние MAX_BACKUPS снапшотов
    snaps = sorted(glob.glob(os.path.join(BACKUP_DIR, "*")))
    for old in snaps[:-MAX_BACKUPS]:
        shutil.rmtree(old, ignore_errors=True)
    return snap

def register_created(snap, path):
    """Отмечает созданный файл в манифесте снапшота: при откате он удалится,
    если существовал ПОСЛЕ снапшота (existed=False)."""
    if not snap:
        return
    mf = os.path.join(snap, "manifest.json")
    try:
        with open(mf, "r", encoding="utf-8") as f:
            man = json.load(f)
    except Exception:
        return
    path = os.path.abspath(path)
    if not any(e["path"] == path for e in man["entries"]):
        man["entries"].append({"path": path, "existed": False,
                               "sha256": None, "backup": None})
        with open(mf, "w", encoding="utf-8") as f:
            json.dump(man, f, ensure_ascii=False, indent=2)

def list_backups():
    snaps = []
    for s in sorted(glob.glob(os.path.join(BACKUP_DIR, "*")), reverse=True):
        mf = os.path.join(s, "manifest.json")
        if not os.path.isfile(mf):
            continue
        try:
            with open(mf, "r", encoding="utf-8") as f:
                man = json.load(f)
            snaps.append((s, man))
        except Exception:
            pass
    return snaps

def rollback_flow():
    console.clear()
    snaps = list_backups()
    if not snaps:
        console.print("[yellow]Снапшотов пока нет — изменения ещё не делались.[/yellow]")
        return
    table = Table(title="Снапшоты (последние сверху)", box=box.ROUNDED)
    table.add_column("Ключ", style="bold cyan")
    table.add_column("Метка времени")
    table.add_column("Описание")
    table.add_column("Файлов")
    for i, (s, man) in enumerate(snaps, 1):
        table.add_row(f"[{i}]", man.get("ts", "?"),
                      man.get("description", ""), str(len(man["entries"])))
    console.print(table)
    ch = read_line_choice(f"Откатить [1-{len(snaps)}], \\[q] — отмена: ")
    if not ch.isdigit() or not (1 <= int(ch) <= len(snaps)):
        return
    snap, man = snaps[int(ch) - 1]
    restored, deleted, skipped = 0, 0, 0
    for ent in man["entries"]:
        p, existed, bak = ent["path"], ent["existed"], ent.get("backup")
        if existed and bak and os.path.isfile(bak):
            # не откатываем, если файл не менялся (SHA совпадает)
            if file_sha(p) == ent.get("sha256"):
                skipped += 1
                continue
            try:
                shutil.copy2(bak, p)
                restored += 1
            except Exception:
                console.print(f"[red]Не удалось восстановить {p}[/red]")
        elif not existed:
            try:
                if os.path.isfile(p):
                    os.remove(p)
                    deleted += 1
            except Exception:
                console.print(f"[red]Не удалось удалить {p}[/red]")
    restart_pipewire_stack()
    wait_wp_ready()
    console.print(Panel(
        f"[bold green]Откат выполнен:[/bold green] восстановлено {restored}, "
        f"удалено {deleted}, без изменений {skipped}.",
        border_style="green"))

# === БЫСТРЫЙ ФИКС ===
def platform_kind():
    """Определяет платформу: 'sof' / 'acpi' / 'hda'.
    На SOF/ACPI отключение power_save может вызвать отказ звука."""
    lsmod = run_cmd("lsmod")
    if re.search(r"\bsnd_sof|\bsnd_pci_acp|\bsnd_soc_", lsmod):
        return "sof"
    for p in ("/sys/firmware/acpi", "/proc/asound/card0/soffw"):
        if os.path.exists(p):
            return "acpi"
    if re.search(r"\bsnd_hda_intel\b", lsmod):
        return "hda"
    return "hda"

def modinfo_parms(module):
    bin_path = shutil.which("modinfo") or ("/sbin/modinfo" if os.path.isfile("/sbin/modinfo") else "/usr/sbin/modinfo")
    return run_cmd([bin_path, module], timeout=4)

def parm_exists(module, parm):
    return re.search(rf"^parm:\s*{re.escape(parm)}:", modinfo_parms(module), re.M) is not None

def power_save_fix(clear_screen=True):
    """Отключение энергосбережения с проверкой совместимости.
    На SOF/ACPI — только сессия и только по явному согласию."""
    if clear_screen:
        console.clear()
    kind = platform_kind()
    mods = ["snd_hda_intel", "snd_usb_audio"]
    supported = {}
    for m in mods:
        supported[m] = parm_exists(m, "power_save")
        if m == "snd_hda_intel":
            supported["power_save_controller"] = parm_exists(m, "power_save_controller")
    console.print(f"Платформа: [bold]{kind.upper()}[/bold]; "
                  f"power_save в modinfo: "
                  f"{', '.join(f'{m}:{supported.get(m)}' for m in mods)}")
    if kind != "hda":
        console.print(Panel(
            "[bold red]Платформа SOF/ACPI: отключение энергосбережения может "
            "вызвать отказ звуковой системы после перезагрузки.[/bold red]\n"
            "По умолчанию применяется ТОЛЬКО на текущую сессию (без /etc).",
            border_style="red"))
        ch = read_single_key("Всё равно отключить (только сессия)? \\[y/n]: ",
                             allowed={"y", "н", "n", "т", "\r", "\n"})
        if ch not in ("y", "н"):
            return
        write_root_file("/sys/module/snd_hda_intel/parameters/power_save", "0\n", append=False)
        if os.path.exists("/sys/module/snd_hda_intel/parameters/power_save_controller"):
            write_root_file("/sys/module/snd_hda_intel/parameters/power_save_controller", "N\n", append=False)
        console.print("[green]Отключено на текущую сессию (перезагрузка вернёт настройку).[/green]")
        return
    files = ["/etc/modprobe.d/99-soundcheck-powersave.conf"]
    make_backup([f for f in files if os.path.isfile(f)],
                "отключение энергосбережения (power_save)")
    lines = []
    for m in mods:
        if supported.get(m):
            lines.append(f"options {m} power_save=0 power_save_controller=N")
    if not lines:
        console.print("[yellow]Параметры power_save не подтверждены modinfo — "
                      "фикс энергосбережения не применяется (безопасность).[/yellow]")
        return
    payload = "\n".join(["# soundcheck: отключение энергосбережения HDA"] + lines) + "\n"
    ch = read_single_key(f"Записать в /etc/modprobe.d ({privilege_label()})? \\[y/n]: ",
                         allowed={"y", "н", "n", "т", "\r", "\n"})
    if ch in ("y", "н"):
        if write_root_file("/etc/modprobe.d/99-soundcheck-powersave.conf", payload, append=True) == 0:
            console.print("[green]Фикс энергосбережения записан (сработает после перезагрузки).[/green]")


def get_boost_controls():
    result = []
    try:
        with open("/proc/asound/cards", "r", encoding="utf-8", errors="ignore") as f:
            cards_out = f.read()
    except Exception:
        cards_out = ""
    card_ids = re.findall(r"^\s*(\d+)\s+\[", cards_out, re.M)
    for cid in card_ids:
        amixer_out = run_cmd(["amixer", "-c", str(cid), "contents"])
        for block in re.split(r"\n(?=numid=)", amixer_out):
            m_name = re.search(r"name='([^']*Boost[^']*)'", block)
            if not m_name:
                continue
            m_vals = re.search(r"^\s*:\s*values=(.+)$", block, re.M)
            if not m_vals:
                continue
            result.append((cid, m_name.group(1), m_vals.group(1).strip().strip(",")))
    return result

def boost_is_raised(vals):
    v_list = [int(x) for x in vals.split(",") if x.strip().lstrip("-").isdigit()]
    return any(v != 0 for v in v_list)

def pactl_default_source():
    return run_cmd(["pactl", "get-default-source"])

def pactl_block_volume(blocks, obj_kind, obj_name):
    for b in blocks.split(obj_kind + " #")[1:]:
        if f"Name: {obj_name}" in b:
            vm = re.search(r"Volume:.*?(\d+)%", b)
            if vm:
                return vm.group(1)
    return None

def get_mic_volume_pct():
    if has_tool("wpctl"):
        out = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"])
        m = re.search(r"Volume:\s*([\d.]+)", out)
        if m:
            return int(round(float(m.group(1)) * 100))
    if has_tool("pactl"):
        out = run_cmd(["pactl", "get-source-volume", "@DEFAULT_SOURCE@"])
        m = re.search(r"(\d+)%", out)
        if m:
            return int(m.group(1))
        src = pactl_default_source()
        if src:
            val = pactl_block_volume(run_cmd(["pactl", "list", "sources"]), "Source", src)
            if val:
                return int(val)
    return None

def set_mic_volume_pct(pct):
    pct = max(5, min(100, int(pct)))
    ok = False
    # 1. PipeWire / WirePlumber (системный ползунок KDE)
    if has_tool("wpctl"):
        rc, _, _ = run_cmd_full(["wpctl", "set-volume", "@DEFAULT_AUDIO_SOURCE@", f"{pct / 100.0:.2f}"], env={"LC_ALL": "C"})
        ok = ok or (rc == 0)
    # 2. PulseAudio-совместимый слой (на случай, если default source не обновился)
    if has_tool("pactl"):
        rc, _, _ = run_cmd_full(["pactl", "set-source-volume", "@DEFAULT_SOURCE@", f"{pct}%"], env={"LC_ALL": "C"})
        ok = ok or (rc == 0)
        src = pactl_default_source()
        if src:
            rc2, _, _ = run_cmd_full(["pactl", "set-source-volume", src, f"{pct}%"], env={"LC_ALL": "C"})
            ok = ok or (rc2 == 0)
    # 3. Аппаратный регулятор Capture в ALSA (если доступен)
    if has_tool("amixer"):
        rc, _, _ = run_cmd_full(["amixer", "sset", "Capture", f"{pct}%", "unmute"])
        ok = ok or (rc == 0)
    if not ok:
        console.print(f"[yellow]Не удалось изменить громкость микрофона (подробности в {DEBUG_LOG}).[/yellow]")
    return pct


def reset_all_alsa_boosts(preserve_mic_vol=True):
    saved_sink, saved_src = _get_default_nodes()
    saved_vol = get_mic_volume_pct() if preserve_mic_vol else None
    reset_count = 0
    for cid, name, vals in get_boost_controls():
        if not boost_is_raised(vals):
            continue
        n_ch = len([x for x in vals.split(",") if x.strip().lstrip("-").isdigit()]) or 1
        zero_str = ",".join(["0"] * n_ch)
        rc, _, err = run_cmd_full(["amixer", "-c", str(cid), "cset", f"name={name}", zero_str])
        if rc == 0:
            reset_count += 1
        else:
            console.print(f"[yellow]Не удалось сбросить {name} (card {cid}): {err or 'см. лог'}[/yellow]")
    if preserve_mic_vol and saved_vol is not None:
        set_mic_volume_pct(saved_vol)
    _restore_default_nodes(saved_sink, saved_src)
    return reset_count

def get_speaker_volume_pct():
    if has_tool("wpctl"):
        out = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
        m = re.search(r"Volume:\s*([\d.]+)", out)
        if m:
            return int(round(float(m.group(1)) * 100))
    if has_tool("pactl"):
        out = run_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
        m = re.search(r"(\d+)%", out)
        if m:
            return int(m.group(1))
    return None

def set_speaker_volume_pct(pct):
    pct = max(0, min(100, int(pct)))
    rc = 1
    if has_tool("wpctl"):
        rc, _, _ = run_cmd_full(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct / 100.0:.2f}"], env={"LC_ALL": "C"})
    elif has_tool("pactl"):
        rc, _, _ = run_cmd_full(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"], env={"LC_ALL": "C"})
    if rc != 0:
        console.print(f"[yellow]Не удалось изменить громкость динамиков (подробности в {DEBUG_LOG}).[/yellow]")
    return pct

def quick_fix():
    console.clear()
    console.print("[bold]Быстрый фикс плохих параметров[/bold]\n")
    rate, rate_desc = best_native_rate()
    r_native, r_note = rate_is_native(rate)
    target_mic = recommended_mic_pct()
    mic_src = "по sweep-тесту" if last_sweep_report else "безопасный базовый"

    fixes = [
        ("1", "Отключение энергосбережения (с проверкой совместимости CPU/платформы)"),
        ("2", "Сброс ALSA Boost в 0"),
        ("3", f"Уровень микрофона {target_mic}% ({mic_src})"),
        ("4", f"Стандартный буфер: quantum 1024, частота {rate} Гц ({rate_desc})"),
        ("a", "Применить все"),
        ("q", "Отмена"),
    ]
    for k, d in fixes:
        console.print(f"  \\[{k}] {d}")
    if not r_native:
        console.print(f"[yellow]Внимание: {r_note}[/yellow]")

    ch = read_line_choice("Выбор: ").strip().lower()
    if ch in ("q", "й", "quit", "выход") or not ch:
        return

    apply_all = ch in ("a", "ф", "all", "все", "всё")
    if not apply_all and ch not in ("1", "2", "3", "4"):
        console.print("[yellow]Неизвестный пункт. Введите 1–4, \\[a] (все) или \\[q] (отмена).[/yellow]")
        return

    if ch == "1" or apply_all:
        power_save_fix(clear_screen=not apply_all)
    if ch == "2" or apply_all:
        n = reset_all_alsa_boosts()
        console.print(f"[green]Сброшено Boost-регуляторов: {n}[/green]")
    if ch == "3" or apply_all:
        set_mic_volume_pct(target_mic)
        console.print(f"[green]Микрофон: {target_mic}% ({mic_src})[/green]")
    if ch == "4" or apply_all:
        files_to_backup = [
            f for f in [PW_CLOCK_CONF] + LEGACY_CLOCK_CONFS
            if os.path.isfile(f)
        ]
        bk = make_backup(files_to_backup, "быстрый фикс (буфер 1024 / частота)")

        for old_path in LEGACY_CLOCK_CONFS:
            if os.path.isfile(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass

        created_path = profile_apply_file(1024, rate)

        if not any(f == PW_CLOCK_CONF for f in files_to_backup):
            register_created(bk, created_path)

        save_current_profile("balanced")
        restart_pipewire_stack()
        wait_wp_ready()
        console.print(f"[green]Буфер 1024 и частота {rate} Гц записаны в "
                      f"единый конфиг ({os.path.basename(PW_CLOCK_CONF)}).[/green]")

# === VU-МЕТР ===
def vu_meter():
    global mic_peak_pct, stop_audio_thread
    if not has_tool("arecord"):
        console.print("[red]arecord не найден (пакет alsa-utils).[/red]")
        return
    console.clear()
    console.print("[bold]VU-метр микрофона (выход — любая клавиша)[/bold]")
    stop_audio_thread = False

    def reader():
        global mic_peak_pct
        try:
            p = subprocess.Popen(
                ["arecord", "-f", "S16_LE", "-r", str(SAMPLE_RATE), "-c", "1"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            while not stop_audio_thread:
                data = p.stdout.read(8192)
                if not data:
                    break
                vals = struct.unpack(f"<{len(data) // 2}h", data[:len(data) // 2 * 2])
                if vals:
                    mic_peak_pct = max(abs(v) for v in vals) / 32767 * 100
            p.terminate()
        except Exception:
            pass
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    import select as _sel
    fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old_settings = termios.tcgetattr(fd) if fd is not None else None
    try:
        if fd is not None:
            tty.setcbreak(fd)
        with Live(console=console, refresh_per_second=10) as live:
            while True:
                lvl = mic_peak_pct
                n_full = min(40, max(0, int(lvl / 2.5)))
                bar = "█" * n_full + "░" * (40 - n_full)
                color = "red" if lvl >= CLIP_LEVEL else ("yellow" if lvl > 60 else "green")
                txt = Text("Пик: ")
                txt.append(bar, style=color)
                txt.append(f" {lvl:5.1f}%  (клиппинг с {CLIP_LEVEL:.0f}%)")
                live.update(txt)
                if fd is not None:
                    r, _, _ = _sel.select([sys.stdin], [], [], 0.1)
                    if r:
                        sys.stdin.read(1)
                        break
                else:
                    time.sleep(0.1)
                    break
    finally:
        if fd is not None and old_settings is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    stop_audio_thread = True
    time.sleep(0.2)

# === SWEEP-ТЕСТ ===
def arecord_wav(seconds, out_path, rate=SAMPLE_RATE, channels=1):
    """Запись WAV с безопасной длиной: arecord не принимает -d 0 (это
    бесконечная запись), поэтому длительность всегда >= 1 с; таймаут
    обрабатывается без падения скрипта."""
    if not has_tool("arecord"):
        console.print("[red]arecord не найден (пакет alsa-utils). Sweep-тест недоступен.[/red]")
        return 127
    d_sec = max(1, int(math.ceil(max(seconds, 0.05) - 0.001)))
    argv = ["arecord", "-D", "default", "-f", "S16_LE", "-r", str(rate),
            "-c", str(channels), "-d", str(d_sec), out_path]
    try:
        return subprocess.run(argv, capture_output=True,
                              timeout=seconds + 8).returncode
    except subprocess.TimeoutExpired:
        console.print("[yellow]arecord не завершился вовремя — запись прервана.[/yellow]")
        return 1
    except FileNotFoundError:
        console.print("[red]arecord не найден.[/red]")
        return 127
    except Exception:
        return 1

def read_wav_samples(path, max_seconds=None):
    try:
        with wave.open(path, "rb") as w:
            rate = w.getframerate()
            frames = w.readframes(w.getnframes())
            if max_seconds:
                n = int(rate * max_seconds)
                frames = frames[:n * 2]
            usable = len(frames) // 2 * 2
            data = struct.unpack(f"<{usable // 2}h", frames[:usable])
            return rate, data
    except Exception:
        return None, None

def goertzel_power(samples, rate, f):
    n = len(samples)
    if n == 0:
        return 0.0
    k = round(f * n / rate)
    if k <= 0 or k >= n:
        return 0.0
    w = 2.0 * math.pi * k / n
    cw = math.cos(w)
    coeff = 2.0 * cw
    s1 = s2 = 0.0
    for x in samples:
        s0 = x + coeff * s1 - s2
        s2, s1 = s1, s0
    return math.sqrt(max(0.0, s1 * s1 + s2 * s2 - coeff * s1 * s2) / n)

def band_powers(samples, rate):
    res = {}
    step = max(1, len(samples) // 8)
    for label, lo, hi in BANDS:
        best = 0.0
        for i in range(0, max(1, len(samples) - step), step):
            chunk = samples[i:i + step]
            best = max(best, goertzel_power(chunk, rate, (lo + hi) / 2))
        res[label] = best / 32767 * 100
    return res

def write_sine_wav(path, freq, dur, rate=SAMPLE_RATE, amp=0.7):
    n = int(rate * dur)
    frames = bytearray()
    for i in range(n):
        v = int(32767 * amp * math.sin(2 * math.pi * freq * i / rate))
        frames += struct.pack("<h", v)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))

def write_sweep_wav(path, rate=SAMPLE_RATE, dur=SWEEP_DURATION):
    n = int(rate * dur)
    frames = bytearray()
    log_r = math.log(SWEEP_F1 / SWEEP_F0)
    for i in range(n):
        t = i / rate
        phase = 2 * math.pi * SWEEP_F0 * ((SWEEP_F1 / SWEEP_F0) ** (t / dur) - 1) / log_r
        v = int(32767 * 0.6 * math.sin(phase))
        frames += struct.pack("<h", v)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))

def measure_peak_during_tone(freq=1000.0, dur=0.8):
    """Воспроизводит тон и одновременно записывает микрофон.
    Возвращает пик в процентах или None."""
    tmp = tempfile.mkdtemp(prefix="soundcheck_tone_")
    player = None
    try:
        tone = os.path.join(tmp, "tone.wav")
        rec = os.path.join(tmp, "rec.wav")
        write_sine_wav(tone, freq, dur)
        player = subprocess.Popen(
            ["aplay", "-q", tone], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL)
        time.sleep(0.12)
        rc = arecord_wav(dur, rec)
        try:
            player.terminate()
            player.wait(timeout=1)
        except Exception:
            try:
                player.kill()
            except Exception:
                pass
        _, samples = read_wav_samples(rec, dur)
        if rc != 0 or not samples:
            return None
        return max(abs(s) for s in samples) / 32767 * 100
    finally:
        if player and player.poll() is None:
            try:
                player.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

def find_clip_threshold_bisect(max_iters=3):
    """Быстрый поиск порога клиппинга (за 3 шага) с последующим
    снижением на -8 дБ (коэффициент ~0.4) для чистого запаса."""
    low, high = 5, 50
    best_safe = 20
    clip_detected = False
    calib_limit = 80.0
    log = []

    for it in range(1, max_iters + 1):
        mid = 25 if it == 1 else (low + high) // 2
        if mid <= low or mid >= high:
            break
        set_mic_volume_pct(mid)
        time.sleep(0.1)

        peaks = []
        for _ in range(2):
            p = measure_peak_during_tone(freq=1000.0, dur=0.5)
            if p is not None:
                peaks.append(p)
        if not peaks:
            log.append((it, mid, None, None, "замер не удался"))
            break

        med = max(peaks)
        spread = max(peaks) - min(peaks)

        if med >= calib_limit:
            clip_detected = True
            act = f"перегруз ({med:.1f}% ≥ {calib_limit:.0f}%) → вниз [{low}..{mid}]"
            high = mid
        else:
            best_safe = mid
            act = f"чисто ({med:.1f}% < {calib_limit:.0f}%) → вверх [{mid}..{high}]"
            low = mid
        log.append((it, mid, med, spread, act))
        if high - low <= 2:
            break

    if not log or log[-1][2] is None:
        return None, False, log

    # Снижаем найденный порог на -3 дБ (10^(-3/20) ≈ 0.71), но не ниже 10%
    raw_threshold = high if clip_detected else best_safe
    target_vol = max(10, int(round(raw_threshold * 0.71)))
    set_mic_volume_pct(target_vol)
    return target_vol, clip_detected, log


def suggest_eq_from_bands(bands_dict):
    """Рассчитывает рекомендуемую коррекцию эквалайзера (в дБ) по результатам свипа.
    Опорная полоса — середина 250-1000 Гц (индекс 2 в BANDS)."""
    ref_label = BANDS[2][0]  # "250-1000 Гц (Середина / голос)"
    ref_val = bands_dict.get(ref_label, 0.0)
    if ref_val <= 0.1:
        return []

    eq_bands = [
        ("60–120 Гц",   BANDS[0][0], "Саб-бас (глубина)"),
        ("120–250 Гц",  BANDS[1][0], "Верхний бас / корпус"),
        ("250–1000 Гц", BANDS[2][0], "Середина (опорная)"),
        ("1–4 кГц",     BANDS[3][0], "Разборчивость / вокал"),
        ("4–8 кГц",     BANDS[4][0], "Высокие / воздух"),
    ]

    result = []
    for short_hz, full_label, desc in eq_bands:
        val = bands_dict.get(full_label, ref_val)
        if full_label == ref_label or val <= 0.05:
            gain_db = 0.0
        else:
            # Сколько нужно добавить/убавить, чтобы выровнять полосу к опорной середине
            raw_db = 20.0 * math.log10(ref_val / val)
            # Ограничиваем безопасным диапазоном [-6.0 .. +6.0] дБ и шагом 0.5 дБ
            clamped = max(-6.0, min(6.0, raw_db))
            gain_db = round(clamped * 2.0) / 2.0
            if abs(gain_db) < 1.0:
                gain_db = 0.0
        result.append({
            "freq": short_hz,
            "desc": desc,
            "measured": val,
            "gain_db": gain_db,
        })
    return result

def sweep_test():
    global last_sweep_report
    console.clear()
    if not has_tool("aplay") or not has_tool("arecord"):
        console.print("[red]Нужны aplay и arecord (пакет alsa-utils).[/red]")
        return

    env_sink = os.environ.get("SOUNDCHECK_TARGET_SINK", "").strip()
    cur_sink, _ = _get_default_nodes()
    saved_sink = env_sink or cur_sink
    if env_sink:
        _wait_and_set_sink(env_sink)

    denoise_was_on = is_denoise_enabled()
    paused_conf = VOICE_FILTER_CONF + ".paused"
    if denoise_was_on:
        console.print("[yellow]Шумодав временно приостановлен для точной калибровки железа…[/yellow]")
        os.replace(VOICE_FILTER_CONF, paused_conf)
        restart_pipewire_stack()
        wait_wp_ready()
        _wait_and_set_sink(saved_sink)
        prev_v = pop_denoise_prev_vol()
        if prev_v is not None:
            set_mic_volume_pct(prev_v)

    orig_spk = get_speaker_volume_pct()
    orig_mic = get_mic_volume_pct()
    orig_mic_str = f"{orig_mic}%" if orig_mic is not None else "не определён"
    orig_spk_str = f"{orig_spk}%" if orig_spk is not None else "не определён"

    console.print(Panel(
        f"Текущий уровень микрофона в системе: [bold cyan]{orig_mic_str}[/bold cyan]\n"
        f"Текущий уровень динамиков в системе: [bold cyan]{orig_spk_str}[/bold cyan]",
        title="Исходные параметры системы",
        border_style="cyan"
    ))

    input("Нажмите Enter для старта (тишина в комнате желательна)… ")

    final_mic = None
    set_speaker_volume_pct(SPEAKER_LEVEL)
    console.print(f"Динамики установлены на {SPEAKER_LEVEL}%. Поиск порога клиппинга микрофона "
                  f"(деление отрезка, макс. {BISECT_ITERS} итерации)…")
    try:
        mic_vol, clip_found, iters = find_clip_threshold_bisect()
        table = Table(title="Поиск границы клиппинга (бисекция по шкале)", box=box.ROUNDED)
        table.add_column("Итерация")
        table.add_column("Тест. уровень, %")
        table.add_column("Медиана пика, %")
        table.add_column("Разброс, %")
        table.add_column("Решение")
        for it, vol, med, spr, act in iters:
            table.add_row(
                str(it),
                str(vol),
                "—" if med is None else f"{med:.1f}",
                "—" if spr is None else f"{spr:.1f}",
                act,
            )
        console.print(table)
        if mic_vol is None:
            console.print("[red]Уровень микрофона измерить не удалось — тест прерван.[/red]")
            return

        final_mic = mic_vol
        console.print(
            f"[bold green]Калибровка завершена. С учётом запаса -3 дБ установлен рабочий уровень: {mic_vol}%[/bold green]"
        )

        tmp = tempfile.mkdtemp(prefix="soundcheck_sweep_")
        runs = []
        try:
            for run in range(1, MAX_SWEEP_RUNS + 1):
                sil = os.path.join(tmp, f"sil{run}.wav")
                console.print(f"Предзапись тишины {SILENCE_SEC} с (прогон {run}, микрофон {mic_vol}%)…")
                arecord_wav(SILENCE_SEC, sil)
                _, sil_samples = read_wav_samples(sil, SILENCE_SEC)
                noise = (max(abs(s) for s in sil_samples) / 32767 * 100
                         if sil_samples else 0.0)

                sweep = os.path.join(tmp, f"sweep{run}.wav")
                rec = os.path.join(tmp, f"rec{run}.wav")
                write_sweep_wav(sweep)
                console.print(f"Воспроизведение свипа {SWEEP_F0:.0f}–{SWEEP_F1:.0f} Гц (прогон {run})…")
                player = subprocess.Popen(["aplay", "-q", sweep],
                                          stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL)
                time.sleep(0.15)
                arecord_wav(SWEEP_DURATION, rec)
                try:
                    player.terminate()
                    player.wait(timeout=1)
                except Exception:
                    try:
                        player.kill()
                    except Exception:
                        pass
                _, samples = read_wav_samples(rec, SWEEP_DURATION)
                if not samples:
                    console.print("[red]Запись свипа не удалась.[/red]")
                    break

                bp = band_powers(samples, SAMPLE_RATE)
                low = bp[BANDS[1][0]]
                mid = bp[BANDS[2][0]]
                ratio = (low / mid) if mid > 0 else 0.0
                peak = max(abs(s) for s in samples) / 32767 * 100
                rattle = ratio > RATTLE_RATIO
                clipped_sweep = peak >= CLIP_LEVEL

                runs.append({"run": run, "peak": peak, "noise": noise,
                             "bands": bp, "ratio": ratio, "rattle": rattle,
                             "mic": mic_vol, "clip_threshold": mic_vol})
                console.print(f"Прогон {run}: пик {peak:.1f}%, шум {noise:.1f}%, "
                              f"низ/середина {ratio:.2f}"
                              + ("  [red]КЛИППИНГ[/red]" if clipped_sweep else "")
                              + ("  [red]ДРЕБЕЗГ[/red]" if rattle else ""))

                if rattle:
                    console.print(f"[yellow]Обнаружена граница дребезга корпуса "
                                  f"(низ/середина > {RATTLE_RATIO:.1f}).[/yellow]")
                    break

                if clipped_sweep and run < MAX_SWEEP_RUNS:
                    mic_vol = max(5, int(round(mic_vol * 0.75)))
                    console.print(f"[yellow]На свипе обнаружен перегруз (пик {peak:.1f}%) — снижаем микрофон до {mic_vol}% и повторяем…[/yellow]")
                    set_mic_volume_pct(mic_vol)
                    time.sleep(0.4)
                    continue

                if not clipped_sweep:
                    break
        finally:
            if runs:
                final_mic = runs[-1]["mic"]
            shutil.rmtree(tmp, ignore_errors=True)

        if runs:
            last_sweep_report = runs
            t = Table(title="Разбор свипа по полосам (последний прогон)",
                      box=box.ROUNDED)
            t.add_column("Полоса")
            t.add_column("Уровень, %")
            for label, val in runs[-1]["bands"].items():
                t.add_row(label, f"{val:.1f}")
            console.print(t)
            if not runs[-1]["rattle"]:
                console.print("[green]Дребезг не обнаружен во всех прогонах.[/green]")

            eq_rec = suggest_eq_from_bands(runs[-1]["bands"])
            if eq_rec:
                runs[-1]["recommended_eq"] = eq_rec
                eq_table = Table(
                    title="Рекомендуемая эквализация",
                    box=box.ROUNDED
                )
                eq_table.add_column("Полоса", style="bold cyan")
                eq_table.add_column("Назначение")
                eq_table.add_column("Поправка, дБ", justify="right")
                eq_table.add_column("Комментарий")

                for item in eq_rec:
                    g = item["gain_db"]
                    if g > 0:
                        g_str = f"[bold green]+{g:.1f} дБ[/bold green]"
                        note = "компенсация провала"
                    elif g < 0:
                        g_str = f"[bold yellow]{g:.1f} дБ[/bold yellow]"
                        note = "подавление резонанса/пика"
                    else:
                        g_str = "[dim]0.0 дБ[/dim]"
                        note = "в норме"
                    eq_table.add_row(item["freq"], item["desc"], g_str, note)

                console.print(eq_table)

        if orig_spk is not None:
            set_speaker_volume_pct(orig_spk)
        if final_mic is not None:
            set_mic_volume_pct(final_mic)
            actual_after = get_mic_volume_pct()
            actual_str = f"{actual_after}%" if actual_after is not None else f"{final_mic}%"
            console.print(Panel(
                f"Исходный уровень микрофона: [yellow]{orig_mic_str}[/yellow]\n"
                f"Полученный оптимальный уровень (-3 дБ): [bold green]{actual_str}[/bold green] (применён в системе)\n"
                f"Громкость динамиков восстановлена: [dim]{orig_spk_str}[/dim]",
                title="Итоги настройки микрофона",
                border_style="green"
            ))

    except KeyboardInterrupt:
        if orig_spk is not None:
            set_speaker_volume_pct(orig_spk)
        if orig_mic is not None:
            set_mic_volume_pct(orig_mic)
        console.print(f"[yellow]Тест прерван. Исходный уровень микрофона ({orig_mic_str}) восстановлен.[/yellow]")
    finally:
        if denoise_was_on and os.path.isfile(paused_conf):
            cur_hw_mic = get_mic_volume_pct()
            os.replace(paused_conf, VOICE_FILTER_CONF)
            save_denoise_prev_vol(cur_hw_mic if cur_hw_mic is not None else orig_mic)
            restart_pipewire_stack()
            wait_wp_ready()
            _wait_and_set_sink(saved_sink)
            if has_tool("pactl"):
                run_cmd_full(["pactl", "set-default-source", "Clean_Mic_Source"])
            set_mic_volume_pct(100)
            console.print("[cyan]Шумодав автоматически включён обратно.[/cyan]")


# === ШУМОДАВ ===

def get_pipewire_version():
    """Возвращает кортеж версии PipeWire (major, minor, patch) или (0, 0, 0)."""
    out = run_cmd(["pipewire", "--version"])
    m = re.search(r"libpipewire\s+(\d+)\.(\d+)\.(\d+)", out)
    if not m:
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    if m:
        return tuple(int(x) for x in m.groups())
    return (0, 0, 0)

def _read_os_release():
    try:
        with open("/etc/os-release", "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except Exception:
        return ""

def denoise_pkg_candidates():
    """Возвращает рекомендуемые имена пакетов шумодава по дистрибутиву."""
    os_rel = _read_os_release().lower()
    if "alt" in os_rel:
        return ["ladspa-deepfilternet-plugins", "ladspa-noise-suppression-for-voice"]
    if has_tool("pacman"):
        return ["deepfilternet", "noise-suppression-for-voice"]
    if has_tool("dnf"):
        return ["ladspa-realtime-noise-suppression-plugin"]
    return ["noise-suppression-for-voice"]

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


def find_ladspa_plugins():
    search_dirs = [
        os.path.expanduser("~/.local/lib/ladspa"),
        "/usr/lib64/ladspa", "/usr/lib/ladspa",
        "/usr/local/lib64/ladspa", "/usr/local/lib/ladspa"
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


def download_rnnoise_user_ladspa():
    """Скачивает готовый librnnoise_ladspa.so в ~/.local/lib/ladspa без прав root."""
    if not has_tool("curl") and not has_tool("wget"):
        return False
    target_dir = os.path.expanduser("~/.local/lib/ladspa")
    os.makedirs(target_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="soundcheck_rnnoise_")
    url = "https://github.com/werman/noise-suppression-for-voice/releases/download/v1.22/linux-rnnoise.zip"
    zip_path = os.path.join(tmp, "rnnoise.zip")
    try:
        dl_argv = (
            ["curl", "-fsSL", url, "-o", zip_path]
            if has_tool("curl")
            else ["wget", "-q", url, "-O", zip_path]
        )
        if subprocess.run(dl_argv, shell=False, timeout=25).returncode != 0:
            return False
        import zipfile
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.namelist():
                if member.endswith("librnnoise_ladspa.so"):
                    out_so = os.path.join(target_dir, "librnnoise_ladspa.so")
                    with zf.open(member) as src, open(out_so, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(out_so, 0o644)
                    return True
        return False
    except Exception:
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def toggle_denoise():
    console.clear()
    if is_denoise_enabled():
        make_backup([VOICE_FILTER_CONF], "отключение шумодава")
        os.remove(VOICE_FILTER_CONF)
        restart_pipewire_stack()
        wait_wp_ready()

        prev_vol = pop_denoise_prev_vol()
        if prev_vol is not None:
            set_mic_volume_pct(prev_vol)
            vol_msg = f"Громкость физического микрофона восстановлена: [cyan]{prev_vol}%[/cyan]."
        else:
            vol_msg = "Уровень микрофона оставлен без изменений."

        console.print(Panel(
            "[bold yellow]Шумоподавление (Clean Mic) отключено.[/bold yellow]\n"
            "Конфиг [cyan]99-voice-filter.conf[/cyan] удалён, активен стандартный микрофон.\n"
            f"{vol_msg}",
            border_style="yellow"))
        return

    # Запоминаем текущий уровень физического микрофона до активации Clean Mic
    orig_mic_vol = get_mic_volume_pct()

    plugins = find_ladspa_plugins()
    cpu_cat = get_cpu_category()

    if not plugins["deepfilter"] and not plugins["rnnoise"]:
        console.print("[yellow]Нейросетевые LADSPA-плагины (DeepFilterNet / RNNoise) "
                      "не найдены в системе.[/yellow]")
        pkgs = denoise_pkg_candidates()
        if cpu_cat == "ULV" and len(pkgs) > 1:
            pkgs = list(reversed(pkgs))
        pkg_str = " ".join(pkgs)
        cmd = distro_pkg_cmd(pkgs)

        if cmd:
            ch = read_single_key(
                f"Установить [cyan]{pkg_str}[/cyan] через {privilege_label()}? \\[y/n]: ",
                allowed={"y", "н", "n", "т", "\r", "\n"}
            )
            if ch in ("y", "н"):
                run_root(cmd)
                plugins = find_ladspa_plugins()

        if not plugins["deepfilter"] and not plugins["rnnoise"]:
            ch_dl = read_single_key(
                "Пакет не найден в репозитории. Загрузить готовый RNNoise в ~/.local/lib/ladspa? \\[y/n]: ",
                allowed={"y", "н", "n", "т", "\r", "\n"}
            )
            if ch_dl in ("y", "н"):
                console.print("[cyan]Загрузка готового плагина RNNoise…[/cyan]")
                if download_rnnoise_user_ladspa():
                    plugins = find_ladspa_plugins()
                    console.print("[green]Плагин RNNoise успешно загружен в ~/.local/lib/ladspa.[/green]")
                else:
                    console.print("[yellow]Не удалось загрузить плагин автоматически — будет использован встроенный EQ.[/yellow]")

    os.makedirs(os.path.dirname(VOICE_FILTER_CONF), exist_ok=True)
    pw_ver = get_pipewire_version()
    use_short_plugin_name = pw_ver >= (1, 6, 3)

    if cpu_cat == "ULV":
        selected = "rnnoise" if plugins["rnnoise"] else ("deepfilter" if plugins["deepfilter"] else "eq")
    else:
        selected = "deepfilter" if plugins["deepfilter"] else ("rnnoise" if plugins["rnnoise"] else "eq")

    if selected == "deepfilter":
        engine_name = "DeepFilterNet"
        p_path = plugins["deepfilter"]
        is_user_local = p_path.startswith(os.path.expanduser("~/.local"))
        plugin_ref = "libdeep_filter_ladspa" if (use_short_plugin_name and not is_user_local) else p_path
        plugin_node = ('{ type = ladspa name = DeepFilterNet plugin = '
                       f'{plugin_ref} label = deep_filter_mono '
                       'control = { "Attenuation Limit (dB)" = 80.0 '
                       '"Post Filter Beta" = 0.02 } }')
        in_port, out_port, hp_freq = "Audio In", "Audio Out", "120.0"
    elif selected == "rnnoise":
        engine_name = "RNNoise"
        p_path = plugins["rnnoise"]
        is_user_local = p_path.startswith(os.path.expanduser("~/.local"))
        plugin_ref = "librnnoise_ladspa" if (use_short_plugin_name and not is_user_local) else p_path
        plugin_node = ('{ type = ladspa name = RNNoise plugin = '
                       f'{plugin_ref} label = noise_suppressor_mono '
                       'control = { "VAD Threshold (%)" = 85.0 } }')
        in_port, out_port, hp_freq = "Input", "Output", "120.0"
    else:
        engine_name = "Builtin EQ"
        plugin_node = ('{ type = builtin name = "Builtin EQ" label = bq_lowpass '
                       'control = { "Freq" = 7500.0 "Q" = 0.7 } }')
        in_port, out_port, hp_freq = "In", "Out", "130.0"

    conf = f"""context.modules = [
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
                    {{ output = "hp_filter:Out" input = "{engine_name}:{in_port}" }}
                ]
                inputs  = [ "hp_filter:In" ]
                outputs = [ "{engine_name}:{out_port}" ]
            }}
            capture.props = {{
                node.name      = "capture.voice_filter_in"
                node.passive   = true
                audio.rate     = 48000
                audio.channels = 1
                audio.position = [ MONO ]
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
                audio.position     = [ MONO ]
            }}
        }}
    }}
]
"""
    bk = make_backup([VOICE_FILTER_CONF] if os.path.isfile(VOICE_FILTER_CONF) else [],
                     "включение шумодава")
    with open(VOICE_FILTER_CONF, "w", encoding="utf-8") as f:
        f.write(conf)
    register_created(bk, VOICE_FILTER_CONF)

    # Сохраняем исходный уровень перед перезапуском стека
    save_denoise_prev_vol(orig_mic_vol)

    restart_pipewire_stack()
    wait_wp_ready()

    # Явно переключаем источник по умолчанию на Clean_Mic_Source и ставим 100%
    if has_tool("pactl"):
        run_cmd(["pactl", "set-default-source", "Clean_Mic_Source"])
    set_mic_volume_pct(100)

    saved_str = f"{orig_mic_vol}%" if orig_mic_vol is not None else "не определён"
    console.print(Panel(
        f"[bold green]Шумоподавление активировано ({engine_name}, CPU: {cpu_cat}).[/bold green]\n"
        f"Активный микрофон: [cyan]Clean Mic ({engine_name})[/cyan] установлен на [bold cyan]100%[/bold cyan]\n"
        f"Исходный уровень физического входа ([yellow]{saved_str}[/yellow]) сохранён и вернётся при отключении.",
        border_style="green"))


# === ОТЧЁТ ===
def build_report():
    hw = check_hardware()
    alsa = check_alsa()
    pw = check_pipewire()
    kde = check_kde_levels()
    rate, quantum = get_pw_settings()
    _, data = scan_native_rates()
    report = {
        "timestamp": datetime.now().isoformat(),
        "system": {
            "os": next((l.split("=", 1)[1].strip('"') for l in _read_os_release().splitlines() if l.startswith("PRETTY_NAME=")), ""),
            "kernel": run_cmd(["uname", "-r"]),
            "cpu_class": get_cpu_category(),
            "denoise_enabled": is_denoise_enabled(),
        },
        "diagnostic_chain": {
            "1_hardware": {"status": hw[0], "info": hw[1], "issues": hw[2]},
            "2_alsa_kernel": {"status": alsa[0], "info": alsa[1], "issues": alsa[2]},
            "3_pipewire_wp": {"status": pw[0], "info": pw[1], "issues": pw[2]},
            "4_kde_levels": {"status": kde[0], "info": kde[1], "issues": kde[2]},
        },
        "buffer": {"rate": rate, "quantum": quantum,
                   "latency_ms": round(quantum / rate * 1000, 1),
                   "source": config_source_label()},
        "native_rates": data,
        "profile": load_current_profile(),
        "collisions": collect_collisions(),
        "last_sweep": last_sweep_report,
    }
    return report

def export_report():
    report = build_report()
    os.makedirs(REPORT_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jpath = os.path.join(REPORT_DIR, f"soundcheck_{ts}.json")
    with open(jpath, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    tpath = os.path.join(REPORT_DIR, f"soundcheck_{ts}.txt")
    with open(tpath, "w", encoding="utf-8") as f:
        f.write(f"Отчёт soundcheck — {report['timestamp']}\n")
        f.write("=" * 60 + "\n\n")
        s = report["system"]
        f.write(f"ОС: {s['os']}  ядро: {s['kernel']}  "
                f"класс CPU: {s['cpu_class']}\n")
        for key, val in report["diagnostic_chain"].items():
            f.write(f"\n[{key}] {val['status']}\n")
            for i in val["info"]:
                f.write(f"  - {i}\n")
            for i in val["issues"]:
                f.write(f"  ! {i}\n")
        b = report["buffer"]
        f.write(f"\nБуфер: rate {b['rate']} Гц, quantum {b['quantum']}, "
                f"задержка {b['latency_ms']} мс, источник: {b['source']}\n")
        f.write(f"Профиль: {report['profile'] or 'не выбран'}\n")
        f.write(f"\nКоллизии: {len(report['collisions'])}\n")
        for c in report["collisions"]:
            f.write(f"  [{c['level'].upper()}] {c['type']}: {c['details']}\n")
            if c.get("all_files"):
                f.write(f"    Файлы: {', '.join(c['all_files'])}\n")
        if report["last_sweep"]:
            f.write("\nПоследний sweep-тест:\n")
            for r in report["last_sweep"]:
                f.write(f"  прогон {r['run']}: микрофон {r.get('mic')}%, "
                        f"пик {r['peak']:.1f}%, шум {r['noise']:.1f}%, "
                        f"низ/сер {r['ratio']:.2f}, "
                        f"дребезг: {'да' if r['rattle'] else 'нет'}\n")
                if r.get("recommended_eq"):
                    eq_line = ", ".join(
                        f"{e['freq']} {e['gain_db']:+.1f} дБ" for e in r["recommended_eq"]
                    )
                    f.write(f"    Рекомендуемый EQ: {eq_line}\n")
    console.print(f"[green]Отчёт сохранён:[/green] {jpath}")
    console.print(f"[green]                [/green] {tpath}")
    return jpath, tpath

# === ДАШБОРД ===
def render_dashboard():
    hw = check_hardware(); alsa = check_alsa(); pw = check_pipewire(); kde = check_kde_levels()
    cols = collect_collisions()
    rate, quantum = get_pw_settings()
    latency = quantum / rate * 1000
    src = config_source_label()
    profile = load_current_profile()
    cat = get_cpu_category()
    rate_native, _ = rate_is_native(rate)

    def st(s):
        if s == "OK": return "[bold green]OK[/bold green]"
        if s == "WARN": return "[bold yellow]WARN[/bold yellow]"
        return f"[bold red]{s}[/bold red]"
    red = sum(1 for c in cols if c["level"] == "red")
    yel = sum(1 for c in cols if c["level"] == "yellow")

    t = Table(title="Soundcheck — дашборд звуковой цепочки", box=box.DOUBLE)
    t.add_column("№", style="bold cyan", width=4)
    t.add_column("Этап")
    t.add_column("Статус")
    t.add_column("Детали", overflow="fold")
    t.add_row("1", "Аппаратура", st(hw[0]), "; ".join(hw[1][:2]))
    t.add_row("2", "ALSA", st(alsa[0]), "; ".join(alsa[1][:2]))
    t.add_row("3", "PipeWire/WP", st(pw[0]), "; ".join(pw[1][:1]))
    t.add_row("4", "KDE/Уровни", st(kde[0]), "; ".join(kde[1][:1]))
    if red:
        t.add_row("5", "Коллизии конфигов", "[bold red]КОНФЛИКТ[/bold red]",
                  f"красных: {red}, жёлтых: {yel}")
    elif yel:
        t.add_row("5", "Коллизии конфигов", "[bold yellow]WARN[/bold yellow]",
                  f"жёлтых (без влияния на звук): {yel}")
    else:
        t.add_row("5", "Коллизии конфигов", st("OK"), "коллизий нет")
    nat = "[green]аппаратная[/green]" if rate_native else "[yellow]ресемплинг CPU[/yellow]"
    t.add_row("6", "Буфер/задержка", st("OK"),
              f"quantum {quantum} @ {rate} Гц → {latency:.1f} мс; "
              f"источник: {src}; частота {nat}")
    if profile:
        t.add_row("7", "Профиль", "[bold green]выбран[/bold green]", profile)
    else:
        avail_names = ", ".join(n for n, q, d, mc in PROFILES
                                if profile_available(mc))
        t.add_row("7", "Профиль", "[dim]не выбран[/dim]",
                  f"доступно для {cat}: {avail_names or 'нет'}")
    t.add_row("8", "Шумодав", "—", get_denoise_status_label())
    t.add_row("9", "Sweep-тест", "—", f"порог клиппинга (бисекция, {BISECT_ITERS} шага)")
    t.add_row("10", "Бэкапы", "—", f"{len(list_backups())} снапшотов")
    t.add_row("11", "Быстрый фикс", "—", "энерго/Boost/буфер/частота")
    t.add_row("12", "Отчёт", "—", "JSON + текст")
    console.print(t)

    console.print("\n[bold]Рекомендации:[/bold]")
    recs = []
    if red:
        recs.append(f"[red]• Конфликтов конфигов: {red} — пункт [5].[/red]")
    elif yel:
        recs.append(f"[yellow]• Системных наложений без влияния на звук: {yel} — "
                    f"пункт [5] (жёлтые).[/yellow]")
    if cat == "ULV":
        recs.append("[yellow]• CPU слабый — выберите профиль econom или balanced — пункт [7].[/yellow]")
    if not is_denoise_enabled():
        recs.append("[yellow]• Шумодав не активирован — рекомендуется для видеосвязи — пункт [8].[/yellow]")
    if not rate_native:
        recs.append(f"[yellow]• Частота {rate} Гц не аппаратная — есть ресемплинг процессором; "
                    f"смотрите пункт [11] или [1].[/yellow]")
    for r in recs:
        console.print(r)

MENU = (
    "\n[bold cyan] 1[/bold cyan] Дашборд   [bold cyan] 5[/bold cyan] Коллизии   "
    "[bold cyan] 9[/bold cyan] Sweep-тест  [bold cyan]12[/bold cyan] Отчёт\n"
    "[bold cyan] 2[/bold cyan] VU-метр   [bold cyan] 6[/bold cyan] Буфер      "
    "[bold cyan]10[/bold cyan] Бэкапы     [bold cyan] 0[/bold cyan] Выход\n"
    "[bold cyan] 3[/bold cyan] PipeWire  [bold cyan] 7[/bold cyan] Профили\n"
    "[bold cyan] 4[/bold cyan] KDE       [bold cyan] 8[/bold cyan] Шумодав\n"
    "[bold cyan]11[/bold cyan] Быстрый фикс\n"
    "Выбор: ")

def details_view(n):
    console.clear()
    if n == 1:
        hw = check_hardware()
        console.print(Panel("\n".join(hw[1]) or "—", title="Аппаратура"))
    elif n == 2:
        alsa = check_alsa()
        console.print(Panel("\n".join(alsa[1]) or "—", title="ALSA"))
    elif n == 3:
        rate, quantum = get_pw_settings()
        lat = quantum / rate * 1000
        console.print(Panel(
            f"PipeWire/WP: {'работает' if has_tool('wpctl') else 'не найден'}\n"
            f"Частота: {rate} Гц ({rate_is_native(rate)[1]})\n"
            f"Quantum: {quantum}\nЗадержка буфера: {lat:.1f} мс\n"
            f"Источник конфига: {config_source_label()}",
            title="PipeWire/WirePlumber"))
    elif n == 4:
        kde = check_kde_levels()
        console.print(Panel("\n".join(kde[1]) or "—", title="KDE/Уровни"))
    elif n == 6:
        rate, quantum = get_pw_settings()
        lat = quantum / rate * 1000
        console.print(Panel(
            f"Quantum: {quantum}\nЧастота: {rate} Гц ({rate_is_native(rate)[1]})\n"
            f"Задержка буфера: {lat:.1f} мс\n"
            f"Источник конфига: {config_source_label()}",
            title="Буфер и задержка"))
        ch = read_single_key("Задать значение quantum вручную? \\[y/n]: ",
                             allowed={"y", "н", "n", "т", "\r", "\n"})
        if ch in ("y", "н"):
            val_str = read_line_choice(
                "Введите новое значение quantum (32..8192, напр. 256, 512, 1024, 2048): ")
            if val_str.isdigit():
                new_q = int(val_str)
                if 32 <= new_q <= 8192:
                    apply_profile(f"custom-{new_q}", new_q)
                else:
                    console.print("[red]Значение должно быть в диапазоне от 32 до 8192.[/red]")
            elif val_str:
                console.print("[red]Некорректное число — изменение отменено.[/red]")
def show_collisions():
    cols = collect_collisions()
    user_confs = list_user_confs()
    if not cols:
        console.print("[green]Коллизий конфигов не обнаружено.[/green]")
        if user_confs:
            console.print(f"[dim]Активных пользовательских конфигов: {len(user_confs)}[/dim]")
            ch = read_single_key(
                "Очистить папку пользователя \\[c], быстрый принудительный сброс \\[f], отмена \\[n]: ",
                allowed={"c", "с", "f", "а", "n", "т", "\r", "\n"}
            )
            if ch in ("c", "с"):
                clean_user_confs_flow(force=False)
            elif ch in ("f", "а"):
                clean_user_confs_flow(force=True)
        return
    t = Table(title="Коллизии конфигов", box=box.ROUNDED)
    t.add_column("Уровень", width=8)
    t.add_column("Тип", width=12)
    t.add_column("Детали", overflow="fold")
    t.add_column("Файлы", overflow="fold")
    t.add_column("Рекомендация", overflow="fold")
    for c in cols:
        lvl = ("[bold red]КРАСНЫЙ[/bold red]" if c["level"] == "red"
               else "[bold yellow]ЖЁЛТЫЙ[/bold yellow]")
        files_str = "\n".join(c.get("all_files") or c.get("files") or ["—"])
        t.add_row(lvl, c["type"], c["details"], files_str, c["recommendation"])
    console.print(t)
    console.print("[dim]Красный — влияет на функционал. Жёлтый — системное наложение "
                  "без влияния на звук.[/dim]")

    red_fixable = any(c["level"] == "red" and c["fix"] for c in cols)

    if red_fixable:
        ch = read_single_key(
            "Исправить красные \\[y], очистить конфиги \\[c], быстрый сброс \\[f], отмена \\[n]: ",
            allowed={"y", "н", "c", "с", "f", "а", "n", "т", "\r", "\n"}
        )
        if ch in ("y", "н"):
            fix_collisions(cols)
        elif ch in ("c", "с"):
            clean_user_confs_flow(force=False)
        elif ch in ("f", "а"):
            clean_user_confs_flow(force=True)
    elif user_confs:
        ch = read_single_key(
            "Очистить конфиги пользователя \\[c], быстрый принудительный сброс \\[f], отмена \\[n]: ",
            allowed={"c", "с", "f", "а", "n", "т", "\r", "\n"}
        )
        if ch in ("c", "с"):
            clean_user_confs_flow(force=False)
        elif ch in ("f", "а"):
            clean_user_confs_flow(force=True)
    else:
        console.print("[dim]Жёлтые наложения исправления не требуют.[/dim]")


def wait_action(prompt_text=None):
    if prompt_text is None:
        prompt_text = ("\n[bold cyan][m / Enter][/bold cyan] На главный экран  |  "
                       "[bold cyan][q][/bold cyan] Выход: ")
    ch = read_single_key(prompt_text,
                         allowed={"m", "ь", "q", "й", "\r", "\n"})
    if ch in ("q", "й"):
        sys.exit(0)
    if ch in ("m", "ь", "\r", "\n"):
        console.clear()
        render_dashboard()

def main_loop():
    console.clear()
    render_dashboard()
    while True:
        ch = read_line_choice(MENU).lower()
        if ch in ("0", "q", "й", "quit", "выход"):
            sys.exit(0)
        if ch == "1":
            console.clear(); render_dashboard()
        elif ch == "2":
            vu_meter()
        elif ch == "3":
            details_view(3)
        elif ch == "4":
            details_view(4)
        elif ch == "5":
            console.clear(); show_collisions()
        elif ch == "6":
            details_view(6)
        elif ch == "7":
            select_profile()
        elif ch == "8":
            toggle_denoise()
        elif ch == "9":
            sweep_test()
        elif ch == "10":
            rollback_flow()
        elif ch == "11":
            quick_fix()
        elif ch == "12":
            export_report()
        elif ch in ("m", "ь"):
            console.clear(); render_dashboard()
        if ch not in ("1", "m"):
            wait_action()

# === CLI И ЗАПУСК ===
def _script_description():
    try:
        with open(__file__, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                s = line.strip()
                if s.startswith("#") and "—" in s:
                    return s.lstrip("# ").strip()
    except Exception:
        pass
    return "Диагностика и настройка звука Linux"

def main():
    parser = argparse.ArgumentParser(description=_script_description())
    parser.add_argument("--check", action="store_true", help="Дашборд без меню")
    parser.add_argument("--live", action="store_true", help="VU-метр")
    parser.add_argument("--fix", action="store_true", help="Быстрый фикс")
    parser.add_argument("--sweep", action="store_true", help="Sweep-тест")
    parser.add_argument("--collisions", action="store_true", help="Коллизии конфигов")
    parser.add_argument("--profiles", metavar="NAME", help="Применить профиль")
    parser.add_argument("--rollback", metavar="N", type=int, help="Откатить снапшот N")
    parser.add_argument("--report", action="store_true", help="Отчёт")
    parser.add_argument("--denoise", action="store_true", help="Шумодав вкл/выкл")
    parser.add_argument("--reset", action="store_true", help="Принудительный сброс конфигов пользователя (с бэкапом)")
    args = parser.parse_args()
    if args.check:
        render_dashboard()
        return
    if args.live:
        vu_meter(); return
    if args.fix:
        quick_fix(); return
    if args.sweep:
        sweep_test(); return
    if args.collisions:
        show_collisions(); return
    if args.profiles:
        found = [p for p in PROFILES if p[0] == args.profiles]
        if not found:
            console.print(f"[red]Профиль {args.profiles} не найден.[/red]"); return
        name, q, _, minc = found[0]
        if not profile_available(minc):
            console.print(f"[red]Профиль {name} недоступен для этого CPU.[/red]"); return
        apply_profile(name, q); return
    if args.rollback is not None:
        snaps = list_backups()
        if 1 <= args.rollback <= len(snaps):
            snap, man = snaps[args.rollback - 1]
            restored = deleted = 0
            for ent in man["entries"]:
                p, existed, bak = ent["path"], ent["existed"], ent.get("backup")
                if existed and bak and os.path.isfile(bak):
                    shutil.copy2(bak, p); restored += 1
                elif not existed and os.path.isfile(p):
                    os.remove(p); deleted += 1
            restart_pipewire_stack()
            console.print(f"[green]Откат: восстановлено {restored}, удалено {deleted}.[/green]")
        else:
            console.print("[red]Снапшот не найден.[/red]")
        return
    if args.report:
        export_report(); return
    if args.denoise:
        toggle_denoise(); return
    if args.reset:
        clean_user_confs_flow(force=True); return
    main_loop()

if __name__ == "__main__":
    main()
