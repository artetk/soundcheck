#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# soundcheck_gui.py — графическая оболочка (Tkinter) для soundcheck.py

import os
import sys
import re
import struct
import shutil
import threading
import subprocess
try:
    import tkinter as tk
    from tkinter import ttk, messagebox
except ImportError:
    pkg = "python3-tkinter" if shutil.which("dnf") else ("tk" if shutil.which("pacman") else "python3-tk")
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

for _d in (
    os.path.dirname(os.path.realpath(__file__)),
    os.path.expanduser("~/.local/bin"),
    os.path.expanduser("~/.local/share/soundcheck"),
):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)

try:
    import soundcheck as sc
except ImportError:
    print("Ошибка: не найден модуль soundcheck.py (положите его рядом с GUI или в ~/.local/bin)")
    sys.exit(1)


class SoundcheckGUI(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Soundcheck — диагностика и настройка звука Linux")
        self.geometry("920x640")
        self.minsize(780, 540)

        style = ttk.Style(self)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Treeview", rowheight=26, font=("Sans", 10))
        style.configure("Treeview.Heading", font=("Sans", 10, "bold"), padding=(6, 4))
        style.configure("TButton", padding=(10, 5), font=("Sans", 10))
        style.configure("TLabelframe.Label", font=("Sans", 10, "bold"))

        self.vu_running = False
        self.vu_proc = None

        self._build_ui()
        self.refresh_dashboard()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        top = ttk.Frame(self, padding=10)
        top.pack(fill=tk.X)

        self.lbl_summary = ttk.Label(
            top, text="Загрузка диагностики...", font=("Sans", 11, "bold")
        )
        self.lbl_summary.pack(side=tk.LEFT)

        ttk.Button(top, text="Обновить", command=self.refresh_dashboard).pack(side=tk.RIGHT)

        tree_wrap = ttk.Frame(self)
        tree_wrap.pack(fill=tk.X, padx=10, pady=(0, 8))

        cols = ("num", "stage", "status", "details")
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=8)
        self.tree.heading("num", text="№")
        self.tree.heading("stage", text="Этап")
        self.tree.heading("status", text="Статус")
        self.tree.heading("details", text="Детали (двойной клик — раскрыть)")
        self.tree.column("num", width=45, minwidth=45, stretch=False, anchor=tk.CENTER)
        self.tree.column("stage", width=145, minwidth=130, stretch=False)
        self.tree.column("status", width=110, minwidth=95, stretch=False, anchor=tk.CENTER)
        self.tree.column("details", width=950, minwidth=500, stretch=True)

        self.tree.tag_configure("ok", background="#eaf7ee", foreground="#14532d")
        self.tree.tag_configure("warn", background="#fef9c3", foreground="#713f12")
        self.tree.tag_configure("err", background="#fee2e2", foreground="#7f1d1d")
        self.tree.tag_configure("neutral", background="#f8fafc", foreground="#1e293b")

        hsb = ttk.Scrollbar(tree_wrap, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(xscrollcommand=hsb.set)
        self.tree.pack(fill=tk.X)
        hsb.pack(fill=tk.X)
        self.tree.bind("<Double-1>", self._on_row_double_click)

        ctrl_frame = ttk.LabelFrame(self, text="Управление и быстрые действия", padding=10)
        ctrl_frame.pack(fill=tk.X, padx=10, pady=4)

        row0 = ttk.Frame(ctrl_frame)
        row0.pack(fill=tk.X, pady=3)
        ttk.Label(row0, text="Звуковая карта (выход):", width=22).pack(side=tk.LEFT)
        self.sink_var = tk.StringVar()
        self.sink_map = {}
        self.cmb_sink = ttk.Combobox(
            row0, textvariable=self.sink_var, state="readonly", width=46
        )
        self.cmb_sink.pack(side=tk.LEFT, padx=5)
        ttk.Button(row0, text="Выбрать карту", command=self.on_select_sink).pack(side=tk.LEFT, padx=5)

        row1 = ttk.Frame(ctrl_frame)
        row1.pack(fill=tk.X, pady=3)
        ttk.Label(row1, text="Профиль задержки:", width=22).pack(side=tk.LEFT)
        self.profile_var = tk.StringVar()
        avail = [p[0] for p in sc.PROFILES if sc.profile_available(p[3])]
        self.cmb_profile = ttk.Combobox(
            row1, textvariable=self.profile_var, values=avail, state="readonly", width=22
        )
        self.cmb_profile.pack(side=tk.LEFT, padx=5)
        ttk.Button(row1, text="Применить профиль", command=self.on_apply_profile).pack(side=tk.LEFT, padx=5)

        row2 = ttk.Frame(ctrl_frame)
        row2.pack(fill=tk.X, pady=6)
        self.btn_denoise = ttk.Button(row2, text="Шумодав: Вкл/Выкл", command=self.on_toggle_denoise)
        self.btn_denoise.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(row2, text="Сброс ALSA Boost", command=self.on_reset_boost).pack(side=tk.LEFT, padx=6)
        ttk.Button(row2, text="Сброс конфигов (--reset)", command=self.on_force_reset).pack(side=tk.LEFT, padx=6)
        ttk.Button(row2, text="Откат из списка…", command=self.on_rollback_dialog).pack(side=tk.LEFT, padx=6)

        row3 = ttk.Frame(ctrl_frame)
        row3.pack(fill=tk.X, pady=3)
        self.btn_vu = ttk.Button(row3, text="Запустить VU-метр", command=self.on_toggle_vu)
        self.btn_vu.pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(row3, text="Sweep-тест (в терминале)", command=self.on_run_sweep_term).pack(side=tk.LEFT, padx=6)
        ttk.Button(row3, text="Сохранить отчёт (--report)", command=self.on_export_report).pack(side=tk.LEFT, padx=6)

        vu_frame = ttk.Frame(self, padding=(10, 4))
        vu_frame.pack(fill=tk.X)
        ttk.Label(vu_frame, text="Пик микрофона:").pack(side=tk.LEFT)
        self.vu_bar = ttk.Progressbar(vu_frame, maximum=100, mode="determinate")
        self.vu_bar.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)
        self.lbl_vu_pct = ttk.Label(vu_frame, text="0.0%", width=8)
        self.lbl_vu_pct.pack(side=tk.RIGHT)

        log_frame = ttk.LabelFrame(self, text="Журнал операций", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(4, 10))
        log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL)
        self.txt_log = tk.Text(
            log_frame, height=7, state=tk.DISABLED, wrap=tk.WORD,
            font=("Monospace", 9), bg="#1e293b", fg="#f1f5f9",
            padx=8, pady=6, relief=tk.FLAT, yscrollcommand=log_scroll.set
        )
        log_scroll.config(command=self.txt_log.yview)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    def log(self, msg):
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.insert(tk.END, msg + "\n")
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def run_bg(self, fn, done_msg=None):
        saved_sink = self.sink_map.get(self.sink_var.get()) or (
            sc.run_cmd(["pactl", "get-default-sink"]) if sc.has_tool("pactl") else ""
        )
        def worker():
            try:
                fn()
                if saved_sink and sc.has_tool("pactl"):
                    sc.run_cmd_full(["pactl", "set-default-sink", saved_sink])
                if done_msg:
                    self.after(0, lambda: self.log(done_msg))
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Ошибка", str(e)))
            finally:
                self.after(0, self.refresh_dashboard)
        threading.Thread(target=worker, daemon=True).start()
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
            label = f"{s_desc} [{s_name.split('.')[-1]}]"
            self.sink_map[label] = s_name
            labels.append(label)
            if s_name == default_sink:
                current_label = label
        self.cmb_sink["values"] = labels
        if current_label:
            self.sink_var.set(current_label)
        elif labels:
            self.sink_var.set(labels[0])

    def on_select_sink(self):
        label = self.sink_var.get()
        sink_name = self.sink_map.get(label)
        if not sink_name:
            messagebox.showwarning("Звуковая карта", "Выберите звуковую карту из списка.")
            return
        def task():
            rc, _, err = sc.run_cmd_full(["pactl", "set-default-sink", sink_name])
            if rc != 0:
                self.after(0, lambda: messagebox.showerror("Ошибка", err or "Не удалось переключить карту"))
                return
            sc._RATES_CACHE["ts"] = 0.0
            rate, desc = sc.best_native_rate()
            self.after(0, lambda: self.log(f"Активная карта: {label} (рекомендуемая частота: {rate} Гц — {desc})"))
        self.run_bg(task)

    def _on_row_double_click(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0], "values")
        if vals:
            messagebox.showinfo(f"[{vals[0]}] {vals[1]} — {vals[2]}", str(vals[3]))

    def refresh_dashboard(self):
        for item in self.tree.get_children():
            self.tree.delete(item)

        hw = sc.check_hardware()
        alsa = sc.check_alsa()
        pw = sc.check_pipewire()
        kde = sc.check_kde_levels()
        cols = sc.collect_collisions()
        rate, quantum = sc.get_pw_settings()
        latency = quantum / rate * 1000
        rate_native, _ = sc.rate_is_native(rate)
        profile = sc.load_current_profile()
        denoise_on = sc.is_denoise_enabled()

        red = sum(1 for c in cols if c["level"] == "red")
        yel = sum(1 for c in cols if c["level"] == "yellow")
        col_status = "КОНФЛИКТ" if red else ("WARN" if yel else "OK")
        col_det = f"красных: {red}, жёлтых: {yel}" if (red or yel) else "коллизий нет"

        nat_str = "аппаратная" if rate_native else "ресемплинг CPU"
        rows = [
            ("1", "Аппаратура", hw[0], "; ".join(hw[1][:2])),
            ("2", "ALSA", alsa[0], "; ".join(alsa[1][:2])),
            ("3", "PipeWire/WP", pw[0], "; ".join(pw[1][:1])),
            ("4", "KDE/Уровни", kde[0], "; ".join(kde[1][:1])),
            ("5", "Коллизии", col_status, col_det),
            ("6", "Буфер", "OK", f"quantum {quantum} @ {rate} Гц ({latency:.1f} мс, {nat_str})"),
            ("7", "Профиль", "выбран" if profile else "не выбран", profile or "—"),
            ("8", "Шумодав", "ВКЛ" if denoise_on else "ВЫКЛ", "Clean Mic активен" if denoise_on else "отключён"),
        ]
        for r in rows:
            st_val = str(r[2])
            if st_val in ("OK", "выбран", "ВКЛ"):
                tag = "ok"
            elif st_val == "WARN":
                tag = "warn"
            elif st_val == "КОНФЛИКТ":
                tag = "err"
            else:
                tag = "neutral"
            self.tree.insert("", tk.END, values=r, tags=(tag,))

        self._refresh_sinks()
        if profile:
            self.profile_var.set(profile)
        self.btn_denoise.configure(text="Шумодав: Выключить" if denoise_on else "Шумодав: Включить")
        self.lbl_summary.configure(
            text=f"CPU: {sc.get_cpu_category()} | Буфер: {quantum} @ {rate} Гц ({latency:.1f} мс) | Бэкапов: {len(sc.list_backups())}"
        )

    def on_apply_profile(self):
        name = self.profile_var.get()
        found = [p for p in sc.PROFILES if p[0] == name]
        if not found:
            messagebox.showwarning("Профиль", "Выберите профиль из списка.")
            return
        _, quantum, _, _ = found[0]
        saved_sink = self.sink_map.get(self.sink_var.get()) or (
            sc.run_cmd(["pactl", "get-default-sink"]) if sc.has_tool("pactl") else ""
        )
        def task():
            sc.apply_profile(name, quantum)
            if saved_sink and sc.has_tool("pactl"):
                sc.run_cmd_full(["pactl", "set-default-sink", saved_sink])
        self.log(f"Применение профиля '{name}' (quantum={quantum})...")
        self.run_bg(task, f"Профиль '{name}' применён.")

    def on_toggle_denoise(self):
        self.log("Переключение шумодава (Clean Mic)...")
        self.run_bg(sc.toggle_denoise, "Состояние шумодава обновлено.")

    def on_reset_boost(self):
        def task():
            n = sc.reset_all_alsa_boosts()
            self.after(0, lambda: self.log(f"Сброшено ALSA Boost-регуляторов: {n}"))
        self.run_bg(task)

    def on_force_reset(self):
        if not messagebox.askyesno("Сброс конфигов", "Удалить все пользовательские конфиги (будет создан бэкап)?"):
            return
        self.log("Принудительный сброс пользовательских конфигов...")
        self.run_bg(lambda: sc.clean_user_confs_flow(force=True), "Пользовательские конфиги сброшены.")

    def on_rollback_dialog(self):
        snaps = sc.list_backups()
        if not snaps:
            messagebox.showinfo("Бэкапы", "Снапшотов пока нет.")
            return

        win = tk.Toplevel(self)
        win.title("Выбор снапшота для отката")
        win.geometry("680x360")
        win.transient(self)
        win.grab_set()

        ttk.Label(
            win, text="Выберите резервную копию (сверху самые свежие):",
            font=("Sans", 10, "bold"), padding=10
        ).pack(anchor=tk.W)

        frame = ttk.Frame(win, padding=(10, 0, 10, 8))
        frame.pack(fill=tk.BOTH, expand=True)

        cols = ("idx", "ts", "desc", "cnt")
        tv = ttk.Treeview(frame, columns=cols, show="headings")
        tv.heading("idx", text="№")
        tv.heading("ts", text="Время создания")
        tv.heading("desc", text="Описание операции")
        tv.heading("cnt", text="Файлов")
        tv.column("idx", width=45, anchor=tk.CENTER, stretch=False)
        tv.column("ts", width=155, anchor=tk.CENTER, stretch=False)
        tv.column("desc", width=380, stretch=True)
        tv.column("cnt", width=65, anchor=tk.CENTER, stretch=False)

        vsb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tv.yview)
        tv.configure(yscrollcommand=vsb.set)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        for i, (_, man) in enumerate(snaps, 1):
            tv.insert("", tk.END, iid=str(i), values=(
                i, man.get("ts", "?"), man.get("description", ""), len(man.get("entries", []))
            ))
        tv.selection_set("1")

        def do_rollback(_event=None):
            sel = tv.selection()
            if not sel:
                messagebox.showwarning("Откат", "Выберите снапшот из списка.", parent=win)
                return
            idx = int(sel[0])
            _, man = snaps[idx - 1]
            desc = man.get("description", "")
            if not messagebox.askyesno(
                "Подтверждение отката",
                f"Восстановить состояние из снапшота #{idx} ({man.get('ts')}: {desc})?",
                parent=win
            ):
                return
            win.destroy()
            script_path = os.path.abspath(sc.__file__)
            self.log(f"Откат снапшота #{idx} ({desc})...")
            self.run_bg(
                lambda: subprocess.run([sys.executable, script_path, "--rollback", str(idx)], check=False),
                f"Откат снапшота #{idx} выполнен."
            )

        tv.bind("<Double-1>", do_rollback)

        btns = ttk.Frame(win, padding=10)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="Откатить выбранный", command=do_rollback).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btns, text="Отмена", command=win.destroy).pack(side=tk.RIGHT)

    def on_export_report(self):
        def task():
            jp, tp = sc.export_report()
            self.after(0, lambda: self.log(f"Отчёт сохранён:\n  {jp}\n  {tp}"))
        self.run_bg(task)

    def on_run_sweep_term(self):
        sink_name = self.sink_map.get(self.sink_var.get()) or ""
        if sink_name and sc.has_tool("pactl"):
            sc.run_cmd_full(["pactl", "set-default-sink", sink_name])
        script_path = os.path.abspath(sc.__file__)
        env = os.environ.copy()
        if sink_name:
            env["SOUNDCHECK_TARGET_SINK"] = sink_name
        cmd = f'"{sys.executable}" "{script_path}" --sweep; echo ""; printf "Нажмите Enter для закрытия окна..."; read _'
        terms = (
            "x-terminal-emulator", "konsole", "xfce4-terminal",
            "mate-terminal", "lxterminal", "qterminal", "tilix",
            "gnome-terminal", "kitty", "alacritty", "xterm"
        )
        for term in terms:
            if shutil.which(term):
                flag = "--" if term in ("gnome-terminal", "tilix") else "-e"
                subprocess.Popen([term, flag, "sh", "-c", cmd], env=env)
                self.log(f"Sweep-тест запущен в {term}.")
                return
        messagebox.showinfo("Терминал", f"Запустите в терминале:\npython3 {script_path} --sweep")

    def on_toggle_vu(self):
        if self.vu_running:
            self.vu_running = False
            if self.vu_proc:
                self.vu_proc.terminate()
            self.btn_vu.configure(text="Запустить VU-метр")
            self.vu_bar["value"] = 0
            self.lbl_vu_pct.configure(text="0.0%")
            return

        if not sc.has_tool("arecord"):
            messagebox.showerror("Ошибка", "Утилита arecord не найдена.")
            return

        self.vu_running = True
        self.btn_vu.configure(text="Остановить VU-метр")

        def reader():
            try:
                self.vu_proc = subprocess.Popen(
                    ["arecord", "-f", "S16_LE", "-r", str(sc.SAMPLE_RATE), "-c", "1"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
                )
                while self.vu_running and self.vu_proc.poll() is None:
                    data = self.vu_proc.stdout.read(4096)
                    if not data:
                        break
                    vals = struct.unpack(f"<{len(data) // 2}h", data[:len(data) // 2 * 2])
                    if vals:
                        pct = min(100.0, max(abs(v) for v in vals) / 32767 * 100)
                        self.after(0, lambda v=pct: self._update_vu_ui(v))
            except Exception:
                pass
            finally:
                if self.vu_proc and self.vu_proc.poll() is None:
                    self.vu_proc.terminate()

        threading.Thread(target=reader, daemon=True).start()

    def _update_vu_ui(self, pct):
        if self.vu_running:
            self.vu_bar["value"] = pct
            self.lbl_vu_pct.configure(text=f"{pct:5.1f}%")

    def _on_close(self):
        self.vu_running = False
        if self.vu_proc and self.vu_proc.poll() is None:
            self.vu_proc.terminate()
        self.destroy()


if __name__ == "__main__":
    app = SoundcheckGUI()
    app.mainloop()
