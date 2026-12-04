"""Manual progress tracking, dated failures and period-based cumulative charts."""
import calendar
import math
from datetime import date, datetime, timedelta
import tkinter as tk
from tkinter import ttk

from . import config, streaks, theme

MONTHS = ("Janvier", "Février", "Mars", "Avril", "Mai", "Juin",
          "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre")


def draw_chart(canvas: tk.Canvas, year: int, month: int | None, points: list[dict]) -> None:
    """Draw a dated staircase: +1 per failure, horizontal between failures."""
    canvas.delete("all")
    width, height = max(canvas.winfo_width(), 300), max(canvas.winfo_height(), 140)
    left, top, right, bottom = 48, 24, width - 25, height - 38
    start = date(year, month or 1, 1)
    end = date(year, month, calendar.monthrange(year, month)[1]) if month else date(year, 12, 31)
    span = max(1, (end - start).days)
    maximum = max(4, points[-1]["count"] if points else 0)
    step = max(1, math.ceil(maximum / 4))
    ceiling = math.ceil(maximum / step) * step

    def x(day):
        return left + (day - start).days / span * (right - left)

    def y(count):
        return bottom - count / ceiling * (bottom - top)

    for count in range(0, ceiling + 1, step):
        canvas.create_line(left, y(count), right, y(count), fill=theme.LINE)
        canvas.create_text(left - 12, y(count), text=str(count), anchor="e",
                           fill=theme.MUTED, font=theme.FONT_SM)
    if month:
        ticks = list(range(1, end.day + 1, 5))
        if end.day - ticks[-1] > 2:
            ticks.append(end.day)
        labels = [(date(year, month, day), str(day)) for day in ticks]
    else:
        labels = [(date(year, index, 1), MONTHS[index - 1][:3].lower()) for index in range(1, 13)]
    for day, text in labels:
        canvas.create_text(x(day), bottom + 19, text=text, fill=theme.MUTED,
                           font=("Segoe UI", 9))
    canvas.create_text(left, 9, text="Échecs cumulés", anchor="w", fill=theme.MUTED,
                       font=("Segoe UI", 9))
    observed_end = min(end, date.today())
    if observed_end < start:
        canvas.create_text((left + right) / 2, (top + bottom) / 2,
                           text="Cette période n’a pas encore commencé.", fill=theme.MUTED,
                           font=theme.FONT_SM)
        return
    line = [x(start), y(0)]
    previous_count = 0
    for point in points:
        day, count = point["date"], point["count"]
        if start <= day <= observed_end:
            line.extend([x(day), y(previous_count), x(day), y(count)])
            previous_count = count
    line.extend([x(observed_end), y(previous_count)])
    if len(line) >= 4:
        canvas.create_polygon(left, bottom, *line, x(observed_end), bottom,
                              fill="#FCECEF", outline="")
        canvas.create_line(*line, fill=theme.PRIMARY, width=3, joinstyle="round")
    for point in points:
        px, py = x(point["date"]), y(point["count"])
        dot = canvas.create_oval(px - 4, py - 4, px + 4, py + 4,
                                 fill=theme.PRIMARY, outline=theme.PAPER, width=2)
        tooltip = f"{streaks.format_french_date(point['date'])} · {point['count']} échec(s) cumulés"

        def show_tip(_event, label=tooltip):
            canvas.delete("tooltip")
            canvas.create_rectangle(left + 8, top + 5, right - 8, top + 32,
                                     fill=theme.HEADER, outline="", tags="tooltip")
            canvas.create_text((left + right) / 2, top + 18, text=label,
                               fill=theme.PAPER, font=("Segoe UI", 9), tags="tooltip")

        canvas.tag_bind(dot, "<Enter>", show_tip)
        canvas.tag_bind(dot, "<Leave>", lambda _event: canvas.delete("tooltip"))
    if not points:
        canvas.create_text((left + right) / 2, (top + bottom) / 2,
                           text="Aucun échec enregistré sur cette période.",
                           fill=theme.MUTED, font=theme.FONT_SM)


class ProgressPanel(tk.Frame):
    def __init__(self, parent, *, window, center):
        super().__init__(parent, bg=theme.PAPER, padx=16, pady=12,
                         highlightthickness=1, highlightbackground=theme.LINE)
        self.window, self.center = window, center
        self._history = None
        self._history_refresh = None
        self._reset_dialog = None
        details = tk.Frame(self, bg=theme.PAPER)
        details.pack(side="left", fill="x", expand=True)
        tk.Label(details, text="MA SÉRIE", font=theme.FONT_LABEL,
                 fg=theme.MUTED, bg=theme.PAPER).pack(anchor="w")
        self.counter = tk.Label(details, text="— jours", font=theme.FONT_HERO,
                                fg=theme.INK, bg=theme.PAPER)
        self.counter.pack(anchor="w")
        self.since = tk.Label(details, text="", font=theme.FONT_SM,
                              fg=theme.MUTED, bg=theme.PAPER)
        self.since.pack(anchor="w")
        actions = tk.Frame(self, bg=theme.PAPER)
        actions.pack(side="right", padx=(18, 0))
        self.reset_button = tk.Button(
            actions, text="RESET", command=self.open_reset, font=("Segoe UI", 18, "bold"),
            bg=theme.PRIMARY, activebackground=theme.PRIMARY_HOVER, fg=theme.PAPER,
            activeforeground=theme.PAPER, relief="flat", bd=0, padx=24, pady=8,
            cursor="hand2",
        )
        self.reset_button.pack(side="left", padx=(0, 10))
        theme.button(actions, "Historique  ↗", self.open_history).pack(side="left")

    def refresh(self, cfg):
        if cfg.get("_config_unreadable"):
            self.counter.config(text="Indisponible")
            self.since.config(text="Configuration illisible")
            self.reset_button.config(state="disabled")
            return
        totals = streaks.summary(cfg)
        self.reset_button.config(state="normal")
        days = totals["current_days"]
        self.counter.config(text=f"{days} jour{'s' if days != 1 else ''}")
        self.since.config(text=f"Depuis le {totals['start_date']:%d/%m/%Y}  ·  Record : {totals['best_days']} j")

    def open_reset(self):
        if self._reset_dialog is not None and self._reset_dialog.winfo_exists():
            self._reset_dialog.lift()
            return
        dlg = self._reset_dialog = tk.Toplevel(self.window)
        dlg.title("Enregistrer un échec")
        dlg.configure(bg=theme.PAPER)
        self.center(dlg, 480, 340)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        dlg.grab_set()
        content = tk.Frame(dlg, bg=theme.PAPER, padx=24, pady=22)
        content.pack(fill="both", expand=True)
        tk.Label(content, text="Repartir à une date choisie", font=theme.FONT_LG,
                 bg=theme.PAPER, fg=theme.INK).pack(anchor="w")
        tk.Label(content, text="Un échec sera enregistré uniquement en validant ci-dessous.",
                 wraplength=420, justify="left", font=theme.FONT_SM,
                 bg=theme.PAPER, fg=theme.MUTED).pack(anchor="w", pady=(8, 18))
        tk.Label(content, text="Date de l’échec · JJ/MM/AAAA", font=theme.FONT_LABEL,
                 bg=theme.PAPER, fg=theme.INK).pack(anchor="w")
        entry = tk.Entry(content, font=("Segoe UI", 16), relief="solid", bd=1)
        entry.insert(0, date.today().strftime("%d/%m/%Y"))
        entry.pack(fill="x", ipady=6, pady=(6, 3))
        tk.Label(content, text="Aujourd’hui par défaut. Une date antérieure est possible.",
                 font=theme.FONT_SM, bg=theme.PAPER, fg=theme.MUTED).pack(anchor="w")
        feedback = tk.Label(content, text="", font=theme.FONT_SM, bg=theme.PAPER,
                            fg=theme.PRIMARY, wraplength=420, justify="left")
        feedback.pack(anchor="w", pady=(10, 4))
        buttons = tk.Frame(content, bg=theme.PAPER)
        buttons.pack(side="bottom", fill="x")

        def confirm():
            try:
                chosen = datetime.strptime(entry.get().strip(), "%d/%m/%Y").date()
            except ValueError:
                feedback.config(text="Saisis une date valide au format JJ/MM/AAAA.")
                return
            try:
                saved = config.record_failure(chosen)
            except (ValueError, OSError, RuntimeError) as exc:
                feedback.config(text=str(exc) if isinstance(exc, ValueError)
                                else "Enregistrement impossible. Le compteur est conservé.")
                return
            self.refresh(saved)
            if self._history is not None and self._history.winfo_exists():
                self._history_refresh()
            dlg.destroy()
            self.show_failure(chosen)

        theme.button(buttons, "Enregistrer l’échec", confirm, kind="Primary").pack(side="right")
        theme.button(buttons, "Annuler", dlg.destroy, kind="Quiet").pack(side="right", padx=(0, 8))
        dlg.bind("<Escape>", lambda _event: dlg.destroy())
        entry.focus_set()
        entry.selection_range(0, "end")

    def show_failure(self, failure_date):
        dlg = tk.Toplevel(self.window)
        dlg.title("Nouvelle série")
        dlg.configure(bg=theme.HEADER)
        self.center(dlg, 570, 420)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        dlg.grab_set()
        canvas = tk.Canvas(dlg, bg=theme.HEADER, highlightthickness=0, height=170)
        canvas.pack(fill="x", pady=(10, 0))

        def draw_face(event):
            canvas.delete("face")
            cx = event.width / 2
            canvas.create_oval(cx - 54, 35, cx + 54, 143, outline="#AEBAD0", width=3, tags="face")
            canvas.create_oval(cx - 27, 69, cx - 22, 76, fill="#AEBAD0", outline="", tags="face")
            canvas.create_oval(cx + 22, 69, cx + 27, 76, fill="#AEBAD0", outline="", tags="face")
            canvas.create_arc(cx - 22, 100, cx + 23, 129, start=0, extent=180,
                               style="arc", outline="#AEBAD0", width=3, tags="face")

        canvas.bind("<Configure>", draw_face)
        title = tk.Label(dlg, text="Tu as perdu.", fg="#FFD2DA", bg=theme.HEADER,
                          font=("Segoe UI", 34, "bold"))
        title.pack(pady=(0, 8))
        tk.Label(dlg, text=streaks.format_french_date(failure_date), fg="#C1CBDD",
                 bg=theme.HEADER, font=theme.FONT_MD).pack()
        tk.Label(dlg, text="Échec enregistré. Tu peux commencer une nouvelle série.",
                 fg="#C1CBDD", bg=theme.HEADER, font=theme.FONT_SM).pack(pady=(10, 18))
        theme.button(dlg, "Repartir", dlg.destroy, kind="Primary").pack()
        job = None
        frame = 0

        def animate():
            nonlocal job, frame
            if not dlg.winfo_exists():
                return
            canvas.delete("rain")
            width = max(canvas.winfo_width(), 1)
            for index in range(20):
                px = (index * 91 + 17) % width
                py = (index * 37 + frame * 3) % 170
                canvas.create_line(px, py, px - 3, py + 12, fill="#34465F", tags="rain")
            canvas.tag_lower("rain")
            pulse = (math.sin(frame / 12) + 1) / 2
            title.config(font=("Segoe UI", 34 + round(2 * pulse), "bold"))
            frame += 1
            job = dlg.after(40, animate)

        def stop(event):
            if event.widget is dlg and job is not None:
                try:
                    dlg.after_cancel(job)
                except tk.TclError:
                    pass

        dlg.bind("<Destroy>", stop, add="+")
        dlg.bind("<Escape>", lambda _event: dlg.destroy())
        animate()

    def open_history(self):
        if self._history is not None and self._history.winfo_exists():
            self._history_refresh()
            self._history.lift()
            return
        dlg = self._history = tk.Toplevel(self.window)
        dlg.title("Historique des échecs — NovaBlock")
        dlg.configure(bg=theme.BG)
        self.center(dlg, 980, 780)
        dlg.minsize(720, 560)
        dlg.transient(self.window)
        viewport = tk.Canvas(dlg, bg=theme.BG, highlightthickness=0)
        page_scroll = ttk.Scrollbar(dlg, orient="vertical", command=viewport.yview)
        viewport.configure(yscrollcommand=page_scroll.set)
        page_scroll.pack(side="right", fill="y")
        viewport.pack(side="left", fill="both", expand=True)
        wrap = tk.Frame(viewport, bg=theme.BG, padx=24, pady=20)
        page = viewport.create_window(0, 0, window=wrap, anchor="nw")

        def fit_page(_event=None):
            viewport.itemconfigure(page, width=max(viewport.winfo_width(), 1),
                                   height=max(viewport.winfo_height(), wrap.winfo_reqheight()))
            viewport.configure(scrollregion=viewport.bbox("all"))

        def scroll_page(event):
            if not isinstance(event.widget, (ttk.Treeview, ttk.Combobox)):
                viewport.yview_scroll(-int(event.delta / 120), "units")

        wrap.bind("<Configure>", fit_page)
        viewport.bind("<Configure>", fit_page)
        dlg.bind("<MouseWheel>", scroll_page)
        tk.Label(wrap, text="Historique des échecs", font=theme.FONT_LG,
                 fg=theme.INK, bg=theme.BG).pack(anchor="w")
        tk.Label(wrap, text="Chaque RESET validé compte pour un échec. Aucun ajout automatique.",
                 font=theme.FONT_SM, fg=theme.MUTED, bg=theme.BG).pack(anchor="w", pady=(3, 16))
        toolbar = tk.Frame(wrap, bg=theme.BG)
        toolbar.pack(fill="x")
        totals = streaks.summary(config.load())
        mode = tk.StringVar(value="Année")
        year = tk.StringVar(value=str(date.today().year))
        month = tk.StringVar(value=MONTHS[date.today().month - 1])
        selectors = []
        for label, variable, values, width in (
            ("Vue", mode, ("Année", "Mois"), 9),
            ("Année", year, tuple(str(value) for value in totals["years"]), 8),
            ("Mois", month, MONTHS, 12),
        ):
            tk.Label(toolbar, text=label, font=theme.FONT_LABEL, bg=theme.BG,
                     fg=theme.MUTED).pack(side="left", padx=(0, 7))
            selector = ttk.Combobox(toolbar, textvariable=variable, values=values,
                                    state="readonly", width=width, font=theme.FONT_SM)
            selector.pack(side="left", padx=(0, 18))
            selectors.append(selector)
        stats = tk.Frame(wrap, bg=theme.BG)
        stats.pack(fill="x", pady=(16, 14))
        metrics = []
        for index, label in enumerate(("Échecs sur la période", "Meilleure série sur la période", "Record global")):
            stats.columnconfigure(index, weight=1)
            card = tk.Frame(stats, bg=theme.PAPER, padx=14, pady=12,
                             highlightthickness=1, highlightbackground=theme.LINE)
            card.grid(row=0, column=index, sticky="nsew", padx=(0, 10) if index < 2 else 0)
            tk.Label(card, text=label, font=("Segoe UI", 9), bg=theme.PAPER,
                     fg=theme.MUTED).pack(anchor="w")
            value = tk.Label(card, text="0", font=("Segoe UI", 25, "bold"),
                              bg=theme.PAPER, fg=theme.INK)
            value.pack(anchor="w")
            metrics.append(value)
        history_footer = tk.Frame(wrap, bg=theme.BG)
        history_footer.pack(side="bottom", fill="x", pady=(12, 0))
        chart_wrap = tk.Frame(wrap, bg=theme.PAPER, padx=8, pady=8,
                              highlightthickness=1, highlightbackground=theme.LINE)
        chart_wrap.pack(fill="both", expand=True)
        period_label = tk.Label(chart_wrap, text="", font=theme.FONT_LABEL,
                                bg=theme.PAPER, fg=theme.INK)
        period_label.pack(anchor="w", padx=12, pady=(6, 4))
        chart = tk.Canvas(chart_wrap, bg=theme.PAPER, height=190, highlightthickness=0)
        chart.pack(fill="both", expand=True)
        tk.Label(history_footer, text="DATES DES ÉCHECS", font=theme.FONT_LABEL, bg=theme.BG,
                 fg=theme.MUTED).pack(anchor="w", pady=(0, 6))
        listing = tk.Frame(history_footer, bg=theme.PAPER)
        listing.pack(fill="x")
        style = ttk.Style(dlg)
        style.configure("History.Nova.Treeview", font=theme.FONT_SM, rowheight=27,
                        background=theme.PAPER, fieldbackground=theme.PAPER, foreground=theme.INK)
        style.configure("History.Nova.Treeview.Heading", font=theme.FONT_LABEL,
                        background=theme.SOFT, foreground=theme.INK, padding=(8, 7))
        table = ttk.Treeview(listing, columns=("date", "streak"), show="headings", height=4,
                             style="History.Nova.Treeview")
        table.heading("date", text="Date exacte de l’échec")
        table.heading("streak", text="Série tenue avant l’échec")
        table.column("date", width=430, minwidth=280)
        table.column("streak", width=220, minwidth=160, anchor="center")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        table.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        empty = tk.Label(history_footer, text="", font=theme.FONT_SM, bg=theme.BG, fg=theme.MUTED)
        empty.pack(anchor="w", pady=(6, 0))
        current = {}

        def redraw(_event=None):
            if current:
                draw_chart(chart, current["year"], current.get("month"), current["cumulative_points"])

        def update(_event=None):
            cfg = config.load()
            selectors[1].configure(values=tuple(str(value) for value in streaks.summary(cfg)["years"]))
            selected_year = int(year.get())
            selected_month = MONTHS.index(month.get()) + 1 if mode.get() == "Mois" else None
            selectors[2].configure(state="readonly" if selected_month else "disabled")
            data = (streaks.monthly_summary(cfg, selected_year, selected_month) if selected_month
                    else streaks.yearly_summary(cfg, selected_year))
            current.clear()
            current.update(data)
            metrics[0].config(text=str(data["failure_count"]))
            metrics[1].config(text=f"{data['period_best_days']} j")
            metrics[2].config(text=f"{data['best_days']} j")
            period = f"{MONTHS[selected_month - 1]} {selected_year}" if selected_month else str(selected_year)
            period_label.config(text=f"Échecs cumulés · {period}")
            for item in table.get_children():
                table.delete(item)
            for event in data["history"]:
                days = event["streak_days"]
                table.insert("", "end", values=(streaks.format_french_date(event["failure_date"]),
                                                  f"{days} jour{'s' if days != 1 else ''}"))
            empty.config(text="Aucun échec enregistré sur cette période." if not data["history"] else "")
            redraw()

        for selector in selectors:
            selector.bind("<<ComboboxSelected>>", update)
        self._history_refresh = update
        chart.bind("<Configure>", redraw)
        theme.button(toolbar, "Actualiser", update, kind="Quiet").pack(side="right")
        dlg.bind("<Escape>", lambda _event: dlg.destroy())
        update()
