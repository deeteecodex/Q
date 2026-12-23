"""hud.py - the link notification, a small floating card at the bottom right of the screen, where Windows shows
its own notifications.

LinkToast   a card that sweeps in from the right when Q answers from a web search: the source title and site.
            Click it to open the page in Brave, click the x, or wait and it slides away by itself.

(The Pause / Resume toggle used to live here as FloatingToggle. It moved INTO the status island, island.py.)

It is a normal top-level window that takes mouse clicks but never takes keyboard focus, so it never steals it
from the app I am working in. Its look comes from theme.qss through the object names #LinkToast,
#LinkToastTitle, #LinkToastUrl, #LinkToastHint, #LinkToastClose (theme.apply() styles the whole app);
nothing is painted by hand here.

Run  python hud.py  to see it without starting Q.
"""

from urllib.parse import urlsplit

from PySide6.QtCore import QEasingCurve, QParallelAnimationGroup, QPoint, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QGridLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from tools import open_url

# ---- Tunables: play with these ------------------------------------------
MARGIN_RIGHT = 24       # px from the right screen edge
MARGIN_BOTTOM = 64      # px from the bottom: clears the auto-hide taskbar when it pops up
TOAST_WIDTH = 340
AUTO_HIDE_MS = 12_000   # the toast slides away after this long...
LEAVE_HIDE_MS = 3_000   # ...or this long after the mouse leaves it
SLIDE_MS = 320
FADE_MS = 260
# --------------------------------------------------------------------------


def _floating_window(widget: QWidget) -> None:
    """Frameless, always on top, no taskbar entry, takes clicks but never takes keyboard focus."""
    widget.setWindowFlags(
        Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
        | Qt.WindowType.Tool
        | Qt.WindowType.WindowDoesNotAcceptFocus
    )
    widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


def _screen():
    return QGuiApplication.primaryScreen().availableGeometry()


class LinkToast(QWidget):
    def __init__(self) -> None:
        super().__init__()
        _floating_window(self)
        self._url = ""
        self._on_click = None
        self._is_reminder = False
        self._session = False          # only show search link toasts while Q is summoned
        self.play_sound = lambda name: None   # set by main.py to SfxPlayer.play
        self._warming = False          # True while the invisible start-up show (see _prewarm) is running
        self._group: QParallelAnimationGroup | None = None
        self.setFixedWidth(TOAST_WIDTH)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = QFrame()
        frame.setObjectName("LinkToast")
        outer.addWidget(frame)

        grid = QGridLayout(frame)
        grid.setContentsMargins(16, 14, 12, 14)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        self._title = QLabel()
        self._title.setObjectName("LinkToastTitle")
        self._title.setWordWrap(True)
        self._host = QLabel()
        self._host.setObjectName("LinkToastUrl")
        self._hint = QLabel()
        self._hint.setObjectName("LinkToastHint")
        close = QPushButton("\u00d7")
        close.setObjectName("LinkToastClose")
        close.setFixedSize(28, 28)
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.setCursor(Qt.CursorShape.ArrowCursor)
        close.clicked.connect(self.dismiss)
        grid.addWidget(self._title, 0, 0)
        grid.addWidget(close, 0, 1, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self._host, 1, 0, 1, 2)
        grid.addWidget(self._hint, 2, 0, 1, 2)
        grid.setColumnStretch(0, 1)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.dismiss)
        QTimer.singleShot(2000, self._prewarm)    # once at start-up, while the models load

    def _prewarm(self) -> None:
        """Show the toast once, invisible and off screen, so the first real sweep-in does not pay for creating the native
        window, loading the theme's fonts and the first layout (a 700 ms hitch on the first search turn)."""
        if self.isVisible():
            return
        self._warming = True
        self._title.setText("Warming up the notification so the first one is smooth for two lines of text")
        self._host.setText("example.com")
        self._hint.setText("Click to open")
        self.setWindowOpacity(0.0)
        self.move(QPoint(-10000, -10000))
        self.show()
        self._fit()
        QTimer.singleShot(250, self._end_prewarm)     # long enough for one real paint

    def _end_prewarm(self) -> None:
        if self._warming:
            self._warming = False
            self.hide()

    # ---- called from main.py ---------------------------------------------
    def on_active_changed(self, active: bool) -> None:
        self._session = active
        if not active and not self._is_reminder:   # Q was dismissed: clear search link toast (keep reminders)
            self._timer.stop()
            self._stop_animation()
            self.hide()

    def show_reminder(self, title: str, subtitle: str, hint: str = "Click to open GCal & Tasks", on_click=None) -> None:
        """Show a bottom-right reminder toast for a due Google Calendar event or Task (works even if Q is dismissed)."""
        self._warming = False
        self._url = ""
        self._on_click = on_click
        self._is_reminder = True
        self.play_sound("timer_done")
        t = (title or "Reminder").strip()
        self._title.setText(t if len(t) <= 90 else t[:87].rstrip() + "...")
        self._host.setText((subtitle or "").strip())
        self._hint.setText(hint)

        self._timer.stop()
        self._stop_animation()
        self.setWindowOpacity(0.0)
        self.show()
        self._fit()
        end = self._rest_pos()
        self.move(QPoint(_screen().right() + 1, end.y()))
        self._animate(end, 1.0, hide_after=False)
        self._timer.start(AUTO_HIDE_MS)

    def show_sources(self, sources: list) -> None:
        """sources: [{"title": ..., "url": ...}], the links Q cited. Shows the first one; the rest are counted."""
        if not self._session or not sources:
            return
        self._warming = False          # a real toast: the invisible start-up show must not hide it
        url = sources[0].get("url", "")
        if not url:
            return
        self._url = url
        self._on_click = None
        self._is_reminder = False
        title = (sources[0].get("title") or url).strip()
        self.play_sound("toast")       # the small bell, as the toast sweeps in
        self._title.setText(title if len(title) <= 90 else title[:87].rstrip() + "...")
        self._host.setText((urlsplit(url).hostname or url).removeprefix("www."))
        more = len(sources) - 1
        self._hint.setText("Click to open" + (f"  \u00b7  {more} more" if more else ""))

        self._timer.stop()
        self._stop_animation()
        self.setWindowOpacity(0.0)
        self.show()                    # after show(): the theme's fonts are applied, so the size below is right
        self._fit()
        end = self._rest_pos()
        self.move(QPoint(_screen().right() + 1, end.y()))   # just off the right edge
        self._animate(end, 1.0, hide_after=False)
        self._timer.start(AUTO_HIDE_MS)

    def dismiss(self) -> None:
        self._timer.stop()
        if self.isVisible():
            self._animate(QPoint(_screen().right() + 1, self.y()), 0.0, hide_after=True)

    # ---- helpers -----------------------------------------------------------
    def _fit(self) -> None:
        self.layout().activate()
        self.setFixedHeight(self.layout().totalHeightForWidth(TOAST_WIDTH))   # the title can wrap to two lines

    def _rest_pos(self) -> QPoint:
        geo = _screen()
        bottom = geo.bottom() - MARGIN_BOTTOM + 1
        return QPoint(geo.right() - MARGIN_RIGHT - self.width() + 1, bottom - self.height())

    def _stop_animation(self) -> None:
        if self._group is not None:
            self._group.stop()
            self._group = None

    def _animate(self, to_pos: QPoint, to_opacity: float, hide_after: bool) -> None:
        self._stop_animation()
        group = QParallelAnimationGroup(self)
        slide = QPropertyAnimation(self, b"pos", group)
        slide.setDuration(SLIDE_MS)
        slide.setStartValue(self.pos())
        slide.setEndValue(to_pos)
        slide.setEasingCurve(QEasingCurve.Type.InCubic if hide_after else QEasingCurve.Type.OutCubic)
        fade = QPropertyAnimation(self, b"windowOpacity", group)
        fade.setDuration(FADE_MS)
        fade.setStartValue(self.windowOpacity())
        fade.setEndValue(to_opacity)
        group.addAnimation(slide)
        group.addAnimation(fade)
        if hide_after:
            group.finished.connect(self.hide)
        self._group = group
        group.start()

    # ---- mouse ---------------------------------------------------------------
    def enterEvent(self, event) -> None:
        self._timer.stop()             # reading it: do not slide away under the mouse

    def leaveEvent(self, event) -> None:
        if self.isVisible():
            self._timer.start(LEAVE_HIDE_MS)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._on_click is not None:
                cb = self._on_click
                self._on_click = None
                self.dismiss()
                try:
                    cb()
                except Exception as exc:
                    print(f"[toast] reminder click failed: {exc}")
                return
            if self._url:
                # open_url.run() applies the same rules as the voice tool: http and https only, Brave, no shell.
                print(f"[toast] {open_url.run(self._url)}")
                self.dismiss()


if __name__ == "__main__":
    import sys

    from PySide6.QtWidgets import QApplication

    import theme

    app = QApplication(sys.argv)
    theme.apply(app)
    toast = LinkToast()
    toast.on_active_changed(True)
    QTimer.singleShot(1200, lambda: toast.show_sources([
        {"title": "'Grand Theft Auto VI' sets record with $3.79B in first-day retail sales, Rockstar Games reports",
         "url": "https://apnews.com/article/15c69f76548ab5bc3fe44a69756d8"},
        {"title": "Grand Theft Auto VI: Out Now", "url": "https://www.rockstargames.com/VI/out-now"},
    ]))
    QTimer.singleShot(25_000, app.quit)
    print("hud demo: click the toast to open it, or wait. It quits by itself after 25 s.")
    sys.exit(app.exec())
