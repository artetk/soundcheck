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
import http.server
import socket
import urllib.request
from datetime import datetime

def _os_release_text():
    """Содержимое /etc/os-release (кэшируется)."""
    global _OS_RELEASE_CACHE
    if _OS_RELEASE_CACHE is None:
        try:
            with open("/etc/os-release", "r", encoding="utf-8", errors="ignore") as f:
                _OS_RELEASE_CACHE = f.read().lower()
        except Exception:
            _OS_RELEASE_CACHE = ""
    return _OS_RELEASE_CACHE

_OS_RELEASE_CACHE = None

def _is_alt_linux():
    """ALT Linux / Альт: apt-get есть, но пакеты RPM (нет dpkg-query)."""
    rel = _os_release_text()
    if "alt" in rel:
        return True
    return bool(shutil.which("apt-get") and not shutil.which("dpkg-query")
                and shutil.which("rpm"))

def py_pkg_names(need_gui=False):
    """Имена пакетов Python по дистрибутиву (rich; tkinter при need_gui).

    Возвращает dict: {"rich": "...", "tkinter": "..."} — пустые строки, если
    пакет не применим. Учтены Debian/Ubuntu, ALT Linux (rpm+apt:
    python3-module-rich / python3-modules-tkinter), Fedora/RHEL, openSUSE,
    Arch и ALT p10 (python3-module-rich).
    """
    which = shutil.which
    if which("pacman"):
        rich, tk = "python-rich", "tk"
    elif _is_alt_linux():
        rich, tk = "python3-module-rich", "python3-modules-tkinter"
    elif which("dnf"):
        rich, tk = "python3-rich", "python3-tkinter"
    elif which("zypper"):
        rich, tk = "python3-rich", "python3-tk"
    else:  # deb-based (apt-get + dpkg-query) или неизвестный
        rich, tk = "python3-rich", "python3-tk"
    return {"rich": rich, "tkinter": tk if need_gui else ""}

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

FIRST_RUN_TK_MARKER = os.path.expanduser(
    "~/.local/share/soundcheck/tkinter_first_run_checked")


def _mark_first_run_tk_checked():
    try:
        os.makedirs(os.path.dirname(FIRST_RUN_TK_MARKER), exist_ok=True)
        with open(FIRST_RUN_TK_MARKER, "w", encoding="utf-8") as f:
            f.write("tkinter checked\n")
    except OSError:
        pass


def ensure_dependencies(need_gui=False):
    missing = []
    py_pkgs = py_pkg_names(need_gui=True)
    try:
        import rich  # noqa: F401
    except ImportError:
        missing.append(py_pkgs["rich"])
    if not all(shutil.which(t) for t in ("aplay", "arecord", "amixer")):
        missing.append("alsa-utils")
    # На первом запуске проверяем tkinter даже в TUI, чтобы GUI потом
    # сразу работал без отдельной ручной установки пакета.
    first_tk_check = not os.path.exists(FIRST_RUN_TK_MARKER)
    if need_gui or first_tk_check:
        try:
            import tkinter  # noqa: F401
        except ImportError:
            missing.append(py_pkgs["tkinter"])
    if not missing:
        _mark_first_run_tk_checked()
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
    ok = _run_as_root(cmd)
    if ok and (need_gui or first_tk_check):
        try:
            import tkinter  # noqa: F401
        except ImportError:
            print(f"Пакет tkinter установлен, но модуль не импортируется. "
                  f"Проверьте пакет: {py_pkgs['tkinter']}")
            return False
    if ok:
        _mark_first_run_tk_checked()
    return ok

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
    print(f"  Debian/Ubuntu:      sudo apt-get install {py_pkg_names()['rich']}")
    print(f"  ALT Linux:          sudo apt-get install python3-module-rich  (или pip install rich)")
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
# Целевой пик для калибровки: -6 dBFS (≈50% шкалы). Раньше порог был 80%
# (≈ -1.9 dBFS) — слишком близко к клиппингу, поэтому запас был мал.
CALIB_TARGET_DBFS = -6.0

BASE_DIR = os.path.expanduser("~/.local/share/soundcheck")
BACKUP_DIR = os.path.join(BASE_DIR, "backups")
REPORT_DIR = os.path.expanduser("~")
PROFILE_STATE = os.path.join(BASE_DIR, "profile.json")
VOICE_FILTER_CONF = os.path.expanduser(
    "~/.config/pipewire/pipewire.conf.d/99-voice-filter.conf")
# Пресет filter-chain (компрессор + лимитер + EQ), пишется автоматически
# по результатам sweep-теста. PipeWire 1.6.12 не имеет ffmpeg-плагина, поэтому
# собираем цепочку из LADSPA-плагинов (ZamComp + ZaMaximX2) и builtin bq_*.
MIC_CHAIN_CONF = os.path.expanduser(
    "~/.config/pipewire/filter-chain.conf.d/98-soundcheck-mic-chain.conf")
MAX_BACKUPS = 20

# === АВТОУСИЛЕНИЕ / НОРМАЛИЗАЦИЯ ВЫВОДА (горячая клавиша + браузерный мост) ===
AUTO_GAIN_STATE = os.path.join(BASE_DIR, "autogain.json")
AUTO_GAIN_TARGET_PEAK = 60.0
AUTO_GAIN_MAX_BOOST_PCT = 150
BRIDGE_DIR = os.path.join(BASE_DIR, "bridge")
BRIDGE_INBOX = os.path.join(BRIDGE_DIR, "inbox")
BRIDGE_OUTBOX = os.path.join(BRIDGE_DIR, "outbox")
BRIDGE_HTTP_HOST = "127.0.0.1"
BRIDGE_HTTP_PORT = int(os.environ.get("SOUNDCHECK_BRIDGE_PORT", "8765"))
BRIDGE_HTTP_PORTS = list(range(8765, 8771))
BRIDGE_HTTP_PORT_FILE = os.path.join(BRIDGE_DIR, "http_port.txt")
BRIDGE_HTTP_HEADER = "x-soundcheck-client"
AUTO_GAIN_LOW_PEAK = 25.0          # ниже — слабый сигнал, нормализатор поднимает
AUTO_GAIN_CEILING_PEAK = 85.0      # выше — сжатие/лимитер снижает (антиклиппинг)
AUTO_GAIN_POLL_INTERVAL = 1.0      # период опроса устройств и пика, с
AUTO_GAIN_MAX_STEP_PCT = 8         # максимальный шаг громкости за один опрос, %
AUTO_GAIN_HYSTERESIS_TICKS = 2     # сколько опросов подряд тихо, прежде чем поднимать
AUTO_GAIN_SILENCE_PEAK = 0.2        # ниже — тишина (нет сигнала), не поднимаем громкость
AUTO_GAIN_SILENCE_RESTORE_TICKS = 3  # сколько тиков тишины, прежде чем вернуть saved_volume
# === EasyEffects: движок нормализации (Autogain) и сжатия (Compressor + Limiter) ===
EASYEFFECTS_PRESET_NAME = "soundcheck"
EASYEFFECTS_OUTPUT_DIR = os.path.expanduser("~/.local/share/easyeffects/output")
EASYEFFECTS_CONFIG_OUTPUT_DIR = os.path.expanduser("~/.config/easyeffects/output")
EASYEFFECTS_PRESET_PATH = os.path.join(EASYEFFECTS_OUTPUT_DIR,
                                       EASYEFFECTS_PRESET_NAME + ".json")
EASYEFFECTS_CONFIG_PRESET_PATH = os.path.join(EASYEFFECTS_CONFIG_OUTPUT_DIR,
                                              EASYEFFECTS_PRESET_NAME + ".json")
EASYEFFECTS_DEFAULT = {
    "autogain_target": -18.0,      # целевая громкость Autogain, dB (LUFS)
    "silence_threshold": -70.0,    # порог тишины Autogain, dB
    "maximum_history": 15,         # история усреднения громкости, с
    "compressor_threshold": -12.0, # порог компрессора, dB
    "compressor_ratio": 4.0,       # степень сжатия
    "compressor_knee": -6.0,       # мягкость колена, dB
    "compressor_attack": 20.0,     # атака, мс
    "compressor_release": 200.0,   # восстановление, мс
    "compressor_makeup": 0.0,      # makeup gain, dB
    "limiter_threshold": -1.0,     # потолок лимитера (антиклиппинг), dB
}
EASYEFFECTS_REFERENCE = "Geometric Mean (MSI)"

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

def parse_rate_values(line):
    """Список поддерживаемых частот из строки RATE (или None — диапазон/CLOSED)."""
    line = (line or "").strip()
    if not line or "CLOSED" in line.upper():
        return None
    if re.match(r"^\[?\s*\d+\s*-\s*\d+", line):
        return None
    return sorted({int(x) for x in re.findall(r"\d+", line)})

def check_single_rate_cards():
    """Карты, у которых ALSA-устройство поддерживает только ОДНУ частоту
    (или только 44100/48000), — источник проблем с браузером/плеерами.

    Возвращает список: {hw, tool, values, supported_single}
    """
    info, data = scan_native_rates()
    res = []
    for key, tool in (("playback", "aplay"), ("capture", "arecord")):
        for d in data.get(key, []):
            vals = d.get("values")
            if d.get("r44") and d.get("r48"):
                continue  # оба — карта обычная
            single = None
            if vals and len(vals) == 1:
                single = vals[0]
            elif not vals and (d.get("r44") or d.get("r48")):
                single = 44100 if d.get("r44") else 48000
            if single is not None:
                res.append({"hw": d["hw"], "tool": tool, "values": vals,
                            "supported_single": single})
    return res

def dump_hw_params(argv):
    """Запускает aplay/arecord --dump-hw-params и возвращает строку RATE."""
    _, out, err = run_cmd_full(argv, timeout=4)
    for line in (out + "\n" + err).splitlines():
        if line.strip().startswith("RATE:"):
            return line.split(":", 1)[1].strip()
    return ""

def stream0_rates(card, dev, direction="playback"):
    """Резерв: частоты из /proc/asound/cardX/streamN (когда --dump-hw-params падает).

    Возвращает список частот или None. Направление: playback/capture.
    """
    try:
        for path in sorted(glob.glob(f"/proc/asound/card{card}/stream*")):
            try:
                txt = open(path, "r", errors="ignore").read()
            except Exception:
                continue
            # stream-файл contiene "Playback:" или "Capture:" секцией
            low = txt.lower()
            if direction == "playback" and "playback:" not in low:
                continue
            if direction == "capture" and "capture:" not in low:
                continue
            m = re.search(r"Rates:\s*([^\n]+)", txt)
            if m:
                vals = sorted({int(x) for x in re.findall(r"\d+", m.group(1))})
                if vals:
                    return vals
    except Exception:
        pass
    return None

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
                # --dump-hw-params не дал RATE (частая беда aplay на USB/HDA) —
                # пробуем /proc/asound/cardX/streamN
                s_vals = stream0_rates(card, dev, key)
                if s_vals:
                    values = s_vals
                    r44 = 44100 in s_vals
                    r48 = 48000 in s_vals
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
        seen_rates = set()
        for d in devs:
            if d["values"]:
                line = f"{d['hw']} частоты: {d['values']}"
                if line not in seen_rates:
                    seen_rates.add(line)
                    info.append(line)
    else:
        info.append("Аппаратные частоты не определены (нет aplay/arecord)")
    # Одночастотные карты: только 44100 или только 48000 — источник проблем с браузером.
    single = []
    for d in devs:
        vals = d.get("values")
        if vals and len(vals) == 1:
            single.append((d["hw"], vals[0]))
    if single:
        hw, r = single[0]
        info.append(f"Одночастотная карта: {hw} только {r} Гц — контент "
                    f"{48000 if r == 44100 else 44100} Гц ресемплируется "
                    f"(справка, не ошибка; работает при allowed-rates = [{r}])")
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
# Проверено по документации PipeWire 1.6.12 (2026):
#   * default.clock.rate = 48000, allowed-rates = [ 48000 ];
#   * default.clock.quantum = 1024 (21.3 мс), min-quantum = 32, max-quantum = 2048;
#   * задержка = quantum / rate (512 = 10.7 мс, 256 = 5.3 мс при 48 кГц).
# Для браузера (Firefox/Chrome через pipewire-pulse) и локальных плееров
# достаточно 1024 (стабильность важнее задержки, A/V-синхронизацию держит
# приложение); 2048 — для слабого CPU (ULV/Atom) и Bluetooth (кодек сам даёт
# задержку, маленький буфер вызывает xrun/обрывы); 512/256 — для игр,
# видеозвонков и записи с USB-интерфейса на CPU от 4 ядер.
PROFILES = [
    ("econom",   2048, "Экономный: буфер 2048 (42.7 мс), минимальная нагрузка CPU — ULV/браузер/Bluetooth", 0),
    ("balanced", 1024, "Сбалансированный: буфер 1024 (21.3 мс) — стандарт PipeWire, браузер/локальное аудио", 0),
    ("lowlat",    512, "Низкая задержка: буфер 512 (10.7 мс) — звонки/USB-интерфейс, 4+ ядра",        4),
    ("gaming",    256, "Игровой: буфер 256 (5.3 мс) — минимальная задержка, 4+ ядра",                 4),
]

# Каталог пресетов для типовых систем (выбор по оборудованию/сценарию).
# Применяется автоматически при первом запуске (или флагом --auto-profile),
# пока пользователь не выберет профиль вручную.
PROFILE_CATALOG = [
    {
        "id": "ulv-browser-bt",
        "title": "Слабый CPU (ULV/Atom/Celeron, <4 ядер): браузер, локальное аудио, Bluetooth",
        "cpu": ["ULV"], "outputs": ["bluetooth", "usb", "hdmi", "analog", "internal", "unknown", "any"],
        "profile": "econom", "quantum": 2048,
        "note": "Буфер 2048 (42.7 мс) — без xrun/треска при ограниченном CPU; 256/512 на ULV запрещены.",
    },
    {
        "id": "bluetooth-headset",
        "title": "Bluetooth-гарнитура/наушники (A2DP/HFP): DT/HEDT",
        "cpu": ["DT", "HEDT"], "outputs": ["bluetooth"],
        "profile": "balanced", "quantum": 1024,
        "note": "Кодек A2DP/HFP (SBC/AAC/LDAC, mSBC) сам даёт большую задержку; 1024 стабильнее, "
                "малый quantum на BT вызывает обрывы. Для звонков профиль HFP выбирает WirePlumber.",
    },
    {
        "id": "hdmi-display",
        "title": "HDMI/DisplayPort-аудио (монитор/ТВ): DT/HEDT",
        "cpu": ["DT", "HEDT"], "outputs": ["hdmi"],
        "profile": "balanced", "quantum": 1024,
        "note": "Для видео/браузера 1024 (21.3 мс) — баланс стабильности и синхронизации A/V.",
    },
    {
        "id": "usb-interface",
        "title": "USB-аудиоинтерфейс/ЦАП (запись, мониторинг): DT/HEDT",
        "cpu": ["DT", "HEDT"], "outputs": ["usb"],
        "profile": "lowlat", "quantum": 512,
        "note": "USB-интерфейсы (Scarlett и др.) хорошо работают на 512 (10.7 мс); для живой игры/записи "
                "на 8+ ядрах можно вручную выбрать gaming 256.",
    },
    {
        "id": "desktop-media",
        "title": "Встроенная/аналоговая карта: браузер и локальный плеер: DT/HEDT",
        "cpu": ["DT", "HEDT"], "outputs": ["analog", "internal", "unknown", "any"],
        "profile": "balanced", "quantum": 1024,
        "note": "Стандарт PipeWire 1.6 (quantum 1024, 21.3 мс @ 48 кГц): подходит для Firefox/Chrome, "
                "YouTube, локальных плееров и видео без ресемплинга.",
    },
    {
        "id": "gaming-manual",
        "title": "Игры/минимальная задержка: DT/HEDT (4+ ядер)",
        "cpu": ["DT", "HEDT"], "outputs": ["any"],
        "profile": "gaming", "quantum": 256,
        "note": "256 (5.3 мс) — только вручную для игр/стриминга на 4+ ядрах; на ULV и Bluetooth не рекомендуется.",
    },
]

def load_profile_state():
    try:
        with open(PROFILE_STATE, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def load_current_profile():
    return load_profile_state().get("name")

def save_current_profile(name, auto=False):
    os.makedirs(BASE_DIR, exist_ok=True)
    with open(PROFILE_STATE, "w", encoding="utf-8") as f:
        json.dump({"name": name, "auto": bool(auto),
                   "ts": datetime.now().isoformat()}, f)

def profile_available(min_cores):
    return get_cpu_category() != "ULV" or min_cores == 0

def detect_default_output():
    """Определяет тип устройства вывода по умолчанию (для каталога профилей)."""
    info = {"name": "", "bus": "", "category": "unknown"}
    raw = ""
    if has_tool("wpctl"):
        raw = run_cmd(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"]) or ""
        m = re.search(r'node\.name\s*=\s*"([^"]+)"', raw)
        if m:
            info["name"] = m.group(1)
        m = re.search(r'device\.bus\s*=\s*"([^"]+)"', raw)
        if m:
            info["bus"] = m.group(1).lower()
    if not info["name"] and has_tool("pactl"):
        info["name"] = run_cmd(["pactl", "get-default-sink"]).strip()
    if has_tool("pactl") and not raw:
        raw = run_cmd(["pactl", "list", "sinks"])
    low = (raw + " " + info["name"]).lower()
    bus = info["bus"]
    if "bluez" in low or info["name"].startswith("bluez_") or "bluetooth" in bus:
        info["category"] = "bluetooth"
    elif "usb" in low or bus == "usb" or info["name"].startswith("alsa_output.usb"):
        info["category"] = "usb"
    elif "hdmi" in low or "iec958" in low:
        info["category"] = "hdmi"
    elif "alsa_output" in info["name"] or bus in ("pci", "platform", "internal", "") and info["name"]:
        info["category"] = "analog"
    return info

def select_catalog_profile(use_case=None):
    """Подбирает профиль из PROFILE_CATALOG по CPU и типу вывода (без применения).

    use_case: None/"playback" — браузер/локальное воспроизведение; "gaming" —
    игры/низкая задержка (256, если 4+ ядра); "record"/"lowlat" — 512, если 4+ ядра.
    Возвращает dict: {profile, quantum, reason, catalog_id, cpu, cores, output, rate}.
    """
    cat = get_cpu_category()
    cores = os.cpu_count() or 0
    out = detect_default_output()
    bus = out["category"]
    rate, rate_desc = best_native_rate()
    chosen = None
    if use_case in ("gaming", "lowlat", "record") and profile_available(4):
        q = 256 if use_case == "gaming" else 512
        name, desc = ("gaming", "Игровой: буфер 256 (5.3 мс)") if use_case == "gaming" else \
                     ("lowlat", "Низкая задержка: буфер 512 (10.7 мс)")
        chosen = {"profile": name, "quantum": q, "catalog_id": "manual-" + use_case,
                  "reason": desc + " — выбранный сценарий использования."}
    elif cat == "ULV":
        chosen = {"profile": "econom", "quantum": 2048, "catalog_id": "ulv-browser-bt",
                  "reason": "CPU отнесён к ULV (<4 ядер либо Atom/Celeron/N100) — "
                            "буфер 2048 снижает нагрузку и риск xrun."}
    elif bus == "bluetooth":
        chosen = {"profile": "balanced", "quantum": 1024, "catalog_id": "bluetooth-headset",
                  "reason": "Вывод Bluetooth: кодек A2DP/HFP добавляет задержку; "
                            "1024 стабильнее и не даёт обрывов."}
    elif bus == "hdmi":
        chosen = {"profile": "balanced", "quantum": 1024, "catalog_id": "hdmi-display",
                  "reason": "HDMI/DisplayPort-аудио: 1024 — баланс стабильности и A/V-синхронизации."}
    elif bus == "usb":
        chosen = {"profile": "lowlat", "quantum": 512, "catalog_id": "usb-interface",
                  "reason": "USB-аудиоинтерфейс/ЦАП: 512 (10.7 мс) — типовой рабочий режим."}
    else:
        chosen = {"profile": "balanced", "quantum": 1024, "catalog_id": "desktop-media",
                  "reason": "Стандартный вывод (встроенная/аналоговая карта): "
                            "1024 — стандарт PipeWire 1.6 для браузера и локальных плееров."}
    chosen.update({"cpu": cat, "cores": cores, "output": out, "rate": rate,
                   "rate_desc": rate_desc})
    return chosen

def maybe_auto_apply_profile(use_case=None, force=False, verbose=False):
    """Автоматически применяет профиль из каталога при обнаружении оборудования.

    Запускается при старте интерактивного скрипта: если профиль ещё не выбран
    или был выбран автоматически, подбирает пресет по CPU/выводу и применяет.
    Ручной выбор (меню/--profiles) не перезаписывается.
    Возвращает dict результата (applied, profile, quantum, reason, ...).
    """
    rec = select_catalog_profile(use_case)
    state = load_profile_state()
    cur_name = state.get("name")
    cur_auto = bool(state.get("auto"))
    if not force:
        if cur_name and not cur_auto:
            rec.update({"applied": False,
                        "message": f"профиль {cur_name} выбран вручную — авто-выбор пропущен"})
            return rec
        if cur_auto and cur_name == rec["profile"]:
            rec.update({"applied": False,
                        "message": f"авто-профиль {cur_name} уже активен"})
            return rec
    apply_profile(rec["profile"], rec["quantum"], auto=True)
    rec["applied"] = True
    rec["message"] = f"авто-профиль {rec['profile']} (quantum {rec['quantum']}) применён"
    if verbose:
        console.print(f"[green]{rec['message']}[/green]: {rec['reason']}")
    return rec

def profile_apply_file(quantum, rate=None, allowed=None):
    """Пишет квант (и опционально частоту) в пользовательский конфиг."""
    os.makedirs(os.path.dirname(PW_CLOCK_CONF), exist_ok=True)
    path = PW_CLOCK_CONF
    if not allowed:
        allowed = [44100, 48000]
    # Решение проблем карт с единственной аппаратной частотой (44100 или 48000):
    # в allowed-rates пишем ТОЛЬКО частоты, которые реально умеет карта.
    # Тогда PipeWire не будет пытаться гнать поток в неподдерживаемой частоте,
    # а приложение-источник (браузер/плеер) ресемплируется внутри PipeWire
    # (при необходимости можно поднять resample.quality через stream.properties).
    allowed_str = " ".join(str(r) for r in allowed)
    if rate:
        allowed_str = " ".join(str(r) for r in allowed)
        body = (f"context.properties = {{\n"
                f"    default.clock.rate = {rate}\n"
                f"    default.clock.allowed-rates = [ {allowed_str} ]\n"
                f"    default.clock.quantum = {quantum}\n"
                f"    default.clock.min-quantum = {quantum}\n"
                f"    default.clock.max-quantum = {quantum}\n"
                f"}}\n"
                f"stream.properties = {{\n"
                f"    resample.quality = 7\n"
                f"}}\n")
    else:
        body = (f"context.properties = {{\n"
                f"    default.clock.allowed-rates = [ {allowed_str} ]\n"
                f"    default.clock.quantum = {quantum}\n"
                f"    default.clock.min-quantum = {quantum}\n"
                f"    default.clock.max-quantum = {quantum}\n"
                f"}}\n"
                f"stream.properties = {{\n"
                f"    resample.quality = 7\n"
                f"}}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    return path

def allowed_rates_for_system():
    """Набор частот, которые реально поддерживают активные устройства.

    Это ключ к картам с единственной частотой (например, только 48000 или
    только 44100): в default.clock.allowed-rates должно быть ТОЛЬКО то, что
    карта умеет. Возвращает dict: {allowed:[...], fixed:bool, rate:int, note:str}
    """
    _, data = scan_native_rates()
    devices, only_active = _target_devices(data)
    # Для частоты важнее устройства воспроизведения (вывод), но учитываем и
    # активные устройства обоих направлений; если playback пуст — берём то, что есть.
    playback = [d for d in devices if d in data.get("playback", [])]
    use_devs = playback or devices
    all_rates = set()
    for d in use_devs:
        if d.get("values"):
            all_rates.update(d["values"])
        else:
            if d.get("r44"):
                all_rates.add(44100)
            if d.get("r48"):
                all_rates.add(48000)
    # в allowed-rates кладём только 44100/48000 (общие для большинства контента)
    allowed = sorted(r for r in all_rates if r in (44100, 48000))
    if not allowed:
        # карта без явных 44100/48000 — безопасный вариант 48000 (PipeWire ресемплит)
        rate, _ = best_native_rate()
        return {"allowed": [rate], "fixed": True,
                "rate": rate,
                "note": f"карта не заявляет 44100/48000 — используется {rate} Гц с ресемплингом"}
    fixed = len(allowed) == 1
    rate = allowed[0] if fixed else best_native_rate()[0]
    note = ("одна аппаратная частота: %d Гц" % allowed[0]) if fixed else \
           ("аппаратные частоты: " + ", ".join(map(str, allowed)))
    return {"allowed": allowed, "fixed": fixed, "rate": rate, "note": note}

def fix_fixed_rate_cards():
    """Исправление карт, застрявших на одной частоте (44100 или 48000).

    Проблема: карта отдаёт только одну частоту (например 48000), а PipeWire
    по умолчанию ждёт 44100 из allowed-rates, и контент 44.1 кГц (CD, часть
    YouTube) идёт с ошибками/щелчками. Решение:
      1) allowed-rates = только реальные аппаратные частоты карты;
      2) default.clock.rate = аппаратная частота;
      3) явный ресемплинг остальных потоков (resample.quality = 7);
      4) сброс/перезапуск PipeWire.
    Возвращает dict: {ok, allowed, rate, fixed, note, path}
    """
    info = allowed_rates_for_system()
    path = profile_apply_file(1024, info["rate"], allowed=info["allowed"])
    _RATES_CACHE["ts"] = 0.0
    saved_sink, saved_src = _get_default_nodes()
    restart_pipewire_stack()
    wait_wp_ready()
    _restore_default_nodes(saved_sink, saved_src)
    dir_name = "fixed-rate-fix-%s" % ("-".join(map(str, info["allowed"])))
    save_current_profile(dir_name, auto=True)
    return {"ok": True, "allowed": info["allowed"], "rate": info["rate"],
            "fixed": info["fixed"], "note": info["note"], "path": path}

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

def apply_profile(name, quantum, auto=False):
    rate, rate_desc = best_native_rate()
    rate_info = allowed_rates_for_system()
    allowed = rate_info["allowed"]
    files = [f for f in [PW_CLOCK_CONF] + LEGACY_CLOCK_CONFS if os.path.isfile(f)]
    bk = make_backup(files, f"профиль {name} (quantum {quantum})")

    for old_path in LEGACY_CLOCK_CONFS:
        if os.path.isfile(old_path):
            try:
                os.remove(old_path)
            except OSError:
                pass

    path = profile_apply_file(quantum, rate, allowed=allowed)
    if not any(f == PW_CLOCK_CONF for f in files):
        register_created(bk, path)
    saved_sink, saved_src = _get_default_nodes()
    save_current_profile(name, auto=auto)
    restart_pipewire_stack()
    wait_wp_ready()
    _restore_default_nodes(saved_sink, saved_src)
    r_native, _ = rate_is_native(rate)
    note = f"частота {rate} Гц ({rate_desc})" if r_native else \
           f"частота {rate} Гц — НЕ аппаратная, будет ресемплинг"
    if rate_info["fixed"]:
        note += f"; одночастотная карта: allowed-rates = [{' '.join(map(str, allowed))}]"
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
            rinfo = allowed_rates_for_system()
            allowed_str = " ".join(str(x) for x in rinfo["allowed"])
            if rinfo["fixed"]:
                rate = rinfo["rate"]
            for p in c["files"]:
                try:
                    with open(p, "r", errors="ignore") as f:
                        txt = f.read()
                    txt = re.sub(r"(default\.)?clock\.rate\s*=\s*\d+",
                                 f"default.clock.rate = {rate}\n    default.clock.allowed-rates = [ {allowed_str} ]", txt)
                    txt = re.sub(r"((?:default\.)?clock\.allowed-rates\s*=\s*\[[^\]]*\])(?:\s*(?:default\.)?clock\.allowed-rates\s*=\s*\[[^\]]*\])+",
                                 r"\1", txt)
                    txt = re.sub(r"\baudio\.rate\s*=\s*\d+",
                                 f"audio.rate = {rate}", txt)
                    with open(p, "w", encoding="utf-8") as f:
                        f.write(txt)
                    console.print(f"[green]Частота в {p} установлена: {rate} Гц ({desc}); "
                                  f"allowed-rates: {rinfo['allowed']}.[/green]")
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


def power_save_state():
    """Текущее состояние энергосбережения аудио (для диагностики/решения)."""
    st = {}
    for name, path in (
        ("hda_power_save", "/sys/module/snd_hda_intel/parameters/power_save"),
        ("hda_power_save_controller", "/sys/module/snd_hda_intel/parameters/power_save_controller"),
        ("usb_power_save", "/sys/module/snd_usb_audio/parameters/power_save"),
    ):
        try:
            with open(path, "r") as f:
                st[name] = f.read().strip()
        except Exception:
            st[name] = None
    return st

def audio_energy_issues():
    """Проблемы энергосбережения, способные «уронить» звук на ноутбуках.

    На SOF/ACPI-ноутбуках (Intel Tiger Lake+, AMD ACP) отключение power_save
    в modprobe.d может, наоборот, сломать звук после перезагрузки; а на старых
    HDA — включённый power_save даёт щелчки/пропадание звука и тихий «высокий
    писк». Возвращает dict: {platform, power_save, risky, advice[], flags[]}
    """
    kind = platform_kind()
    st = power_save_state()
    issues = []
    risky = []
    flags = []
    # 1) HDA: power_save=10 (по умолчанию) — источник щелчков/писка
    if kind == "hda" and st.get("hda_power_save") not in (None, "0"):
        issues.append({"level": "warn",
                       "text": "snd_hda_intel power_save=%s (энергосбережение включено)"
                               % st["hda_power_save"],
                       "advice": "Отключите power_save для HDA: "
                                 "options snd_hda-intel power_save=0 power_save_controller=N"})
        flags.append("hda.power_save")
    # 2) SOF: отключать power_save в /etc нельзя — звук может пропасть после ребута
    if kind in ("sof", "acpi"):
        risky.append("SOF/ACPI: постоянное отключение power_save через /etc/modprobe.d "
                     "может сломать звук после перезагрузки — только сессия или не трогать")
    # 3) USB-аудио: autosuspend убивает USB-интерфейс при простое
    usbctl = "/sys/bus/usb/devices"
    try:
        for dev in glob.glob(os.path.join(usbctl, "*", "idVendor")):
            pass
    except Exception:
        pass
    return {"platform": kind, "power_save": st, "issues": issues,
            "risky": risky, "flags": flags}

def energy_safe_advice():
    """Безопасные флаги ядра/модулей, снижающие обрывы звука на ноутбуках."""
    kind = platform_kind()
    adv = []
    if kind == "hda":
        adv.append(("snd_hda_intel", "power_save=0 power_save_controller=N",
                    "убирает щелчки/писк и пропадание звука при простое"))
    else:
        adv.append(("snd-intel-dspcfg", "dsp_driver=1",
                    "принудительно legacy HDA, если SOF-драйвер роняет звук "
                    "(только если есть звук в Windows/HDA)"))
        adv.append(("snd_hda_intel", "power_save=0",
                    "только как сессионный эксперимент на SOF/ACPI"))
    adv.append(("snd_usb_audio", "autosuspend=0",
                "не приостанавливать USB-аудиоинтерфейсы при простое"))
    return adv

def energy_protect_fix(clear_screen=True, assume_yes=False):
    """Устранение падения звука на ноутбуках из-за энергосбережения.

    Стратегия (по результатам практики 2025–2026):
      * HDA (старые/обычные ноутбуки): power_save=0 + power_save_controller=N
        через /etc/modprobe.d/99-soundcheck-powersave.conf (постоянно) и сразу
        в /sys для текущей сессии;
      * SOF/ACPI (Intel Tiger Lake+, AMD ACP): НЕ пишем в /etc по умолчанию
        (риск полного отказа звука после ребута) — предлагаем сессионно и
        фолбэк snd-intel-dspcfg dsp_driver=1 (legacy HDA) только по выбору;
      * USB-аудио: autosuspend=0 для snd_usb_audio.
    """
    if clear_screen:
        console.clear()
    kind = platform_kind()
    issues = audio_energy_issues()
    console.print("[bold]Защита от падения звука в энергорежимах[/bold]\n")
    console.print(f"Платформа: [bold]{kind.upper()}[/bold] | power_save: "
                  f"{issues['power_save']}")
    for i in issues["issues"]:
        console.print(f"  [yellow]• {i['text']}[/yellow] — {i['advice']}")
    for r in issues["risky"]:
        console.print(f"  [red]• {r}[/red]")
    if kind in ("sof", "acpi"):
        console.print(Panel(
            "[bold yellow]Платформа SOF/ACPI[/bold yellow]: постоянные правки\n"
            "[cyan]/etc/modprobe.d[/cyan] с power_save=0 могут привести к полному\n"
            "исчезновению звука после перезагрузки. Безопасно: [green]сессионно[/green]\n"
            "или вариант [cyan]snd-intel-dspcfg dsp_driver=1[/cyan] (legacy HDA).\n"
            "Рекомендуемые флаги:\n" + "\n".join(
                f"  • options {m} {p}  — {d}" for m, p, d in energy_safe_advice()),
            border_style="yellow"))
        ch = read_line_choice(
            "Выбор: [1] только сессия (power_save=0), [2] dsp_driver=1 (legacy HDA), [q] отмена: ").strip().lower()
        if ch == "1":
            for m, p in (("snd_hda_intel", "power_save"),):
                write_root_file(f"/sys/module/{m}/parameters/{p}", "0\n", append=False)
            console.print("[green]power_save=0 на текущую сессию (ребут вернёт).[/green]")
        elif ch in ("2", "2."):
            ch_mod = read_single_key(
                f"Записать options snd-intel-dspcfg dsp_driver=1 в "
                f"/etc/modprobe.d/99-soundcheck-energy.conf ({privilege_label()})? \\[y/n]: ",
                allowed={"y", "н", "n", "т", "\r", "\n"})
            if ch_mod in ("y", "н") and write_root_file(
                    "/etc/modprobe.d/99-soundcheck-energy.conf",
                    "# soundcheck: legacy HDA вместо SOF при падении звука\n"
                    "options snd-intel-dspcfg dsp_driver=1\n", append=False) == 0:
                console.print("[green]Записано (потребуется перезагрузка).[/green]")
        return

    # HDA: безопасно отключить power_save постоянно + сейчас
    files = ["/etc/modprobe.d/99-soundcheck-powersave.conf"]
    make_backup([f for f in files if os.path.isfile(f)],
                "энергосбережение: power_save=0 (HDA)")
    lines = ["# soundcheck: отключение энергосбережения HDA (щелчки/писк/пропадание звука)"]
    for m, p, d in energy_safe_advice():
        if m == "snd-intel-dspcfg":
            continue
        lines.append(f"options {m} {p}  # {d}")
    payload = "\n".join(lines) + "\n"
    if assume_yes or _gui_or_tty_confirm(
            "Записать power_save=0 в /etc/modprobe.d/99-soundcheck-powersave.conf?") :
        if write_root_file("/etc/modprobe.d/99-soundcheck-powersave.conf", payload,
                           append=False) == 0:
            console.print("[green]Записано в /etc/modprobe.d (сработает после перезагрузки).[/green]")
            # сразу и на сессию
            write_root_file("/sys/module/snd_hda_intel/parameters/power_save", "0\n", append=False)
            if os.path.exists("/sys/module/snd_hda_intel/parameters/power_save_controller"):
                write_root_file("/sys/module/snd_hda_intel/parameters/power_save_controller",
                                "N\n", append=False)
            console.print("[green]power_save=0 применено также на текущую сессию.[/green]")
    # USB autosuspend
    usb_conf = "/etc/modprobe.d/99-soundcheck-usb-audio.conf"
    if os.path.exists("/sys/module/snd_usb_audio") and (
            assume_yes or _gui_or_tty_confirm("Отключить автоприостановку USB-аудио (autosuspend=0)?")):
        if write_root_file(usb_conf,
                           "# soundcheck: USB-аудио не приостанавливать\n"
                           "options snd_usb_audio autosuspend=0\n", append=False) == 0:
            console.print("[green]USB-аудио: autosuspend=0 записано.[/green]")


def get_boost_controls():
    """Возвращает [(card_id, name, values_str)] для всех ALSA-регуляторов Boost."""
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
        out = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"], env={"LC_ALL": "C"})
        m = re.search(r"Volume:\s*([\d.]+)", out)
        if m:
            return int(round(float(m.group(1)) * 100))
    if has_tool("pactl"):
        out = run_cmd(["pactl", "get-source-volume", "@DEFAULT_SOURCE@"], env={"LC_ALL": "C"})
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
    # 3. Аналоговый preamp ALSA (Capture / Mic) на всех картах, без Boost
    if has_tool("amixer"):
        done = set_alsa_capture_pct(pct)
        ok = ok or bool(done)
    if not ok:
        console.print(f"[yellow]Не удалось изменить громкость микрофона (подробности в {DEBUG_LOG}).[/yellow]")
    return pct


def alsa_capture_controls():
    """Регуляторы аналогового захвата по всем картам.

    Возвращает [(card, amixer_name, cur_pct, is_boost)]. amixer_name — это
    простое имя для `amixer -c N sset NAME`, а не полное `X Volume`.
    У HDA (ALC269VC) preamp — `Capture` (0..63), у USB-микрофона
    (MV-SILICON) — `Mic` (0..4096). Учитываются только rw-регуляторы:
    read-only (!) элементы пропускаются.
    """
    res = []
    try:
        with open("/proc/asound/cards", "r", encoding="utf-8", errors="ignore") as f:
            cards = re.findall(r"^\s*(\d+)\s+\[", f.read(), re.M)
    except Exception:
        cards = []
    for cid in cards:
        scl = run_cmd(["amixer", "-c", str(cid), "scontrols"])
        names = re.findall(r"Simple mixer control '([^']+)'", scl)
        for name in names:
            low = name.lower()
            is_boost = "boost" in low
            if not is_boost and not ("capture" in low or low == "mic"):
                continue
            out = run_cmd(["amixer", "-c", str(cid), "sget", name])
            if not out:
                continue
            # только capture-путь и без read-only: playback-регуляторы с тем же
            # именем (например, 'Mic' у HDA-карты) сюда не подходят
            if "Capture channels" not in out:
                continue
            m_lim = re.search(r"Limits:\s*Capture\s+(\d+)\s*-\s*(\d+)", out)
            if not m_lim:
                continue
            m_pct = re.search(r"Capture Volume\s+(\d+)%", out)
            if not m_pct:
                m_pct = re.search(r"(\d+)%", out)
            if not m_pct:
                continue
            res.append((cid, name, int(m_pct.group(1)), is_boost))
    return res

def set_alsa_capture_pct(pct):
    """Выставляет аналоговый preamp на pct% (не Boost)."""
    pct = max(0, min(100, int(pct)))
    done = []
    for cid, name, _cur, is_boost in alsa_capture_controls():
        if is_boost:
            continue
        rc, _, _ = run_cmd_full(["amixer", "-c", str(cid), "sset", name, "%d%%" % pct, "unmute"])
        if rc == 0:
            done.append((cid, name, pct))
    return done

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

def speaker_is_muted():
    """True, если основной выход заглушён (mute) — тогда sweep-тест недостоверен."""
    if has_tool("wpctl"):
        out = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], env={"LC_ALL": "C"})
        if "muted" in out.lower():
            return True
    if has_tool("pactl"):
        out = run_cmd(["pactl", "list", "sinks"])
        def_sink = run_cmd(["pactl", "get-default-sink"])
        for block in out.split("Sink #")[1:]:
            m_name = re.search(r"^\s*Name:\s*(.+)$", block, re.M)
            if m_name and m_name.group(1).strip() == def_sink:
                return "Mute: yes" in block
    return False

def get_speaker_volume_pct():
    if has_tool("wpctl"):
        out = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], env={"LC_ALL": "C"})
        m = re.search(r"Volume:\s*([\d.]+)", out)
        if m:
            return int(round(float(m.group(1)) * 100))
    if has_tool("pactl"):
        out = run_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], env={"LC_ALL": "C"})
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
    rate_info = allowed_rates_for_system()
    r_native, r_note = rate_is_native(rate)
    target_mic = recommended_mic_pct()
    mic_src = "по sweep-тесту" if last_sweep_report else "безопасный базовый"

    fixes = [
        ("1", "Защита от падения звука в энергорежимах (power_save/энергосбережение)"),
        ("2", "Сброс ALSA Boost в 0"),
        ("3", f"Уровень микрофона {target_mic}% ({mic_src})"),
        ("4", f"Стандартный буфер: quantum 1024, частота {rate} Гц, "
              f"allowed-rates [{' '.join(map(str, rate_info['allowed']))}]"),
        ("a", "Применить все"),
        ("q", "Отмена"),
    ]
    for k, d in fixes:
        console.print(f"  \\[{k}] {d}")
    if not r_native:
        console.print(f"[yellow]Внимание: {r_note}[/yellow]")
    if rate_info["fixed"]:
        console.print(f"[yellow]Одночастотная карта: {rate_info['note']} — "
                      f"allowed-rates будет ограничен ею.[/yellow]")


    ch = read_line_choice("Выбор: ").strip().lower()
    if ch in ("q", "й", "quit", "выход") or not ch:
        return

    apply_all = ch in ("a", "ф", "all", "все", "всё")
    if not apply_all and ch not in ("1", "2", "3", "4"):
        console.print("[yellow]Неизвестный пункт. Введите 1–4, \\[a] (все) или \\[q] (отмена).[/yellow]")
        return

    if ch == "1" or apply_all:
        energy_protect_fix(clear_screen=not apply_all)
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

        created_path = profile_apply_file(1024, rate, allowed=rate_info["allowed"])

        if not any(f == PW_CLOCK_CONF for f in files_to_backup):
            register_created(bk, created_path)

        save_current_profile("balanced")
        restart_pipewire_stack()
        wait_wp_ready()
        console.print(f"[green]Буфер 1024 и частота {rate} Гц записаны в "
                      f"единый конфиг ({os.path.basename(PW_CLOCK_CONF)}); "
                      f"allowed-rates: {rate_info['allowed']}.[/green]")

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

def _peak_pct_to_dbfs(pct):
    """Процент шкалы (0..100) → dBFS; 0% → -inf."""
    if pct is None or pct <= 0:
        return -120.0
    return 20.0 * math.log10(max(1e-6, pct / 100.0))

def _dbfs_target_pct(dbfs):
    """Целевой уровень в dBFS → процент шкалы."""
    return max(1.0, min(100.0, 10.0 ** (dbfs / 20.0) * 100.0))

def find_clip_threshold_bisect(max_iters=3, target_dbfs=None):
    """Поиск порога клиппинга бисекцией по системной громкости источника.

    target_dbfs: целевой пик в dBFS (по умолчанию CALIB_TARGET_DBFS = -6).
    Возвращает (target_pct, clip_detected, log).
    """
    if target_dbfs is None:
        target_dbfs = CALIB_TARGET_DBFS
    low, high = 5, 50
    best_safe = 20
    best_safe_med = None
    clip_med = None
    clip_detected = False
    calib_limit = 80.0
    log = []

    # Гарантированно обнуляем ALSA Boost до бисекции: иначе сигнал
    # перегружен ещё в железе и системным ползунком его не спасти.
    try:
        reset_count = reset_all_alsa_boosts(preserve_mic_vol=False)
        if reset_count:
            log.append((0, 0, None, None,
                        "ALSA Boost сброшен (%d регул.)" % reset_count))
    except Exception:
        pass

    for it in range(1, max_iters + 1):
        mid = 25 if it == 1 else (low + high) // 2
        if mid <= low or mid >= high:
            break
        # set_mic_volume_pct теперь выставляет и системную громкость, и
        # аналоговый preamp ALSA (Capture/Mic) — бисекция учитывает оба.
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
        dbfs = _peak_pct_to_dbfs(med)

        if med >= calib_limit:
            clip_detected = True
            clip_med = med
            act = (f"перегруз {med:.1f}% ({dbfs:.1f} dBFS) ≥ {calib_limit:.0f}% "
                   f"→ вниз [{low}..{mid}]")
            high = mid
        else:
            best_safe = mid
            best_safe_med = med
            act = (f"чисто {med:.1f}% ({dbfs:.1f} dBFS) < {calib_limit:.0f}% "
                   f"→ вверх [{mid}..{high}]")
            low = mid
        log.append((it, mid, med, spread, act))
        if high - low <= 2:
            break

    if best_safe_med is None and clip_med is None:
        return None, False, log

    # Целевой пик в dBFS: пересчитываем от безопасного замера
    # (target_pct/med), а не «минус N% от порога».
    target_pct_dbfs = _dbfs_target_pct(target_dbfs)
    if best_safe_med is not None and best_safe_med > 0:
        target_vol = int(round(best_safe * (target_pct_dbfs / best_safe_med)))
        if clip_detected:
            target_vol = min(target_vol, max(10, high - 1))
    elif clip_med is not None and clip_med > 0:
        target_vol = int(round(high * (target_pct_dbfs / clip_med)))
    else:
        target_vol = int(round((high if clip_detected else best_safe) * 0.71))
    target_vol = max(10, min(100, target_vol))
    set_mic_volume_pct(target_vol)
    log.append((0, target_vol, None, None,
                "итог: %d%% (цель %.1f dBFS)" % (target_vol, target_dbfs)))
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


_EQ_PRESET_MAP = {
    # короткая метка из suggest_eq_from_bands -> (частота, тип biquad, назначение)
    "60–120 Гц":   (90.0,  "bq_lowshelf"),
    "120–250 Гц":  (185.0, "bq_peaking"),
    "250–1000 Гц": (625.0, "bq_peaking"),
    "1–4 кГц":     (2500.0, "bq_peaking"),
    "4–8 кГц":     (6000.0, "bq_highshelf"),
}


def _find_ladspa_plugin(base):
    """Проверяет, что LADSPA-плагин установлен, и возвращает базовое имя."""
    for d in ("/usr/lib/ladspa", "/usr/lib64/ladspa",
              "/usr/local/lib/ladspa", "/usr/lib/x86_64-linux-gnu/ladspa"):
        if os.path.isfile(os.path.join(d, base + ".so")):
            return base
    return None


def build_mic_filter_chain_conf(eq_rec=None):
    """Строит текст PipeWire filter-chain.conf: EQ -> компрессор -> лимитер.

    eq_rec — результат suggest_eq_from_bands (может отсутствовать; в этом случае
    цепочка состоит только из компрессора и лимитера). Возвращает None, если
    нужные LADSPA-плагины отсутствуют.
    """
    comp_plugin = _find_ladspa_plugin("ZamComp-ladspa")
    lim_plugin = _find_ladspa_plugin("ZaMaximX2-ladspa")
    if not (comp_plugin and lim_plugin):
        return None

    eq_items = []  # (short_freq, freq_hz, label, gain_db)
    for item in (eq_rec or []):
        key = str(item.get("freq", "")).strip()
        spec = _EQ_PRESET_MAP.get(key)
        if not spec:
            continue
        try:
            gain = float(item.get("gain_db") or 0.0)
        except (TypeError, ValueError):
            gain = 0.0
        if abs(gain) >= 0.1:
            eq_items.append((key, spec[0], spec[1], gain))

    node_blocks = []
    links = []
    prev = None  # (имя узла, имя порта выхода)
    for i, (key, freq, label, gain) in enumerate(eq_items):
        nm = "eq_%d" % i
        node_blocks.append(
            "                    {\n"
            "                        type  = builtin\n"
            "                        name  = %s\n"
            "                        label = %s\n"
            "                        control = { \"Freq\" = %.1f \"Gain\" = %.1f \"Q\" = 1.0 }\n"
            "                    }" % (nm, label, freq, gain)
        )
        if prev is not None:
            links.append("                    { output = \"%s:Out\" input = \"%s:In\" }" % (prev, nm))
        prev = nm
    if not eq_items:
        # цепочка без EQ: только компрессор+лимитер
        pass
    node_blocks.append(
        "                    {\n"
        "                        type  = ladspa\n"
        "                        name  = comp\n"
        "                        plugin = \"%s\"\n"
        "                        label = %s\n"
        "                        control = {\n"
        "                            \"Attack\" = 0.005\n"
        "                            \"Release\" = 0.10\n"
        "                            \"Knee\" = 6.0\n"
        "                            \"Ratio\" = 4.0\n"
        "                            \"Threshold\" = -18.0\n"
        "                            \"Makeup\" = 0.0\n"
        "                        }\n"
        "                    }" % (comp_plugin, "ZamComp")
    )
    node_blocks.append(
        "                    {\n"
        "                        type  = ladspa\n"
        "                        name  = limit\n"
        "                        plugin = \"%s\"\n"
        "                        label = %s\n"
        "                        control = {\n"
        "                            \"Release\" = 0.05\n"
        "                            \"Input Gain\" = 0.0\n"
        "                            \"Threshold\" = -1.0\n"
        "                        }\n"
        "                    }" % (lim_plugin, "ZaMaximX2")
    )
    if prev is not None:
        links.append("                    { output = \"%s:Out\" input = \"comp:Audio Input 1\" }" % prev)
    links.append("                    { output = \"comp:Audio Output 1\" input = \"limit:Audio Input 1\" }")

    inputs = '"%s:In"' % (eq_items[0][0] if eq_items else "comp")
    if eq_items:
        inputs = '"eq_0:In"'
    outputs = '"limit:Audio Output 1"'

    nodes_text = ",\n".join(node_blocks)
    links_text = ",\n".join(links)

    return """# Generated by soundcheck — filter-chain: EQ -> compressor -> limiter
# Apply: create PipeWire config from this file (e.g. via `pipewire -c` or
#        by dropping it in ~/.config/pipewire/filter-chain.conf.d/)
context.modules = [
    { name = libpipewire-module-filter-chain
        flags = [ nofail ]
        args = {
            node.description = "Soundcheck Mic Chain (EQ+compressor+limiter)"
            media.name       = "Soundcheck Mic Chain"
            filter.graph = {
                nodes = [
%s
                ]
                links = [
%s
                ]
                inputs  = [ %s ]
                outputs = [ %s ]
            }
            audio.rate = 48000
            audio.channels = 1
            audio.position = [ MONO ]
            capture.props = {
                node.name = "effect_input.soundcheck_mic"
                node.passive = true
            }
            playback.props = {
                node.name = "Soundcheck_Mic_Chain"
                media.class = Audio/Source
            }
        }
    }
]
""" % (nodes_text, links_text, inputs, outputs)


def write_mic_filter_chain_preset(eq_rec=None, path=None):
    """Сохраняет пресет filter-chain в ~/.config/pipewire/filter-chain.conf.d/.

    Возвращает путь к файлу или None, если LADSPA-плагины отсутствуют.
    """
    text = build_mic_filter_chain_conf(eq_rec)
    if text is None:
        return None
    if path is None:
        path = MIC_CHAIN_CONF
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        print("[soundcheck] Ошибка записи filter-chain: %s" % e)
        return None
    return path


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

            if runs:
                preset_path = write_mic_filter_chain_preset(eq_rec)
                if preset_path:
                    console.print(f"[green]Пресет filter-chain принят:[/green] [bold]{preset_path}[/bold]")
                    console.print("[dim]Применить: скопировать файл в ~/.config/pipewire/filter-chain.conf.d/ `(или указать его в PipeWire)`.[/dim]")
                else:
                    console.print("[yellow]Пресет filter-chain не сохранён — не найдены LADSPA-плагины (ZamComp/ZaMaximX2).[/yellow]")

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


def sweep_test_gui(progress=None, use_sink=None):
    """Неинтерактивный sweep-тест для GUI.

    surface колбэк progress(str) вместо console.print/input. Возвращает dict:
    {ok, error, runs, eq, final_mic, speaker_muted, notes[]}.
    """
    def emit(msg):
        if progress:
            try:
                progress(msg)
            except Exception:
                pass

    res = {"ok": False, "error": None, "runs": [], "eq": [],
           "final_mic": None, "speaker_muted": False, "notes": []}
    if not has_tool("aplay") or not has_tool("arecord"):
        res["error"] = "Нужны aplay и arecord (пакет alsa-utils)."
        return res
    res["speaker_muted"] = speaker_is_muted()
    if res["speaker_muted"]:
        emit("🔇 Динамики заглушены (mute) — sweep будет неинформативным. Включите звук и повторите.")

    env_sink = (use_sink or os.environ.get("SOUNDCHECK_TARGET_SINK", "")).strip()
    cur_sink, _ = _get_default_nodes()
    saved_sink = env_sink or cur_sink
    if env_sink:
        _wait_and_set_sink(env_sink)

    denoise_was_on = is_denoise_enabled()
    paused_conf = VOICE_FILTER_CONF + ".paused"
    if denoise_was_on:
        emit("Шумодав временно приостановлен для точной калибровки…")
        try:
            os.replace(VOICE_FILTER_CONF, paused_conf)
            restart_pipewire_stack()
            wait_wp_ready()
            _wait_and_set_sink(saved_sink)
            prev_v = pop_denoise_prev_vol()
            if prev_v is not None:
                set_mic_volume_pct(prev_v)
        except Exception as e:
            res["error"] = "Не удалось временно отключить шумодав: %s" % e
            return res

    orig_spk = get_speaker_volume_pct()
    orig_mic = get_mic_volume_pct()
    emit("Микрофон: %s | динамики: %s" % (
        ("%s%%" % orig_mic) if orig_mic is not None else "н/д",
        ("%s%%" % orig_spk) if orig_spk is not None else "н/д"))
    final_mic = None
    try:
        set_speaker_volume_pct(SPEAKER_LEVEL)
        emit("Динамики установлены на %d%%. Поиск порога клиппинга (бисекция)…" % SPEAKER_LEVEL)
        mic_vol, clip_found, iters = find_clip_threshold_bisect()
        for it, vol, med, spr, act in iters:
            emit("  итерация %d: уровень %d%%, пик %s, %s" % (
                it, vol, ("%.1f%%" % med) if med is not None else "—", act))
        if mic_vol is None:
            res["error"] = "Уровень микрофона измерить не удалось — тест прерван."
            return res
        final_mic = mic_vol
        emit("Калибровка: рабочий уровень микрофона %d%% (-3 дБ)." % mic_vol)

        tmp = tempfile.mkdtemp(prefix="soundcheck_sweep_")
        runs = []
        try:
            for run in range(1, MAX_SWEEP_RUNS + 1):
                sil = os.path.join(tmp, "sil%d.wav" % run)
                emit("Прогон %d: предзапись тишины %.1f с…" % (run, SILENCE_SEC))
                arecord_wav(SILENCE_SEC, sil)
                _, sil_samples = read_wav_samples(sil, SILENCE_SEC)
                noise = (max(abs(s) for s in sil_samples) / 32767 * 100
                         if sil_samples else 0.0)

                sweep = os.path.join(tmp, "sweep%d.wav" % run)
                rec = os.path.join(tmp, "rec%d.wav" % run)
                write_sweep_wav(sweep)
                emit("Прогон %d: воспроизведение свипа %.0f–%.0f Гц…" % (
                    run, SWEEP_F0, SWEEP_F1))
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
                    emit("Запись свипа не удалась.")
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
                emit("Прогон %d: пик %.1f%%, шум %.1f%%, низ/середина %.2f%s%s" % (
                    run, peak, noise, ratio,
                    " КЛИППИНГ" if clipped_sweep else "",
                    " ДРЕБЕЗГ" if rattle else ""))

                if rattle:
                    emit("Дребезг корпуса (низ/середина > %.1f)." % RATTLE_RATIO)
                    break
                if clipped_sweep and run < MAX_SWEEP_RUNS:
                    mic_vol = max(5, int(round(mic_vol * 0.75)))
                    emit("Перегруз — снижаем микрофон до %d%%, повторяем…" % mic_vol)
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
            global last_sweep_report
            last_sweep_report = runs
            res["runs"] = runs
            res["final_mic"] = final_mic
            emit("Разбор по полосам (последний прогон):")
            for label, val in runs[-1]["bands"].items():
                emit("  %s: %.1f" % (label, val))
            if not runs[-1]["rattle"]:
                emit("Дребезг не обнаружен.")
            eq_rec = suggest_eq_from_bands(runs[-1]["bands"])
            if eq_rec:
                runs[-1]["recommended_eq"] = eq_rec
                res["eq"] = eq_rec
                emit("Рекомендуемая эквализация:")
                for item in eq_rec:
                    emit("  %s: %+.1f дБ (%s)" % (
                        item["freq"], item["gain_db"], item["desc"]))
                preset_path = write_mic_filter_chain_preset(eq_rec)
                if preset_path:
                    res["filter_preset"] = preset_path
                    emit("Пресет filter-chain сохранён: %s" % preset_path)
                else:
                    emit("Пресет filter-chain не сохранён — нет LADSPA-плагинов (ZamComp/ZaMaximX2).")
        else:
            res["error"] = "Ни одного прогона не выполнено."
        res["ok"] = bool(runs)

        if orig_spk is not None:
            set_speaker_volume_pct(orig_spk)
        if final_mic is not None:
            set_mic_volume_pct(final_mic)
            actual = get_mic_volume_pct()
            emit("Итог: микрофон %s%% (применён), громкость динамиков восстановлена." % (
                actual if actual is not None else final_mic))
        return res
    except Exception as e:
        res["error"] = str(e)
        return res
    finally:
        if denoise_was_on and os.path.isfile(paused_conf):
            try:
                cur_hw_mic = get_mic_volume_pct()
                os.replace(paused_conf, VOICE_FILTER_CONF)
                save_denoise_prev_vol(cur_hw_mic if cur_hw_mic is not None else orig_mic)
                restart_pipewire_stack()
                wait_wp_ready()
                _wait_and_set_sink(saved_sink)
                if has_tool("pactl"):
                    run_cmd_full(["pactl", "set-default-source", "Clean_Mic_Source"])
                set_mic_volume_pct(100)
                emit("Шумодав включён обратно.")
            except Exception:
                pass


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


def _pkg_installed(name):
    """Установлен ли пакет дистрибутива (по менеджеру пакетов)."""
    if has_tool("dpkg-query"):
        rc, _, _ = run_cmd_full(["dpkg-query", "-W", "-f=${Status}", name], timeout=3)
        return rc == 0
    if has_tool("rpm"):
        return run_cmd_full(["rpm", "-q", name], timeout=3)[0] == 0
    if has_tool("pacman"):
        return run_cmd_full(["pacman", "-Q", name], timeout=3)[0] == 0
    return False

def component_status():
    """Проверка системных компонентов, нужных Soundcheck.

    Возвращает список словарей: {id, title, ok, detail, pkg, source}.
    source: "pkg" (пакет репозитория), "download" (user LADSPA), None.
    """
    comps = []
    # 1) Базовые утилиты звука (alsa-utils)
    missing_alsa = [t for t in ("aplay", "arecord", "amixer") if not has_tool(t)]
    comps.append({
        "id": "alsa-utils", "title": "alsa-utils (aplay/arecord/amixer)",
        "ok": not missing_alsa, "pkg": "alsa-utils",
        "detail": "найдено" if not missing_alsa else "нет: " + ", ".join(missing_alsa),
        "source": "pkg",
    })
    # 2) Python rich (TUI) / tkinter (GUI)
    py_pkgs = py_pkg_names(need_gui=True)
    try:
        import rich  # noqa: F401
        rich_ok = True
    except ImportError:
        rich_ok = False
    comps.append({
        "id": "python3-rich", "title": "Python модуль rich (TUI)",
        "ok": rich_ok,
        "pkg": py_pkgs["rich"],
        "detail": "установлен" if rich_ok else "не установлен",
        "source": "pkg",
    })
    try:
        import tkinter  # noqa: F401
        tk_ok = True
    except ImportError:
        tk_ok = False
    tk_pkg = py_pkgs["tkinter"]
    comps.append({
        "id": "tkinter", "title": "Python модуль tkinter (GUI)",
        "ok": tk_ok, "pkg": tk_pkg,
        "detail": "установлен" if tk_ok else "не установлен",
        "source": "pkg",
    })
    # 3) PipeWire / WirePlumber / PulseAudio-утилиты
    for cid, title, tools in (
        ("pipewire", "PipeWire (pw-cli/pw-linked)", ("pw-cli", "pw-link", "pw-record")),
        ("wireplumber", "WirePlumber (wpctl)", ("wpctl",)),
        ("pulse", "PulseAudio-утилиты (pactl)", ("pactl",)),
    ):
        missing = [t for t in tools if not has_tool(t)]
        comps.append({
            "id": cid, "title": title, "ok": not missing,
            "pkg": {"pipewire": "pipewire", "wireplumber": "wireplumber",
                    "pulse": "pulseaudio-utils"}[cid],
            "detail": "найдено" if not missing else "нет: " + ", ".join(missing),
            "source": "pkg",
        })
    # 4) Шумодав: LADSPA-плагины DeepFilterNet / RNNoise
    plugins = find_ladspa_plugins()
    have_dn = bool(plugins["deepfilter"] or plugins["rnnoise"])
    pkgs = denoise_pkg_candidates()
    api = _pipewire_major_minor()
    comps.append({
        "id": "denoise", "title": "Шумодав (DeepFilterNet / RNNoise LADSPA)",
        "ok": have_dn, "pkg": pkgs,
        "detail": (("найдено: " + ", ".join(p for p in (
            plugins["deepfilter"], plugins["rnnoise"]) if p)) if have_dn
            else "не найден — будет использован встроенный EQ"),
        "source": "download",
    })
    # 5) Автоуровень: EasyEffects (не критично, но нужно для автоусиления)
    comps.append({
        "id": "easyeffects", "title": "EasyEffects (автоуровень/нормализация)",
        "ok": has_tool("easyeffects"), "pkg": "easyeffects",
        "detail": "установлен" if has_tool("easyeffects") else "не установлен",
        "source": "pkg",
    })
    return comps

def components_missing():
    return [c for c in component_status() if not c["ok"]]

def _pipewire_major_minor():
    try:
        v = get_pipewire_version()
        return v[:2]
    except Exception:
        return (0, 0)

# --- Ресурсы шумодава: проверка ссылок и контрольные суммы ---
# RNNoise: релиз noise-suppression-for-voice v1.22, linux-rnnoise.zip
RNNOISE_RESOURCE = {
    "name": "RNNoise LADSPA (noise-suppression-for-voice v1.22)",
    "url": "https://github.com/werman/noise-suppression-for-voice/releases/download/v1.22/linux-rnnoise.zip",
    "zip_sha256": "df97df45a4ce81709ec20db75d3f771e4fcad33c5b863d1c29a87e9a49f186aa",
    "zip_size": 14274078,
    "so_name": "librnnoise_ladspa.so",
    "so_sha256": "240234d4f3e0a3a5b34be93cac1215248e9446c3b799e6bfa29f9328fd5a90e4",
    "so_member_suffix": "librnnoise_ladspa.so",
}

def check_resource_urls(timeout=8):
    """Проверяет доступность и актуальность ссылок на ресурсы шумодава.

    Для GitHub-релизов сначала спрашивает GitHub API (быстро): сверяет
    имя ассета, размер и digest (sha256) с закреплёнными в RNNOISE_RESOURCE.
    Если API недоступен — резерв: HTTP HEAD по прямой ссылке (curl/wget).
    Возвращает список: {name, url, ok, code, error, source}.
    """
    results = []
    res = RNNOISE_RESOURCE
    name, url = res["name"], res["url"]
    ok, code, err, source = False, None, None, None
    # 1) GitHub API: releases/tags/v1.22
    m = re.match(r"https://github\.com/([^/]+/[^/]+)/releases/download/([^/]+)/([^/]+)$", url)
    if m:
        repo, tag, asset_name = m.groups()
        api_url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
        try:
            req = urllib.request.Request(api_url, headers={
                "User-Agent": "soundcheck-resource-check",
                "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                code = r.status
                data = json.loads(r.read().decode("utf-8"))
            asset = None
            for a in data.get("assets", []):
                if a.get("name") == asset_name:
                    asset = a
                    break
            if asset is None:
                err = "ассет %s не найден в релизе %s" % (asset_name, tag)
            else:
                digest = asset.get("digest") or ""
                api_ok = (asset.get("size") == res.get("zip_size") or
                          res.get("zip_size") is None)
                if digest:
                    want = "sha256:" + res["zip_sha256"]
                    if digest != want:
                        err = "SHA-256 релиза не совпадает с закреплённым"
                        api_ok = False
                if api_ok:
                    ok = True
                    source = "api"
                elif not err:
                    err = "размер ассета не совпадает"
        except Exception as e:
            err = "API: %s" % e
    # 2) Резерв: прямой HEAD через curl/wget
    if not ok:
        argv = None
        if has_tool("curl"):
            argv = ["curl", "-sIL", "-m", str(timeout), "-o", "/dev/null",
                    "-w", "%{http_code}", url]
        elif has_tool("wget"):
            argv = ["wget", "--spider", "--timeout", str(timeout), url]
        if argv:
            try:
                r = subprocess.run(argv, capture_output=True, text=True,
                                   timeout=timeout + 3)
                if r.returncode == 0:
                    out = (r.stdout or "").strip()
                    hcode = int(out) if out.isdigit() else 200
                    if hcode in (200, 206, 301, 302):
                        ok, code, err, source = True, hcode, None, "head"
                elif not err:
                    err = (r.stderr or "").strip()[:200]
            except Exception as e:
                if not err:
                    err = str(e)
        elif not err:
            err = "нет curl/wget"
    results.append({"name": name, "url": url, "ok": ok,
                    "code": code, "error": err, "source": source})
    return results

def resource_check_ok():
    return all(r["ok"] for r in check_resource_urls())

def download_rnnoise_user_ladspa(progress=None):
    """Скачивает готовый librnnoise_ladspa.so в ~/.local/lib/ladspa без прав root.

    Проверяет контрольные суммы архива (SHA-256) и самого плагина. Если ссылка
    недоступна — пробует альтернативный способ (wget/curl), затем возвращает
    False. progress(msg: str) — необязательный колбэк прогресса.
    """
    def _p(msg):
        if progress:
            try:
                progress(msg)
            except Exception:
                pass
        _log_debug("[denoise] " + msg)
    if not has_tool("curl") and not has_tool("wget"):
        _p("нет curl/wget для загрузки RNNoise")
        return False
    target_dir = os.path.expanduser("~/.local/lib/ladspa")
    os.makedirs(target_dir, exist_ok=True)
    out_so = os.path.join(target_dir, RNNOISE_RESOURCE["so_name"])
    tmp = tempfile.mkdtemp(prefix="soundcheck_rnnoise_")
    zip_path = os.path.join(tmp, "rnnoise.zip")
    try:
        _p("Проверка ссылки: " + RNNOISE_RESOURCE["url"])
        # 1) Проверяем доступность ссылки (API GitHub / HEAD)
        url = RNNOISE_RESOURCE["url"]
        checked = check_resource_urls()
        if checked and not checked[0]["ok"]:
            _p("Ссылка недоступна: " + (checked[0].get("error") or "нет ответа"))
            return False
        _p("Загрузка " + RNNOISE_RESOURCE["name"] + "…")
        # 2) Скачивание архива
        dl_argv = (["curl", "-fL", url, "-o", zip_path]
                   if has_tool("curl")
                   else ["wget", "-q", url, "-O", zip_path])
        r = subprocess.run(dl_argv, shell=False, capture_output=True, text=True,
                           timeout=120)
        if r.returncode != 0 or not os.path.isfile(zip_path) or \
                os.path.getsize(zip_path) < 128:
            _p("Загрузка не удалась: " + (r.stderr or "").strip()[:150])
            return False
        # 3) Проверка SHA-256 архива
        got = file_sha(zip_path)
        if got != RNNOISE_RESOURCE["zip_sha256"]:
            _p("Несовпадение SHA-256 архива (получено %s)" % got)
            return False
        import zipfile
        with zipfile.ZipFile(zip_path, "r") as zf:
            member = None
            for m in zf.namelist():
                if m.endswith(RNNOISE_RESOURCE["so_member_suffix"]):
                    member = m
                    break
            if not member:
                _p("В архиве нет " + RNNOISE_RESOURCE["so_name"])
                return False
            with zf.open(member) as src, open(out_so + ".part", "wb") as dst:
                shutil.copyfileobj(src, dst)
        # 4) Проверка SHA-256 самого плагина
        got_so = file_sha(out_so + ".part")
        if got_so != RNNOISE_RESOURCE["so_sha256"]:
            _p("Несовпадение SHA-256 плагина (получено %s)" % got_so)
            try:
                os.remove(out_so + ".part")
            except OSError:
                pass
            return False
        os.replace(out_so + ".part", out_so)
        os.chmod(out_so, 0o644)
        _p("RNNoise установлен: " + out_so)
        return True
    except Exception as e:
        _p("Ошибка загрузки RNNoise: %s" % e)
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def install_components(progress=None, with_denoise_download=True,
                       assume_yes=False):
    """Автоустановщик недостающих системных компонентов Soundcheck.

    Проверяет компоненты (см. component_status()) и ставит недостающие:
      * пакеты дистрибутива через менеджер пакетов (sudo/pkexec/root);
      * шумодав: сначала пакеты репозитория; если плагин не появился —
        скачивает готовый RNNoise в ~/.local/lib/ladspa с проверкой SHA-256.
    progress(msg, kind) — колбэк: kind = "info"|"step"|"ok"|"warn"|"err".
    Возвращает dict: {installed:[], failed:[], missing_before:[], missing_after:[]}.
    """
    def _p(msg, kind="info"):
        _log_debug("[install] " + msg)
        if progress:
            try:
                progress(msg, kind)
            except Exception:
                pass
    before = components_missing()
    result = {"installed": [], "failed": [],
              "missing_before": [c["id"] for c in before],
              "missing_after": []}
    if not before:
        _p("Все компоненты уже установлены.", "ok")
        return result
    _p("Проверка ссылок на ресурсы…", "step")
    res_ok = resource_check_ok()
    for r in check_resource_urls():
        if r["ok"]:
            _p("Ссылка OK: %s" % r["name"], "info")
        else:
            _p("Ссылка недоступна: %s (%s)" % (r["name"], r.get("error") or r.get("code")), "warn")
    # Пакеты репозитория
    pkg_names = []
    for c in before:
        pkg = c.get("pkg")
        if isinstance(pkg, str):
            if c["id"] == "denoise":
                continue  # шумодав ставим отдельно (пакеты могут отсутствовать)
            pkg_names.append(pkg)
        elif isinstance(pkg, list):
            pkg_names.extend(pkg)
    if pkg_names:
        cmd = distro_pkg_cmd(pkg_names)
        if cmd:
            _p("Установка пакетов: %s" % " ".join(pkg_names), "step")
            if not assume_yes and not _gui_or_tty_confirm(
                    "Установить пакеты: %s\nчерез %s?" % (" ".join(pkg_names), privilege_label())):
                _p("Установка пакетов отменена пользователем.", "warn")
            else:
                if has_tool("apt-get"):
                    _p("Обновление списков пакетов…", "step")
                    _run_as_root(["apt-get", "update"])
                _p("Выполняется: " + " ".join(cmd), "step")
                rc = _run_as_root_capture(cmd, progress)
                if rc == 0:
                    for p in pkg_names:
                        result["installed"].append(p)
                    _p("Пакеты установлены.", "ok")
                else:
                    result["failed"].append("пакеты: " + " ".join(pkg_names))
                    _p("Ошибка установки пакетов (код %s)." % rc, "err")
        else:
            _p("Менеджер пакетов не найден — установите вручную: " + " ".join(pkg_names), "warn")
    # Шумодав: пакеты репозитория, затем RNNoise в user LADSPA
    plugins = find_ladspa_plugins()
    if not (plugins["deepfilter"] or plugins["rnnoise"]):
        pkgs = denoise_pkg_candidates()
        cmd = distro_pkg_cmd(pkgs)
        ok_pkg = False
        if cmd:
            _p("Шумодав: установка пакетов %s" % " ".join(pkgs), "step")
            if assume_yes or _gui_or_tty_confirm(
                    "Установить пакеты шумодава: %s\nчерез %s?" % (" ".join(pkgs), privilege_label())):
                rc = _run_as_root_capture(cmd, progress)
                ok_pkg = (rc == 0)
                plugins = find_ladspa_plugins()
                if plugins["deepfilter"] or plugins["rnnoise"]:
                    result["installed"].append("шумодав (пакет)")
                    _p("Пакет шумодава установлен.", "ok")
                else:
                    _p("Пакет шумодава не дал LADSPA-плагина.", "warn")
            else:
                _p("Установка пакета шумодава отменена.", "warn")
        if not (plugins["deepfilter"] or plugins["rnnoise"]):
            if with_denoise_download:
                if res_ok:
                    _p("Скачивание готового RNNoise в ~/.local/lib/ladspa (SHA-256 проверка)…", "step")
                    if download_rnnoise_user_ladspa(progress=lambda m: _p(m, "step")):
                        plugins = find_ladspa_plugins()
                        if plugins["rnnoise"]:
                            result["installed"].append("RNNoise LADSPA (user)")
                            _p("RNNoise LADSPA установлен.", "ok")
                    else:
                        result["failed"].append("RNNoise LADSPA")
                        _p("Не удалось загрузить RNNoise.", "err")
                else:
                    result["failed"].append("RNNoise LADSPA (ссылка недоступна)")
                    _p("Ссылка на RNNoise недоступна — проверьте интернет.", "warn")
    after = components_missing()
    result["missing_after"] = [c["id"] for c in after]
    return result

def _gui_or_tty_confirm(text):
    """Подтверждение в GUI (zenity/kdialog) или TUI (read_single_key)."""
    if not sys.stdin.isatty():
        # если запущено из GUI/без терминала — спрашиваем через zenity/kdialog
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            if has_tool("zenity"):
                r = subprocess.run(["zenity", "--question", "--text", text,
                                    "--no-markup"], capture_output=True, text=True)
                return r.returncode == 0
            if has_tool("kdialog"):
                r = subprocess.run(["kdialog", "--yesno", text], capture_output=True, text=True)
                return r.returncode == 0
        return False
    ch = read_single_key(text + " \\[y/n]: ",
                         allowed={"y", "н", "n", "т", "\r", "\n"})
    return ch in ("y", "н")

def _run_as_root_capture(argv, progress=None):
    """Выполняет команду с root-правами, отдавая прогресс построчно."""
    if os.geteuid() == 0:
        full = list(argv)
    elif has_tool("sudo"):
        full = ["sudo", *argv]
    elif has_tool("pkexec"):
        full = ["pkexec", *argv]
    elif has_tool("su"):
        full = ["su", "-c", shlex.join(argv)]
    else:
        return 127
    try:
        p = subprocess.Popen(full, shell=False, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, bufsize=1)
        for line in p.stdout:
            line = line.rstrip()
            if line:
                _log_debug("[install] " + line)
                if progress:
                    try:
                        progress(line, "step")
                    except Exception:
                        pass
        return p.wait()
    except Exception as e:
        _log_debug("[install] root cmd error: %s" % e)
        return 1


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
        res = install_components(
            progress=lambda msg, kind="info": console.print(
                ("[green]• [/green]" if kind == "ok" else
                 "[red]• [/red]" if kind == "err" else
                 "[yellow]• [/yellow]" if kind == "warn" else "[cyan]• [/cyan]") + msg),
            with_denoise_download=True, assume_yes=False)
        plugins = find_ladspa_plugins()
        if not (plugins["deepfilter"] or plugins["rnnoise"]):
            console.print("[yellow]Не удалось установить плагин шумодава — будет использован встроенный EQ.[/yellow]")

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

# === АВТОУСИЛЕНИЕ / НОРМАЛИЗАЦИЯ ВЫВОДА (горячая клавиша + браузерный мост) ===

def autogain_default_state():
    return {
        "enabled": False,
        "engine": "easyeffects",
        "ee_preset": EASYEFFECTS_PRESET_NAME,
        "easyeffects": dict(EASYEFFECTS_DEFAULT),
        "target_peak": AUTO_GAIN_TARGET_PEAK,
        "max_boost_pct": AUTO_GAIN_MAX_BOOST_PCT,
        "low_peak": AUTO_GAIN_LOW_PEAK,
        "ceiling_peak": AUTO_GAIN_CEILING_PEAK,
        "poll_interval": AUTO_GAIN_POLL_INTERVAL,
        "max_step_pct": AUTO_GAIN_MAX_STEP_PCT,
        "hysteresis_ticks": AUTO_GAIN_HYSTERESIS_TICKS,
        "silence_restore_ticks": AUTO_GAIN_SILENCE_RESTORE_TICKS,
        "devices": {},
        "calib": {},
        "watch": None,
        "saved_volume": None,
        "last_set_volume": None,
        "last": None,
        "updated": None,
    }

def _ee_settings(st):
    """Настройки EasyEffects из состояния (старые поля дополняются значениями по умолчанию)."""
    ee = dict(EASYEFFECTS_DEFAULT)
    saved = st.get("easyeffects") if isinstance(st, dict) else None
    if isinstance(saved, dict):
        for k, v in saved.items():
            ee[k] = v
    try:
        ee["autogain_target"] = float(ee["autogain_target"])
        ee["silence_threshold"] = float(ee["silence_threshold"])
        ee["maximum_history"] = int(ee["maximum_history"])
        ee["compressor_threshold"] = float(ee["compressor_threshold"])
        ee["compressor_ratio"] = max(1.0, float(ee["compressor_ratio"]))
        ee["compressor_knee"] = float(ee["compressor_knee"])
        ee["compressor_attack"] = max(0.0, float(ee["compressor_attack"]))
        ee["compressor_release"] = max(0.0, float(ee["compressor_release"]))
        ee["compressor_makeup"] = float(ee["compressor_makeup"])
        ee["limiter_threshold"] = float(ee["limiter_threshold"])
    except (TypeError, ValueError):
        ee = dict(EASYEFFECTS_DEFAULT)
    return ee

def load_autogain_state():
    try:
        with open(AUTO_GAIN_STATE, "r", encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict):
            merged = autogain_default_state()
            merged.update(st)
            return merged
    except Exception:
        pass
    return autogain_default_state()

def save_autogain_state(st):
    os.makedirs(BASE_DIR, exist_ok=True)
    st = dict(st)
    st["updated"] = datetime.now().isoformat()
    with open(AUTO_GAIN_STATE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
    return st

# === EasyEffects: движок нормализации (Autogain) и сжатия (Compressor + Limiter) ===
_EE_CAPS_CACHE = None
_EE_VERSION_CACHE = None

def easyeffects_installed():
    return has_tool("easyeffects")

def _ee_run(args, timeout=5):
    return run_cmd_full(["easyeffects", *args], timeout=timeout,
                        env={"LC_ALL": "C"})

def easyeffects_version():
    global _EE_VERSION_CACHE
    if not easyeffects_installed():
        return (0, 0, 0)
    if _EE_VERSION_CACHE is not None:
        return _EE_VERSION_CACHE
    ver = (0, 0, 0)
    _rc, out, err = run_cmd_full(["easyeffects", "--version"], timeout=3,
                                 env={"LC_ALL": "C"})
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", (out or "") + " " + (err or ""))
    if m:
        parts = [int(x) if x is not None else 0 for x in m.groups()]
        while len(parts) < 3:
            parts.append(0)
        ver = tuple(parts[:3])
        _EE_VERSION_CACHE = ver
    return ver

def easyeffects_cli_caps():
    """Определяет поддерживаемые CLI-флаги по `easyeffects --help`."""
    global _EE_CAPS_CACHE
    caps = {
        "help_ok": False,
        "service_mode": False,
        "gapplication_service": False,
        "hide_window": None,
        "load_preset": False,
        "last_loaded": False,
        "active_preset_query": None,
        "bypass": False,
    }
    if not easyeffects_installed():
        return caps
    if _EE_CAPS_CACHE is not None:
        return _EE_CAPS_CACHE
    rc, out, err = run_cmd_full(["easyeffects", "--help"], timeout=4,
                                env={"LC_ALL": "C"})
    rc2, out2, err2 = run_cmd_full(["easyeffects", "--help-gapplication"],
                                   timeout=3, env={"LC_ALL": "C"})
    txt = "\n".join([(out or ""), (err or ""), (out2 or ""), (err2 or "")])
    caps["help_ok"] = bool(txt.strip())
    if txt:
        caps["service_mode"] = "--service-mode" in txt
        caps["gapplication_service"] = "--gapplication-service" in txt
        if "--hide-window" in txt:
            caps["hide_window"] = "--hide-window"
        elif re.search(r"(?<![\w-])-w(?![\w-])", txt):
            caps["hide_window"] = "-w"
        caps["load_preset"] = (
            "--load-preset" in txt or
            bool(re.search(r"(?<![\w-])-l(?![\w-])", txt)))
        # 8.x: -a/--last-loaded-preset <input|output>
        # 7.x (ALT p11): -a/--active-presets без типа, а -s/--active-preset <input|output>
        if "--last-loaded-preset" in txt:
            caps["active_preset_query"] = ["-a", "output"]
        elif re.search(r"--active-preset(?!s)\b", txt) or \
                re.search(r"(?m)^\s*-s\b", txt):
            caps["active_preset_query"] = ["-s", "output"]
        elif re.search(r"(?m)^\s*-a\b", txt):
            caps["active_preset_query"] = ["-a"]
        caps["last_loaded"] = caps["active_preset_query"] is not None
        caps["bypass"] = (
            "--bypass" in txt or
            bool(re.search(r"(?<![\w-])-b(?![\w-])", txt)))
    _EE_CAPS_CACHE = caps
    return caps

def _ee_bypass_supported():
    caps = easyeffects_cli_caps()
    if not caps.get("help_ok"):
        return True  # help недоступен — пробуем старый путь
    return bool(caps.get("bypass"))

def _ee_active_preset_cmd():
    caps = easyeffects_cli_caps()
    if not caps.get("help_ok"):
        return ["-a", "output"]
    return caps.get("active_preset_query")

def _ee_last_loaded_supported():
    return _ee_active_preset_cmd() is not None

def easyeffects_output_dirs():
    """Каталоги output-пресетов с учётом версии EasyEffects.

    EasyEffects 8.x использует ~/.local/share/easyeffects/output,
    EasyEffects 6.x/7.x (включая ALT p10/p11) — ~/.config/easyeffects/output.
    """
    v = easyeffects_version()
    if v and v[0] > 0:
        if v[0] < 8:
            return [EASYEFFECTS_CONFIG_OUTPUT_DIR]
        return [EASYEFFECTS_OUTPUT_DIR]
    return [EASYEFFECTS_OUTPUT_DIR, EASYEFFECTS_CONFIG_OUTPUT_DIR]

def _ee_bypass_state():
    """'1' — bypass включён (обработка выключена), '2' — обработка активна, None — неизвестно."""
    if not _ee_bypass_supported():
        return None
    rc, out, err = _ee_run(["-b", "3"], timeout=3)
    if rc != 0:
        return None
    raw = (out or "").strip()
    # EasyEffects 8.x печатает 1/2, а 7.2.x (ALT) — 0/1:
    # 0 = bypass выключен (обработка активна), 1 = bypass включён.
    m = re.search(r"(?<!\d)([012])(?!\d)", raw)
    if not m:
        return None
    val = m.group(1)
    return "2" if val in ("0", "2") else "1"

def _ensure_easyeffects_installed():
    """Автоматически устанавливает EasyEffects пакетным менеджером дистрибутива."""
    global _EE_CAPS_CACHE, _EE_VERSION_CACHE
    if easyeffects_installed():
        return True
    pkg_cmd = _detect_pkg_cmd(["easyeffects"])
    if not pkg_cmd:
        _log_debug("[easyeffects] no package manager found")
        return False
    if shutil.which("apt-get"):
        _run_as_root(["apt-get", "update"])
    if not _run_as_root(pkg_cmd):
        _log_debug(f"[easyeffects] install failed: {' '.join(pkg_cmd)}")
    _EE_CAPS_CACHE = None
    _EE_VERSION_CACHE = None
    return easyeffects_installed()

def _ee_use_legacy_preset():
    """True для EasyEffects 6.x/7.x: у них другой набор полей JSON-пресета."""
    v = easyeffects_version()
    if v and v[0] > 0:
        return v[0] < 8
    caps = easyeffects_cli_caps()
    return bool(caps.get("help_ok") and
                caps.get("active_preset_query") == ["-s", "output"])

def build_easyeffects_preset(st=None):
    """JSON-пресет вывода: Autogain (нормализация) → Compressor (сжатие) → Limiter (антиклиппинг)."""
    ee = _ee_settings(st)
    legacy = _ee_use_legacy_preset()

    autogain = {
        "bypass": False,
        "input-gain": 0.0,
        "output-gain": 0.0,
        "target": ee["autogain_target"],
        "silence-threshold": ee["silence_threshold"],
        "maximum-history": ee["maximum_history"],
        "reference": EASYEFFECTS_REFERENCE,
    }
    if not legacy:
        autogain["force-silence"] = False

    compressor = {
        "bypass": False,
        "input-gain": 0.0,
        "output-gain": 0.0,
        "dry": -80.01,
        "wet": 0.0,
        "mode": "Downward",
        "attack": ee["compressor_attack"],
        "release": ee["compressor_release"],
        "threshold": ee["compressor_threshold"],
        "ratio": ee["compressor_ratio"],
        "knee": ee["compressor_knee"],
        "makeup": ee["compressor_makeup"],
    }
    if legacy:
        compressor.update({
            "release-threshold": -100.0,
            "boost-amount": 6.0,
            "boost-threshold": -72.0,
            "stereo-split": False,
            "sidechain": {
                "type": "Feed-forward",
                "mode": "RMS",
                "source": "Middle",
                "stereo-split-source": "Left/Right",
                "preamp": 0.0,
                "reactivity": 10.0,
                "lookahead": 0.0,
            },
            "hpf-mode": "off",
            "hpf-frequency": 10.0,
            "lpf-mode": "off",
            "lpf-frequency": 20000.0,
        })
    else:
        compressor["dry-wet-balance"] = 100.0
        compressor["hold"] = 0.0

    limiter = {
        "bypass": False,
        "input-gain": 0.0,
        "output-gain": 0.0,
        "threshold": ee["limiter_threshold"],
        "lookahead": 5.0,
        "attack": 5.0,
        "release": 50.0,
    }
    if legacy:
        limiter.update({
            "mode": "Herm Thin",
            "oversampling": "None",
            "dithering": "None",
            "sidechain-preamp": 0.0,
            "stereo-link": 100.0,
            "alr": False,
            "alr-attack": 5.0,
            "alr-release": 50.0,
            "alr-knee": 0.0,
            "gain-boost": True,
            "external-sidechain": False,
        })

    return {
        "output": {
            "blocklist": [],
            "plugins_order": ["autogain#0", "compressor#0", "limiter#0"],
            "autogain#0": autogain,
            "compressor#0": compressor,
            "limiter#0": limiter,
        }
    }

def write_easyeffects_preset(st=None):
    preset = build_easyeffects_preset(st)
    paths = []
    for out_dir in easyeffects_output_dirs():
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, EASYEFFECTS_PRESET_NAME + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(preset, f, ensure_ascii=False, indent=2)
        paths.append(path)
    return paths[0] if paths else EASYEFFECTS_PRESET_PATH

def easyeffects_service_running():
    try:
        if run_cmd(["pgrep", "-x", "easyeffects"], timeout=2).strip():
            return True
    except Exception:
        pass
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/comm", "r") as f:
                    if f.read().strip() == "easyeffects":
                        return True
            except Exception:
                continue
    except Exception:
        pass
    return False

def _ee_service_candidates():
    """Варианты запуска службы EasyEffects с учётом версии CLI."""
    caps = easyeffects_cli_caps()
    hide = caps.get("hide_window")
    cands = []
    if caps.get("service_mode"):
        args = ["--service-mode"]
        if hide:
            args.append(hide)
        cands.append(args)
    if caps.get("gapplication_service"):
        cands.append(["--gapplication-service"])
    if not cands:
        v = easyeffects_version()
        if v and v[0] >= 8:
            cands.append(["--service-mode", "--hide-window"])
            cands.append(["--gapplication-service"])
        else:
            # старые EasyEffects (ALT p10/p11, 6.x/7.x) используют
            # --gapplication-service вместо --service-mode
            cands.append(["--gapplication-service"])
            cands.append(["--service-mode", "--hide-window"])
    if hide and not any(hide in c for c in cands):
        cands.append([hide])
    return cands

def _ee_kill_child(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:
        pass
    deadline = time.time() + 1.0
    while time.time() < deadline and proc.poll() is None:
        time.sleep(0.05)
    if proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass

def start_easyeffects_service(timeout=8.0):
    if not easyeffects_installed():
        return False
    if easyeffects_service_running():
        return True
    for svc_args in _ee_service_candidates():
        proc = None
        try:
            proc = subprocess.Popen(
                ["easyeffects", *svc_args],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
                env=os.environ.copy())
        except Exception as e:
            _log_debug(f"[easyeffects] service start failed ({' '.join(svc_args)}): {e}")
            continue
        deadline = time.time() + timeout
        ok = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if easyeffects_service_running():
                if not _ee_bypass_supported():
                    ok = True
                    break
                rc, out, err = _ee_run(["-b", "3"], timeout=3)
                if rc == 0:
                    ok = True
                    break
            time.sleep(0.2)
        if ok:
            return True
        _ee_kill_child(proc)
        _log_debug("[easyeffects] service start attempt failed: " + " ".join(svc_args))
    return easyeffects_service_running()

def easyeffects_active_preset():
    cmd = _ee_active_preset_cmd()
    if not cmd:
        return None
    rc, out, err = _ee_run(cmd, timeout=3)
    if rc != 0:
        return None
    txt = (out or "").strip()
    if not txt:
        return None
    if ":" in txt:
        txt = txt.split(":", 1)[1].strip()
    return txt.splitlines()[0].strip() or None

def _ee_active_preset_matches(name=EASYEFFECTS_PRESET_NAME):
    active = easyeffects_active_preset()
    if not active:
        return False
    active = active.strip().strip("\"'")
    return active == name or name in active.replace("\n", " ").split()

def easyeffects_load_preset():
    rc, out, err = _ee_run(["-l", EASYEFFECTS_PRESET_NAME], timeout=5)
    if rc != 0:
        return False
    if not _ee_last_loaded_supported():
        time.sleep(0.3)
        return True
    deadline = time.time() + 2.0
    while time.time() < deadline:
        if _ee_active_preset_matches(EASYEFFECTS_PRESET_NAME):
            return True
        time.sleep(0.2)
    return False

def easyeffects_status_dict(st=None):
    installed = easyeffects_installed()
    running = installed and easyeffects_service_running()
    bypass_supported = _ee_bypass_supported()
    bypass = None
    loaded = False
    if running:
        if bypass_supported:
            bypass = _ee_bypass_state()
        if _ee_last_loaded_supported():
            loaded = _ee_active_preset_matches(EASYEFFECTS_PRESET_NAME)
        else:
            loaded = (bypass == "2") if bypass_supported else True
    active = running and loaded and (bypass == "2" if bypass_supported else True)
    preset_dirs = easyeffects_output_dirs()
    preset_path = os.path.join(preset_dirs[0], EASYEFFECTS_PRESET_NAME + ".json") if preset_dirs else EASYEFFECTS_PRESET_PATH
    return {
        "installed": installed,
        "running": running,
        "loaded": loaded,
        "bypass": bypass,  # "1" = bypass вкл (обработка выкл), "2" = обработка вкл
        "active": active,
        "preset": EASYEFFECTS_PRESET_NAME,
        "preset_path": preset_path,
    }

def _easyeffects_activate(st=None):
    """Готовит пресет, запускает службу EasyEffects, загружает пресет и включает обработку.

    Возвращает (ok, message).
    """
    if not easyeffects_installed():
        if not _ensure_easyeffects_installed():
            return False, ("EasyEffects не установлен и не удалось установить автоматически. "
                           "Установите вручную: sudo apt-get install easyeffects")
    st = st if isinstance(st, dict) else load_autogain_state()
    try:
        write_easyeffects_preset(st)
    except Exception as e:
        return False, f"не удалось записать пресет EasyEffects: {e}"
    if not start_easyeffects_service():
        return False, "не удалось запустить службу EasyEffects"
    if not easyeffects_load_preset():
        return False, "не удалось загрузить пресет 'soundcheck'"
    if _ee_bypass_supported():
        _ee_run(["-b", "2"], timeout=4)
        time.sleep(0.3)
        if not _ee_bypass_off():
            return False, "не удалось включить обработку в EasyEffects"
    else:
        _log_debug("[easyeffects] bypass command unavailable in this version")
    return True, "EasyEffects: Autogain + Compressor + Limiter активны"

def _ee_bypass_off():
    if not _ee_bypass_supported():
        return True
    return _ee_bypass_state() == "2"

def _set_output_volume_wide(pct):
    """Устанавливает громкость динамиков с допуском выше 100% (0..200)."""
    pct = max(0, min(200, int(pct)))
    rc = 1
    if has_tool("wpctl"):
        rc, _, _ = run_cmd_full(
            ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct / 100.0:.2f}"],
            env={"LC_ALL": "C"})
    if rc != 0 and has_tool("pactl"):
        rc, _, _ = run_cmd_full(
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"],
            env={"LC_ALL": "C"})
    if rc != 0:
        console.print(f"[yellow]Не удалось изменить громкость динамиков (см. {DEBUG_LOG}).[/yellow]")
        return None
    return pct

def _default_sink_name():
    if has_tool("pactl"):
        name = run_cmd(["pactl", "get-default-sink"]).strip()
        if name:
            return name
    if has_tool("wpctl"):
        out = run_cmd(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"])
        m = re.search(r'node\.name\s*=\s*"([^"]+)"', out)
        if m:
            return m.group(1)
    return None

def _peak_from_raw(data):
    """Пик (% FS) из raw PCM s16le (моно/стерео), с отрезанием заголовков AU/WAV."""
    if not data:
        return None, "нет данных захвата"
    if data.startswith(b".snd"):
        data = data[24:]
    elif data.startswith(b"RIFF"):
        data = data[44:]
    n = len(data) // 2
    if n < 8:
        return None, "нет сигнала (тишина или устройство недоступно)"
    vals = struct.unpack(f"<{n}h", data[: n * 2])
    mx = max(abs(v) for v in vals)
    peak = mx / 32768 * 100
    return peak, f"пик {peak:.1f}% FS"

class _MonitorCapture:
    """Постоянный захват монитора дефолтного sink в PipeWire.

    Нативный `pw-record --target <sink>` ошибочно линкуется к дефолтному
    источнику (микрофону), поэтому запускаем `pw-record --target 0` с
    уникальным node.name и вручную соединяем порты `pw-link`:
    <sink>:monitor_FL/FR -> soundcheck_monitor_capture:input_FL/FR.
    Один процесс живёт всё время работы watcher — без открытия/закрытия
    захвата на каждом тике.
    """
    NODE_NAME_PREFIX = "soundcheck_monitor_capture"

    def __init__(self):
        self.proc = None
        self.sink = None
        self.linked = False
        # Уникальное имя на процесс/экземпляр: иначе второй захват (one-shot
        # `--autoboost now` при работающем watcher или после аварийно
        # завершённого watcher) конфликтует с оставшимся узлом и pw-link
        # не может подключиться -> «не удалось подключить захват монитора».
        self.node_name = "%s_%d_%d" % (
            self.NODE_NAME_PREFIX, os.getpid(),
            int((time.time() * 1000) % 1000000))

    def start(self, sink=None):
        self.close()
        sink = sink or _default_sink_name()
        if not sink:
            return False
        if not has_tool("pw-record") or not has_tool("pw-link"):
            _log_debug("[autogain] pw-record/pw-link not found")
            return False
        try:
            self.proc = subprocess.Popen(
                ["pw-record", "-P", f"node.name={self.node_name}",
                 "--target", "0", "--container", "raw",
                 "--rate", str(SAMPLE_RATE), "--channels", "2",
                 "--format", "s16", "-"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL)
        except Exception as e:
            _log_debug(f"[autogain] pw-record start failed: {e}")
            return False
        self.sink = sink
        ports = []
        for _ in range(30):
            time.sleep(0.05)
            out = run_cmd(["pw-link", "-i"], timeout=1)
            ports = [ln.strip() for ln in out.splitlines()
                     if ln.strip().startswith(self.node_name + ":")]
            if len(ports) >= 2:
                break
        if not ports:
            _log_debug("[autogain] pw-record ports not found")
            self.close()
            return False
        ok = False
        for port in ports:
            suffix = port.split(":", 1)[1]
            if suffix.startswith("input_"):
                ch = suffix.split("_", 1)[1]
                src_port = f"{sink}:monitor_{ch}"
                rc, _, _ = run_cmd_full(["pw-link", src_port, port], timeout=2)
                if rc == 0:
                    ok = True
                else:
                    _log_debug(f"[autogain] pw-link {src_port}->{port} failed")
        self.linked = ok
        if not ok:
            self.close()
        return ok

    def read(self, duration):
        """Читает raw PCM за duration секунд; перезапускает захват при обрыве."""
        if (self.proc is None or self.proc.poll() is not None or
                not self.linked):
            if not self.start():
                time.sleep(min(duration, 0.3))
                return b""
        data = b""
        deadline = time.time() + duration
        while time.time() < deadline:
            r, _, _ = select.select([self.proc.stdout], [], [],
                                    max(0.0, deadline - time.time()))
            if not r:
                break
            chunk = self.proc.stdout.read(8192)
            if not chunk:
                self.close()
                break
            data += chunk
        return data

    def close(self):
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        self.linked = False

def measure_output_peak(duration=0.8):
    """Одноразовый замер пика с монитора дефолтного sink (% FS)."""
    cap = _MonitorCapture()
    try:
        if not cap.start():
            return None, "не удалось подключить захват монитора (pw-record/pw-link)"
        data = cap.read(duration)
    finally:
        cap.close()
    if not data:
        return None, "нет данных захвата монитора"
    return _peak_from_raw(data)

def list_output_sinks():
    """Опрашивает подключённые устройства вывода (sinks) и активный по умолчанию."""
    sinks = []
    default = None
    if has_tool("pactl"):
        out = run_cmd(["pactl", "list", "sinks", "short"])
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t") if "\t" in line else line.split()
            if len(parts) >= 2:
                sinks.append({"id": parts[0], "name": parts[1],
                              "state": parts[-1] if len(parts) > 2 else ""})
        default = run_cmd(["pactl", "get-default-sink"]).strip() or None
    if not sinks and has_tool("wpctl"):
        out = run_cmd(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"])
        m = re.search(r'node\.name\s*=\s*"([^"]+)"', out)
        if m:
            sinks.append({"id": "@DEFAULT", "name": m.group(1), "state": "ACTIVE"})
            default = m.group(1)
    return {"sinks": sinks, "default": default}

def _autogain_base_volume(st, cur):
    """Исходная громкость до вмешательства скрипта для нового изменения.

    Если saved_volume ещё нет — это текущая громкость. Если пользователь
    вручную менял громкость после последнего выставленного скриптом значения
    (last_set_volume), то новая «исходная» — текущая громкость.
    """
    if cur is None:
        return st.get("saved_volume")
    try:
        cur_i = int(cur)
    except (TypeError, ValueError):
        return st.get("saved_volume")
    saved = st.get("saved_volume")
    last = st.get("last_set_volume")
    if saved is None:
        return cur_i
    try:
        if last is not None and int(last) != cur_i:
            return cur_i
    except (TypeError, ValueError):
        pass
    return saved

def autoboost_rule_step(st, cur_vol, peak, monitor_mode=None):
    """Правило нормализатора + сжатия диапазона и возврата к исходной громкости.

    peak — измеренный пик монитора:
      monitor_mode == "pre"  — монитор снимает сигнал ДО регулятора громкости,
                               выходной пик = peak * cur_vol / 100;
      иначе ("post" / None)  — выходной пик = peak.

    Поведение:
      * тишина (peak <= AUTO_GAIN_SILENCE_PEAK) — не трогаем (возврат в тишине
        делает watcher после AUTO_GAIN_SILENCE_RESTORE_TICKS);
      * out_peak >= ceiling_peak — сжатие/антиклиппинг: снижаем громкость;
      * при исходной громкости (saved_volume) выходной пик в пределах
        [low_peak, ceiling_peak) — плавно возвращаем громкость к saved_volume
        (mode "restore"), чтобы после подъёма слабого сигнала не оставаться
        на завышенной громкости;
      * иначе, если out_peak < low_peak — нормализатор поднимает к target_peak
        шагом не более max_step_pct;
      * иначе (в полосе) — не трогаем.

    Возвращает (new_volume_pct | None, mode).
    """
    if peak is None or cur_vol is None:
        return None, "no-data"
    if peak <= AUTO_GAIN_SILENCE_PEAK:
        return None, "silence"
    target = float(st.get("target_peak", AUTO_GAIN_TARGET_PEAK))
    low = float(st.get("low_peak", AUTO_GAIN_LOW_PEAK))
    ceiling = float(st.get("ceiling_peak", AUTO_GAIN_CEILING_PEAK))
    max_pct = int(st.get("max_boost_pct", AUTO_GAIN_MAX_BOOST_PCT))
    step = max(1, int(st.get("max_step_pct", AUTO_GAIN_MAX_STEP_PCT)))
    pre = (monitor_mode == "pre")
    out_peak = peak * (cur_vol / 100.0) if pre else peak
    if out_peak <= 0:
        return None, "silence"
    saved = st.get("saved_volume")
    try:
        saved = int(saved) if saved is not None else None
    except (TypeError, ValueError):
        saved = None
    if saved is not None:
        saved = max(0, min(max_pct, saved))

    if out_peak >= ceiling:
        ratio = (ceiling * 0.9) / out_peak
        new = int(round(cur_vol * ratio))
        new = min(cur_vol - 1, new) if cur_vol > 0 else 0
        mode = "compress"
    elif saved is not None and cur_vol != saved:
        out_at_saved = out_peak * (saved / float(cur_vol)) if cur_vol > 0 else 0.0
        if low <= out_at_saved < ceiling:
            # при исходной громкости сигнал уже приемлем — возвращаемся к ней
            if cur_vol > saved:
                new = max(saved, cur_vol - step)
            else:
                new = min(saved, cur_vol + step)
            mode = "restore"
        elif out_peak < low:
            ratio = target / max(out_peak, 0.01)
            want = int(round(cur_vol * ratio))
            new = min(want, cur_vol + step)
            new = max(cur_vol + 1, new)
            mode = "normalize"
        else:
            return None, "idle"
    elif out_peak < low:
        ratio = target / max(out_peak, 0.01)
        want = int(round(cur_vol * ratio))
        new = min(want, cur_vol + step)
        new = max(cur_vol + 1, new)
        mode = "normalize"
    else:
        return None, "idle"
    new = max(0, min(max_pct, int(new)))
    if new == cur_vol:
        return None, mode
    return new, mode

def _watch_pid_path():
    return os.path.join(BASE_DIR, "autoboost_watch.pid")

def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False
    # зомби-процесс уже завершился (ждёт reap) — считаем его мёртвым
    try:
        with open("/proc/%d/stat" % int(pid), "rb") as f:
            data = f.read()
        idx = data.rfind(b")")
        if idx != -1 and data[idx + 2:idx + 3] == b"Z":
            return False
    except Exception:
        pass
    return True

def read_watch_pid():
    try:
        with open(_watch_pid_path(), "r", encoding="utf-8") as f:
            return int(f.read().strip())
    except Exception:
        return None

def is_autoboost_watcher_running():
    pid = read_watch_pid()
    if pid is None:
        return False
    if _pid_alive(pid):
        return True
    try:
        os.remove(_watch_pid_path())
    except OSError:
        pass
    return False

def start_autoboost_watcher(script_path=None):
    """Запускает фоновый процесс `--autoboost watch` (отвязанный от терминала)."""
    if is_autoboost_watcher_running():
        return True
    script = script_path or os.path.realpath(__file__)
    env = os.environ.copy()
    env["SOUNDCHECK_NO_INSTALL_PROMPT"] = "1"
    try:
        proc = subprocess.Popen(
            [sys.executable, script, "--autoboost", "watch", "--no-install-offer"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, env=env)
    except Exception as e:
        _log_debug(f"[autogain] watcher start failed: {e}")
        return False
    try:
        os.makedirs(BASE_DIR, exist_ok=True)
        with open(_watch_pid_path(), "w", encoding="utf-8") as f:
            f.write(str(proc.pid))
    except Exception:
        pass
    return True

def _cleanup_stale_captures():
    """Завершает зависшие pw-record-захваты soundcheck_monitor_capture*."""
    if not has_tool("pgrep"):
        return 0
    killed = 0
    out = run_cmd(["pgrep", "-f",
                   "pw-record.*node.name=soundcheck_monitor_capture"], timeout=2)
    for ln in out.splitlines():
        try:
            pid = int(ln.strip())
        except ValueError:
            continue
        if pid == os.getpid():
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed += 1
        except Exception:
            pass
    return killed

def _cmdline_of(pid):
    try:
        with open("/proc/%d/cmdline" % int(pid), "rb") as f:
            return f.read().replace(b"\x00", b" ").decode("utf-8", "ignore")
    except Exception:
        return ""

def _watcher_pids():
    """PID-ы реальных watcher-процессов soundcheck (не shell-команд с этим текстом)."""
    pids = []
    if not has_tool("pgrep"):
        return pids
    out = run_cmd(["pgrep", "-f", "soundcheck.py --autoboost watch"], timeout=2)
    for ln in out.splitlines():
        try:
            opid = int(ln.strip())
        except ValueError:
            continue
        if opid == os.getpid():
            continue
        cmd = _cmdline_of(opid)
        if cmd and not ("soundcheck.py" in cmd and "--autoboost" in cmd
                        and "watch" in cmd):
            continue
        pids.append(opid)
    return pids

def stop_autoboost_watcher():
    pids = []
    pid = read_watch_pid()
    if pid is not None and pid != os.getpid() and _pid_alive(pid):
        pids.append(pid)
    for opid in _watcher_pids():
        if opid != os.getpid() and opid not in pids:
            pids.append(opid)
    for p in pids:
        try:
            os.killpg(p, signal.SIGTERM)
        except Exception:
            try:
                os.kill(p, signal.SIGTERM)
            except Exception:
                pass
    deadline = time.time() + 2.0
    while time.time() < deadline and any(_pid_alive(p) for p in pids):
        time.sleep(0.1)
    for p in pids:
        if _pid_alive(p):
            try:
                os.killpg(p, signal.SIGKILL)
            except Exception:
                try:
                    os.kill(p, signal.SIGKILL)
                except Exception:
                    pass
    try:
        os.remove(_watch_pid_path())
    except OSError:
        pass
    _cleanup_stale_captures()
    return True

def autoboost_watch(interval=None, max_ticks=None, print_each=False):
    """Постоянный наблюдатель за цепью EasyEffects (Autogain + Compressor + Limiter).

    Не крутит громкость: EasyEffects сам держит рабочий процессор. Watch может
    раз в interval секунд проверять, что служба и пресет живы, и восстанавливать
    конфигурацию при сбое. Исходную громкость не трогает и не сохраняет.
    """
    pid_path = _watch_pid_path()
    other = read_watch_pid()
    if other is not None and other != os.getpid() and _pid_alive(other):
        if print_each:
            print("Автоусиление: фоновый watcher уже запущен (pid %d)." % other)
        return 0
    try:
        os.makedirs(BASE_DIR, exist_ok=True)
        with open(pid_path, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass

    stop_flag = {"stop": False}
    def _on_term(signum, frame):
        stop_flag["stop"] = True
    old_term = None
    try:
        old_term = signal.signal(signal.SIGTERM, _on_term)
    except Exception:
        pass

    st = load_autogain_state()
    interval = float(interval if interval is not None else st.get("poll_interval", AUTO_GAIN_POLL_INTERVAL))
    interval = max(0.8, min(5.0, interval))
    if not st.get("enabled"):
        st = autoboost_toggle(True)
        if not st.get("enabled", False):
            if print_each:
                print("Автоусиление: не удалось включить (EasyEffects).")
            try:
                os.remove(pid_path)
            except OSError:
                pass
            return 0
    ticks = 0
    if print_each:
        print(f"Автоусиление (EasyEffects): контроль каждые {interval:.1f} с (Ctrl-C — выход)")
    try:
        while not stop_flag["stop"]:
            ticks += 1
            st = load_autogain_state()
            if not st.get("enabled", False):
                break
            status = easyeffects_status_dict(st)
            changed = False
            note = None
            if not status["installed"]:
                note = "EasyEffects не установлен"
            elif not status["running"] or not status["loaded"] or status["bypass"] != "2":
                ok, msg = _easyeffects_activate(st)
                changed = ok
                note = msg
                status = easyeffects_status_dict(st)
            tick = {
                "ts": datetime.now().isoformat(),
                "engine": "easyeffects",
                "installed": status["installed"],
                "running": status["running"],
                "loaded": status["loaded"],
                "bypass": status["bypass"],
                "active": status["active"],
                "volume": get_speaker_volume_pct(),
                "note": note,
            }
            fresh = load_autogain_state()
            fresh["watch"] = tick
            save_autogain_state(fresh)
            if print_each and changed:
                print(f"[easyeffects] конфигурация восстановлена: {note}")
            if max_ticks is not None and ticks >= max_ticks:
                break
            slept = 0.0
            while slept < interval and not stop_flag["stop"]:
                time.sleep(0.1)
                slept += 0.1
    except KeyboardInterrupt:
        if print_each:
            print("\nАвтоусиление: контроль остановлен.")
    finally:
        if old_term is not None:
            try:
                signal.signal(signal.SIGTERM, old_term)
            except Exception:
                pass
        try:
            if read_watch_pid() == os.getpid():
                os.remove(pid_path)
        except OSError:
            pass
    return ticks

def autoboost_now(target_peak=None, max_boost_pct=None, duration=0.8, headless=False):
    """Нормализация вывода через EasyEffects: записывает пресет
    'soundcheck' (Autogain + Compressor + Limiter), запускает службу EasyEffects
    и включает обработку. Возвращает dict с результатом."""
    st = load_autogain_state()
    if target_peak is not None or max_boost_pct is not None:
        st = _autoboost_legacy_set_target(st, target_peak, max_boost_pct)
    ok, msg = _easyeffects_activate(st)
    cur = get_speaker_volume_pct()
    st_new = load_autogain_state()
    st_new["enabled"] = bool(ok)
    st_new["saved_volume"] = None
    st_new["last_set_volume"] = None
    st_new["watch"] = None
    st_new["last"] = {
        "ts": datetime.now().isoformat(),
        "mode": "now",
        "ok": bool(ok),
        "message": msg,
        "engine": "easyeffects",
    }
    save_autogain_state(st_new)
    if ok:
        try:
            start_autoboost_watcher()
        except Exception as e:
            _log_debug(f"[autogain] watcher start failed: {e}")
    status = easyeffects_status_dict(st_new)
    return {"ok": ok, "message": msg, "engine": "easyeffects",
            "enabled": bool(ok), "speaker_volume_pct": cur,
            "status": status, "error": None if ok else msg,
            "target_peak": st_new.get("target_peak", AUTO_GAIN_TARGET_PEAK),
            "max_boost_pct": st_new.get("max_boost_pct", AUTO_GAIN_MAX_BOOST_PCT),
            "peak_pct": None}

def _autoboost_legacy_set_target(st, target_peak=None, max_boost_pct=None):
    """Совместимость: старые поля цель/макс громкости сохраняем (не управляют EasyEffects)."""
    st = dict(st)
    if target_peak is not None:
        try:
            st["target_peak"] = max(20.0, min(92.0, float(target_peak)))
        except (TypeError, ValueError):
            pass
    if max_boost_pct is not None:
        try:
            st["max_boost_pct"] = max(100, min(200, int(max_boost_pct)))
        except (TypeError, ValueError):
            pass
    save_autogain_state(st)
    return st

def autoboost_toggle(enabled=None):
    st = load_autogain_state()
    new_enabled = (not st["enabled"]) if enabled is None else bool(enabled)
    if new_enabled:
        ok, msg = _easyeffects_activate(st)
        fresh = load_autogain_state()
        fresh["enabled"] = bool(ok)
        fresh["saved_volume"] = None
        fresh["last_set_volume"] = None
        fresh["watch"] = None
        fresh["last"] = {
            "ts": datetime.now().isoformat(),
            "mode": "enable" if ok else "enable-failed",
            "ok": bool(ok),
            "message": msg,
            "engine": "easyeffects",
        }
        save_autogain_state(fresh)
        if ok:
            try:
                start_autoboost_watcher()
            except Exception as e:
                _log_debug(f"[autogain] watcher start failed: {e}")
        return fresh
    # выключение: снимаем обработку (bypass on), watcher останавливаем
    try:
        stop_autoboost_watcher()
    except Exception as e:
        _log_debug(f"[autogain] stop watcher failed: {e}")
    fresh = load_autogain_state()
    fresh["enabled"] = False
    fresh["saved_volume"] = None
    fresh["last_set_volume"] = None
    fresh["watch"] = None
    fresh["last"] = {
        "ts": datetime.now().isoformat(),
        "mode": "disable",
        "ok": True,
        "message": "Автоусиление выключено",
        "engine": "easyeffects",
    }
    save_autogain_state(fresh)
    if easyeffects_installed() and easyeffects_service_running() and _ee_bypass_supported():
        try:
            _ee_run(["-b", "1"], timeout=4)
        except Exception as e:
            _log_debug(f"[easyeffects] bypass on failed: {e}")
    return fresh

def autoboost_dashboard_line():
    st = load_autogain_state()
    ee = _ee_settings(st)
    cur = get_speaker_volume_pct()
    status = easyeffects_status_dict(st)
    if status["active"]:
        state = "[green]ВКЛ[/green]"
    elif st["enabled"]:
        state = "[yellow]ВКЛ·неактивно[/yellow]"
    else:
        state = "[dim]Выкл[/dim]"
    if status["running"]:
        eng = "EasyEffects работает"
    elif status["installed"]:
        eng = "EasyEffects не запущен"
    else:
        eng = "EasyEffects не установлен"
    line = (f"{state} | {eng} | цель {ee['autogain_target']:.1f} dB | "
            f"лимит {ee['limiter_threshold']:.1f} dB")
    if cur is not None:
        line += f" | громкость {cur}%"
    return line

def autoboost_status():
    st = load_autogain_state()
    cur = get_speaker_volume_pct()
    ee = _ee_settings(st)
    status = easyeffects_status_dict(st)
    return {
        "enabled": st["enabled"],
        "engine": "easyeffects",
        "target_peak": st.get("target_peak", AUTO_GAIN_TARGET_PEAK),
        "max_boost_pct": st.get("max_boost_pct", AUTO_GAIN_MAX_BOOST_PCT),
        "low_peak": st.get("low_peak", AUTO_GAIN_LOW_PEAK),
        "ceiling_peak": st.get("ceiling_peak", AUTO_GAIN_CEILING_PEAK),
        "poll_interval": st.get("poll_interval", AUTO_GAIN_POLL_INTERVAL),
        "max_step_pct": st.get("max_step_pct", AUTO_GAIN_MAX_STEP_PCT),
        "saved_volume": st.get("saved_volume"),
        "speaker_volume_pct": cur,
        "devices": st.get("devices") or {},
        "watch": st.get("watch"),
        "watcher_running": is_autoboost_watcher_running(),
        "last": st.get("last"),
        "updated": st.get("updated"),
        "preset": EASYEFFECTS_PRESET_NAME,
        "easyeffects": ee,
        "easyeffects_status": status,
    }

def autoboost_set_target(target_peak=None, max_boost_pct=None,
                         low_peak=None, ceiling_peak=None):
    st = load_autogain_state()
    if low_peak is not None:
        st["low_peak"] = max(5.0, min(45.0, float(low_peak)))
    if ceiling_peak is not None:
        st["ceiling_peak"] = max(60.0, min(99.0, float(ceiling_peak)))
    if target_peak is not None:
        st["target_peak"] = max(20.0, min(92.0, float(target_peak)))
    if max_boost_pct is not None:
        st["max_boost_pct"] = max(100, min(200, int(max_boost_pct)))
    if st["target_peak"] <= st["low_peak"]:
        st["low_peak"] = max(5.0, st["target_peak"] - 10.0)
    if st["target_peak"] >= st["ceiling_peak"]:
        st["ceiling_peak"] = min(99.0, st["target_peak"] + 10.0)
    save_autogain_state(st)
    return autoboost_status()

def autoboost_menu():
    console.clear()
    st = load_autogain_state()
    ee = _ee_settings(st)
    status = easyeffects_status_dict(st)
    console.print("[bold cyan]Автоусиление и нормализация вывода[/bold cyan]\n")
    console.print(f"  Состояние: {'[bold green]ВКЛ[/bold green]' if st['enabled'] else 'Выкл'}")
    console.print(f"  Движок: EasyEffects | цель Autogain {ee['autogain_target']:.1f} dB | "
                  f"сжатие {ee['compressor_threshold']:.1f} dB @ {ee['compressor_ratio']:.1f}:1 | "
                  f"лимит {ee['limiter_threshold']:.1f} dB")
    console.print(f"  Служба: {'работает' if status['running'] else 'выключена'} | "
                  f"пресет: {'загружен' if status['loaded'] else 'не загружен'} | "
                  f"обработка: {'вкл' if status['bypass'] == '2' else 'выкл'}")
    cur = get_speaker_volume_pct()
    console.print(f"  Текущая громкость: {cur if cur is not None else '?'}%")
    if st.get("last"):
        console.print(f"  Последняя операция: {st['last']}")
    console.print("\n  [1] Нормализовать сейчас   [2] Вкл/Выкл   [3] Устройства вывода   [q] назад")
    ch = read_line_choice("Выбор: ").strip().lower()
    if ch == "1":
        res = autoboost_now()
        if res.get("ok"):
            console.print(f"[green]{res.get('message')}[/green]")
        else:
            console.print(f"[red]Не удалось: {res.get('error')}[/red]")
    elif ch == "2":
        new = autoboost_toggle()
        console.print(f"[green]Автоусиление {'включено' if new['enabled'] else 'выключено'}.[/green]")
    elif ch == "3":
        dev = list_output_sinks()
        console.print(f"Устройства вывода: {len(dev['sinks'])}, по умолчанию: {dev['default'] or '—'}")
        for s in dev["sinks"]:
            console.print(f"  {s['name']} [{s.get('state', '')}]"
                          + (" [bold green]*[/bold green]" if s["name"] == dev["default"] else ""))

# === МОСТ БРАУЗЕРНОГО КОННЕКТОРА (файловый inbox/outbox) ===
def bridge_ensure_dirs():
    os.makedirs(BRIDGE_INBOX, exist_ok=True)
    os.makedirs(BRIDGE_OUTBOX, exist_ok=True)

_BRIDGE_LOCK = threading.Lock()

def bridge_execute(req):
    """Выполняет команду моста (dict) и возвращает ответ (dict)."""
    rid = str(req.get("id") or "")
    cmd = str(req.get("cmd", "status")).strip().lower()
    result = {"id": rid, "ok": True, "cmd": cmd,
              "ts": datetime.now().isoformat()}
    try:
        if cmd in ("status", "info"):
            result["status"] = "ok"
            result["state"] = autoboost_status()
        elif cmd == "now":
            res = autoboost_now(headless=True)
            ok_now = bool(res.get("ok"))
            result["status"] = "ok" if ok_now else "error"
            result["ok"] = ok_now
            result["result"] = res
            if not ok_now:
                result["error"] = res.get("error") or "не удалось нормализовать"
        elif cmd == "toggle":
            new = autoboost_toggle()
            result["status"] = "ok"
            result["state"] = {"enabled": new["enabled"],
                               "speaker_volume_pct": get_speaker_volume_pct()}
        elif cmd == "enable":
            new = autoboost_toggle(True)
            result["status"] = "ok"
            result["state"] = {"enabled": new["enabled"],
                               "speaker_volume_pct": get_speaker_volume_pct()}
        elif cmd == "disable":
            new = autoboost_toggle(False)
            result["status"] = "ok"
            result["state"] = {"enabled": new["enabled"],
                               "speaker_volume_pct": get_speaker_volume_pct()}
        elif cmd == "set_target":
            new = autoboost_set_target(
                target_peak=req.get("target_peak"),
                max_boost_pct=req.get("max_boost_pct"),
                low_peak=req.get("low_peak"),
                ceiling_peak=req.get("ceiling_peak"))
            result["status"] = "ok"
            result["state"] = new
        elif cmd == "devices":
            result["status"] = "ok"
            result["devices"] = list_output_sinks()
        else:
            result["ok"] = False
            result["status"] = "unknown"
            result["error"] = f"unknown cmd: {cmd}"
    except Exception as e:
        result["ok"] = False
        result["status"] = "error"
        result["error"] = str(e)
    return result

def bridge_handle_item(path):
    fname = os.path.basename(path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            req = json.load(f)
        if not isinstance(req, dict):
            raise ValueError("not a JSON object")
    except Exception as e:
        _log_debug(f"[bridge] bad inbox file {fname}: {e}")
        try:
            os.remove(path)
        except Exception:
            pass
        return None
    if not req.get("id"):
        req["id"] = os.path.splitext(fname)[0]
    with _BRIDGE_LOCK:
        result = bridge_execute(req)
    try:
        with open(os.path.join(BRIDGE_OUTBOX, f"{result['id']}.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    except Exception as e:
        _log_debug(f"[bridge] outbox write fail: {e}")
    try:
        os.remove(path)
    except Exception:
        pass
    return result

def _bridge_http_handler_class():
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "SoundcheckBridge/1.0"

        def log_message(self, fmt, *args):
            pass  # тихо, без спама в консоль

        def _send_json(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def _client_allowed(self):
            # Запрос должен идти от Tampermonkey/GM_xmlhttpRequest: кастомный
            # заголовок X-Soundcheck-Client. Page-JS не может его выставить без
            # CORS-preflight (OPTIONS), который сервер отклоняет; Origin не
            # проверяем — Tampermonkey в Firefox может передавать Origin страницы.
            return self.headers.get(BRIDGE_HTTP_HEADER, "").strip().lower() == "tampermonkey"

        def do_OPTIONS(self):
            self._send_json(403, {"ok": False, "error": "CORS preflight not allowed"})

        def do_GET(self):
            self._send_json(405, {"ok": False, "error": "use POST /cmd"})

        def do_POST(self):
            if self.path.split("?", 1)[0] not in ("/cmd", "/"):
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            if not self._client_allowed():
                self._send_json(403, {"ok": False, "error": "forbidden"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if length <= 0 or length > 65536:
                self._send_json(400, {"ok": False, "error": "bad content length"})
                return
            try:
                raw = self.rfile.read(length)
                req = json.loads(raw.decode("utf-8"))
                if not isinstance(req, dict):
                    raise ValueError("not a JSON object")
            except Exception as e:
                self._send_json(400, {"ok": False, "error": f"bad json: {e}"})
                return
            with _BRIDGE_LOCK:
                result = bridge_execute(req)
            self._send_json(200, result)
    return Handler

_BRIDGE_HTTP_SERVER = {"server": None, "thread": None}

def start_bridge_http_server(port=None):
    """Поднимает локальный HTTP-мост на 127.0.0.1 (для Tampermonkey в Firefox ESR).

    Если порт не задан явно, перебирает 8765..8770 (или значение
    SOUNDCHECK_BRIDGE_PORT) и записывает выбранный порт в bridge/http_port.txt.
    """
    if _BRIDGE_HTTP_SERVER["server"] is not None:
        return _BRIDGE_HTTP_SERVER["server"]
    if port is not None:
        candidates = [int(port)]
    elif os.environ.get("SOUNDCHECK_BRIDGE_PORT"):
        candidates = [int(os.environ["SOUNDCHECK_BRIDGE_PORT"])]
    else:
        candidates = list(BRIDGE_HTTP_PORTS)
    httpd = None
    for use_port in candidates:
        try:
            httpd = http.server.ThreadingHTTPServer(
                (BRIDGE_HTTP_HOST, use_port), _bridge_http_handler_class())
            break
        except OSError as e:
            _log_debug(f"[bridge] http bind {BRIDGE_HTTP_HOST}:{use_port} failed: {e}")
            httpd = None
    if httpd is None:
        return None
    t = threading.Thread(target=httpd.serve_forever, daemon=True,
                         name="soundcheck-bridge-http")
    t.start()
    _BRIDGE_HTTP_SERVER["server"] = httpd
    _BRIDGE_HTTP_SERVER["thread"] = t
    try:
        os.makedirs(BRIDGE_DIR, exist_ok=True)
        with open(BRIDGE_HTTP_PORT_FILE, "w", encoding="utf-8") as f:
            f.write(str(httpd.server_address[1]))
    except Exception:
        pass
    return httpd

def stop_bridge_http_server():
    srv = _BRIDGE_HTTP_SERVER.get("server")
    if srv is not None:
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
    _BRIDGE_HTTP_SERVER["server"] = None
    _BRIDGE_HTTP_SERVER["thread"] = None
    try:
        if os.path.isfile(BRIDGE_HTTP_PORT_FILE):
            os.remove(BRIDGE_HTTP_PORT_FILE)
    except OSError:
        pass

def bridge_http_status():
    """Сводка о локальном HTTP-мосте: слушает ли, на каком порту, статус службы."""
    info = {"listening": False, "port": None, "service": None, "url": None,
            "in_process": _BRIDGE_HTTP_SERVER.get("server") is not None}
    srv = _BRIDGE_HTTP_SERVER.get("server")
    if srv is not None:
        info["port"] = srv.server_address[1]
        info["listening"] = True
    # порт из файла (мог записать другой процесс — systemd-служба моста)
    try:
        with open(BRIDGE_HTTP_PORT_FILE, "r", encoding="utf-8") as f:
            p = int(f.read().strip())
        if info["port"] is None:
            info["port"] = p
    except Exception:
        pass
    candidates = [info["port"]] if info["port"] else []
    for p in BRIDGE_HTTP_PORTS:
        if p not in candidates:
            candidates.append(p)
    if not info["listening"]:
        for p in candidates:
            try:
                with socket.create_connection((BRIDGE_HTTP_HOST, int(p)), timeout=0.25):
                    info["listening"] = True
                    info["port"] = p
                    break
            except Exception:
                continue
    if info["listening"] and info["port"]:
        info["url"] = f"http://{BRIDGE_HTTP_HOST}:{info['port']}/cmd"
    if has_tool("systemctl"):
        rc, out, _ = run_cmd_full(
            ["systemctl", "--user", "is-active", "soundcheck-bridge.service"], timeout=2)
        state = (out or "").strip() or ("active" if rc == 0 else "inactive")
        rc2, out2, _ = run_cmd_full(
            ["systemctl", "--user", "is-enabled", "soundcheck-bridge.service"], timeout=2)
        enabled = (out2 or "").strip()
        info["service"] = state + ("" if enabled != "disabled" else " (disabled)")
    return info

def bridge_http_activate(with_systemd=True):
    """Поднимает HTTP-мост сейчас.

    Если установлена пользовательская служба моста (systemd --user) — включает
    её с флагом --bridge-http и запускает; иначе поднимает HTTP-сервер в
    текущем процессе (и сообщает, что он умрёт вместе с ним).
    """
    if with_systemd and has_tool("systemctl"):
        try:
            rc, _, _ = run_cmd_full(
                ["systemctl", "--user", "enable", "soundcheck-bridge.service"], timeout=5)
            rc2, _, _ = run_cmd_full(
                ["systemctl", "--user", "restart", "soundcheck-bridge.service"], timeout=8)
            if rc == 0 and rc2 == 0:
                for _ in range(20):
                    time.sleep(0.25)
                    info = bridge_http_status()
                    if info["listening"]:
                        return True, info
            else:
                # службы может не быть — падаем на in-process вариант
                pass
        except Exception:
            pass
    srv = start_bridge_http_server()
    if srv is None:
        return False, bridge_http_status()
    return True, bridge_http_status()

def bridge_http_dashboard_line():
    info = bridge_http_status()
    if info["listening"]:
        return (f"[green]слушает[/green] {info['url']}"
                + (f" | служба: {info['service']}" if info["service"] else ""))
    return ("[dim]не запущен[/dim]"
            + (f" | служба: {info['service']}" if info["service"] else "")
            + " — включите: soundcheck.py --bridge-http-now или systemctl --user enable --now soundcheck-bridge")

def _download_dirs():
    """Каталоги загрузок браузера, куда Tampermonkey/GM_download пишет файлы."""
    dirs = []
    env = os.environ.get("SOUNDCHECK_DOWNLOAD_DIR", "").strip()
    if env:
        dirs.append(os.path.expanduser(env))
    if has_tool("xdg-user-dir"):
        d = run_cmd(["xdg-user-dir", "DOWNLOAD"]).strip()
        if d:
            dirs.append(d)
    try:
        with open(os.path.expanduser("~/.config/user-dirs.dirs"),
                  "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("XDG_DOWNLOAD_DIR="):
                    val = line.split("=", 1)[1].strip().strip('"')
                    val = val.replace("$HOME", os.path.expanduser("~"))
                    dirs.append(val)
    except Exception:
        pass
    try:
        for prof in glob.glob(os.path.expanduser("~/.mozilla/firefox/*/prefs.js")):
            with open(prof, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "browser.download.dir" in line:
                        m = re.search(r'"browser\.download\.dir"\s*,\s*"([^"]+)"', line)
                        if m:
                            dirs.append(m.group(1))
    except Exception:
        pass
    dirs.append(os.path.join(os.path.expanduser("~"), "Downloads"))
    out = []
    for d in dirs:
        if d and os.path.isdir(d) and d not in out:
            out.append(d)
    return out

def bridge_process_once():
    bridge_ensure_dirs()
    processed = 0
    # 1) классический inbox моста
    for fname in sorted(os.listdir(BRIDGE_INBOX)):
        path = os.path.join(BRIDGE_INBOX, fname)
        if os.path.isdir(path) or not fname.endswith(".json"):
            continue
        if bridge_handle_item(path) is not None:
            processed += 1
    # 2) файлы-команды из папки загрузок браузера (GM_download, Firefox)
    for ddir in _download_dirs():
        try:
            for fname in sorted(os.listdir(ddir)):
                if not (fname.startswith("soundcheck-cmd-") and fname.endswith(".json")):
                    continue
                path = os.path.join(ddir, fname)
                if os.path.isfile(path):
                    if bridge_handle_item(path) is not None:
                        processed += 1
        except Exception as e:
            _log_debug(f"[bridge] download dir scan {ddir} failed: {e}")
    return processed

def bridge_serve(interval=0.3):
    bridge_ensure_dirs()
    print(f"Браузерный коннектор: inbox → {BRIDGE_INBOX}")
    print(f"                      outbox → {BRIDGE_OUTBOX}")
    print(f"                      Downloads → {', '.join(_download_dirs()) or 'не найден'}")
    if _BRIDGE_HTTP_SERVER.get("server") is not None:
        srv = _BRIDGE_HTTP_SERVER["server"]
        print(f"HTTP-мост включён: http://{BRIDGE_HTTP_HOST}:{srv.server_address[1]}/cmd")
    print("Ctrl-C для выхода.")
    last_watch_check = 0.0
    while True:
        try:
            bridge_process_once()
            if time.time() - last_watch_check >= 2.0:
                last_watch_check = time.time()
                st = load_autogain_state()
                if st.get("enabled") and not is_autoboost_watcher_running():
                    start_autoboost_watcher()
        except Exception as e:
            _log_debug(f"[bridge] loop error: {e}")
        time.sleep(interval)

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
    t.add_row("13", "Автоусиление", "—", autoboost_dashboard_line())
    info_http = bridge_http_status()
    http_status = ("[green]OK[/green]" if info_http["listening"]
                   else "[dim]не запущен[/dim]")
    t.add_row("14", "HTTP-мост браузера", http_status,
              bridge_http_dashboard_line())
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
    try:
        rinfo = allowed_rates_for_system()
        if rinfo["fixed"]:
            recs.append(f"[yellow]• Одночастотная карта ({rinfo['note']}): "
                        f"allowed-rates ограничен ею — примените профиль [7] или "
                        f"быстрый фикс [11] п.4.[/yellow]")
    except Exception:
        pass
    try:
        einfo = audio_energy_issues()
        if einfo["issues"]:
            recs.append("[yellow]• Энергосбережение может ронять звук "
                        f"({einfo['platform']}): пункт [11] п.1 — защита от "
                        f"падения звука в энергорежимах.[/yellow]")
        if einfo["risky"]:
            recs.append("[yellow]• SOF/ACPI: без необходимости не отключайте "
                        "power_save через /etc/modprobe.d (риск отказа звука "
                        "после перезагрузки).[/yellow]")
    except Exception:
        pass
    for r in recs:
        console.print(r)

def bridge_http_menu():
    console.clear()
    console.print("[bold cyan]HTTP-мост браузера (локальный, 127.0.0.1)[/bold cyan]\n")
    info = bridge_http_status()
    if info["listening"]:
        console.print(f"  Статус: [green]работает[/green] — {info['url']}")
    else:
        console.print("  Статус: [dim]не запущен[/dim]")
    if info.get("service"):
        console.print(f"  Служба: {info['service']} (soundcheck-bridge.service)")
    else:
        console.print("  Служба: [dim]не установлена[/dim]")
    console.print("\n  [1] Активировать HTTP-мост   [q] назад")
    ch = read_line_choice("Выбор: ").strip().lower()
    if ch == "1":
        ok, info = bridge_http_activate()
        if ok and info.get("url"):
            console.print(f"[green]HTTP-мост активен: {info['url']}"
                          + (f" | служба: {info['service']}" if info.get("service") else "")
                          + "[/green]")
        else:
            console.print("[red]Не удалось запустить HTTP-мост.[/red]")

MENU = (
    "\n[bold cyan] 1[/bold cyan] Дашборд   [bold cyan] 5[/bold cyan] Коллизии   "
    "[bold cyan] 9[/bold cyan] Sweep-тест  [bold cyan]12[/bold cyan] Отчёт\n"
    "[bold cyan] 2[/bold cyan] VU-метр   [bold cyan] 6[/bold cyan] Буфер      "
    "[bold cyan]10[/bold cyan] Бэкапы     [bold cyan] 0[/bold cyan] Выход\n"
    "[bold cyan] 3[/bold cyan] PipeWire  [bold cyan] 7[/bold cyan] Профили\n"
    "[bold cyan] 4[/bold cyan] KDE       [bold cyan] 8[/bold cyan] Шумодав\n"
    "[bold cyan]11[/bold cyan] Быстрый фикс   [bold cyan]13[/bold cyan] Автоусиление   "
    "[bold cyan]14[/bold cyan] HTTP-мост   [bold cyan]15[/bold cyan] Удалить программу\n"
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
    # Автовыбор профиля из каталога при обнаружении оборудования: только когда
    # профиль ещё не выбран или был выбран автоматически (ручной не трогаем).
    if not os.environ.get("SOUNDCHECK_NO_AUTO_PROFILE"):
        try:
            rec = maybe_auto_apply_profile()
            if rec.get("applied"):
                console.print(f"[green]Авто-профиль: {rec['profile']} "
                              f"(quantum {rec['quantum']}, {rec['quantum']/rec['rate']*1000:.1f} мс)[/green] "
                              f"[dim]{rec['reason']}[/dim]")
            elif rec.get("message"):
                _log_debug("[auto-profile] " + rec["message"])
        except Exception as e:
            _log_debug(f"[auto-profile] error: {e}")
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
        elif ch == "13":
            autoboost_menu()
        elif ch == "14":
            bridge_http_menu()
        elif ch == "15":
            uninstall_mode()
        elif ch in ("m", "ь"):
            console.clear(); render_dashboard()
        if ch not in ("1", "m"):
            wait_action()

# === УСТАНОВКА В ПРОСТРАНСТВО ПОЛЬЗОВАТЕЛЯ (без root) ===
def _install_paths():
    home = os.path.expanduser("~")
    bindir = os.path.join(home, ".local", "bin")
    appsdir = os.path.join(home, ".local", "share", "applications")
    unitdir = os.path.join(home, ".config", "systemd", "user")
    return {
        "bin": bindir,
        "apps": appsdir,
        "unit": unitdir,
        "soundcheck": os.path.join(bindir, "soundcheck.py"),
        "gui": os.path.join(bindir, "soundcheck_gui.py"),
        "desktop": os.path.join(appsdir, "soundcheck-gui.desktop"),
        "service": os.path.join(unitdir, "soundcheck-bridge.service"),
        "connector": os.path.join(BASE_DIR, "soundcheck-connector.user.js"),
        "native_host": os.path.join(bindir, "soundcheck-native-host"),
        "nm_manifest": os.path.join(home, ".mozilla", "native-messaging-hosts",
                                    "soundcheck.json"),
        "extension": os.path.join(BASE_DIR, "firefox-extension"),
    }

def user_install():
    """Копирует скрипты в ~/.local/bin, создаёт .desktop и systemd --user unit моста."""
    print("[install] Установка Soundcheck в пространство пользователя...")
    src_dir = os.path.dirname(os.path.realpath(__file__))
    paths = _install_paths()
    for d in (paths["bin"], paths["apps"], paths["unit"], BASE_DIR):
        os.makedirs(d, exist_ok=True)
    installed = []

    def copy_one(name, dst):
        src = os.path.join(src_dir, name)
        if not os.path.isfile(src):
            return False
        if os.path.realpath(src) == os.path.realpath(dst):
            return True
        shutil.copy2(src, dst)
        os.chmod(dst, 0o755)
        installed.append(dst)
        return True

    if not copy_one("soundcheck.py", paths["soundcheck"]):
        print("[install] не найден исходный soundcheck.py")
        return False
    if not copy_one("soundcheck_gui.py", paths["gui"]):
        print("[install] soundcheck_gui.py не найден — GUI пропущен")

    conn_src = os.path.join(src_dir, "soundcheck-connector.user.js")
    if os.path.isfile(conn_src):
        shutil.copy2(conn_src, paths["connector"])
        installed.append(paths["connector"])

    # Firefox extension: native messaging host + манифест + файлы расширения
    py = shutil.which("python3") or sys.executable or "/usr/bin/python3"
    nh_txt = (
        "#!/bin/sh\n"
        f'exec "{py}" "{paths["soundcheck"]}" --native-messaging\n'
    )
    with open(paths["native_host"], "w", encoding="utf-8") as f:
        f.write(nh_txt)
    os.chmod(paths["native_host"], 0o755)
    installed.append(paths["native_host"])

    os.makedirs(os.path.dirname(paths["nm_manifest"]), exist_ok=True)
    nm = {
        "name": "soundcheck",
        "description": "Soundcheck autogain control",
        "path": paths["native_host"],
        "type": "stdio",
        "allowed_extensions": ["soundcheck@local"],
    }
    with open(paths["nm_manifest"], "w", encoding="utf-8") as f:
        json.dump(nm, f, ensure_ascii=False, indent=2)
    installed.append(paths["nm_manifest"])

    ext_src = os.path.join(src_dir, "firefox-extension")
    if os.path.isdir(ext_src):
        os.makedirs(paths["extension"], exist_ok=True)
        for fn in sorted(os.listdir(ext_src)):
            sp = os.path.join(ext_src, fn)
            if os.path.isfile(sp):
                shutil.copy2(sp, os.path.join(paths["extension"], fn))
        installed.append(paths["extension"] + "/")

    desktop_txt = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Soundcheck GUI\n"
        "Comment=Диагностика и настройка звука Linux\n"
        f"Exec={paths['gui']}\n"
        "Icon=audio-card\n"
        "Terminal=false\n"
        "Categories=AudioVideo;Audio;Utility;\n"
    )
    with open(paths["desktop"], "w", encoding="utf-8") as f:
        f.write(desktop_txt)
    installed.append(paths["desktop"])

    service_txt = (
        "[Unit]\n"
        "Description=Soundcheck browser bridge (inbox/outbox + HTTP статус)\n"
        "After=pipewire.service\n\n"
        "[Service]\n"
        f"ExecStart={paths['soundcheck']} --bridge --bridge-http\n"
        "Restart=on-failure\n"
        "RestartSec=2\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    with open(paths["service"], "w", encoding="utf-8") as f:
        f.write(service_txt)
    installed.append(paths["service"])

    if has_tool("systemctl"):
        run_cmd_full(["systemctl", "--user", "daemon-reload"], timeout=5)
        # перезапускаем работающий мост, чтобы подхватил новую версию/HTTP-мост
        run_cmd_full(["systemctl", "--user", "try-restart",
                      "soundcheck-bridge.service"], timeout=5)

    # перезапускаем watcher, чтобы работал уже новый установленный код
    try:
        was_enabled = bool(load_autogain_state().get("enabled", False))
        if is_autoboost_watcher_running() or was_enabled:
            stop_autoboost_watcher()
        if was_enabled:
            start_autoboost_watcher(script_path=paths["soundcheck"])
    except Exception as e:
        _log_debug(f"[install] watcher restart failed: {e}")

    print("[install] Установлено:")
    for p in installed:
        print("  " + p)
    if paths["bin"] not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"\n[!] Каталог {paths['bin']} не в PATH. Добавьте в ~/.profile или ~/.bashrc:")
        print('    export PATH="$HOME/.local/bin:$PATH"')
    print("\nАвтозапуск моста (для браузерного коннектора):")
    print("    systemctl --user enable --now soundcheck-bridge.service")
    print("Горячая клавиша — привязать команду:")
    print(f"    {paths['soundcheck']} --hotkey  (или добавьте --target N)")
    print("Коннектор для браузера (импортировать в Tampermonkey/Violentmonkey):")
    print(f"    {paths['connector']}")
    print("Расширение Firefox (управление автоусилением, native messaging):")
    print(f"    {paths['extension']}/manifest.json — загрузить через about:debugging → Временное дополнение,")
    print(f"    либо собрать .xpi; native-host: {paths['native_host']},")
    print(f"    манифест: {paths['nm_manifest']}")
    return True

def _uninstall_out(progress, msg):
    if progress:
        try:
            progress(msg)
        except Exception:
            pass
    else:
        print(msg)

def _uninstall_remove(path, removed, progress):
    """Удаляет файл/каталог и добавляет путь в список удалённого."""
    if not os.path.lexists(path):
        return False
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
            removed.append(path + "/")
        else:
            os.remove(path)
            removed.append(path)
        return True
    except Exception as e:
        _uninstall_out(progress, "[uninstall] Не удалось удалить %s: %s" % (path, e))
        return False

def _terminate_pid(pid):
    if not pid or pid <= 0 or pid == os.getpid():
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    deadline = time.time() + 0.8
    while time.time() < deadline and _pid_alive(pid):
        time.sleep(0.05)
    if _pid_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass

def _soundcheck_procs_with(arg):
    pids = []
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            pid = int(name)
            if pid == os.getpid():
                continue
            cmd = _cmdline_of(pid)
            if not cmd or "soundcheck_gui.py" in cmd:
                continue
            if "soundcheck.py" not in cmd and "/soundcheck" not in cmd:
                continue
            if arg in cmd:
                pids.append(pid)
    except Exception:
        pass
    return pids

def _uninstall_stop_processes(progress=None, close_gui=True):
    """Останавливает watcher, мост, native-host, трей и (опционально) GUI."""
    try:
        stop_autoboost_watcher()
    except Exception:
        pass
    try:
        if easyeffects_installed() and easyeffects_service_running() and _ee_bypass_supported():
            _ee_run(["-b", "1"], timeout=4)
    except Exception:
        pass
    runtime = os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.cache")
    uid = os.getuid()
    sock = os.path.join(runtime, "soundcheck-gui-%s.sock" % uid)
    lock = os.path.join(runtime, "soundcheck-tray-%s.lock" % uid)
    if close_gui and os.path.exists(sock):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.connect(sock)
                s.sendall(b"quit\n")
            time.sleep(0.4)
        except Exception:
            pass
    try:
        with open(lock, "r", encoding="utf-8") as f:
            pid = int((f.read().strip() or "0"))
        if pid > 0 and pid != os.getpid():
            cmd = _cmdline_of(pid)
            if "soundcheck_gui.py" in cmd and "--tray" in cmd:
                _terminate_pid(pid)
    except Exception:
        pass
    for pid in _soundcheck_procs_with("--bridge"):
        _terminate_pid(pid)
    for pid in _soundcheck_procs_with("--native-messaging"):
        _terminate_pid(pid)

def user_uninstall(close_gui=True, progress=None):
    """Полное удаление пользовательской установки Soundcheck.

    Удаляются программа, ярлык, systemd-служба, расширение Firefox и
    native-host, пользовательские LADSPA-плагины, пресет EasyEffects,
    конфиги PipeWire, состояние, бэкапы, KDE-трей и фоновые процессы.
    Системные пакеты дистрибутива не удаляются.
    """
    paths = _install_paths()
    removed = []
    config_paths = [
        PW_CLOCK_CONF, *LEGACY_CLOCK_CONFS,
        VOICE_FILTER_CONF, VOICE_FILTER_CONF + ".paused",
        MIC_CHAIN_CONF, EASYEFFECTS_PRESET_PATH,
        EASYEFFECTS_CONFIG_PRESET_PATH, DEBUG_LOG,
    ]
    had_audio_conf = any(os.path.isfile(p) for p in (
        PW_CLOCK_CONF, *LEGACY_CLOCK_CONFS, VOICE_FILTER_CONF, MIC_CHAIN_CONF))
    if has_tool("systemctl"):
        run_cmd_full(["systemctl", "--user", "disable", "--now",
                      "soundcheck-bridge.service"], timeout=5)
    _uninstall_stop_processes(progress, close_gui=close_gui)
    # Вернуть исходный уровень микрофона, сохранённый шумодавом
    try:
        prev_vol = pop_denoise_prev_vol()
        if prev_vol is not None:
            set_mic_volume_pct(prev_vol)
    except Exception:
        pass
    # Конфиги PipeWire/EasyEffects и лог
    for p in config_paths:
        _uninstall_remove(p, removed, progress)
    # Пользовательские LADSPA-плагины, скачанные Soundcheck
    ladspa_dir = os.path.expanduser("~/.local/lib/ladspa")
    for fn in ("librnnoise_ladspa.so", "libdeep_filter_ladspa.so"):
        _uninstall_remove(os.path.join(ladspa_dir, fn), removed, progress)
    try:
        if os.path.isdir(ladspa_dir) and not os.listdir(ladspa_dir):
            os.rmdir(ladspa_dir)
            removed.append(ladspa_dir + "/")
    except OSError:
        pass
    # Файлы установки (вне BASE_DIR)
    for key in ("soundcheck", "gui", "desktop", "service",
                "native_host", "nm_manifest"):
        _uninstall_remove(paths[key], removed, progress)
    _uninstall_remove(os.path.join(paths["apps"], "soundcheck.desktop"),
                      removed, progress)
    sym = os.path.join(paths["bin"], "soundcheck")
    if os.path.islink(sym):
        try:
            tgt = os.path.realpath(sym)
            if tgt == os.path.realpath(paths["soundcheck"]) or \
                    "soundcheck.py" in os.readlink(sym):
                _uninstall_remove(sym, removed, progress)
        except OSError:
            pass
    # Состояние, профили, бэкапы, bridge, расширение и коннектор
    _uninstall_remove(paths["extension"], removed, progress)
    _uninstall_remove(paths["connector"], removed, progress)
    _uninstall_remove(BASE_DIR, removed, progress)
    # Runtime-файлы GUI/трея
    runtime = os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.cache")
    uid = os.getuid()
    for fn in ("soundcheck-gui-%s.sock" % uid, "soundcheck-tray-%s.lock" % uid):
        _uninstall_remove(os.path.join(runtime, fn), removed, progress)
    if has_tool("systemctl"):
        run_cmd_full(["systemctl", "--user", "daemon-reload"], timeout=5)
    if had_audio_conf:
        try:
            restart_pipewire_stack()
            wait_wp_ready()
        except Exception:
            pass
    if removed:
        _uninstall_out(progress, "[uninstall] Удалено (%d):" % len(removed))
        for p in removed:
            _uninstall_out(progress, "  " + p)
    else:
        _uninstall_out(progress, "[uninstall] Установленных файлов и настроек Soundcheck не найдено.")
    _uninstall_out(progress, "[uninstall] Системные пакеты (PipeWire, alsa-utils, tkinter и т. п.) не удалялись.")
    return True

def uninstall_mode():
    """Интерактивный режим удаления в TUI."""
    console.clear()
    console.print(Panel(
        "[bold red]Полное удаление Soundcheck[/bold red]\n\n"
        "Будут удалены программа, плагины и пользовательские компоненты,\n"
        "конфиги PipeWire, шумодав, бэкапы, расширение Firefox,\n"
        "systemd-служба моста, фоновые процессы и KDE-трей.\n\n"
        "Системные пакеты (PipeWire, alsa-utils, tkinter и т. п.) не удаляются.",
        title="Режим удаления", border_style="red"))
    try:
        ans = input("Введите 'да' для полного удаления (любое другое — отмена): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        console.print("\nОтменено.")
        return
    if ans not in ("да", "д", "yes", "y"):
        console.print("[yellow]Удаление отменено.[/yellow]")
        return
    user_uninstall(close_gui=True)
    console.print("[green]Soundcheck удалён. Завершение работы…[/green]")
    sys.exit(0)

def is_installed_location():
    """True, если скрипт запущен из места пользовательской установки (~/.local/bin)."""
    try:
        return os.path.realpath(__file__) == os.path.realpath(_install_paths()["soundcheck"])
    except Exception:
        return False

def maybe_offer_install():
    """Если скрипт запущен не из ~/.local/bin и есть интерактивный ввод —
    предлагает установить его в пользовательское окружение. Возвращает True,
    если установка была выполнена."""
    if is_installed_location():
        return False
    if os.environ.get("SOUNDCHECK_NO_INSTALL_PROMPT"):
        return False
    if not sys.stdin.isatty():
        return False
    target = _install_paths()["soundcheck"]
    try:
        ans = input(
            f"Скрипт запущен не из места установки ({target}).\n"
            "Установить в пользовательское окружение ~/.local/bin? [y/n]: "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    if ans not in ("y", "д", "yes", "да"):
        return False
    ok = user_install()
    if ok:
        print(f"\nГотово. Запускать можно так: {target}")
    return ok

def _nm_read_exact(stream, n):
    buf = b""
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf

def native_messaging_loop():
    """Native messaging host для Firefox-расширения (stdio: 4 байта длины + JSON)."""
    real_out = sys.stdout.buffer
    try:
        sys.stdout = sys.stderr  # console.print не должен ломать протокол
    except Exception:
        pass
    stream_in = sys.stdin.buffer
    while True:
        hdr = _nm_read_exact(stream_in, 4)
        if not hdr:
            break
        try:
            length = struct.unpack("<I", hdr)[0]
        except Exception:
            break
        if length <= 0 or length > 4 * 1024 * 1024:
            break
        raw = _nm_read_exact(stream_in, length)
        if not raw:
            break
        try:
            req = json.loads(raw.decode("utf-8"))
        except Exception:
            continue
        if not isinstance(req, dict):
            continue
        with _BRIDGE_LOCK:
            resp = bridge_execute(req)
        data = json.dumps(resp, ensure_ascii=False).encode("utf-8")
        try:
            real_out.write(struct.pack("<I", len(data)))
            real_out.write(data)
            real_out.flush()
        except Exception:
            break
    return 0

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
    parser.add_argument("--profile-catalog", action="store_true",
                        help="Показать каталог пресетов по оборудованию и автовыбор профиля")
    parser.add_argument("--auto-profile", action="store_true",
                        help="Подобрать и применить профиль из каталога по CPU и устройству вывода")
    parser.add_argument("--use-case", choices=["playback", "gaming", "lowlat", "record"],
                        default=None,
                        help="Сценарий для автопрофиля: playback (браузер/локально), gaming, lowlat/record")
    parser.add_argument("--no-auto-profile", action="store_true",
                        help="Не применять авто-профиль при запуске")
    parser.add_argument("--fix-rate", action="store_true",
                        help="Исправить частоту для карт с единственной аппаратной частотой "
                             "(allowed-rates = реальные частоты карты, ресемплинг)")
    parser.add_argument("--energy-fix", action="store_true",
                        help="Защита от падения звука в энергорежимах (power_save / SOF / USB)")
    parser.add_argument("--rollback", metavar="N", type=int, help="Откатить снапшот N")
    parser.add_argument("--report", action="store_true", help="Отчёт")
    parser.add_argument("--denoise", action="store_true", help="Шумодав вкл/выкл")
    parser.add_argument("--reset", action="store_true", help="Принудительный сброс конфигов пользователя (с бэкапом)")
    parser.add_argument("--install", action="store_true",
                        help="Установить в пространство пользователя (~/.local/bin, .desktop, systemd --user)")
    parser.add_argument("--autoboost", nargs="?", const="now", default=None,
                        choices=["status", "now", "toggle", "enable", "disable", "devices", "watch"],
                        help="Автоусиление/нормализация вывода: status|now|toggle|enable|disable|devices|watch")
    parser.add_argument("--hotkey", action="store_true",
                        help="Режим горячей клавиши: автоусиление одной строкой без меню (сочетается с --autoboost)")
    parser.add_argument("--target", type=float, default=None,
                        help="Цель пика нормализации, %% (20..92, по умолчанию из состояния)")
    parser.add_argument("--bridge", action="store_true",
                        help="Демона файлового моста для браузерного коннектора (inbox/outbox + Downloads)")
    parser.add_argument("--bridge-http", action="store_true",
                        help="Дополнительно поднять локальный HTTP-мост (127.0.0.1:8765–8770)")
    parser.add_argument("--bridge-http-now", action="store_true",
                        help="Включить и запустить HTTP-мост через systemd --user (soundcheck-bridge.service)")
    parser.add_argument("--bridge-http-status", action="store_true",
                        help="Показать статус HTTP-моста (порт, служба)")
    parser.add_argument("--bridge-once", action="store_true",
                        help="Обработать один батч команд моста и выйти")
    parser.add_argument("--native-messaging", action="store_true",
                        help="Режим native messaging host для Firefox-расширения (stdio)")
    parser.add_argument("--no-install-offer", action="store_true",
                        help="Не предлагать установку в ~/.local/bin при запуске из репозитория")
    args = parser.parse_args()
    if args.native_messaging:
        sys.exit(native_messaging_loop())
    if args.install:
        sys.exit(0 if user_install() else 1)
    if not args.no_install_offer:
        maybe_offer_install()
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
    if args.profile_catalog:
        console.print("[bold cyan]Каталог пресетов по оборудованию[/bold cyan]")
        for c in PROFILE_CATALOG:
            console.print(f"  [cyan]{c['id']}[/cyan] → {c['profile']} (quantum {c['quantum']}): "
                          f"{c['title']}\n    [dim]{c['note']}[/dim]")
        rec = select_catalog_profile(args.use_case)
        console.print(f"\n[bold]Для этой системы:[/bold] {rec['profile']} "
                      f"(quantum {rec['quantum']}, {rec['quantum']/rec['rate']*1000:.1f} мс) — "
                      f"CPU {rec['cpu']}, вывод: {rec['output']['category'] or 'unknown'} "
                      f"({rec['output']['name'] or '—'})\n[dim]{rec['reason']}[/dim]")
        return
    if args.auto_profile or (use_case := getattr(args, "use_case", None)) is not None:
        rec = maybe_auto_apply_profile(use_case, force=True, verbose=True)
        if not rec.get("applied"):
            console.print(f"[yellow]{rec.get('message')}[/yellow]"); return
        console.print(f"[green]{rec['message']}[/green]: {rec['reason']}")
        return
    if args.fix_rate:
        res = fix_fixed_rate_cards()
        console.print(f"[green]Частота исправлена: allowed-rates {res['allowed']}, "
                      f"rate {res['rate']} Гц ({res['note']}); "
                      f"ресемплинг включён. Конфиг: {res['path']}[/green]")
        return
    if args.energy_fix:
        energy_protect_fix(clear_screen=False, assume_yes=False)
        return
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
    if args.bridge_http_status:
        info = bridge_http_status()
        print(f"HTTP-мост: {'работает' if info['listening'] else 'не запущен'}"
              + (f" | {info['url']}" if info.get("url") else "")
              + (f" | служба: {info['service']}" if info.get("service") else ""))
        return
    if args.bridge_http_now:
        ok, info = bridge_http_activate()
        if ok and info.get("url"):
            print(f"HTTP-мост активен: {info['url']}"
                  + (f" | служба: {info['service']}" if info.get("service") else ""))
            return
        print("HTTP-мост не запущен: " + (
            f"служба {info.get('service')}" if info.get("service")
            else "нет systemd-службы и не удалось поднять порт 8765–8770"))
        sys.exit(1)
    if args.bridge:
        if args.bridge_http:
            start_bridge_http_server()
        bridge_serve(); return
    if args.bridge_once:
        n = bridge_process_once()
        print(f"Мост обработан: {n} команд")
        return
    if args.autoboost or args.hotkey:
        action = args.autoboost or "now"
        if args.hotkey and args.autoboost is None:
            action = "now"
        if action == "status":
            st = autoboost_status()
            status = st.get("easyeffects_status") or {}
            ee = st.get("easyeffects") or {}
            print(f"Автоусиление: {'ВКЛ' if st['enabled'] else 'ВЫКЛ'} | "
                  f"движок EasyEffects | Autogain {ee.get('autogain_target', 0):.1f} dB | "
                  f"лимит {ee.get('limiter_threshold', 0):.1f} dB | "
                  f"служба {'работает' if status.get('running') else 'выключена'} | "
                  f"пресет {'загружен' if status.get('loaded') else 'не загружен'} | "
                  f"обработка {'вкл' if status.get('bypass') == '2' else 'выкл'} | "
                  f"громкость {st.get('speaker_volume_pct')}%")
            return
        if action == "devices":
            dev = list_output_sinks()
            print(f"Устройства вывода (sinks): {len(dev['sinks'])}")
            for s in dev["sinks"]:
                mark = " *" if s["name"] == dev["default"] else ""
                print(f"  {s['name']} [{s.get('state', '')}]{mark}")
            print(f"По умолчанию: {dev['default'] or '—'}")
            return
        if action == "watch":
            autoboost_watch(print_each=True)
            return
        if action == "toggle":
            new = autoboost_toggle()
            print(f"Автоусиление {'включено' if new['enabled'] else 'выключено'}.")
            return
        if action == "enable":
            new = autoboost_toggle(True)
            if new["enabled"]:
                print("Автоусиление включено.")
            else:
                print(f"Автоусиление не включено: {new.get('last', {}).get('message', 'ошибка')}")
                sys.exit(1)
            return
        if action == "disable":
            new = autoboost_toggle(False)
            print("Автоусиление выключено.")
            return
        # action == "now"
        res = autoboost_now(target_peak=args.target)
        if res.get("ok"):
            print(f"Автоусиление: {res.get('message', 'ок')}")
        else:
            print(f"Автоусиление: не удалось — {res.get('error')}")
            sys.exit(1)
        return
    main_loop()

if __name__ == "__main__":
    main()
