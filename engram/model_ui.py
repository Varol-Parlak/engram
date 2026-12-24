"""Desktop controls for the local generation model and its runtime status."""
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import ttk

from . import local_model, model_settings


class ModelControls(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pending = {}
        self.dialog = None
        self.status = tk.StringVar(self)
        self.warning = tk.StringVar(self)
        ttk.Button(self, text="Model settings…", command=self.open).pack(side="right")
        ttk.Label(self, textvariable=self.status, wraplength=640, justify="left",
                  style="Muted.TLabel").pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.check()

    def submit(self, task, callback, *args):
        self.pending[self.pool.submit(task, *args)] = callback

    def poll(self):
        for future in tuple(self.pending):
            if not future.done():
                continue
            callback = self.pending.pop(future)
            try:
                value = future.result()
            except local_model.ModelError:
                value = None
            callback(value)

    def selected_model(self):
        return model_settings.Settings.from_store(self.app.store).model

    def check(self, model=None, *, after_inference=False, on_cpu=None):
        enabled = self.app.jobs.enabled
        if model is None:
            model = self.selected_model()
            self.warning.set("")
            message = "Checking Ollama placement…" if enabled else "Local AI is disabled"
            self.status.set(f"{model} · {message}")
        if not enabled:
            return

        def show(value):
            status, uses_cpu = value or (f"{model} · Ollama status unavailable", False)
            current = model == self.selected_model()
            if current:
                self.status.set(status)
            if current or after_inference:
                self.warning.set(f"{model} · CPU fallback" if uses_cpu else "")
            dialog = self.dialog
            if dialog and dialog.winfo_exists() and model == dialog.model.get():
                dialog.placement.set(status + ("\nGeneration may be slower." if uses_cpu else ""))
            if uses_cpu and on_cpu:
                on_cpu()

        self.submit(local_model.model_status, show, model)

    def open(self):
        if self.dialog and self.dialog.winfo_exists():
            self.dialog.lift()
            self.dialog.focus_set()
            return
        self.dialog = _ModelSettings(self)
        self.dialog.refresh()

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.pending.clear()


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

        body = ttk.Frame(self, padding=22)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text="Local model settings", style="Heading.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
        ttk.Label(body, text="Generation model").grid(row=1, column=0, sticky="w", padx=(0, 14))
        self.chooser = ttk.Combobox(body, textvariable=self.model, values=[settings.model],
                                    state="readonly", width=25)
        self.chooser.grid(row=1, column=1, sticky="ew")
        self.chooser.bind("<<ComboboxSelected>>", self.check)
        self.refresh_button = ttk.Button(body, text="Refresh", command=self.refresh)
        self.refresh_button.grid(row=1, column=2, padx=(8, 0))
        for row, feedback in enumerate((self.catalog, self.placement), 2):
            ttk.Label(body, textvariable=feedback, style="Muted.TLabel", wraplength=450,
                      justify="left").grid(row=row, column=0, columnspan=3, sticky="w", pady=3)

        fields = (("Context (tokens)", self.num_ctx), ("Batch size", self.num_batch),
                  ("Temperature", self.temperature))
        for row, (label, var) in enumerate(fields, 4):
            ttk.Label(body, text=label).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=4)
            ttk.Entry(body, textvariable=var, width=12).grid(row=row, column=1, sticky="w", pady=4)
        ttk.Checkbutton(body, text="Enable thinking for questions", variable=self.think).grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(body, textvariable=self.error, wraplength=450, justify="left").grid(
            row=8, column=0, columnspan=3, sticky="w", pady=(4, 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=9, column=0, columnspan=3, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).pack(side="right", padx=(0, 6))
        self.chooser.focus_set()

    def refresh(self):
        self.refresh_button.state(["disabled"])
        if not self.controls.app.jobs.enabled:
            self.catalog.set("Local AI is disabled")
            return
        self.catalog.set("Looking for installed Ollama models…")
        self.check()
        self.controls.submit(local_model.installed_models, self._show_models)

    def _show_models(self, models):
        if not self.winfo_exists():
            return
        self.refresh_button.state(["!disabled"])
        current = self.model.get()
        self.models = models
        self.chooser.configure(values=models if current in (models or ()) else [current, *(models or ())])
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
        if not self.refresh_button.instate(["disabled"]):
            self._catalog_status()
        model = self.model.get()
        self.placement.set(f"{model} · Checking Ollama placement…")
        self.controls.check(model)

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
        self.controls.check()
        self.destroy()
