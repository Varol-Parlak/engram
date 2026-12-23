"""Desktop controls for the local generation model and its runtime status."""
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import ttk

from . import model_settings
from .local_model import ModelError


class ModelControls(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pending = []
        self.timer = None
        self.dialog = None
        self.status = tk.StringVar(self)
        self.warning = tk.StringVar(self)
        ttk.Button(self, text="Model settings…", command=self.open).pack(side="right")
        ttk.Label(self, textvariable=self.status, wraplength=640, justify="left",
                  style="Muted.TLabel").pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.refresh()

    def _background(self, callback, task, *args):
        self.pending.append((self.pool.submit(task, *args), callback))
        if self.timer is None:
            self.timer = self.after(100, self._poll)

    def _poll(self):
        self.timer = None
        pending, self.pending = self.pending, []
        for future, callback in pending:
            if future.done():
                try:
                    value = future.result()
                except ModelError:
                    value = None
                callback(value)
            else:
                self.pending.append((future, callback))
        if self.pending and self.timer is None:
            self.timer = self.after(100, self._poll)

    def refresh(self):
        model = model_settings.Settings.from_store(self.app.store).model
        self.warning.set("")
        if self.app.jobs.enabled:
            self.status.set(f"{model} · Checking Ollama placement…")
            self.check(model)
        else:
            self.status.set(f"{model} · Local AI is disabled")

    def check(self, model, callback=None, *, after_inference=False):
        def show(value):
            status = value or f"{model} · Ollama status unavailable"
            uses_cpu = "CPU" in status.removeprefix(f"{model} · ")
            current = model == model_settings.Settings.from_store(self.app.store).model
            if current:
                self.status.set(status)
            if current or after_inference:
                self.warning.set(f"{model} · CPU fallback" if uses_cpu else "")
            if callback:
                callback(status, uses_cpu)

        if self.app.jobs.enabled:
            self._background(show, model_settings.model_status, model)

    def open(self):
        if self.dialog and self.dialog.winfo_exists():
            self.dialog.lift()
            self.dialog.focus_set()
            return
        self.dialog = _ModelSettings(self)

    def close(self):
        if self.timer:
            self.after_cancel(self.timer)
        self.pool.shutdown(wait=False, cancel_futures=True)


class _ModelSettings(tk.Toplevel):
    def __init__(self, controls):
        super().__init__(controls.app.root)
        self.controls = controls
        self.title("Local model settings")
        self.transient(controls.app.root)
        self.bind("<Escape>", lambda event: self.destroy())
        self.resizable(False, False)
        self.grab_set()
        settings = model_settings.Settings.from_store(controls.app.store)
        self.model = tk.StringVar(self, settings.model)
        self.num_ctx = tk.StringVar(self, settings.num_ctx)
        self.num_batch = tk.StringVar(self, settings.num_batch)
        self.temperature = tk.StringVar(self, settings.temperature)
        self.think = tk.BooleanVar(self, settings.think)
        self.catalog = tk.StringVar(self)
        self.placement = tk.StringVar(self)
        self.error = tk.StringVar(self)
        self.models = None

        body = ttk.Frame(self, padding=18)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text="Generation model").grid(row=0, column=0, sticky="w", padx=(0, 14))
        self.chooser = ttk.Combobox(body, textvariable=self.model, values=[settings.model],
                                    state="readonly", width=25)
        self.chooser.grid(row=0, column=1, sticky="ew")
        self.chooser.bind("<<ComboboxSelected>>", self.check)
        self.refresh_button = ttk.Button(body, text="Refresh", command=self.refresh)
        self.refresh_button.grid(row=0, column=2, padx=(8, 0))
        ttk.Label(body, textvariable=self.catalog, style="Muted.TLabel").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        ttk.Label(body, textvariable=self.placement, style="Muted.TLabel", wraplength=450,
                  justify="left").grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 12))

        fields = (("Context (tokens)", self.num_ctx), ("Batch size", self.num_batch),
                  ("Temperature", self.temperature))
        for row, (label, var) in enumerate(fields, 3):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=3)
            ttk.Entry(body, textvariable=var, width=12).grid(row=row, column=1, sticky="w", pady=3)
        ttk.Checkbutton(body, text="Enable thinking for questions", variable=self.think).grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(7, 0))
        ttk.Label(body, textvariable=self.error, wraplength=450, justify="left").grid(
            row=7, column=0, columnspan=3, sticky="w")
        buttons = ttk.Frame(body)
        buttons.grid(row=8, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).pack(side="right", padx=6)
        self.refresh()
        self.chooser.focus_set()

    def refresh(self):
        self.check()
        if self.controls.app.jobs.enabled:
            self.refresh_button.state(["disabled"])
            self.catalog.set("Looking for installed Ollama models…")
            self.controls._background(self._show_models, model_settings.installed_models)
        else:
            self.catalog.set("Local AI is disabled")

    def _show_models(self, models):
        if not self.winfo_exists():
            return
        self.refresh_button.state(["!disabled"])
        current = self.model.get()
        names = sorted(set(models or ()), key=str.casefold)
        self.models = names if models is not None else None
        self.chooser.configure(values=names if current in names else [current, *names])
        self._catalog_status()

    def _catalog_status(self):
        if self.models is None:
            self.catalog.set("Could not list installed models. Check Ollama and refresh.")
        elif not self.models:
            self.catalog.set("No generation models installed.")
        elif self.model.get() not in self.models:
            self.catalog.set("Selected model is not installed.")
        else:
            self.catalog.set("")

    def check(self, _event=None):
        if not self.controls.app.jobs.enabled:
            return
        if _event is not None:
            self._catalog_status()
        model = self.model.get()
        self.placement.set(f"{model} · Checking Ollama placement…")

        def show(status, uses_cpu):
            if self.winfo_exists() and model == self.model.get():
                self.placement.set(status + ("\nGeneration may be slower." if uses_cpu else ""))

        self.controls.check(model, show)

    def save(self):
        try:
            num_ctx, num_batch = int(self.num_ctx.get()), int(self.num_batch.get())
            temperature = float(self.temperature.get())
        except ValueError:
            self.error.set("Enter whole numbers for context and batch size, and a number for temperature.")
            return
        try:
            settings = model_settings.Settings(model=self.model.get(), num_ctx=num_ctx, num_batch=num_batch,
                                               temperature=temperature, think=self.think.get())
        except ValueError as exc:
            self.error.set(str(exc))
            return
        settings.save(self.controls.app.store)
        self.controls.app.jobs.model_changed()
        self.controls.refresh()
        self.destroy()
