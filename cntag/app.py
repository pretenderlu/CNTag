"""CNTag main window: startup, threading helpers, settings and shutdown."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox

from . import cache, http, i18n
from .i18n import tr
from .settings import load_settings
from .ui.apply import ApplyMixin
from .ui.candidates import CandidatesMixin
from .ui.common import BACKGROUND, LATEST_RELEASE_URL, _resource_path, _settings_path
from .ui.compare import CompareMixin
from .ui.keyboard import KeyboardMixin
from .ui.layout import LayoutMixin
from .ui.library import LibraryMixin
from .ui.options import OptionsMixin
from .ui.session import SessionMixin
from .ui.theme import ThemeMixin
from .ui.updates import UpdateMixin
from .windowing import apply_native_window_style, configure_native_window
from .workspace import Workspace


def _workspace_state(name: str) -> property:
    """An attribute of the app that lives on its Workspace."""
    return property(lambda self: getattr(self.workspace, name),
                    lambda self, value: setattr(self.workspace, name, value))


class CNTagApp(ThemeMixin, LayoutMixin, OptionsMixin, LibraryMixin,
               CandidatesMixin, CompareMixin, ApplyMixin, KeyboardMixin,
               SessionMixin, UpdateMixin):
    # The result list and its state belong to the Workspace (no Tk in there);
    # the mixins read and write them through the app as before.
    library_path = _workspace_state("library_path")
    albums = _workspace_state("albums")
    selected_index = _workspace_state("selected_index")
    scanning = _workspace_state("scanning")
    applying = _workspace_state("applying")

    def __init__(self):
        self.workspace = Workspace()
        self.ui_font = "SF Pro Text" if sys.platform == "darwin" else "Segoe UI"
        self.ui_semibold = "SF Pro Display" if sys.platform == "darwin" else "Segoe UI Semibold"
        self.cjk_font = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei UI"
        self._enable_dpi_awareness()
        if sys.platform == "win32":
            try:
                import ctypes

                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "pretenderlu.CNTag")
            except (AttributeError, OSError):
                pass
        self.root = tk.Tk()
        try:
            self.root.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        self.root.title(tr("CNTag — 中文音乐标签还原工具"))
        self.ui_scale = 1.0
        if sys.platform == "win32":
            pixels_per_inch = self.root.winfo_fpixels("1i")
            self.ui_scale = max(1.0, pixels_per_inch / 96)
            self.root.tk.call("tk", "scaling", pixels_per_inch / 72)
        self._configure_window()
        configure_native_window(self.root, "#1D1C31")
        self.root.configure(bg=BACKGROUND)
        self.settings = self._load_settings()
        self.language_setting = self.settings.get("language", "auto")
        self.icon_image = None
        self.latest_release_url = LATEST_RELEASE_URL
        self.latest_update = None
        self.updating = False
        self._downloaded_installer = None   # an update downloaded while busy, installed on the next click
        self.update_dialog = None
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()
        self.library_var = tk.StringVar(value=tr("尚未选择音乐库文件夹"))
        self.status_var = tk.StringVar(value=tr("就绪"))
        self.scan_cancel = None
        self._session_dirty = False
        self._session_saving = False
        self._configure_styles()
        # iconbitmap must precede iconphoto on Windows: setting iconphoto first
        # and iconbitmap afterwards leaves the title-bar small icon blank.
        if sys.platform == "win32":
            try:
                ico = _resource_path("assets/icon.ico")
                if ico.is_file():
                    self.root.iconbitmap(default=str(ico))
            except tk.TclError:
                pass
        self._load_icon()
        self._build_ui()
        self._bind_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._drain_after_id = self.root.after(50, self._drain_ui_queue)
        self._update_after_id = self.root.after(300, self._check_for_updates)
        self._init_session()
        http.pacing_listener = self._on_request_pacing
        # Drop cache entries nothing will read again (once a day, off the UI thread).
        self._run_async(cache.purge_if_due, lambda _removed: None, lambda _exc: None)
        self.root.bind("<Destroy>", self._on_root_destroy)
        self._reveal()

    def _on_request_pacing(self, service: str, seconds: float) -> None:
        """Called from a worker thread when a request waits for a rate limit."""
        self._post(lambda: self.status_var.set(
            tr("{0} 的请求额度已用完，等待 {1:.0f} 秒后继续…", service, seconds)))

    def _reveal(self) -> None:
        self.root.update()
        try:
            apply_native_window_style(self.root, "#1D1C31")
        except (OSError, AttributeError):
            pass
        self.root.update_idletasks()
        try:
            self.root.attributes("-alpha", 1.0)
        except tk.TclError:
            pass

    @staticmethod
    def _enable_dpi_awareness() -> None:
        if sys.platform != "win32":
            return
        try:
            import ctypes

            if not ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                raise OSError("Unable to enable per-monitor DPI awareness")
        except (AttributeError, OSError):
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except (AttributeError, OSError):
                pass

    def _configure_window(self) -> None:
        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()
        minimum_width = min(self._px(1179), int(screen_width * 0.96))
        minimum_height = min(self._px(880), int(screen_height * 0.94))
        width = max(minimum_width, min(self._px(1440), int(screen_width * 0.92)))
        height = max(minimum_height, min(self._px(1100), int(screen_height * 0.92)))
        self.root.minsize(minimum_width, minimum_height)
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _px(self, value: float) -> int:
        return max(1, round(value * self.ui_scale))

    def run(self) -> None:
        self.root.mainloop()

    def _run_async(self, work, done, failed) -> threading.Thread:
        def runner():
            try:
                result = work()
            except Exception as exc:
                self._post(lambda error=exc: failed(error))
            else:
                self._post(lambda: done(result))

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        return thread

    def _post(self, callback) -> None:
        """Queues a callback for the Tk main thread; Tk itself must only be touched from that thread."""
        self._ui_queue.put(callback)

    def _drain_ui_queue(self) -> None:
        self._drain_after_id = None
        try:
            while True:
                callback = self._ui_queue.get_nowait()
                try:
                    callback()
                except Exception:
                    import traceback

                    traceback.print_exc()
        except queue.Empty:
            pass
        try:
            if self.root.winfo_exists():
                self._drain_after_id = self.root.after(30, self._drain_ui_queue)
        except tk.TclError:
            pass

    def _cancel_timers(self) -> None:
        for attr in ("_drain_after_id", "_update_after_id", "_autosave_after_id"):
            after_id = getattr(self, attr, None)
            if after_id:
                try:
                    self.root.after_cancel(after_id)
                except tk.TclError:
                    pass
                setattr(self, attr, None)

    def _on_root_destroy(self, event) -> None:
        if event.widget is self.root:
            self._cancel_timers()

    def _close(self) -> None:
        if self.scanning or self.applying:
            if not messagebox.askyesno(
                    tr("正在运行"), tr("扫描或写入仍在进行，确定要退出吗？"),
                    parent=self.root):
                return
            if self.scan_cancel is not None:
                self.scan_cancel.set()
        self._cancel_timers()
        self._close_update_dialog()
        self._save_settings()
        self._save_session_now()
        self.root.destroy()

    def _manage_cache(self) -> None:
        if self.scanning or self.applying:
            messagebox.showwarning(
                tr("缓存管理"), tr("请等待当前操作完成后再管理缓存。"), parent=self.root
            )
            return
        info = cache.stats()
        total = info.get("total", 0)
        if not total:
            messagebox.showinfo(tr("缓存管理"), tr("当前没有缓存记录。"), parent=self.root)
            return
        kb = info.get("bytes", 0) / 1024.0
        if not messagebox.askyesno(
            tr("缓存管理"),
            tr("当前共有 {0} 条缓存记录（约 {1:.1f} KB）。\n\n是否清空全部缓存？", total, kb),
            parent=self.root,
        ):
            return
        cleared = cache.clear()
        self.status_var.set(tr("已清空 {0} 条缓存记录。", cleared))

    def _switch_language(self) -> None:
        target = "en" if i18n.language() == "zh" else "zh"
        if self.updating or self.scanning or self.applying:
            messagebox.showwarning(
                tr("无法切换语言"), tr("请等待当前操作完成后再切换语言。"), parent=self.root
            )
            return
        # 提示用目标语言书写，方便看不懂当前界面语言的用户确认。
        prompt = "Switch CNTag to English? CNTag will restart." if target == "en" else "切换为中文界面？CNTag 将重新启动。"
        if not messagebox.askyesno("Language / 语言", prompt, parent=self.root):
            return
        self.language_setting = target
        self._save_settings()
        self._save_session_now()
        self._restart()

    def _restart(self) -> None:
        command = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, *sys.argv]
        try:
            subprocess.Popen(command)
        except OSError as exc:
            messagebox.showerror(tr("无法重新启动"), tr("语言已保存，请手动重新打开 CNTag。\n\n{0}", exc), parent=self.root)
            return
        self._close_update_dialog()
        self.root.destroy()

    def _load_settings(self) -> dict:
        return load_settings()

    def _save_settings(self) -> None:
        settings = {
            "language": self.language_setting,
        }
        try:
            settings.update(self._persistable_options())
        except (AttributeError, tk.TclError):
            pass
        try:
            path = _settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(settings, ensure_ascii=False, indent=2)
            temporary = path.with_name(f"{path.stem}.{os.getpid()}.tmp")
            try:
                temporary.write_text(payload, encoding="utf-8")
                for delay in (0.02, 0.05, 0.1, 0.2, None):
                    try:
                        os.replace(temporary, path)
                        break
                    except PermissionError:
                        if delay is None:
                            path.write_text(payload, encoding="utf-8")
                            break
                        import time
                        time.sleep(delay)
            finally:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass
