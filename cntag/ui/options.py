"""Options bar: catalog priority, country, conversion, encyclopedia, threshold, rename — persisted."""
from __future__ import annotations

import math
import tkinter as tk
from tkinter import ttk

from ..i18n import tr
from ..models import DEFAULT_SOURCES, ScanOptions, normalize_sources
from .common import CARD

COUNTRIES = ("cn", "tw", "hk", "jp", "us")
DEFAULT_COUNTRY = "tw"
SOURCE_PRESETS: tuple[tuple[str, ...], ...] = (
    ("musicbrainz", "itunes"),
    ("qq", "musicbrainz", "itunes"),
    ("kugou", "musicbrainz", "itunes"),
    ("discogs", "musicbrainz", "itunes"),
    ("itunes", "musicbrainz"),
    ("qq",),
    ("kugou",),
    ("discogs",),
    ("musicbrainz",),
    ("itunes",),
)


def source_preset_names() -> list[str]:
    return [
        tr("MB 优先"),
        tr("QQ 音乐优先"),
        tr("酷狗优先"),
        tr("Discogs 优先"),
        tr("iTunes 优先"),
        tr("仅 QQ 音乐"),
        tr("仅 酷狗"),
        tr("仅 Discogs"),
        tr("仅 MusicBrainz"),
        tr("仅 iTunes"),
    ]


def country_names() -> list[str]:
    return [tr("中国大陆"), tr("中国台湾"), tr("中国香港"), tr("日本"), tr("美国")]


THRESHOLD_MIN, THRESHOLD_MAX, THRESHOLD_DEFAULT = 0.3, 0.95, 0.6


def _float(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def clamp_threshold(value) -> float:
    """A threshold within the range the spinbox offers; typed-in values
    outside it (or not numbers at all) are brought back into it."""
    number = _float(value, THRESHOLD_DEFAULT)
    if not math.isfinite(number):
        number = THRESHOLD_DEFAULT
    return min(max(number, THRESHOLD_MIN), THRESHOLD_MAX)


class OptionsMixin:
    def _init_option_vars(self) -> None:
        """Create the option variables from loaded settings."""
        settings = self.settings
        try:
            saved_sources = normalize_sources(settings.get("sources"))
        except ValueError:
            saved_sources = DEFAULT_SOURCES
        self.source_index = (
            SOURCE_PRESETS.index(saved_sources)
            if saved_sources in SOURCE_PRESETS
            else 0
        )
        self.source_var = tk.StringVar(value=source_preset_names()[self.source_index])
        country = str(settings.get("country", DEFAULT_COUNTRY))
        self.country_index = (
            COUNTRIES.index(country)
            if country in COUNTRIES
            else COUNTRIES.index(DEFAULT_COUNTRY)
        )
        self.country_var = tk.StringVar(value=country_names()[self.country_index])
        self.simplified_var = tk.BooleanVar(value=bool(settings.get("simplified", True)))
        self.encyclopedia_var = tk.BooleanVar(value=bool(settings.get("encyclopedia", True)))
        self.skip_chinese_var = tk.BooleanVar(value=bool(settings.get("skip_chinese", False)))
        self.threshold_var = tk.StringVar(value=f"{clamp_threshold(settings.get('threshold')):.2f}")
        self._applied_threshold = self._threshold()
        self.rename_var = tk.BooleanVar(value=bool(settings.get("rename", False)))
        self.rename_folder_var = tk.BooleanVar(value=bool(settings.get("rename_folder", False)))

    def _build_options_bar(self, parent) -> None:
        self._init_option_vars()
        bar = tk.Frame(parent, bg=CARD, highlightthickness=1,
                       highlightbackground="#E3E6EF")
        bar.pack(fill="x", pady=(self._px(12), 0))
        inner = tk.Frame(bar, bg=CARD)
        inner.pack(fill="x", padx=self._px(14), pady=self._px(8))

        self._option_widgets: list[tk.Widget] = []

        def add(widget) -> None:
            widget.pack(side="left", padx=(0, self._px(10)))
            self._option_widgets.append(widget)

        ttk.Label(inner, text=tr("曲库"), style="Card.TLabel").pack(
            side="left", padx=(0, self._px(6)))
        self.source_combo = ttk.Combobox(inner, textvariable=self.source_var,
                                         values=source_preset_names(), state="readonly",
                                         width=13)
        self.source_combo.bind("<<ComboboxSelected>>", lambda _e: self._options_changed())
        add(self.source_combo)

        ttk.Label(inner, text=tr("iTunes 地区"), style="Card.TLabel").pack(
            side="left", padx=(0, self._px(6)))
        self.country_combo = ttk.Combobox(inner, textvariable=self.country_var,
                                          values=country_names(), state="readonly",
                                          width=8)
        self.country_combo.bind("<<ComboboxSelected>>", lambda _e: self._options_changed())
        add(self.country_combo)

        add(ttk.Checkbutton(inner, text=tr("繁转简"), variable=self.simplified_var,
                            command=self._options_changed))
        add(ttk.Checkbutton(inner, text=tr("百科解析"), variable=self.encyclopedia_var,
                            command=self._options_changed))
        add(ttk.Checkbutton(inner, text=tr("跳过已中文"), variable=self.skip_chinese_var,
                            command=self._options_changed))

        ttk.Label(inner, text=tr("置信度阈值"), style="Card.TLabel").pack(
            side="left", padx=(self._px(6), self._px(6)))
        self.threshold_spin = ttk.Spinbox(inner, from_=THRESHOLD_MIN, to=THRESHOLD_MAX, increment=0.05,
                                          textvariable=self.threshold_var, width=5,
                                          command=self._options_changed)
        self.threshold_spin.bind("<FocusOut>", lambda _e: self._options_changed())
        add(self.threshold_spin)

        add(ttk.Checkbutton(inner, text=tr("重命名文件"), variable=self.rename_var,
                            command=self._options_changed))
        add(ttk.Checkbutton(inner, text=tr("重命名文件夹"), variable=self.rename_folder_var,
                            command=self._options_changed))

        # Right side: undo + apply.
        self._build_apply_bar(inner)
        self._set_options_state()

    def _options_changed(self) -> None:
        self._set_options_state()
        threshold = self._threshold()
        if _float(self.threshold_var.get(), math.nan) != threshold:
            self.threshold_var.set(f"{threshold:.2f}")   # show the value actually in use
        if threshold != self._applied_threshold:
            changed = self._recheck_by_threshold()
            if changed:
                self.status_var.set(tr("已按新的置信度阈值重新勾选，{0} 行有变化", changed))
        self._applied_threshold = threshold
        self._refresh_compare_table()
        self._refilter_albums()
        self._update_apply_count()
        try:
            self._save_settings()
        except Exception:
            pass

    def _threshold(self) -> float:
        return clamp_threshold(self.threshold_var.get())

    def _sources(self) -> tuple[str, ...]:
        try:
            index = source_preset_names().index(self.source_var.get())
        except ValueError:
            index = self.source_index
        return SOURCE_PRESETS[index]

    def _country(self) -> str:
        try:
            index = country_names().index(self.country_var.get())
        except ValueError:
            index = self.country_index
        return COUNTRIES[index]

    def scan_options(self) -> ScanOptions:
        return ScanOptions(
            country=self._country(),
            simplified=self.simplified_var.get(),
            sources=self._sources(),
            use_encyclopedia=self.encyclopedia_var.get(),
            skip_chinese=self.skip_chinese_var.get(),
            threshold=self._threshold(),
        )

    def _set_options_state(self) -> None:
        """Disable option widgets while scanning or applying."""
        busy = self.scanning or self.applying
        state = "disabled" if busy else "normal"
        for widget in self._option_widgets:
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass
        self.source_combo.configure(state="disabled" if busy else "readonly")
        itunes_enabled = "itunes" in self._sources()
        self.country_combo.configure(state="disabled" if (busy or not itunes_enabled) else "readonly")

    def _persistable_options(self) -> dict:
        return {
            "sources": list(self._sources()),
            "country": self._country(),
            "simplified": bool(self.simplified_var.get()),
            "encyclopedia": bool(self.encyclopedia_var.get()),
            "skip_chinese": bool(self.skip_chinese_var.get()),
            "threshold": self._threshold(),
            "rename": bool(self.rename_var.get()),
            "rename_folder": bool(self.rename_folder_var.get()),
            "library": self.library_path,
        }
