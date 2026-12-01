"""Global keyboard shortcuts."""
from __future__ import annotations

import sys


class KeyboardMixin:
    def _bind_shortcuts(self) -> None:
        modifier = "Command" if sys.platform == "darwin" else "Control"
        self.root.bind(f"<{modifier}-o>", lambda _e: self._choose_folder())
        self.root.bind(f"<{modifier}-Return>", lambda _e: self._apply())
        self.root.bind(f"<{modifier}-Shift-Return>", lambda _e: self._apply_current_album())
        self.root.bind("<F5>", lambda _e: self._request_scan())
        # Working through the albums that need confirming: F6 to the next one,
        # Enter in the candidate list to pick, Ctrl/Cmd+Shift+Enter to apply
        # (which moves on to the next by itself).
        self.root.bind("<F6>", lambda _e: self._select_pending(1))
        self.root.bind("<Shift-F6>", lambda _e: self._select_pending(-1))
