"""Global hotkeys, bridged safely into Qt.

pynput listens for keys on its OWN thread. Qt widgets may only be touched from
the main (GUI) thread. A Qt Signal is the bridge: emitting it from the pynput
thread gets queued and delivered on the main thread's event loop.
"""

from pynput import keyboard
from PySide6.QtCore import QObject, Signal


class HotkeyListener(QObject):
    toggle_requested = Signal()
    quit_requested = Signal()
    snip_requested = Signal()

    def __init__(self, toggle_combo: str, quit_combo: str, snip_combo: str | None = None, parent=None) -> None:
        super().__init__(parent)

        mapping = {
            toggle_combo: self.toggle_requested.emit,
            quit_combo: self.quit_requested.emit,
        }
        if snip_combo:
            mapping[snip_combo] = self.snip_requested.emit
        # Maps a key combo string -> a function to call when it's pressed.
        self._listener = keyboard.GlobalHotKeys(mapping)

    def start(self) -> None:
        self._listener.start()   # spawns the background thread

    def stop(self) -> None:
        self._listener.stop()
