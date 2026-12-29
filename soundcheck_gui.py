#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# soundcheck_gui.py — графическая оболочка (Tkinter) для soundcheck.py
#
# Особенности:
#   * лаконичная монохромная карточная раскладка: статусы — пиктограммами,
#     ключевые действия — крупными кнопками, подробности — по наведению;
#   * прямой коннект к soundcheck.py (импорт модуля): статусы читаются из тех
#     же функций, что и TUI (check_* / autoboost_status / bridge_http_status /
#     component_status), управление вызывает те же действия — без разбора
#     текста TUI и без промежуточных файлов;
#   * автоустановщик недостающих компонентов (шумодав RNNoise/DeepFilterNet,
#     alsa-utils, rich, tkinter, pipewire/wireplumber, EasyEffects) с окном
#     установщика: ввод пароля sudo, живой журнал процесса, прогресс.

import os
import sys
import re
import shlex
import struct
import shutil
import socket
import threading
import subprocess
import queue
try:
    import tkinter as tk
    from tkinter import ttk, messagebox
except ImportError:
    # имена пакетов по дистрибутиву: ALT Linux (rpm+apt) — python3-modules-tkinter,
    # Fedora/RHEL — python3-tkinter, Arch — tk, Debian/Ubuntu/openSUSE — python3-tk
    def _pkg_name():
        try:
            rel = open("/etc/os-release", "r", errors="ignore").read().lower()
        except Exception:
            rel = ""
        if shutil.which("pacman"):
            return "tk"
        if "alt" in rel or (shutil.which("apt-get") and not shutil.which("dpkg-query") and shutil.which("rpm")):
            return "python3-modules-tkinter"
        if shutil.which("dnf"):
            return "python3-tkinter"
        return "python3-tk"
    pkg = _pkg_name()
    cmd = (["apt-get", "install", "-y", pkg] if shutil.which("apt-get") else
           ["dnf", "install", "-y", pkg] if shutil.which("dnf") else
           ["zypper", "install", "-y", pkg] if shutil.which("zypper") else
           ["pacman", "-S", "--noconfirm", pkg] if shutil.which("pacman") else None)
    print(f"Модуль 'tkinter' не установлен (требуется пакет {pkg}).")
    installed = False
    if cmd and sys.stdin.isatty():
        try:
            ans = input(f"Установить автоматически ({' '.join(cmd)})? [y/n]: ").strip().lower()
            if ans in ("y", "д", "н", "yes", "да"):
                elev = ["sudo"] if (os.geteuid() != 0 and shutil.which("sudo")) else (["pkexec"] if (os.geteuid() != 0 and shutil.which("pkexec")) else [])
                installed = (subprocess.run([*elev, *cmd], check=False).returncode == 0)
        except (EOFError, KeyboardInterrupt):
            print()
    if installed:
        import tkinter as tk
        from tkinter import ttk, messagebox
    else:
        sys.exit(1)

_here = os.path.dirname(os.path.realpath(__file__))
for _d in (
    os.path.expanduser("~/.local/bin"),
    os.path.expanduser("~/.local/share/soundcheck"),
    _here,
):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)
# приоритет: каталог самого GUI (соседний soundcheck.py) — первым
if _here in sys.path:
    sys.path.remove(_here)
sys.path.insert(0, _here)

try:
    import soundcheck as sc
except ImportError:
    print("Ошибка: не найден модуль soundcheck.py (положите его рядом с GUI или в ~/.local/bin)")
    sys.exit(1)

# === ПАЛИТРА И ПИКТОГРАММЫ (монохром) ======================================
BG = "#0f172a"          # фон окна
CARD = "#1e293b"        # карточка
CARD_HOVER = "#273549"
FG = "#e2e8f0"
FG_DIM = "#94a3b8"
FG_OK = "#a7f3d0"       # светлый зелёный (монохромная подсветка «хорошо»)
FG_WARN = "#fde68a"
FG_ERR = "#fecaca"
BORDER = "#334155"

# Пиктограммы нарисованы через Canvas: простые фигуры, не зависят от шрифтов.
PICTO_CHECK = "check"
PICTO_WARN = "warn"
PICTO_ERR = "err"
PICTO_OFF = "off"


class PicIcon(tk.Canvas):
    """Маленькая векторная пиктограмма (монохром) на Canvas."""

    def __init__(self, parent, kind="ok", size=34, bg=CARD, **kw):
        super().__init__(parent, width=size, height=size, bg=bg,
                         highlightthickness=0, bd=0, **kw)
        self.size = size
        self.kind = kind
        self._draw()

    def set_kind(self, kind):
        if kind != self.kind:
            self.kind = kind
            self._draw()

    def _draw(self):
        self.delete("all")
        s = self.size
        c = s / 2.0
        if self.kind in ("ok", "on"):
            color = FG_OK
            # круг + галочка
            r = s * 0.40
            self.create_oval(c - r, c - r, c + r, c + r, outline=color, width=2)
            self.create_line(c - r * 0.45, c + r * 0.05, c - r * 0.12, c + r * 0.38,
                             fill=color, width=2.5, capstyle=tk.ROUND)
            self.create_line(c - r * 0.12, c + r * 0.38, c + r * 0.5, c - r * 0.35,
                             fill=color, width=2.5, capstyle=tk.ROUND)
        elif self.kind == "warn":
            color = FG_WARN
            p = s * 0.40
            pts = (c, c - p, c - p * 0.95, c + p * 0.7, c + p * 0.95, c + p * 0.7)
            self.create_polygon(pts, outline=color, fill="", width=2)
            self.create_line(c, c - p * 0.35, c, c + p * 0.25, fill=color, width=2.2)
            self.create_oval(c - 1.6, c + p * 0.42, c + 1.6, c + p * 0.42 + 3.2,
                             fill=color, outline=color)
        elif self.kind == "err":
            color = FG_ERR
            r = s * 0.40
            self.create_oval(c - r, c - r, c + r, c + r, outline=color, width=2)
            o = r * 0.42
            self.create_line(c - o, c - o, c + o, c + o, fill=color, width=2.5, capstyle=tk.ROUND)
            self.create_line(c - o, c + o, c + o, c - o, fill=color, width=2.5, capstyle=tk.ROUND)
        else:  # "off"
            color = FG_DIM
            r = s * 0.40
            self.create_oval(c - r, c - r, c + r, c + r, outline=color, width=2)


class StatusCard(tk.Frame):
    """Карточка-статус: пиктограмма + заголовок + краткое значение."""

    def __init__(self, parent, title, on_click=None, actions=None, **kw):
        super().__init__(parent, bg=CARD, **kw)
        self.title = title
        self.on_click = on_click
        self.icon = PicIcon(self, "off", size=36, bg=CARD)
        self.icon.grid(row=0, column=0, rowspan=2, padx=(12, 8), pady=10)
        self.lbl_title = tk.Label(self, text=title, bg=CARD, fg=FG_DIM,
                                  font=("Sans", 9), anchor="w")
        self.lbl_title.grid(row=0, column=1, sticky="sw", padx=(0, 10), pady=(9, 0))
        self.lbl_val = tk.Label(self, text="…", bg=CARD, fg=FG,
                                font=("Sans", 12, "bold"), anchor="w")
        self.lbl_val.grid(row=1, column=1, sticky="nw", padx=(0, 10), pady=(0, 9))
        self.lbl_detail = tk.Label(self, text="", bg=CARD, fg=FG_DIM,
                                   font=("Sans", 8), anchor="w", justify="left")
        self.lbl_detail.grid(row=2, column=0, columnspan=2, sticky="ew",
                             padx=12, pady=(0, 8))
        self._actions_frame = None
        self._action_btns = []
        if actions:
            self._actions_frame = tk.Frame(self, bg=CARD)
            self._actions_frame.grid(row=3, column=0, columnspan=2, sticky="ew",
                                      padx=12, pady=(0, 10))
            for i, spec in enumerate(actions):
                text, cb = spec[0], spec[1]
                btn = FlatButton(self._actions_frame, text, cb, accent=(i == 0))
                btn.pack(side=tk.LEFT, padx=(0 if i == 0 else 4, 4))
                self._action_btns.append(btn)
        self.columnconfigure(1, weight=1)
        self.bind("<Button-1>", self._click)
        for w in (self.icon, self.lbl_title, self.lbl_val, self.lbl_detail):
            w.bind("<Button-1>", self._click)

    def _click(self, _e):
        if self.on_click:
            self.on_click()

    def set(self, kind, value, detail=""):
        self.icon.set_kind(kind)
        self.lbl_val.configure(text=str(value))
        color = {"ok": FG_OK, "on": FG_OK, "warn": FG_WARN,
                 "err": FG_ERR, "off": FG_DIM}.get(kind, FG)
        self.lbl_val.configure(fg=color if kind in ("ok", "on", "warn", "err") else FG)
        self.lbl_detail.configure(text=detail)
        if self._actions_frame:
            if kind in ("warn", "err"):
                self._actions_frame.grid()
            else:
                self._actions_frame.grid_remove()


class FlatButton(tk.Button):
    """Плоская монохромная кнопка."""

    def __init__(self, parent, text, command=None, accent=False, **kw):
        bg = "#e2e8f0" if accent else CARD_HOVER
        fg = "#0f172a" if accent else FG
        super().__init__(parent, text=text, command=command, bg=bg, fg=fg,
                         activebackground="#cbd5e1" if accent else "#334155",
                         activeforeground=fg, relief=tk.FLAT, bd=0,
                         padx=14, pady=8, font=("Sans", 10, "bold" if accent else "normal"),
                         cursor="hand2", highlightthickness=0, **kw)
        self._accent = accent

    def set_text(self, text):
        self.configure(text=text)


class InstallWindow(tk.Toplevel):
    """Окно автоустановщика компонентов: пароль sudo, журнал, прогресс.

    Пароль запрашивается один раз на всю установку и передаётся sudo через
    временный SUDO_ASKPASS-скрипт (каталог 0700, файл пароля 0600) и нигде не
    логируется. Для сенсорных экранов по клику на поле пароля появляется
    встроенная экранная клавиатура.
    """

    def __init__(self, parent, missing, on_done=None):
        super().__init__(parent)
        self.title("Soundcheck — установка компонентов")
        self.geometry("760x680")
        self.configure(bg=BG)
        self.minsize(660, 560)
        self.transient(parent)
        self.grab_set()
        self.on_done = on_done
        self.missing = missing
        self.q = queue.Queue()
        self.proc = None
        self.askpass_dir = None
        self._closing = False
        self._notified = False
        self._install_finished = False
        self._kb_visible = False
        self._kb_layout = "en"
        self._kb_shift = False
        self._kb_letter_btns = []
        self._build()
        self.after(80, self._poll_queue)

    def _build(self):
        tk.Label(self, text="Недостающие компоненты", bg=BG, fg=FG,
                 font=("Sans", 13, "bold")).pack(anchor="w", padx=16, pady=(14, 2))
        names = ", ".join(c["title"] for c in self.missing) or "—"
        tk.Label(self, text=names, bg=BG, fg=FG_DIM, font=("Sans", 9),
                 wraplength=590, justify="left").pack(anchor="w", padx=16, pady=(0, 10))

        # строка пароля
        pw_frame = tk.Frame(self, bg=BG)
        pw_frame.pack(fill=tk.X, padx=16, pady=(0, 8))
        tk.Label(pw_frame, text="Пароль sudo:", bg=BG, fg=FG,
                 font=("Sans", 10)).pack(side=tk.LEFT)
        self.pw_var = tk.StringVar()
        self.ent_pw = tk.Entry(pw_frame, textvariable=self.pw_var, show="•",
                               bg=CARD, fg=FG, insertbackground=FG,
                               relief=tk.FLAT, font=("Sans", 10))
        self.ent_pw.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8, ipady=4)
        tk.Label(pw_frame, text="(нужен, если нет прав root)", bg=BG,
                 fg=FG_DIM, font=("Sans", 8)).pack(side=tk.LEFT)
        self.ent_pw.bind("<Return>", lambda _e: self.start())
        self.ent_pw.bind("<Button-1>", self._on_pw_click)
        self.ent_pw.bind("<FocusIn>", self._on_pw_click)

        # Экранная клавиатура создаётся скрытой и появляется при касании
        # поля пароля (поддержка сенсорных экранов).
        self._build_keyboard()

        self.lbl_status = tk.Label(self, text="Готово к установке", bg=BG, fg=FG_DIM,
                                   font=("Sans", 9), anchor="w")
        self.lbl_status.pack(fill=tk.X, padx=16)

        self.prog = ttk.Progressbar(self, mode="indeterminate")
        self.prog.pack(fill=tk.X, padx=16, pady=(4, 8))

        self.txt = tk.Text(self, height=12, bg="#0b1220", fg=FG, insertbackground=FG,
                           font=("Monospace", 9), relief=tk.FLAT, padx=8, pady=6,
                           state=tk.DISABLED, wrap=tk.WORD)
        self.txt.pack(fill=tk.BOTH, expand=True, padx=16)

        btns = tk.Frame(self, bg=BG)
        btns.pack(fill=tk.X, padx=16, pady=12)
        self.btn_start = FlatButton(btns, "Установить", self.start, accent=True)
        self.btn_start.pack(side=tk.RIGHT)
        self.btn_close = FlatButton(btns, "Закрыть", self._close)
        self.btn_close.pack(side=tk.RIGHT, padx=(0, 8))

    def log(self, msg):
        self.txt.configure(state=tk.NORMAL)
        self.txt.insert(tk.END, msg + "\n")
        self.txt.see(tk.END)
        self.txt.configure(state=tk.DISABLED)

    # --- экранная клавиатура для сенсорных экранов -------------------------
    def _build_keyboard(self):
        self.kb_frame = tk.Frame(self, bg=CARD, highlightbackground=BORDER,
                                 highlightthickness=1)
        self._kb_grid = tk.Frame(self.kb_frame, bg=CARD)
        self._kb_grid.pack(fill=tk.X, padx=6, pady=6)
        for col in range(10):
            self._kb_grid.columnconfigure(col, weight=1, uniform="kb")
        self._render_keyboard()

    def _kb_key(self, row, col, text, cmd, colspan=1, accent=False):
        bg = "#e2e8f0" if accent else CARD_HOVER
        fg = "#0f172a" if accent else FG
        b = tk.Button(self._kb_grid, text=text, command=cmd, bg=bg, fg=fg,
                      activebackground="#cbd5e1" if accent else "#334155",
                      activeforeground=fg, relief=tk.FLAT, bd=0,
                      padx=4, pady=6, font=("Sans", 11, "bold" if accent else "normal"),
                      takefocus=0, highlightthickness=0, cursor="hand2")
        b.grid(row=row, column=col, columnspan=colspan, sticky="ew", padx=2, pady=2)
        return b

    def _render_keyboard(self):
        for w in self._kb_grid.winfo_children():
            w.destroy()
        self._kb_letter_btns = []
        if self._kb_layout == "ru":
            rows = ("1234567890", "йцукенгшщз", "фывапролдж", "ячсмить")
        else:
            rows = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm")
        symbols = "@#$%&-_.!?"

        for i, ch in enumerate(rows[0]):
            self._kb_key(0, i, ch, lambda c=ch: self._kb_insert(c))
        for i, ch in enumerate(rows[1]):
            b = self._kb_key(1, i, ch.upper() if self._kb_shift else ch,
                             lambda c=ch: self._kb_insert(c.upper() if self._kb_shift else c))
            self._kb_letter_btns.append((b, ch))
        for i, ch in enumerate(rows[2]):
            b = self._kb_key(2, i, ch.upper() if self._kb_shift else ch,
                             lambda c=ch: self._kb_insert(c.upper() if self._kb_shift else c))
            self._kb_letter_btns.append((b, ch))

        self._kb_shift_btn = self._kb_key(
            3, 0, "⇧", self._kb_toggle_shift,
            accent=self._kb_shift)
        for i, ch in enumerate(rows[3]):
            b = self._kb_key(3, i + 1, ch.upper() if self._kb_shift else ch,
                             lambda c=ch: self._kb_insert(c.upper() if self._kb_shift else c))
            self._kb_letter_btns.append((b, ch))
        self._kb_key(3, 8, "⌫", self._kb_backspace, colspan=2)

        for i, ch in enumerate(symbols):
            self._kb_key(4, i, ch, lambda c=ch: self._kb_insert(c))

        layout_text = "РУС" if self._kb_layout == "en" else "EN"
        self._kb_key(5, 0, layout_text, self._kb_toggle_layout, colspan=2)
        self._kb_key(5, 2, "Пробел", lambda: self._kb_insert(" "), colspan=3)
        self._kb_key(5, 5, "Очистить", self._kb_clear, colspan=2)
        self._kb_key(5, 7, "Скрыть", self._hide_keyboard)
        self._kb_key(5, 8, "Ввод", self.start, colspan=2, accent=True)

    def _on_pw_click(self, _event=None):
        if not self._install_finished and not self._closing:
            self._show_keyboard()

    def _show_keyboard(self):
        if self._kb_visible or self._closing:
            return
        try:
            self.kb_frame.pack(fill=tk.X, padx=16, pady=(0, 8),
                               before=self.lbl_status)
            self._kb_visible = True
        except Exception:
            pass

    def _hide_keyboard(self):
        try:
            self.kb_frame.pack_forget()
        except Exception:
            pass
        self._kb_visible = False

    def _kb_insert(self, ch):
        if self._install_finished or self._closing:
            return
        self.pw_var.set(self.pw_var.get() + ch)
        try:
            self.ent_pw.icursor(tk.END)
        except Exception:
            pass

    def _kb_backspace(self):
        if self._install_finished or self._closing:
            return
        self.pw_var.set(self.pw_var.get()[:-1])
        try:
            self.ent_pw.icursor(tk.END)
        except Exception:
            pass

    def _kb_clear(self):
        if not self._install_finished:
            self.pw_var.set("")

    def _kb_toggle_shift(self):
        self._kb_shift = not self._kb_shift
        for btn, ch in self._kb_letter_btns:
            btn.configure(text=ch.upper() if self._kb_shift else ch)
        self._kb_shift_btn.configure(
            bg="#e2e8f0" if self._kb_shift else CARD_HOVER,
            fg="#0f172a" if self._kb_shift else FG)

    def _kb_toggle_layout(self):
        self._kb_layout = "ru" if self._kb_layout == "en" else "en"
        self._render_keyboard()

    def _make_askpass(self, password):
        """Временный SUDO_ASKPASS-скрипт (каталог 0700, пароль в файле 0600)."""
        import tempfile
        d = tempfile.mkdtemp(prefix="soundcheck_sudo_")
        os.chmod(d, 0o700)
        pw_file = os.path.join(d, "pw")
        with open(pw_file, "w", encoding="utf-8") as f:
            f.write(password + "\n")
        os.chmod(pw_file, 0o600)
        p = os.path.join(d, "askpass.sh")
        with open(p, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\ncat \"$(dirname \"$0\")/pw\"\n")
        os.chmod(p, 0o700)
        self.askpass_dir = d
        return p

    def _cleanup_askpass(self):
        if self.askpass_dir and os.path.isdir(self.askpass_dir):
            shutil.rmtree(self.askpass_dir, ignore_errors=True)
        self.askpass_dir = None

    def start(self):
        if self.proc is not None or self._install_finished or self._closing:
            return
        password = self.pw_var.get()
        # Если sudo требует пароль, а поле пустое — не запускаем установку,
        # а открываем экранную клавиатуру и просим ввести пароль один раз.
        if os.geteuid() != 0 and sc.has_tool("sudo") and not password:
            try:
                probe = subprocess.run(
                    ["sudo", "-n", "true"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=5)
                need_pw = probe.returncode != 0
            except Exception:
                need_pw = True
            if need_pw:
                self.lbl_status.configure(text="Введите пароль sudo для установки")
                self.log("Нажмите на поле пароля и введите пароль (экранная клавиатура).")
                self._show_keyboard()
                try:
                    self.ent_pw.focus_set()
                except Exception:
                    pass
                return
        self._hide_keyboard()
        self.ent_pw.configure(state=tk.DISABLED)
        self.btn_start.configure(state=tk.DISABLED)
        self.prog.start(12)
        self.lbl_status.configure(text="Проверка ссылок и установка…")
        self.log("=== Установка компонентов ===")
        env = os.environ.copy()
        if password and os.geteuid() != 0:
            if sc.has_tool("sudo"):
                ap = self._make_askpass(password)
                env["SUDO_ASKPASS"] = ap
                # sudo -A использует SUDO_ASKPASS; пароль просится один раз
            elif sc.has_tool("pkexec"):
                self.log("Внимание: pkexec может показать системный диалог (пароль не принимается).")
        self.pw_var.set("")

        def worker():
            try:
                res = self._run_install(env)
                self.q.put(("done", res))
            except Exception as e:
                self.q.put(("error", str(e)))

        threading.Thread(target=worker, daemon=True).start()

    def _run_install(self, env):
        """Установка всех пакетов одним привилегированным вызовом (один пароль),
        затем шумодав — без root."""
        missing = self.missing
        # 1) Пакеты дистрибутива — все в одном списке
        pkg_names = []
        for c in missing:
            pkg = c.get("pkg")
            if isinstance(pkg, str):
                if c["id"] == "denoise":
                    continue
                pkg_names.append(pkg)
            elif isinstance(pkg, list):
                pkg_names.extend(pkg)
        pkg_names = list(dict.fromkeys(pkg_names))
        if pkg_names:
            cmd = sc.distro_pkg_cmd(pkg_names)
            if cmd:
                base = cmd
                if sc.has_tool("apt-get"):
                    # обновление списка пакетов и установка — одной командой
                    base = ["sh", "-c",
                            shlex.join(["apt-get", "update"]) + " && " + shlex.join(cmd)]
                    self.q.put(("log", "Обновление списка пакетов и установка (одним вызовом)…"))
                else:
                    self.q.put(("log", "Установка пакетов (одним вызовом)…"))
                self.q.put(("log", "Пакеты: " + " ".join(pkg_names)))
                if os.geteuid() == 0:
                    full = base
                elif sc.has_tool("sudo"):
                    full = (["sudo", "-A", *base] if env.get("SUDO_ASKPASS")
                            else ["sudo", "-n", *base])
                elif sc.has_tool("pkexec"):
                    full = ["pkexec", *base]
                else:
                    self.q.put(("log", "Не найден sudo/pkexec — установка пакетов пропущена."))
                    full = None
                if full:
                    pr = subprocess.Popen(full, shell=False, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, text=True,
                                          bufsize=1, env=env)
                    self.proc = pr
                    for line in pr.stdout:
                        line = line.rstrip()
                        if line:
                            self.q.put(("log", line))
                    pr.wait()
                    self.proc = None
                    self.q.put(("log", "Пакеты: код возврата %s" % pr.returncode))
        # 2) Шумодав: проверка ссылок и загрузка RNNoise в пользовательский LADSPA
        plugins = sc.find_ladspa_plugins()
        if not (plugins["deepfilter"] or plugins["rnnoise"]):
            self.q.put(("log", "Шумодав: проверка ссылок на ресурсы…"))
            for r in sc.check_resource_urls():
                self.q.put(("log", ("OK: " if r["ok"] else "НЕДОСТУПНО: ")
                            + r["name"] + (" " + str(r.get("error") or "") if not r["ok"] else "")))
            ok = sc.download_rnnoise_user_ladspa(progress=lambda m: self.q.put(("log", m)))
            self.q.put(("log", "RNNoise: " + ("установлен" if ok else "не установлен")))
        after = sc.components_missing()
        self.q.put(("log", "=== Готово: осталось неустановлено: %d ===" % len(after)))
        return {"missing_after": [c["id"] for c in after]}

    def _notify_done_cb(self):
        if self.on_done and not self._notified:
            self._notified = True
            try:
                self.on_done()
            except Exception:
                pass

    def _poll_queue(self):
        if self._closing:
            return
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "done":
                    self.prog.stop()
                    self._cleanup_askpass()
                    self._install_finished = True
                    self.btn_start.configure(state=tk.DISABLED)
                    try:
                        self.ent_pw.configure(state=tk.DISABLED)
                    except Exception:
                        pass
                    left = payload.get("missing_after") or []
                    if left:
                        self.lbl_status.configure(
                            text="Установлено частично: осталось %s" % ", ".join(left))
                        self.log("Не удалось установить: " + ", ".join(left))
                        self._notify_done_cb()
                    else:
                        self.lbl_status.configure(text="Все компоненты установлены")
                        self.log("Все компоненты установлены. Окно закроется автоматически.")
                        self._notify_done_cb()
                        self.after(500, self._close)
                elif kind == "error":
                    self.prog.stop()
                    self._cleanup_askpass()
                    self._install_finished = True
                    self.btn_start.configure(state=tk.DISABLED)
                    try:
                        self.ent_pw.configure(state=tk.DISABLED)
                    except Exception:
                        pass
                    self.log("ОШИБКА: " + payload)
                    self._notify_done_cb()
        except queue.Empty:
            pass
        if not self._closing:
            try:
                if self.winfo_exists():
                    self.after(100, self._poll_queue)
            except tk.TclError:
                pass

    def _close(self):
        if self._closing:
            return
        self._closing = True
        try:
            self._cleanup_askpass()
        except Exception:
            pass
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
        try:
            self.destroy()
        except Exception:
            pass


class SoundcheckGUI(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Soundcheck")
        self.geometry("880x700")
        self.minsize(760, 600)
        self.configure(bg=BG)

        self.vu_running = False
        self.vu_proc = None
        self._vu_gen = 0
        self._denoise_proc = None

        self._build_style()
        self._build_ui()
        self.refresh_dashboard()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_style(self):
        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Horizontal.TProgressbar", troughcolor=CARD,
                        background=FG, bordercolor=BORDER, lightcolor=FG, darkcolor=FG)
        # списки входа/выхода — зелёный фон, без кнопок «Выбрать»:
        # первый клик раскрывает список, второй по устройству применяет выбор
        style.configure("Device.TCombobox",
                        fieldbackground=FG_OK, foreground=BG,
                        background=FG_OK, arrowcolor=BG)
        style.map("Device.TCombobox",
                  fieldbackground=[("readonly", FG_OK)],
                  foreground=[("readonly", BG)],
                  selectbackground=[("readonly", FG_OK)],
                  selectforeground=[("readonly", BG)],
                  background=[("readonly", FG_OK), ("active", FG_OK)])
        self.option_add("*TCombobox*Listbox.background", FG_OK)
        self.option_add("*TCombobox*Listbox.foreground", BG)
        self.option_add("*TCombobox*Listbox.selectBackground", BG)
        self.option_add("*TCombobox*Listbox.selectForeground", FG_OK)

    # --- заголовок ---------------------------------------------------------
    def _build_ui(self):
        head = tk.Frame(self, bg=BG)
        head.pack(fill=tk.X, padx=18, pady=(14, 6))
        tk.Label(head, text="Soundcheck", bg=BG, fg=FG,
                 font=("Sans", 18, "bold")).pack(side=tk.LEFT)
        self.lbl_sub = tk.Label(head, text="", bg=BG, fg=FG_DIM, font=("Sans", 9))
        self.lbl_sub.pack(side=tk.LEFT, padx=(12, 0), pady=(6, 0))
        FlatButton(head, "⟳", self.refresh_dashboard, accent=False).pack(side=tk.RIGHT)

        # --- ряд карточек статуса ---
        grid = tk.Frame(self, bg=BG)
        grid.pack(fill=tk.X, padx=12, pady=(4, 4))
        for c in range(3):
            grid.columnconfigure(c, weight=1, uniform="card")

        self.card_audio = StatusCard(grid, "Звук (PipeWire/ALSA)",
                                     on_click=self.on_audio_details,
                                     actions=[("Исправить", self.on_fix_audio),
                                              ("Очистить конфиги", self.on_clean_user_configs),
                                              ("Убрать предупреждение", self.on_dismiss_audio_warning)])
        self.card_audio.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        self.card_denoise = StatusCard(grid, "Шумодав (Clean Mic)", on_click=self.on_toggle_denoise)
        self.card_denoise.grid(row=0, column=1, sticky="nsew", padx=6, pady=6)
        self.card_autoboost = StatusCard(grid, "Автоуровень (EasyEffects)", on_click=self.on_toggle_autoboost)
        self.card_autoboost.grid(row=0, column=2, sticky="nsew", padx=6, pady=6)

        self.card_buffer = StatusCard(grid, "Буфер / частота", on_click=self.on_pick_profile)
        self.card_buffer.grid(row=1, column=0, sticky="nsew", padx=6, pady=6)
        self.card_components = StatusCard(grid, "Компоненты", on_click=self.on_install_components)
        self.card_components.grid(row=1, column=1, sticky="nsew", padx=6, pady=6)
        self.card_bridge = StatusCard(grid, "HTTP-мост браузера", on_click=self.on_bridge_http)
        self.card_bridge.grid(row=1, column=2, sticky="nsew", padx=6, pady=6)

        # --- строка кнопок: 3 равные части ---
        ctrl = tk.Frame(self, bg=BG)
        ctrl.pack(fill=tk.X, padx=14, pady=(8, 4))
        for c in range(3):
            ctrl.columnconfigure(c, weight=1, uniform="ctrl")
        self.btn_report = FlatButton(ctrl, "Отчёт", self.on_export_report)
        self.btn_report.grid(row=0, column=0, sticky="ew", padx=4)
        self.btn_vu = FlatButton(ctrl, "▶ VU-метр", self.on_toggle_vu)
        self.btn_vu.grid(row=0, column=1, sticky="ew", padx=4)
        self.btn_install = FlatButton(ctrl, "Установить компоненты", self.on_install_components)
        self.btn_install.grid(row=0, column=2, sticky="ew", padx=4)

        # --- микрофон: рамка с надписью поверх линии + шкала ---
        vu, _vubody = self._section_block(self, "Микрофон")
        vubar = tk.Frame(_vubody, bg=BG)
        vubar.pack(fill=tk.X)
        self.vu_canvas = tk.Canvas(vubar, height=18, bg=CARD, highlightthickness=0)
        self.vu_canvas.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)
        self.vu_canvas.bind("<Configure>", lambda _e: self._draw_vu(self.vu_pct))
        self.lbl_vu_pct = tk.Label(vubar, text="0%", bg=BG, fg=FG_DIM,
                                   font=("Sans", 9), width=6, anchor="e")
        self.lbl_vu_pct.pack(side=tk.RIGHT)
        self.vu_pct = 0.0

        # --- кнопка запуска sweep-теста: на всю ширину сразу под шкалой ---
        self.btn_sweep = FlatButton(_vubody, "Sweep-тест микрофона", self.on_sweep_test)
        self.btn_sweep.pack(fill=tk.X, pady=(6, 0))

        # --- профили: в том же стиле ---
        prof, prow = self._section_block(self, "Профили")
        self.profile_btns = {}
        self.profile_var = tk.StringVar()
        for i, (name, _q, _desc, _minc) in enumerate(sc.PROFILES):
            if not sc.profile_available(_minc):
                continue
            btn = FlatButton(prow, name, lambda n=name: self.on_apply_profile(n))
            btn.pack(side=tk.LEFT, padx=3, fill=tk.X, expand=True)
            self.profile_btns[name] = btn

        # --- вход и выход: 2 блока-рамки в одном стиле (на одной строке) ---
        io = tk.Frame(self, bg=BG)
        io.pack(fill=tk.X, padx=18, pady=(8, 2))
        io.columnconfigure(0, weight=1, uniform="io")
        io.columnconfigure(1, weight=1, uniform="io")
        mic_blk, mic_row = self._section_block(io, "Вход")
        mic_blk.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.mic_var = tk.StringVar()
        self.mic_map = {}
        self.cmb_mic = self._device_choice(mic_row, self.mic_var, self.on_select_mic)
        self._vu_source = None

        sink_blk, sink_row = self._section_block(io, "Выход")
        sink_blk.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self.sink_var = tk.StringVar()
        self.sink_map = {}
        self.cmb_sink = self._device_choice(sink_row, self.sink_var, self.on_select_sink)

        # --- журнал ---
        logf, logbody = self._section_block(self, "Журнал", fill="both", expand=True)
        self.txt_log = tk.Text(logbody, height=8, bg="#0b1220", fg=FG, insertbackground=FG,
                               font=("Monospace", 9), relief=tk.FLAT,
                               padx=8, pady=6, wrap=tk.WORD, state=tk.DISABLED)
        self.txt_log.pack(fill=tk.BOTH, expand=True)

    def _device_choice(self, parent, var, on_pick):
        """Зелёный readonly-список устройств без кнопки «Выбрать».

        Первый клик раскрывает список, второй клик по устройству выбирает его
        и сразу применяет через on_pick().
        """
        cb = ttk.Combobox(parent, textvariable=var, state="readonly",
                          width=28, style="Device.TCombobox")
        cb.pack(fill=tk.X, expand=True)
        cb.bind("<<ComboboxSelected>>", lambda _e: on_pick())
        return cb

    def _section_title(self, parent, text):
        """Заголовок раздела: надпись по центру поверх верхней линии рамки."""
        lbl = tk.Label(parent, text=text, bg=BG, fg=FG_DIM, font=("Sans", 9))
        lbl.pack(fill=tk.X)
        return lbl

    def _section_block(self, parent, text, fill="x", expand=False):
        """Прямоугольная рамка с подписью, разрывающей верхнюю линию по центру.

        Рамка начинается на половине высоты подписи, поэтому текст ложится
        ровно на верхнюю линию (по её середине), а его фон BG затирает линию.
        Возвращает (контейнер, тело).
        """
        wrap = tk.Frame(parent, bg=BG)
        if parent is self:
            wrap.pack(fill=fill, expand=expand, padx=18, pady=(10, 2))
        box = tk.Frame(wrap, bg=BG, highlightthickness=1,
                       highlightbackground=BORDER, highlightcolor=BORDER)
        body = tk.Frame(box, bg=BG)
        lbl = tk.Label(wrap, text=text, bg=BG, fg=FG_DIM,
                       font=("Sans", 9), padx=6)
        lbl.update_idletasks()
        h = lbl.winfo_reqheight()
        half = max(1, h // 2)
        body.pack(fill=tk.BOTH, expand=True, padx=8, pady=(h - half + 2, 8))
        box.pack(fill=tk.BOTH, expand=True, pady=(half, 0))
        lbl.place(relx=0.5, y=0, anchor="n")
        lbl.lift()
        return wrap, body

    def _section(self, parent, text, fill="x", expand=False):
        """Рамка-раздел верхнего уровня (авто-упаковка во фрейм родителя)."""
        box, body = self._section_block(parent, text, fill=fill, expand=expand)
        return box, body

    def log(self, msg):
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.insert(tk.END, msg + "\n")
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    # --- фоновые задачи ----------------------------------------------------
    def _stop_vu(self, reset_ui=True):
        """Останавливает VU-метр (перед другой операцией или по кнопке)."""
        was_running = bool(self.vu_running or self.vu_proc)
        self.vu_running = False
        # новое поколение: старый поток-читатель больше не трогает UI
        self._vu_gen = getattr(self, "_vu_gen", 0) + 1
        proc = self.vu_proc
        self.vu_proc = None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        if was_running:
            if reset_ui:
                try:
                    self.btn_vu.set_text("▶ VU-метр")
                    self._update_vu_ui(0.0)
                except Exception:
                    pass
        return was_running

    def run_bg(self, fn, done_msg=None):
        # любая фоновая операция (профиль, шумодав, установка, мост и т. п.)
        # может перезапустить PipeWire/устроить устройство — VU-метр при этом
        # замирает и остаётся «активным»; поэтому сначала безопасно его гасим
        self._stop_vu()
        saved_sink = self.sink_map.get(self.sink_var.get()) or ""
        def worker():
            try:
                fn()
                if saved_sink and sc.has_tool("pactl"):
                    sc.run_cmd_full(["pactl", "set-default-sink", saved_sink])
                if done_msg:
                    self.after(0, lambda: self.log(done_msg))
            except Exception as e:
                self.after(0, lambda: self.log("Ошибка: " + str(e)))
            finally:
                self.after(0, self.refresh_dashboard)
        threading.Thread(target=worker, daemon=True).start()

    # --- коннект статусов (те же функции, что у TUI) -----------------------
    def refresh_dashboard(self):
        # одновременно читаем всё, что нужно для карточек
        try:
            hw = sc.check_hardware()
            alsa = sc.check_alsa()
            pw = sc.check_pipewire()
            rate, quantum = sc.get_pw_settings()
            latency = quantum / rate * 1000
            rate_native, _ = sc.rate_is_native(rate)
            profile = sc.load_current_profile()
            denoise_on = sc.is_denoise_enabled()
        except Exception as e:
            self.log("Ошибка чтения статуса: %s" % e)
            return

        # 1) Звук
        worst = "ok"
        for st in (hw[0], alsa[0], pw[0]):
            if st == "WARN" and worst == "ok":
                worst = "warn"
            if st not in ("OK", "WARN"):
                worst = "err"
        self._audio_snapshot = {"hardware": hw, "alsa": alsa, "pipewire": pw}
        audio_detail = "PipeWire %s · ALSA %s" % (pw[0], alsa[0])
        if worst != "ok":
            audio_detail += " · клик — причины"
        self.card_audio.set("ok" if worst == "ok" else worst,
                            "OK" if worst == "ok" else ("Внимание" if worst == "warn" else "Ошибка"),
                            audio_detail)

        # 2) Шумодав
        if denoise_on:
            lbl = sc.get_denoise_status_label()
            clean = re.sub(r"\[/?[a-zA-Z0-9 _=]+\]", "", lbl)
            if "DeepFilterNet" in clean:
                name = "DeepFilterNet"
            elif "RNNoise" in clean:
                name = "RNNoise"
            else:
                name = "Builtin EQ"
            self.card_denoise.set("ok", "Включён", "Clean Mic · %s · клик — выключить" % name)
        else:
            has_plug = bool(sc.find_ladspa_plugins()["deepfilter"] or sc.find_ladspa_plugins()["rnnoise"])
            self.card_denoise.set("off", "Выключен",
                                  "плагин найден · клик — включить" if has_plug
                                  else "плагин не установлен · клик — включить")

        # 3) Автоуровень
        st_ee = sc.autoboost_status()
        ee = st_ee.get("easyeffects_status") or {}
        if st_ee.get("enabled"):
            active = bool(ee.get("running") and ee.get("loaded") and ee.get("bypass") == "2")
            self.card_autoboost.set("ok" if active else "warn",
                                    "Включён" if active else "Включён (неактивен)",
                                    "Autogain %.0f dB · лимитер %.0f dB" % (
                                        st_ee["easyeffects"]["autogain_target"],
                                        st_ee["easyeffects"]["limiter_threshold"]))
        else:
            self.card_autoboost.set("off", "Выключен",
                                    "Autogain %.0f dB · клик — включить" %
                                    st_ee["easyeffects"]["autogain_target"])

        # 4) Буфер
        self.card_buffer.set("ok" if rate_native else "warn",
                              "%d Гц · %.1f мс" % (rate, latency),
                              "quantum %d · %s" % (
                                  quantum, "аппаратная частота" if rate_native
                                  else "ресемплинг CPU"))
        if profile:
            self.profile_var.set(profile)

        # 5) Компоненты
        miss = sc.components_missing()
        if not miss:
            self.card_components.set("ok", "Всё установлено", "клик — проверить ещё раз")
        else:
            names = ", ".join(c["title"].split(" (")[0] for c in miss)
            self.card_components.set("warn", "Не хватает: %d" % len(miss),
                                     names + " — клик — установить")

        # 6) HTTP-мост
        info_http = sc.bridge_http_status()
        if info_http["listening"]:
            self.card_bridge.set("ok", "Работает", info_http.get("url") or "")
        else:
            self.card_bridge.set("off", "Не запущен", "клик — активировать")

        self.lbl_sub.configure(
            text="CPU: %s · бэкапов: %d" % (sc.get_cpu_category(), len(sc.list_backups())))
        self._refresh_sinks()
        self._refresh_sources()

    def _refresh_sources(self):
        """Список микрофонов из PipeWire/PulseAudio для VU-теста."""
        self.mic_map.clear()
        if not sc.has_tool("pactl"):
            self.cmb_mic["values"] = []
            return
        default_src = sc.run_cmd(["pactl", "get-default-source"])
        out = sc.run_cmd(["pactl", "list", "sources"])
        labels = []
        default_label = None
        for block in out.split("Source #")[1:]:
            m_name = re.search(r"^\s*Name:\s*(.+)$", block, re.M)
            m_desc = re.search(r"^\s*Description:\s*(.+)$", block, re.M)
            if not m_name:
                continue
            s_name = m_name.group(1).strip()
            s_desc = m_desc.group(1).strip() if m_desc else s_name
            # мониторы и виртуальные источники EasyEffects (шумодав) — не
            # микрофоны, пропускаем: они не открываются для записи и ломают VU
            if s_name.endswith(".monitor") or s_name.startswith("easyeffects"):
                continue
            label = "%s [%s]" % (s_desc, s_name.split(".")[-1])
            self.mic_map[label] = s_name
            labels.append(label)
            if s_name == default_src:
                default_label = label
        self.cmb_mic["values"] = labels
        if labels:
            # сохраняем ранее выбранный микрофон, если он ещё есть; иначе —
            # устройство по умолчанию, затем первый в списке
            prev = self.mic_map.get(self.mic_var.get())
            if prev:
                self._vu_source = prev
            elif default_label:
                self.mic_var.set(default_label)
                self._vu_source = self.mic_map[default_label]
            else:
                self.mic_var.set(labels[0])
                self._vu_source = self.mic_map[labels[0]]
        else:
            self.mic_var.set("")
            self._vu_source = None

    def on_select_mic(self):
        name = self.mic_map.get(self.mic_var.get())
        if not name:
            return
        if self.vu_running and name != self._vu_source:
            self._stop_vu()
            self.log("VU-метр остановлен (смена микрофона).")
        self._vu_source = name
        self.log("Микрофон для VU-теста: %s" % name)

    def _refresh_sinks(self):
        self.sink_map.clear()
        if not sc.has_tool("pactl"):
            self.cmb_sink["values"] = []
            return
        default_sink = sc.run_cmd(["pactl", "get-default-sink"])
        out = sc.run_cmd(["pactl", "list", "sinks"])
        labels = []
        current_label = None
        for block in out.split("Sink #")[1:]:
            m_name = re.search(r"^\s*Name:\s*(.+)$", block, re.M)
            m_desc = re.search(r"^\s*Description:\s*(.+)$", block, re.M)
            if not m_name:
                continue
            s_name = m_name.group(1).strip()
            s_desc = m_desc.group(1).strip() if m_desc else s_name
            label = "%s [%s]" % (s_desc, s_name.split(".")[-1])
            self.sink_map[label] = s_name
            labels.append(label)
            if s_name == default_sink:
                current_label = label
        self.cmb_sink["values"] = labels
        if current_label:
            self.sink_var.set(current_label)
        elif labels:
            self.sink_var.set(labels[0])

    # --- действия ----------------------------------------------------------
    def on_toggle_denoise(self):
        def task():
            plugins = sc.find_ladspa_plugins()
            if not sc.is_denoise_enabled() and not (plugins["deepfilter"] or plugins["rnnoise"]):
                self.after(0, self.on_install_components_after_denoise)
                return
            sc.toggle_denoise()
        self.log("Переключение шумодава (Clean Mic)…")
        self.run_bg(task, "Шумодав переключён.")

    def on_install_components_after_denoise(self):
        miss = sc.components_missing()
        if miss:
            self.on_install_components()
        else:
            self.run_bg(sc.toggle_denoise, "Шумодав включён.")

    def on_toggle_autoboost(self):
        self.log("Переключение автоуровня (EasyEffects)…")
        def task():
            st = sc.autoboost_status()
            new = sc.autoboost_toggle(not st.get("enabled"))
            if new.get("enabled"):
                self.after(0, lambda: self.log("Автоуровень включён."))
            else:
                self.after(0, lambda: self.log("Автоуровень выключен."))
        self.run_bg(task)

    def on_install_components(self):
        miss = sc.components_missing()
        if not miss:
            messagebox.showinfo("Компоненты", "Все компоненты уже установлены.")
            return
        InstallWindow(self, miss, on_done=self.refresh_dashboard)

    def on_pick_profile(self):
        # клик по карточке «Буфер / частота»: переключение по циклу
        avail = [p for p in sc.PROFILES if sc.profile_available(p[3])]
        if not avail:
            messagebox.showwarning("Профиль", "Нет доступных профилей для этого CPU.")
            return
        cur = sc.load_current_profile()
        names = [p[0] for p in avail]
        nxt = names[(names.index(cur) + 1) % len(names)] if cur in names else names[0]
        self.on_apply_profile(nxt)

    def on_apply_profile(self, name=None):
        if name is None:
            name = self.profile_var.get()
        found = [p for p in sc.PROFILES if p[0] == name]
        if not found:
            return
        _, quantum, _, _ = found[0]
        self.profile_var.set(name)
        for nm, btn in self.profile_btns.items():
            btn.configure(bg="#e2e8f0" if nm == name else CARD_HOVER,
                          fg="#0f172a" if nm == name else FG)

        def task():
            sc.apply_profile(name, quantum)
        self.log("Применение профиля '%s' (quantum=%d)…" % (name, quantum))
        self.run_bg(task, "Профиль применён: %s" % name)

    def on_select_sink(self):
        sink_name = self.sink_map.get(self.sink_var.get())
        if not sink_name:
            return
        def task():
            rc, _, err = sc.run_cmd_full(["pactl", "set-default-sink", sink_name])
            if rc != 0:
                self.after(0, lambda: self.log("Ошибка выбора выхода: %s" % err))
                return
            self.after(0, lambda: self.log("Выход: %s" % sink_name))
        self.run_bg(task)

    def on_audio_details(self):
        """Клик по карточке «Звук (PipeWire/ALSA)»: причины в журнал."""
        snap = getattr(self, "_audio_snapshot", None)
        if not snap:
            self.log("Звук (PipeWire/ALSA): данные ещё не собраны, обновите статус.")
            return
        self.log("== Звук (PipeWire/ALSA): причины ==")
        any_issue = False
        for title, (status, info, issues) in (
                ("Железо", snap["hardware"]),
                ("ALSA", snap["alsa"]),
                ("PipeWire", snap["pipewire"])):
            if issues:
                any_issue = True
                self.log("%s [%s] — причины (%d):" % (title, status, len(issues)))
                for it in issues:
                    self.log("  • %s" % it)
            else:
                self.log("%s [%s] — предупреждений нет" % (title, status))
            seen = set()
            for it in info or []:
                key = str(it).strip()
                if not key or key in seen:
                    continue
                seen.add(key)
                self.log("  · %s" % key)
        user_confs = sc.list_user_confs()
        if user_confs:
            self.log("Пользовательские конфиги (%d):" % len(user_confs))
            for p in user_confs:
                self.log("  · " + p)
        else:
            self.log("Пользовательских конфигов нет.")
        if not any_issue:
            self.log("Предупреждений нет — звук в порядке.")

    def on_dismiss_audio_warning(self):
        """Убрать жёлтое предупреждение: вернуть allowed-rates = [ 44100 48000 ]."""
        quantum = sc.get_pw_settings()[1]
        rate = sc.best_native_rate()[0]
        if not messagebox.askyesno(
                "Убрать предупреждение",
                "Вернуть allowed-rates = [ 44100 48000 ] (будет ресемплинг на лету)?\n\n"
                "Карта физически поддерживает только %d Гц — предупреждение исчезнет,\n"
                "тогда 48000-контент будет ресемплироваться PipeWire в %d Гц." % (rate, rate)):
            return
        self.log("Убираю предупреждение: allowed-rates = [ 44100 48000 ]…")

        def task():
            sc.make_backup([p for p in [sc.PW_CLOCK_CONF] if os.path.isfile(p)],
                           "убрать предупреждение (allowed-rates 44100/48000)")
            sc.profile_apply_file(quantum, rate, allowed=[44100, 48000])
            sc.restart_pipewire_stack()
            sc.wait_wp_ready()
            self.after(0, lambda: self.log(
                "Готово: allowed-rates = [ 44100 48000 ], quantum %d, частота %d Гц" % (
                    quantum, rate)))

        self.run_bg(task, "Предупреждение убрано")

    def on_clean_user_configs(self):
        """Полная очистка пользовательских конфигов PipeWire/WirePlumber."""
        files = sc.list_user_confs()
        if not files:
            self.log("Пользовательских конфигов нет — нечего удалять.")
            return
        lines = "\n".join("  • " + p for p in files)
        if not messagebox.askyesno(
                "Очистить пользовательские конфиги",
                "Будут удалены файлы (бэкап создастся автоматически):\n\n" + lines +
                "\n\nПоследний профиль будет сброшен, PipeWire — перезапущен.\nПродолжить?"):
            return
        self.log("Очистка пользовательских конфигов…")

        def task():
            sc.make_backup(files, "очистка из GUI")
            n = 0
            for p in files:
                try:
                    os.remove(p)
                    n += 1
                except Exception as e:
                    self.after(0, lambda e=e, p=p: self.log("Не удалось удалить %s: %s" % (p, e)))
            for base in ("pipewire", "wireplumber"):
                root_dir = os.path.expanduser("~/.config/%s" % base)
                if os.path.isdir(root_dir):
                    for dirpath, _dirs, _files in os.walk(root_dir, topdown=False):
                        try:
                            if not os.listdir(dirpath):
                                os.rmdir(dirpath)
                        except OSError:
                            pass
            try:
                if os.path.isfile(sc.PROFILE_STATE):
                    os.remove(sc.PROFILE_STATE)
            except OSError:
                pass
            sc.restart_pipewire_stack()
            sc.wait_wp_ready()
            self.after(0, lambda: self.log("Конфиги: удалено %d из %d (бэкап создан)" % (n, len(files))))

        self.run_bg(task, "Очистка конфигов завершена")

    def on_fix_audio(self):
        """Исправление предупреждений звука (фоновая задача, итог в журнал)."""
        info = sc.allowed_rates_for_system()
        energy = sc.audio_energy_issues()
        platform = energy.get("platform") or "?"
        single = bool(info.get("fixed"))
        msg = []
        if single:
            msg.append("частота: карта только %d Гц → allowed-rates %s" % (
                info.get("rate"), info.get("allowed")))
        msg.append("ALSA Boost: сбросить значения в 0")
        if single:
            msg.append("PipeWire будет перезапущен")
        if platform in ("sof", "acpi"):
            extra = " (энергосбережение: только предупреждение — автоправки modprobe.d не применяются)"
        else:
            extra = " (энергосбережение: рекомендуется подтвердить в --energy-fix)"
        if not messagebox.askyesno("Исправить звук",
                                    "Применить исправления?\n\n· " + "\n· ".join(msg) + extra):
            return
        self.log("Исправление звука…")

        def task():
            # 1) сброс ALSA Boost (безопасно, без root)
            n = sc.reset_all_alsa_boosts()
            self.after(0, lambda n=n: self.log("ALSA Boost: сброшено регуляторов: %d" % n))
            # 2) одночастотные карты: ограничить allowed-rates аппаратной частотой
            if single:
                res = sc.fix_fixed_rate_cards()
                self.after(0, lambda r=res: self.log(
                    "Частота: карта ограничена allowed-rates %s, rate %s Гц (%s)" % (
                        r.get("allowed"), r.get("rate"), r.get("note"))))
            else:
                self.after(0, lambda: self.log("Частота: одночастотных карт нет — не требуется"))
            # 3) энергосбережение — только рекомендация (применение требует root)
            self.after(0, lambda: self.log(
                "Энергосбережение: платформа %s — автоматические правки modprobe.d не применяются"
                % platform.upper()))
            for r in energy.get("risky") or []:
                self.after(0, lambda r=r: self.log("  · " + r))

        self.run_bg(task, "Исправление завершено")

    def on_bridge_http(self):
        ok, info = sc.bridge_http_activate()
        if ok:
            self.log("HTTP-мост активен: %s" % info.get("url"))
        else:
            self.log("HTTP-мост не запущен.")
        self.refresh_dashboard()

    def on_export_report(self):
        def task():
            jp, tp = sc.export_report()
            self.after(0, lambda: self.log("Отчёт: %s\n        %s" % (jp, tp)))
        self.run_bg(task)

    # --- VU-метр -----------------------------------------------------------
    def _draw_vu(self, pct):
        c = self.vu_canvas
        c.delete("all")
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        c.create_rectangle(0, 0, w, h, fill=CARD, outline="")
        fill_w = int(w * max(0.0, min(1.0, pct / 100.0)))
        if fill_w > 0:
            c.create_rectangle(0, 0, fill_w, h, fill=FG_OK, outline="")
            if pct > 85:
                c.create_rectangle(0, 0, fill_w, h, fill=FG_ERR, outline="")

    def on_sweep_test(self):
        """Запуск sweep-теста микрофона (в фоне, отчёт в журнал)."""
        if getattr(self, "_sweep_running", False):
            self.log("Sweep-тест уже выполняется…")
            return
        muted = sc.speaker_is_muted()
        msg = ("Запустить sweep-тест микрофона?\n\n"
               "Тест воспроизведёт тон/свип через динамики (громкость %.0f%%) "
               "и запишет микрофон. В комнате желательна тишина, шумодав будет "
               "временно отключён и затем возвращён." % sc.SPEAKER_LEVEL)
        if muted:
            msg += ("\n\n⚠ Динамики сейчас ЗАГЛУШЕНЫ (mute) — результат будет "
                    "недостоверным. Включите звук и повторите.")
        if not messagebox.askyesno("Sweep-тест микрофона", msg):
            return
        self._sweep_running = True
        self.btn_sweep.set_text("Sweep-тест… (выполняется)")
        self.log("== Sweep-тест микрофона ==")

        def progress(text):
            self.after(0, lambda t=text: self.log("  " + t))

        def task():
            try:
                res = sc.sweep_test_gui(progress=progress)
                if res.get("error"):
                    self.after(0, lambda e=res["error"]: self.log("Sweep: ошибка — %s" % e))
                else:
                    self.after(0, lambda: self.log(
                        "Sweep завершён: прогонов %d, микрофон %s%%" % (
                            len(res.get("runs") or []), res.get("final_mic"))))
                    if res.get("speaker_muted"):
                        self.after(0, lambda: self.log(
                            "  ⚠ динамики были заглушены — результат недостоверен"))
            finally:
                def done():
                    self._sweep_running = False
                    self.btn_sweep.set_text("Sweep-тест микрофона")
                self.after(0, done)

        threading.Thread(target=task, daemon=True).start()
        self.after(0, self.refresh_dashboard)

    def on_toggle_vu(self):
        if self.vu_running:
            self._stop_vu()
            return
        src = self.mic_map.get(self.mic_var.get()) or self._vu_source
        if not src:
            src = sc.run_cmd(["pactl", "get-default-source"]) if sc.has_tool("pactl") else ""
        if src and (src.endswith(".monitor") or src.startswith("easyeffects")):
            src = ""
        if not (sc.has_tool("pw-record") or sc.has_tool("arecord")):
            self.log("Не найден ни pw-record, ни arecord — перехват микрофона невозможен.")
            return
        self._vu_use_pw = sc.has_tool("pw-record")
        if self._vu_use_pw:
            # pw-record адресует источник по имени узла PipeWire, поэтому
            # работает и для alsa_input.*, и после включения шумодава
            self.log("VU-тест: источник %s" % (src or "по умолчанию"))
        else:
            # arecord принимает только имена ALSA-устройств (plughw:0,0, hw:0,0);
            # если имя не похоже на ALSA — берём устройство по умолчанию
            alsa_dev = src if src and (src.startswith(("plughw:", "hw:", "front:", "sysdefault:"))) else None
            self._vu_alsa = alsa_dev
            self.log("VU-тест: %s" % (alsa_dev or "устройство по умолчанию"))
        self._vu_gen = getattr(self, "_vu_gen", 0) + 1
        gen = self._vu_gen
        self.vu_running = True
        self.btn_vu.set_text("■ Стоп VU")
        use_pw = self._vu_use_pw
        alsa_dev = getattr(self, "_vu_alsa", None)

        def reader():
            proc = None
            try:
                if use_pw:
                    # --raw обязателен: без него pw-record пишет в stdout
                    # AU-контейнер (.snd, big-endian), и сырой s16-парсинг
                    # даёт «дичь» (уровень 100% при любом сигнале)
                    cmd = ["pw-record", "--raw", "--rate", str(sc.SAMPLE_RATE),
                           "--channels", "1", "--format", "s16"]
                    if src:
                        cmd += ["--target", src]
                    cmd += ["-"]
                else:
                    cmd = ["arecord", "-f", "S16_LE", "-r", str(sc.SAMPLE_RATE), "-c", "1"]
                    if alsa_dev:
                        cmd += ["-D", alsa_dev]
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                if self._vu_gen != gen or not self.vu_running:
                    proc.terminate()
                    return
                self.vu_proc = proc
                while (self.vu_running and self._vu_gen == gen
                       and proc.poll() is None):
                    data = proc.stdout.read(4096)
                    if not data:
                        break
                    vals = struct.unpack("<%dh" % (len(data) // 2), data[:len(data) // 2 * 2])
                    if vals and self._vu_gen == gen:
                        # RMS даёт стабильный уровень; пиковый absmax
                        # скакал к 100% на одиночных выбросах
                        rms = (sum(v * v for v in vals) / len(vals)) ** 0.5
                        raw_pct = min(100.0, rms / 32767 * 100)
                        # мягкое сглаживание: быстрый подъём, медленный спад
                        if raw_pct > self.vu_pct:
                            self.vu_pct += (raw_pct - self.vu_pct) * 0.5
                        else:
                            self.vu_pct += (raw_pct - self.vu_pct) * 0.2
                        self.after(0, lambda v=self.vu_pct: self._update_vu_ui(v))
            except Exception as e:
                self.after(0, lambda e=e: self.log("VU-метр: ошибка — %s" % e))
            finally:
                if proc and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                # если процесс завершился сам (перезапуск PipeWire, занятое
                # устройство) — возвращаем кнопку в неактивное состояние
                if self._vu_gen == gen and self.vu_running:
                    self.vu_running = False
                    self.vu_proc = None
                    try:
                        self.after(0, self._reset_vu_idle)
                    except Exception:
                        pass

        threading.Thread(target=reader, daemon=True).start()

    def _reset_vu_idle(self):
        """Сброс VU-метра в неактивный вид (конец сессии)."""
        if self.vu_running:
            return
        self.vu_pct = 0.0
        self.btn_vu.set_text("▶ VU-метр")
        self._update_vu_ui(0.0)

    def _update_vu_ui(self, pct):
        self.vu_pct = pct
        self.lbl_vu_pct.configure(text="%3.0f%%" % pct)
        self._draw_vu(pct)

    def start_gui_ipc(self):
        """Unix-сокет для команд от трея: show/quit (один экземпляр GUI)."""
        path = gui_ipc_socket_path()
        self._gui_ipc_path = path
        self._gui_ipc_sock = None
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(path)
            srv.listen(5)
            srv.settimeout(0.5)
            self._gui_ipc_sock = srv
            threading.Thread(target=self._ipc_loop, args=(srv,), daemon=True).start()
        except OSError:
            self._gui_ipc_sock = None

    def _ipc_loop(self, srv):
        while True:
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                with conn:
                    data = conn.recv(128).decode("utf-8", "ignore").strip()
            except OSError:
                continue
            if not data:
                continue
            try:
                self.after(0, lambda d=data: self._handle_ipc(d))
            except Exception:
                pass

    def _handle_ipc(self, cmd):
        if cmd == "show":
            self._show_window()
        elif cmd == "quit":
            self._on_close()

    def _show_window(self):
        try:
            self.deiconify()
        except Exception:
            pass
        try:
            self.state("normal")
        except Exception:
            pass
        try:
            self.lift()
            self.focus_force()
        except Exception:
            pass

    def _on_close(self):
        self.vu_running = False
        if self.vu_proc and self.vu_proc.poll() is None:
            self.vu_proc.terminate()
        try:
            if getattr(self, "_gui_ipc_sock", None):
                self._gui_ipc_sock.close()
        except Exception:
            pass
        try:
            p = getattr(self, "_gui_ipc_path", None)
            if p and os.path.exists(p):
                os.unlink(p)
        except Exception:
            pass
        self.destroy()


# === ЗНАЧОК В СИСТЕМНОМ ТРЕЕ KDE6 ==========================================
def _runtime_dir():
    return os.environ.get("XDG_RUNTIME_DIR") or os.path.expanduser("~/.cache")


def gui_ipc_socket_path():
    return os.path.join(_runtime_dir(), "soundcheck-gui-%s.sock" % os.getuid())


def tray_lock_path():
    return os.path.join(_runtime_dir(), "soundcheck-tray-%s.lock" % os.getuid())


def send_gui_command(cmd):
    """Отправляет команду уже запущенному GUI (show/quit), если он есть."""
    path = gui_ipc_socket_path()
    if not os.path.exists(path):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            s.connect(path)
            s.sendall((cmd + "\n").encode("utf-8"))
        return True
    except OSError:
        return False


def is_kde_desktop():
    for key in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "KDE_FULL_SESSION"):
        if "kde" in os.environ.get(key, "").lower():
            return True
    return False


def _tray_helper_running():
    try:
        with open(tray_lock_path(), "r", encoding="utf-8") as f:
            pid = int((f.read().strip() or "0"))
        if pid > 0:
            os.kill(pid, 0)
            return True
    except (OSError, ValueError):
        pass
    return False


def ensure_kde_tray():
    """Запускает фоновый значок трея KDE (если это KDE и есть PyQt6)."""
    if os.environ.get("SOUNDCHECK_NO_TRAY"):
        return False
    if not is_kde_desktop():
        return False
    if _tray_helper_running():
        return True
    script = os.path.realpath(__file__)
    try:
        p = subprocess.Popen(
            [sys.executable, script, "--tray"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        threading.Thread(target=p.wait, daemon=True).start()
    except Exception:
        return False
    return True


def run_kde_tray():
    """Фоновый процесс-значок KDE6 (PyQt6 QSystemTrayIcon / StatusNotifierItem)."""
    try:
        import fcntl
    except Exception:
        return 1
    lp = tray_lock_path()
    try:
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        lock_f = open(lp, "w", encoding="utf-8")
    except OSError:
        return 1
    try:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_f.close()
        return 0
    lock_f.write(str(os.getpid()))
    lock_f.flush()
    try:
        from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QMenu
        from PyQt6.QtGui import QIcon, QPixmap, QPainter, QColor, QPen, QBrush
        from PyQt6.QtCore import Qt, QRectF
    except Exception:
        return 1

    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return 0

    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor(BORDER), 2))
    p.setBrush(QBrush(QColor(BG)))
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(QColor(FG_OK)))
    p.drawRoundedRect(25, 11, 14, 25, 7, 7)
    p.setPen(QPen(QColor(FG), 3))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(20, 20, 24, 24), 180 * 16, 180 * 16)
    p.drawLine(32, 45, 32, 53)
    p.drawLine(24, 53, 40, 53)
    p.end()
    icon = QIcon(pix)
    app.setWindowIcon(icon)

    tray = QSystemTrayIcon(icon)
    tray.setToolTip("Soundcheck — открыть GUI")
    menu = QMenu()
    menu.setStyleSheet(
        "QMenu { background: %s; color: %s; } "
        "QMenu::item:selected { background: #334155; }" % (CARD, FG))
    act_open = menu.addAction("Открыть Soundcheck")
    menu.addSeparator()
    act_quit = menu.addAction("Выход (убрать значок)")
    tray.setContextMenu(menu)

    def open_gui():
        if send_gui_command("show"):
            return
        script = os.path.realpath(__file__)
        try:
            subprocess.Popen(
                [sys.executable, script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except Exception:
            pass

    def on_activated(reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            open_gui()

    def quit_all():
        send_gui_command("quit")
        tray.hide()
        app.quit()

    act_open.triggered.connect(open_gui)
    act_quit.triggered.connect(quit_all)
    tray.activated.connect(on_activated)
    tray.show()
    return app.exec()


def main():
    if "--tray" in sys.argv:
        return run_kde_tray()
    if send_gui_command("show"):
        return 0
    app = SoundcheckGUI()
    app.start_gui_ipc()
    ensure_kde_tray()
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
