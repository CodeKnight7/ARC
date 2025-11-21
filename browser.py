"""
READ THIS
Please run this before in your cmd to run this 
pip install PySide6
pip install PySide6-Qt6-WebEngine
pip install mysql-connector-python
"""

"""
READ THIS
and also this in sql 
CREATE DATABASE browserdb;
"""


import sys
import os
import pathlib
import datetime as dt
import time
from dataclasses import dataclass
from typing import Optional, List, Callable
from urllib.parse import urlparse

from PySide6.QtCore import (
    QUrl, Qt, QSize, QTimer, QEvent, QEasingCurve, QObject
)
from PySide6.QtGui import (
    QAction, QPalette, QColor, QGuiApplication, QFont, QShortcut, QKeySequence, QIcon
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QToolBar, QLineEdit, QTabWidget, QWidget,
    QVBoxLayout, QTableWidget, QTableWidgetItem, QAbstractItemView, QLabel,
    QHeaderView, QToolButton, QStatusBar, QFrame, QHBoxLayout, QMessageBox,
    QSizePolicy, QGraphicsDropShadowEffect
)
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtCore import QStandardPaths
from PySide6.QtWebEngineCore import (
    QWebEngineProfile, QWebEngineDownloadRequest, QWebEnginePage, QWebEngineUrlRequestInterceptor
)

from PySide6.QtNetwork import QNetworkCookie

import mysql.connector
import json

# --------------------------
# Configuration / DB
# --------------------------
DB_CONFIG = {
    "host": "localhost",
    "user": "root",            # <-- change
    "password": "1234",  # <-- change
    "database": "browserdb",
    "autocommit": True,
}

# "https://google.com/search?q=" or "https://duckduckgo.com/?q=").

SEARCH_ENGINE = "https://www.google.com/search?q="

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS visits (
    id INT AUTO_INCREMENT PRIMARY KEY,
    url TEXT NOT NULL,
    title VARCHAR(512) NULL,
    visited_at DATETIME NOT NULL,
    tab_index INT NOT NULL,
    user_id VARCHAR(64) NOT NULL DEFAULT 'default'
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

# store simple snapshots of localStorage per origin (best-effort)
CREATE_LOCALSTORAGE_SQL = """
CREATE TABLE IF NOT EXISTS local_storage (
    origin VARCHAR(512) PRIMARY KEY,
    data LONGTEXT NOT NULL,
    updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

CREATE_COOKIES_SQL = """
CREATE TABLE IF NOT EXISTS cookies (
    id INT AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(256) NOT NULL,
    value LONGTEXT NOT NULL,
    domain VARCHAR(256) NULL,
    path VARCHAR(128) NULL,
    secure TINYINT(1) DEFAULT 0,
    httponly TINYINT(1) DEFAULT 0,
    expires DATETIME NULL,
    origin VARCHAR(512) NULL,
    UNIQUE KEY uniq_cookie (name, domain, path)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

INSERT_VISIT_SQL = (
    "INSERT INTO visits (url, title, visited_at, tab_index, user_id)"
    " VALUES (%s, %s, %s, %s, %s)"
)

SELECT_RECENT_SQL = (
    "SELECT id, url, title, visited_at, tab_index FROM visits"
    " ORDER BY visited_at DESC LIMIT %s"
)

DELETE_HISTORY_SQL = "DELETE FROM visits"
DELETE_ONE_SQL = "DELETE FROM visits WHERE id = %s"

# --------------------------
# Theme (dark only)
# --------------------------
class Theme:
    bg = "#121212"
    base = "#1b1b1b"
    control = "#232323"
    text = "#ffffff"
    subtext = "#cfcfcf"
    border = "#2f2f2f"
    accent = "#6b78ff"
    danger = "#ff6b6b"


def apply_palette(theme: 'Theme'):
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor(theme.bg))
    pal.setColor(QPalette.Base, QColor(theme.base))
    pal.setColor(QPalette.AlternateBase, QColor(theme.base))
    pal.setColor(QPalette.ToolTipBase, QColor(theme.base))
    pal.setColor(QPalette.ToolTipText, QColor(theme.text))
    pal.setColor(QPalette.Text, QColor(theme.text))
    pal.setColor(QPalette.Button, QColor(theme.control))
    pal.setColor(QPalette.ButtonText, QColor(theme.text))
    pal.setColor(QPalette.WindowText, QColor(theme.text))
    pal.setColor(QPalette.BrightText, QColor("#ff5a5a"))
    pal.setColor(QPalette.Highlight, QColor(theme.accent))
    pal.setColor(QPalette.HighlightedText, QColor("#000000"))
    QApplication.instance().setPalette(pal)


# --------------------------
# Icons helper
# --------------------------
_SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
_ICONS_DIR = _SCRIPT_DIR / "icons"
_SESSION_PATH = _SCRIPT_DIR / "profile" / "session.json"

# Will hold the persistent QWebEngineProfile instance created at startup
WEB_PROFILE = None
# Set to True to enable verbose cache/interceptor debugging
DEBUG_CACHE = False


def icon_path(name: str) -> pathlib.Path:
    """Return the absolute path to an icon PNG inside ./icons."""
    return _ICONS_DIR / name


def load_icon(name: str, fallback_text: Optional[str] = None) -> Optional[QIcon]:
    """Try to load an icon; if missing, return None (caller may fall back)."""
    p = icon_path(name)
    if p.exists():
        ic = QIcon(str(p))
        if not ic.isNull():
            return ic
    return None


def is_home_url(candidate: Optional[str]) -> bool:
    """Return True when the candidate URL is the configured HOME page.

    This treats exact matches ignoring a trailing slash and common index paths
    (e.g. /, /index.html) on the same origin as the HOME URL as the home page.
    """
    try:
        if not candidate:
            return False
        cand = candidate.strip()
        home = MainWindow.HOME_URL
        # exact match ignoring trailing slash
        if cand.rstrip('/') == home.rstrip('/'):
            return True
        # origin + root path matches
        p_c = urlparse(cand)
        p_h = urlparse(home)
        if p_c.scheme == p_h.scheme and p_c.netloc == p_h.netloc and (p_c.path in ('', '/', '/index.html', '/index.htm')):
            return True
    except Exception:
        pass
    return False


# --------------------------
# Data layer (concise errors)
# --------------------------
@dataclass
class Visit:
    id: int
    url: str
    title: Optional[str]
    visited_at: dt.datetime
    tab_index: int


class HistoryDAO:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.conn = None
        try:
            self._connect()
            self._ensure_schema()
        except Exception as e:
            print(f"[Arc] DB init error: {e}")
            raise

    def _connect(self):
        self.conn = mysql.connector.connect(**self.cfg)
        try:
            # Ensure autocommit is enabled so inserts persist immediately
            self.conn.autocommit = True
        except Exception:
            pass

    def _ensure_schema(self):
        try:
            with self.conn.cursor() as cur:
                cur.execute(CREATE_TABLE_SQL)
                # also ensure local_storage table
                cur.execute(CREATE_LOCALSTORAGE_SQL)
                # ensure cookies table for HttpOnly cookie persistence
                cur.execute(CREATE_COOKIES_SQL)
        except Exception as e:
            print(f"[Arc] DB schema error: {e}")

    def log_visit(self, url: str, title: Optional[str], tab_index: int, user_id: str = "default"):
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute(INSERT_VISIT_SQL, (url, title, dt.datetime.now(), tab_index, user_id))
        except Exception as e:
            print(f"[Arc] Could not log visit: {e}")

    def recent(self, limit: int = 200) -> List[Visit]:
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute(SELECT_RECENT_SQL, (limit,))
                rows = cur.fetchall()
            return [Visit(*r) for r in rows]
        except Exception as e:
            print(f"[Arc] Could not fetch history: {e}")
            return []

    def clear_history(self):
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute(DELETE_HISTORY_SQL)
                try:
                    # reset AUTO_INCREMENT so IDs start from 1 on next insert
                    cur.execute("ALTER TABLE visits AUTO_INCREMENT = 1")
                except Exception:
                    pass
        except Exception as e:
            print(f"[Arc] Could not clear history: {e}")

    def delete_one(self, visit_id: int):
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute(DELETE_ONE_SQL, (visit_id,))
        except Exception as e:
            print(f"[Arc] Could not delete id {visit_id}: {e}")

    # Local storage persistence (best-effort snapshots)
    def save_local_storage(self, origin: str, data_json: str):
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute(
                    "REPLACE INTO local_storage (origin, data, updated_at) VALUES (%s, %s, %s)",
                    (origin, data_json or "", dt.datetime.now()),
                )
        except Exception as e:
            print(f"[Arc] Could not save localStorage for {origin}: {e}")

    def load_local_storage(self, origin: str) -> Optional[str]:
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute("SELECT data FROM local_storage WHERE origin = %s", (origin,))
                row = cur.fetchone()
            return row[0] if row else None
        except Exception as e:
            print(f"[Arc] Could not load localStorage for {origin}: {e}")
            return None

    def load_all_local_storage(self) -> dict:
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute("SELECT origin, data FROM local_storage")
                rows = cur.fetchall()
            return {r[0]: r[1] for r in rows}
        except Exception as e:
            print(f"[Arc] Could not load localStorage table: {e}")
            return {}

    def delete_local_storage(self, origin: str):
        """Remove local_storage snapshot for a given origin (best-effort)."""
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute("DELETE FROM local_storage WHERE origin = %s", (origin,))
        except Exception as e:
            print(f"[Arc] Could not delete localStorage for {origin}: {e}")

    def clear_all_local_storage(self):
        """Clear the local_storage table entirely (best-effort)."""
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute("DELETE FROM local_storage")
        except Exception as e:
            print(f"[Arc] Could not clear localStorage table: {e}")

    # Cookie persistence: save/load raw cookie fields so we can restore HttpOnly cookies
    def save_cookie(self, name: str, value: str, domain: str, path: str, secure: int, httponly: int, expires: Optional[dt.datetime], origin: Optional[str]):
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute(
                    "REPLACE INTO cookies (name, value, domain, path, secure, httponly, expires, origin) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                    (name, value or "", domain, path, int(bool(secure)), int(bool(httponly)), expires if expires is None else (expires if isinstance(expires, dt.datetime) else dt.datetime.fromisoformat(str(expires))), origin),
                )
        except Exception as e:
            print(f"[Arc] Could not save cookie {name}@{domain}: {e}")

    def load_all_cookies(self) -> List[dict]:
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                cur.execute("SELECT name, value, domain, path, secure, httponly, expires, origin FROM cookies")
                rows = cur.fetchall()
            out = []
            for r in rows:
                out.append({
                    "name": r[0],
                    "value": r[1],
                    "domain": r[2],
                    "path": r[3],
                    "secure": bool(r[4]),
                    "httponly": bool(r[5]),
                    "expires": (r[6] if isinstance(r[6], dt.datetime) else (r[6] if r[6] is None else dt.datetime.fromisoformat(str(r[6])))),
                    "origin": r[7],
                })
            return out
        except Exception as e:
            print(f"[Arc] Could not load cookies table: {e}")
            return []

    def delete_cookies_by_origin(self, origin: Optional[str]):
        """Delete cookie rows that match a given origin or domain fragment (best-effort)."""
        if not origin:
            return
        try:
            # try to extract domain
            parsed = urlparse(origin)
            domain = parsed.netloc if parsed.scheme else origin
        except Exception:
            domain = origin
        try:
            if not self.conn.is_connected():
                self._connect()
            with self.conn.cursor() as cur:
                # match either exact origin column or domain-like matches
                cur.execute("DELETE FROM cookies WHERE origin = %s OR domain LIKE %s", (origin, '%' + domain))
        except Exception as e:
            print(f"[Arc] Could not delete cookies for {origin}: {e}")


# Interceptor to add no-cache headers for the HOME_URL origin only
class HomeNoCacheInterceptor(QWebEngineUrlRequestInterceptor):
    def __init__(self, scheme: str, netloc: str):
        super().__init__()
        self.home_scheme = scheme
        self.home_netloc = netloc

    def interceptRequest(self, info):
        try:
            u = info.requestUrl()
            if not u.isValid():
                return
            # match scheme and host/netloc
            if u.scheme() == self.home_scheme and u.host() == self.home_netloc:
                # Only apply no-cache headers for exact HOME origin.
                try:
                    info.setHttpHeader(b"Cache-Control", b"no-cache, no-store, must-revalidate")
                    info.setHttpHeader(b"Pragma", b"no-cache")
                    info.setHttpHeader(b"Expires", b"0")
                    if DEBUG_CACHE:
                        try:
                            print(f"[Arc][Cache] No-cache headers applied to: {u.toString()}")
                        except Exception:
                            pass
                except Exception:
                    pass
        except Exception:
            pass


# --------------------------
# Address bar (domain-only view when unfocused) + glow animation
# --------------------------
class AddressBar(QLineEdit):
    def __init__(self, parent=None, theme: 'Theme' = Theme):
        super().__init__(parent)
        self._full_provider: Optional[Callable[[], str]] = None
        self.setPlaceholderText("Search or enter URL")
        self.theme = theme

        # Expands to fill center region entirely
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(38)

        # Subtle glow on focus using shadow effect + animation
        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setOffset(0, 0)
        self._shadow.setBlurRadius(0)
        self._shadow.setColor(QColor(0, 0, 0, 0))
        self.setGraphicsEffect(self._shadow)

        self._glow_anim = None

    def set_full_url_provider(self, provider: Callable[[], str]):
        self._full_provider = provider

    def _animate_glow(self, to_on: bool):
        # Lazy-create animation
        from PySide6.QtCore import QPropertyAnimation
        if self._glow_anim is not None and self._glow_anim.state() == self._glow_anim.Running:
            self._glow_anim.stop()
        self._glow_anim = QPropertyAnimation(self._shadow, b"blurRadius", self)
        self._glow_anim.setDuration(160)
        self._glow_anim.setEasingCurve(QEasingCurve.OutCubic)
        start = self._shadow.blurRadius()
        end = 20.0 if to_on else 0.0
        self._glow_anim.setStartValue(start)
        self._glow_anim.setEndValue(end)

        def on_value_changed(_):
            a = int((self._shadow.blurRadius() / 20.0) * 110)
            c = QColor(self.theme.accent)
            c.setAlpha(a)
            self._shadow.setColor(c)

        self._glow_anim.valueChanged.connect(on_value_changed)
        self._glow_anim.start()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        if self._full_provider:
            full = self._full_provider()
            if full:
                self.setText(full)
                # Do not auto-select the URL text when the field gains focus.
                # Place the caret at the end so selection only happens when user explicitly selects.
                try:
                    self.setCursorPosition(len(full))
                except Exception:
                    pass
        self._animate_glow(True)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        if self._full_provider:
            full = self._full_provider()
            if full:
                parsed = urlparse(full)
                self.setText(parsed.netloc or full)
        self._animate_glow(False)


# --------------------------
# In-app toast
# --------------------------
class Toast(QFrame):
    def __init__(self, parent, theme=Theme):
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("Toast")
        self.label = QLabel("", self)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(True)
        self.setStyle()
        self.hide()

    def setStyle(self):
        self.setStyleSheet(f"""
            QFrame#Toast {{
                background: {self.theme.control};
                border: 1px solid {self.theme.border};
                border-radius: 10px;
            }}
            QFrame#Toast QLabel {{
                color: {self.theme.text};
                padding: 10px 14px;
                font-size: 13px;
            }}
        """)

    def show_message(self, text: str, timeout_ms: int = 1800):
        self.label.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        w = min(parent.width() - 40, 520)
        self.resize(w, self.sizeHint().height())
        self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 28)
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()

        def fade(to, step, interval):
            def tick():
                op = self.windowOpacity()
                if (step > 0 and op >= to) or (step < 0 and op <= to):
                    timer.stop()
                    if to == 0.0:
                        self.hide()
                    return
                self.setWindowOpacity(op + step)
            timer = QTimer(self)
            timer.timeout.connect(tick)
            timer.start(interval)

        fade(1.0, +0.08, 16)
        QTimer.singleShot(timeout_ms, lambda: fade(0.0, -0.08, 16))


# --------------------------
# Icon-based QToolButton
# --------------------------
class IconToolButton(QToolButton):
    """
    A QToolButton that uses a PNG icon (with optional text fallback).
    """
    def __init__(
        self,
        icon_name: Optional[str] = None,
        tooltip: str = "",
        click: Optional[Callable] = None,
        *,
        h: int = 36,
        w: int = 36,
        icon_px: int = 20,
        fallback_text: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoRaise(True)
        self.setCheckable(False)
        self.setFocusPolicy(Qt.NoFocus)

        # Sizing
        self.setFixedHeight(h)
        self.setMinimumWidth(w)
        self.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.setIconSize(QSize(icon_px, icon_px))

        # Try to set icon; fall back to text
        ic = load_icon(icon_name) if icon_name else None
        if ic is not None:
            self.setIcon(ic)
            self.setText("")
        else:
            # Fallback text style
            if fallback_text is None:
                fallback_text = "?"
            f = QFont()
            f.setPixelSize(18)
            self.setFont(f)
            self.setText(fallback_text)

        self.setToolTip(tooltip)

        # Style
        self.setStyleSheet("""
            QToolButton {
                color: #ffffff;
                background: transparent;
                border: none;
                padding: 6px 8px;
                border-radius: 8px;
            }
            QToolButton:hover { background: rgba(255,255,255,0.08); }
            QToolButton:pressed { background: rgba(255,255,255,0.12); }
        """)

        if click:
            self.clicked.connect(click)


# --------------------------
# Browser tab (with downloads)
# --------------------------
class BrowserTab(QWidget):
    def __init__(self, dao: 'HistoryDAO', url: str, tab_index: int, parent=None):
        super().__init__(parent)
        self.dao = dao
        self.tab_index = tab_index
        self.current_title = None

        # Create a QWebEngineView whose page uses the persistent profile (WEB_PROFILE)
        self.view = QWebEngineView(self)
        prof = None
        try:
            prof = WEB_PROFILE or QWebEngineProfile.defaultProfile()
            page = QWebEnginePage(prof, self.view)
            self.view.setPage(page)
        except Exception:
            # fallback: leave default page/profile
            prof = QWebEngineProfile.defaultProfile()

        self.view.setUrl(QUrl(url))

        # Connect download handling once via profile
        profile = prof
        # Avoid duplicate connections in case multiple tabs are created:
        try:
            if not hasattr(profile, "_arc_download_connected"):
                profile.downloadRequested.connect(self._on_download_requested)
                profile._arc_download_connected = True
        except Exception:
            profile.downloadRequested.connect(self._on_download_requested)

        self.view.urlChanged.connect(self.on_url_changed)
        self.view.titleChanged.connect(self.on_title_changed)
        self.view.iconChanged.connect(self.on_icon_changed)
        self.view.loadFinished.connect(self.on_load_finished)

        # track whether we've restored localStorage for this origin already
        self._localstorage_restored = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view)

    # ---- download routing to OS Downloads folder ----
    def _on_download_requested(self, download: QWebEngineDownloadRequest):
        downloads_dir = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
        if not downloads_dir:
            downloads_dir = str(pathlib.Path.home() / "Downloads")
        os.makedirs(downloads_dir, exist_ok=True)

        filename = download.downloadFileName() or f"download_{int(dt.datetime.now().timestamp())}"
        download.setDownloadDirectory(downloads_dir)
        download.setDownloadFileName(filename)
        download.accept()

        mw = self.window()
        if isinstance(mw, MainWindow):
            mw.toast.show_message(f"Downloading to Downloads: {filename}")
            def on_state_changed(state):
                if state == QWebEngineDownloadRequest.DownloadCompleted:
                    mw.statusBar().showMessage(f"Download complete: {filename}", 4000)
                    mw.toast.show_message("Download complete")
                elif state == QWebEngineDownloadRequest.DownloadInterrupted:
                    mw.statusBar().showMessage(f"Download interrupted: {filename}", 5000)
                    mw.toast.show_message("Download interrupted")
            download.stateChanged.connect(on_state_changed)

    # ---- standard webview hooks ----
    def on_url_changed(self, qurl: QUrl):
        mw = self.window()
        if isinstance(mw, MainWindow):
            parsed = urlparse(qurl.toString())
            mw.address_bar.setText(parsed.netloc or qurl.toString())

    def on_title_changed(self, title: str):
        self.current_title = title
        mw = self.window()
        if isinstance(mw, MainWindow):
            mw.update_tab_title(self, title)

    def on_icon_changed(self, _icon):
        pass

    def on_load_finished(self, ok: bool):
        mw = self.window()
        if ok:
            try:
                # Skip logging and localStorage snapshot/restore for HOME_URL (exact match ignoring trailing slash)
                try:
                    current_url = self.url()
                    is_home = is_home_url(current_url)
                except Exception:
                    is_home = False

                if not is_home:
                    self.dao.log_visit(self.url(), self.current_title, self.tab_index)
                    if isinstance(mw, MainWindow):
                        mw.refresh_history_table_if_open()
                    # Snapshot localStorage for this origin (best-effort)
                    try:
                        parsed = urlparse(self.url())
                        origin = f"{QUrl(self.url()).scheme()}://{parsed.netloc}"
                        # request localStorage JSON
                        def _save_ls(res):
                            try:
                                if res is None:
                                    return
                                self.dao.save_local_storage(origin, res)
                            except Exception as e:
                                print(f"[Arc] Failed saving localStorage callback: {e}")

                        self.view.page().runJavaScript("(function(){try{return JSON.stringify(localStorage);}catch(e){return null;}})();", _save_ls)
                    except Exception as e:
                        print(f"[Arc] localStorage snapshot failed: {e}")

                    # Try to restore localStorage once (if we haven't yet)
                    try:
                        if not getattr(self, "_localstorage_restored", False):
                            parsed = urlparse(self.url())
                            origin = f"{QUrl(self.url()).scheme()}://{parsed.netloc}"
                            data = self.dao.load_local_storage(origin)
                            if data:
                                # Inject data into localStorage in-place (no reload)
                                js = (
                                    "(function(){var d = JSON.parse(%s); for(var k in d){ localStorage.setItem(k, d[k]); } return true; })();"
                                    % (json.dumps(data))
                                )
                                def _on_restore(res):
                                    try:
                                        self._localstorage_restored = True
                                    except Exception:
                                        pass

                                self.view.page().runJavaScript(js, _on_restore)
                    except Exception as e:
                        print(f"[Arc] localStorage restore failed: {e}")
            except Exception as e:
                if isinstance(mw, MainWindow):
                    mw.toast.show_message("History save failed")
                print(f"[Arc] History save error: {e}")
        else:
            if isinstance(mw, MainWindow):
                mw.toast.show_message("Page failed to load")

    # API
    def navigate(self, url: str):
        if not url:
            return
        # Treat as search or URL: if contains space or no dot, send to DuckDuckGo (avoid Google human verification)
        if not url.startswith(("http://", "https://")):
            # If the text is likely a search (contains spaces or no dot),
            # send it to the configured search engine. Otherwise treat it as
            # a domain and prefix with https://
            if (" " in url) or ("." not in url):
                url = SEARCH_ENGINE + QUrl.toPercentEncoding(url).data().decode()
            else:
                url = "https://" + url
        # Log the navigation immediately so quick-close actions still record the visit.
        try:
            # Do not log navigations to the HOME_URL into history
            try:
                is_home_nav = is_home_url(url)
            except Exception:
                is_home_nav = False
            if not is_home_nav:
                self.dao.log_visit(url, None, self.tab_index)
        except Exception as e:
            print(f"[Arc] Immediate log failed: {e}")

        self.view.setUrl(QUrl(url))

    def url(self) -> str:
        return self.view.url().toString()

    def back(self): self.view.back()
    def forward(self): self.view.forward()
    def reload(self): self.view.reload()


# --------------------------
# Main window
# --------------------------
class MainWindow(QMainWindow):
    HOME_URL = "https://codeknight7.github.io/Browser"

    def __init__(self, dao: HistoryDAO):
        super().__init__()
        self.dao = dao
        self.setWindowTitle("Arc")
        QApplication.setApplicationDisplayName("Arc")
        self.resize(1280, 860)
        self.theme = Theme

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.currentChanged.connect(self.on_tab_switched)
        self.setCentralWidget(self.tabs)

        self.history_tab_index: Optional[int] = None
        self.history_table: Optional[QTableWidget] = None
        self.history_container: Optional[QWidget] = None

        self._apply_theme()
        self._build_toolbar_compact_full_middle()  # icon-based toolbar
        self._install_shortcuts()

        sb = QStatusBar()
        self.setStatusBar(sb)
        self.toast = Toast(self, self.theme)

        # restore previous session (tabs) or add home tab
        self.restore_session()

    # ---------- styling ----------
    def _apply_theme(self):
        apply_palette(self.theme)
        self.setStyleSheet(f"""
            * {{ font-family: Inter, "Segoe UI", Roboto, sans-serif; }}
            QMainWindow, QWidget {{ background: {self.theme.bg}; color: {self.theme.text}; font-size: 14px; }}
            QToolBar {{
                background: {self.theme.base};
                border: 0px;
                padding: 0px;   /* remove inner padding so the center bar can be truly flush */
                spacing: 0px;
            }}
            QLineEdit {{
                background: {self.theme.control};
                border: 1px solid {self.theme.border};
                border-radius: 10px;
                padding: 8px 12px;
                color: {self.theme.text};
                selection-background-color: {self.theme.accent};
            }}
            QLineEdit:focus {{ border: 1px solid {self.theme.accent}; }}
            QTabWidget::pane {{ border: 0px; background: {self.theme.base}; }}
            QTabBar::tab {{
                background: {self.theme.control};
                color: {self.theme.text};
                padding: 8px 14px;
                border-radius: 10px;
                margin-right: 6px; margin-top: 6px; margin-bottom: 6px;
                border: 1px solid {self.theme.border};
            }}
            QTabBar::tab:selected {{ background: {self.theme.base}; font-weight: 600; border: 1px solid {self.theme.accent}; }}
            QTabBar::tab:hover {{ background: {self.theme.base}; }}
            QTableWidget {{ background: {self.theme.base}; color: {self.theme.text}; }}
        """)

    # ---------- toolbar (icon buttons; center fully expands) ----------
    def _build_toolbar_compact_full_middle(self):
        tb = QToolBar("Navigation")
        tb.setMovable(False)
        tb.setIconSize(QSize(24, 24))  # default for actions (we use widgets)
        tb.setContentsMargins(0, 0, 0, 0)
        self.addToolBar(tb)

        root = QWidget()
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(8, 6, 8, 6)
        root_layout.setSpacing(8)

        # Helper: icon button with fallback text
        def ibtn(icon_file: str, tip: str, slot: Callable, *, fallback: str, w: int = 36, h: int = 36, icon_px: int = 20):
            b = IconToolButton(icon_file, tip, slot, w=w, h=h, icon_px=icon_px, fallback_text=fallback, parent=self)
            return b

        # Left cluster
        left_cluster = QWidget()
        left_layout = QHBoxLayout(left_cluster)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)

        self.btn_back    = ibtn("back.png",    "Back",    lambda: self.current_tab().back(),    fallback="←")
        self.btn_forward = ibtn("forward.png", "Forward", lambda: self.current_tab().forward(), fallback="→")
        self.btn_reload  = ibtn("refresh.png", "Reload",  lambda: self.current_tab().reload(),  fallback="⟳")
        self.btn_home    = ibtn("home.png",    "Home",    lambda: self.current_tab().navigate(self.HOME_URL), fallback="⌂")

        for b in (self.btn_back, self.btn_forward, self.btn_reload, self.btn_home):
            left_layout.addWidget(b)

        # Center container (address bar)
        center_container = QWidget()
        center_layout = QHBoxLayout(center_container)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)

        self.address_bar = AddressBar(theme=self.theme)
        self.address_bar.setClearButtonEnabled(True)
        self.address_bar.returnPressed.connect(self.on_address_entered)
        self.address_bar.set_full_url_provider(lambda: self.current_tab().url())
        self.address_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        center_layout.addWidget(self.address_bar, 1)

        # Right cluster
        right_cluster = QWidget()
        right_layout = QHBoxLayout(right_cluster)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # New Tab: keep "+" text unless you also add a plus.png yourself
        self.btn_newtab = IconToolButton("newtab.png", "New Tab", lambda: self.add_new_tab(self.HOME_URL), h=36, w=36, icon_px=20, fallback_text="+")
        self.btn_hist   = ibtn("history.png", "History", self.show_history_tab, fallback="H")
        self.btn_clear  = ibtn("clear.png",   "Clear History", self.clear_history, fallback="C")

        for b in (self.btn_newtab, self.btn_hist, self.btn_clear):
            right_layout.addWidget(b)

        # Assemble
        root_layout.addWidget(left_cluster, 0)
        root_layout.addWidget(center_container, 1)
        root_layout.addWidget(right_cluster, 0)

        left_cluster.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        right_cluster.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        center_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        tb.addWidget(root)

    # ---------- shortcuts ----------
    def _install_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+L"), self, activated=lambda: (self.address_bar.setFocus(), self.address_bar.selectAll()))
        QShortcut(QKeySequence("Ctrl+T"), self, activated=lambda: self.add_new_tab(self.HOME_URL))
        QShortcut(QKeySequence("Ctrl+W"), self, activated=lambda: self.close_tab(self.tabs.currentIndex()))
        QShortcut(QKeySequence.Refresh, self, activated=lambda: self.current_tab().reload())
        QShortcut(QKeySequence.Back, self, activated=lambda: self.current_tab().back())
        QShortcut(QKeySequence.Forward, self, activated=lambda: self.current_tab().forward())

    # ---------- navigation ----------
    def on_address_entered(self):
        url = self.address_bar.text().strip()
        if not url:
            return
        try:
            self.current_tab().navigate(url)
        except Exception as e:
            print(f"[Arc] Navigation failed: {e}")
            self.toast.show_message("Navigation failed")

    def add_new_tab(self, url: str):
        idx = self.tabs.count()
        tab = BrowserTab(self.dao, url, idx, self)
        i = self.tabs.addTab(tab, "New Tab")
        self.tabs.setCurrentIndex(i)
        # Ensure the address bar doesn't auto-select its text when a new tab is opened.
        try:
            txt = self.address_bar.text() or ""
            self.address_bar.setSelection(0, 0)
            self.address_bar.setCursorPosition(len(txt))
            self.address_bar.clearFocus()
        except Exception:
            pass
        self._animate_tab_change()

    def save_session(self):
        try:
            sess = {
                "tabs": [],
                "active_index": self.tabs.currentIndex()
            }
            for i in range(self.tabs.count()):
                w = self.tabs.widget(i)
                if isinstance(w, BrowserTab):
                    sess["tabs"].append({"url": w.url()})
            # ensure profile dir exists
            sp = _SESSION_PATH.parent
            sp.mkdir(parents=True, exist_ok=True)
            with open(_SESSION_PATH, "w", encoding="utf-8") as f:
                json.dump(sess, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[Arc] Could not save session: {e}")

    def restore_session(self):
        try:
            if _SESSION_PATH.exists():
                with open(_SESSION_PATH, "r", encoding="utf-8") as f:
                    sess = json.load(f)
                tabs = sess.get("tabs", [])
                if tabs:
                    # remove any default tabs
                    while self.tabs.count() > 0:
                        self.tabs.removeTab(0)

                    # Collapse duplicate HOME tabs: keep first only
                    new_tabs = []
                    seen_home = False
                    removed_home_duplicates = False
                    for t in tabs:
                        url = t.get("url") or self.HOME_URL
                        # normalize trailing slash when considering HOME_URL duplicates
                        if url.rstrip('/') == self.HOME_URL.rstrip('/'):
                            if not seen_home:
                                new_tabs.append(url)
                                seen_home = True
                            else:
                                # skip duplicate home tab
                                removed_home_duplicates = True
                                continue
                        else:
                            new_tabs.append(url)

                    # Add tabs
                    for url in new_tabs:
                        self.add_new_tab(url)

                    # If we removed duplicates of the home page, clear saved localStorage and cookies for the home origin
                    if removed_home_duplicates:
                        try:
                            parsed = urlparse(self.HOME_URL)
                            home_origin = f"{QUrl(self.HOME_URL).scheme()}://{parsed.netloc}"

                            # remove saved localStorage for the home origin (best-effort)
                            try:
                                self.dao.delete_local_storage(home_origin)
                            except Exception:
                                pass

                            # gather cookies stored in DB first, then delete DB rows and try to remove live cookies
                            try:
                                cookies_before = self.dao.load_all_cookies() or []
                            except Exception:
                                cookies_before = []

                            try:
                                self.dao.delete_cookies_by_origin(home_origin)
                            except Exception:
                                pass

                            try:
                                profile = WEB_PROFILE or QWebEngineProfile.defaultProfile()
                                try:
                                    cookie_store = profile.cookieStore()
                                except Exception:
                                    cookie_store = None

                                if cookie_store is not None:
                                    for c in cookies_before:
                                        try:
                                            origin = c.get("origin") or (f"https://{(c.get('domain') or '').lstrip('.')}")
                                            if not origin:
                                                continue
                                            if origin != home_origin and (parsed.netloc and parsed.netloc not in (c.get('domain') or '')):
                                                continue
                                            qc = QNetworkCookie()
                                            nm = (c.get("name") or "").encode("utf-8")
                                            val = (c.get("value") or "").encode("utf-8")
                                            qc.setName(nm)
                                            qc.setValue(val)
                                            if c.get("domain"):
                                                qc.setDomain(c.get("domain"))
                                            qc.setPath(c.get("path") or "/")
                                            try:
                                                cookie_store.deleteCookie(qc)
                                            except Exception:
                                                pass
                                        except Exception:
                                            pass
                            except Exception:
                                pass
                        except Exception as e:
                            print(f"[Arc] Error cleaning home origin data: {e}")

                    ai = sess.get("active_index", 0)
                    if 0 <= ai < self.tabs.count():
                        self.tabs.setCurrentIndex(ai)
                    return
        except Exception as e:
            print(f"[Arc] Could not restore session: {e}")
        # fallback: add home tab
        self.add_new_tab(self.HOME_URL)

    def closeEvent(self, event):
        try:
            self.save_session()
        except Exception:
            pass
        super().closeEvent(event)

    def close_tab(self, index: int):
        if self.tabs.count() <= 1:
            self.close()
            return
        self.tabs.removeTab(index)
        # reindex stored tab_index values in BrowserTab instances
        for i in range(self.tabs.count()):
            w = self.tabs.widget(i)
            if isinstance(w, BrowserTab):
                w.tab_index = i
        self._animate_tab_change()

    def current_tab(self) -> BrowserTab:
        w = self.tabs.currentWidget()
        assert isinstance(w, BrowserTab)
        return w

    def update_tab_title(self, tab_widget: QWidget, title: str):
        idx = self.tabs.indexOf(tab_widget)
        if idx >= 0:
            short = (title[:22] + "…") if len(title) > 24 else (title or "")
            self.tabs.setTabText(idx, short or "Loading…")

    def on_tab_switched(self, index: int):
        w = self.tabs.widget(index)
        # If switched to a normal browser tab, show its domain in the address bar.
        if isinstance(w, BrowserTab):
            parsed = urlparse(w.url())
            self.address_bar.setText(parsed.netloc or w.url())
        # If switched to our History container, keep the address bar and tab text showing "History".
        elif index == self.history_tab_index:
            try:
                self.address_bar.setText("History")
            except Exception:
                pass
            try:
                self.tabs.setTabText(index, "History")
            except Exception:
                pass
        self._animate_tab_change()

    # ---------- subtle tab-change fade animation ----------
    def _animate_tab_change(self):
        from PySide6.QtCore import QPropertyAnimation
        anim = QPropertyAnimation(self.centralWidget(), b"windowOpacity", self)
        anim.setDuration(120)
        anim.setStartValue(0.96)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.start()
        self._last_anim = anim  # keep reference

    # ---------------- History widgets & behavior ----------------
    def build_history_container(self):
        container = QWidget()
        vbox = QVBoxLayout(container)
        vbox.setContentsMargins(10, 10, 10, 10)
        vbox.setSpacing(10)

        header_row = QWidget()
        header_layout = QHBoxLayout(header_row)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(8)

        hdr = QLabel("History")
        hdr.setStyleSheet(f"color:{self.theme.text}; font-size:16px; font-weight:600;")
        header_layout.addWidget(hdr)
        header_layout.addStretch(1)

        # Clear All: icon button with danger styling
        clear_all_btn = IconToolButton("clear.png", "Delete All", self.clear_history, h=30, w=36, icon_px=18, fallback_text="✖")
        clear_all_btn.setStyleSheet(f"""
            QToolButton {{
                color: #fff; background: {self.theme.danger};
                border: 1px solid rgba(255,255,255,0.08);
                padding: 4px 10px; border-radius: 8px;
            }}
            QToolButton:hover {{ filter: brightness(1.1); }}
            QToolButton:pressed {{ filter: brightness(0.95); }}
        """)
        header_layout.addWidget(clear_all_btn)

        vbox.addWidget(header_row)

        table = QTableWidget()
        # Columns: Sl.no, Title, Visited At, Open, Delete
        table.setColumnCount(5)
        table.setHorizontalHeaderLabels(["Sl.no", "Title", "Visited At", "", ""]) 
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        table.setStyleSheet(f"""
            QTableWidget {{
                background:{self.theme.base}; color:{self.theme.text};
                gridline-color:{self.theme.border};
                alternate-background-color:{self.theme.control};
                border:1px solid {self.theme.border}; border-radius:8px;
            }}
            QHeaderView::section {{
                background:{self.theme.control}; color:{self.theme.subtext};
                padding:6px; border:0px; font-weight:600;
            }}
            QTableWidget::item:selected {{ background:{self.theme.accent}; color:#000; }}
        """)
        vbox.addWidget(table)

        # double click to open
        def on_double(idx):
            if not idx.isValid():
                return
            ud = table.item(idx.row(), 1).data(Qt.UserRole)
            if not ud:
                return
            url, saved_tab_index = ud
            self.open_history_url(url, saved_tab_index)
        table.doubleClicked.connect(on_double)

        self.history_container = container
        self.history_table = table
        return container

    def show_history_tab(self):
        if self.history_container and self.history_tab_index is not None:
            if 0 <= self.history_tab_index < self.tabs.count() and self.tabs.widget(self.history_tab_index) == self.history_container:
                self.tabs.setCurrentIndex(self.history_tab_index)
                return
            else:
                self.history_tab_index = None

        if not self.history_container:
            container = self.build_history_container()
        else:
            container = self.history_container

        idx = self.tabs.addTab(container, "History")
        self.history_tab_index = idx
        self.tabs.setCurrentIndex(idx)
        # Ensure the tab text remains 'History' (avoid accidental overwrite)
        try:
            self.tabs.setTabText(idx, "History")
        except Exception:
            pass
        self.refresh_history_table_if_open()

    def refresh_history_table_if_open(self):
        if self.history_table is None:
            return
        visits = self.dao.recent(200)
        table = self.history_table
        table.setRowCount(len(visits))
        for r, v in enumerate(visits):
            title_text = v.title or v.url
            title_item = QTableWidgetItem(title_text)
            title_item.setData(Qt.UserRole, (v.url, v.tab_index))
            # Show sequential row index (starting at 1) in the UI so numbers remain contiguous after deletions
            table.setItem(r, 0, QTableWidgetItem(str(r + 1)))
            table.setItem(r, 1, title_item)
            table.setItem(r, 2, QTableWidgetItem(v.visited_at.strftime("%Y-%m-%d %H:%M:%S")))

            # Open icon button
            btn_open = IconToolButton("open.png", "Open in tab", None, h=28, w=36, icon_px=18, fallback_text="↗")
            btn_open.clicked.connect(lambda _, url=v.url, ti=v.tab_index: self.open_history_url(url, ti))
            btn_open.setStyleSheet(f"""
                QToolButton {{
                    color:#000; background:{self.theme.accent};
                    border:1px solid rgba(255,255,255,0.0);
                    padding:4px 8px; border-radius:8px;
                }}
                QToolButton:hover {{ filter: brightness(1.05); }}
                QToolButton:pressed {{ filter: brightness(0.95); }}
            """)
            table.setCellWidget(r, 3, btn_open)

            # Delete icon button
            btn_del = IconToolButton("delete.png", "Delete entry", None, h=28, w=36, icon_px=18, fallback_text="✖")
            btn_del.clicked.connect(lambda _, vid=v.id: self.delete_one_history(vid))
            btn_del.setStyleSheet(f"""
                QToolButton {{
                    color:#fff; background:{self.theme.control};
                    border:1px solid {self.theme.border}; padding:4px 8px; border-radius:8px;
                }}
                QToolButton:hover {{ background: rgba(255,255,255,0.1); }}
                QToolButton:pressed {{ background: rgba(255,255,255,0.14); }}
            """)
            table.setCellWidget(r, 4, btn_del)

    def clear_history(self):
        try:
            if QMessageBox.question(self, "Confirm", "Delete all history? This cannot be undone.") != QMessageBox.Yes:
                return
            self.dao.clear_history()
            # Also clear localStorage snapshots in DB and clear WebEngine HTTP cache (best-effort).
            try:
                self.dao.clear_all_local_storage()
            except Exception:
                pass
            try:
                profile = WEB_PROFILE or QWebEngineProfile.defaultProfile()
                if hasattr(profile, "clearHttpCache"):
                    try:
                        if DEBUG_CACHE:
                            print("[Arc][Cache] Clearing WebEngine HTTP cache (user requested)")
                        profile.clearHttpCache()
                    except Exception:
                        pass
            except Exception:
                pass
            self.refresh_history_table_if_open()
            self.toast.show_message("All history deleted")
            print("You deleted all history")
        except Exception as e:
            print(f"[Arc] clear history failed: {e}")
            self.toast.show_message("Could not clear history")

    def delete_one_history(self, visit_id: int):
        try:
            self.dao.delete_one(visit_id)
            self.refresh_history_table_if_open()
            self.toast.show_message("Deleted entry")
            print(f"You deleted: {visit_id}")
        except Exception as e:
            print(f"[Arc] delete one failed: {e}")
            self.toast.show_message("Could not delete entry")

    def open_history_url(self, url: str, original_tab_index: Optional[int] = None):
        """
        Try to open the URL in its original tab index (if that tab still exists).
        Otherwise open in a new tab and navigate there.
        """
        try:
            if original_tab_index is not None and 0 <= original_tab_index < self.tabs.count():
                self.tabs.setCurrentIndex(original_tab_index)
                tab_widget = self.tabs.widget(original_tab_index)
                if isinstance(tab_widget, BrowserTab):
                    tab_widget.navigate(url)
                    self.toast.show_message("Opened in original tab")
                    return
            self.add_new_tab(url)
            self.toast.show_message("Opened in new tab")
        except Exception as e:
            print(f"[Arc] open from history failed: {e}")
            self.toast.show_message("Could not open URL")


# --------------------------
# Bootstrap
# --------------------------

def main():
    # Configure high-DPI scaling BEFORE creating the application instance
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QApplication(sys.argv)
    apply_palette(Theme)

    # Ensure persistent WebEngine profile storage so cookies/localStorage persist across runs
    # This enables saving sessions (e.g., Gmail) between launches.
    try:
        # Use a dedicated, explicitly created persistent profile instead of
        # relying on the global defaultProfile(). Creating our own profile
        # ensures we can control when storage paths are set (avoid transient
        # in-memory cache behavior across runs) and avoid surprises where the
        # default profile may be created earlier by the Qt internals.
        _PROFILE_DIR = _SCRIPT_DIR / "profile"
        _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        cache_dir = _PROFILE_DIR / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)

        # Try to create an explicitly named profile; if that fails, fall back
        # to the default profile but still set persistent paths.
        try:
            profile = QWebEngineProfile("arc_profile")
        except Exception:
            profile = QWebEngineProfile.defaultProfile()

        # Ensure persistent storage and cache paths are set on the profile we
        # will use for all BrowserTab pages. This reduces chances of the
        # WebEngine falling back to an in-memory cache that disappears.
        try:
            profile.setPersistentStoragePath(str(_PROFILE_DIR))
        except Exception:
            try:
                # some bindings require a QUrl wrapper or different call
                profile.setPersistentStoragePath(str(_PROFILE_DIR))
            except Exception:
                pass
        try:
            profile.setCachePath(str(cache_dir))
        except Exception:
            pass
        # Prefer forcing persistent cookies so logins persist
        try:
            profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
        except Exception:
            # Some bindings expose the enum under PersistentCookiesPolicy
            try:
                profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
            except Exception:
                # As a final fallback, try to set attributes if available
                try:
                    if hasattr(profile, "setPersistentCookiesPolicy") and hasattr(QWebEngineProfile, "ForcePersistentCookies"):
                        profile.setPersistentCookiesPolicy(getattr(QWebEngineProfile, "ForcePersistentCookies"))
                except Exception:
                    pass

        # Use on-disk HTTP cache when available to persist service worker/cache data
        # Prefer disk-backed HTTP cache when available so service workers and
        # large media caches persist between runs rather than being evicted or
        # lost unexpectedly.
        try:
            if hasattr(profile, "setHttpCacheType"):
                try:
                    profile.setHttpCacheType(QWebEngineProfile.DiskHttpCache)
                except Exception:
                    # Try the enum under a different attribute name
                    try:
                        profile.setHttpCacheType(getattr(QWebEngineProfile, "DiskHttpCache"))
                    except Exception:
                        pass
            if hasattr(profile, "setHttpCacheMaximumSize"):
                # 200MB cap to avoid aggressive eviction for media-heavy sites
                try:
                    profile.setHttpCacheMaximumSize(200 * 1024 * 1024)
                except Exception:
                    pass
        except Exception:
            pass

        # Expose profile globally so BrowserTab can create pages with it
        try:
            # expose the profile globally so BrowserTab uses it explicitly
            global WEB_PROFILE
            WEB_PROFILE = profile
        except Exception:
            pass

        # Register a URL request interceptor that disables caching for the HOME_URL only
        try:
            parsed_home = urlparse(MainWindow.HOME_URL)
            home_scheme = QUrl(MainWindow.HOME_URL).scheme()
            home_netloc = parsed_home.netloc
            try:
                interceptor = HomeNoCacheInterceptor(home_scheme, home_netloc)
                # setUrlRequestInterceptor/setRequestInterceptor availability
                # varies across Qt/PySide builds. Register on our profile only.
                registered = False
                try:
                    if hasattr(profile, "setUrlRequestInterceptor"):
                        profile.setUrlRequestInterceptor(interceptor)
                        registered = True
                except Exception:
                    registered = False
                if not registered:
                    try:
                        if hasattr(profile, "setRequestInterceptor"):
                            profile.setRequestInterceptor(interceptor)
                            registered = True
                    except Exception:
                        registered = False

                if DEBUG_CACHE:
                    try:
                        print(f"[Arc][Cache] Home interceptor registered: {registered} for {home_scheme}://{home_netloc}")
                    except Exception:
                        pass
            except Exception:
                pass
        except Exception:
            pass

        # Log profile settings for debug
        try:
            print(f"[Arc] Profile storage: {profile.persistentStoragePath()}, cache: {profile.cachePath()}")
        except Exception:
            pass
    except Exception as e:
        print(f"[Arc] Could not set persistent profile: {e}")

    # Verify icons directory exists; warn if not
    if not _ICONS_DIR.exists():
        print(f"[Arc] Warning: icons folder not found at: {_ICONS_DIR}")

    try:
        dao = HistoryDAO(DB_CONFIG)
    except Exception as e:
        # inline minimal error window
        err = QMainWindow()
        err.setWindowTitle("Arc – DB Error")
        lbl = QLabel(f"DB connection failed:\n{e}\n\nEdit DB_CONFIG and relaunch.")
        lbl.setAlignment(Qt.AlignCenter)
        err.setCentralWidget(lbl)
        err.resize(640, 220)
        err.show()
        print(f"[Arc] DB error: {e}")
        return app.exec()

    # --- Restore cookies from DB into the WebEngine profile and wire cookie changes back to DB ---
    try:
        profile = WEB_PROFILE or QWebEngineProfile.defaultProfile()
        try:
            cookie_store = profile.cookieStore()
        except Exception:
            cookie_store = None

        if cookie_store is not None:
            # Restore cookies saved in the DB
            try:
                from PySide6.QtCore import QDateTime
                cookies = dao.load_all_cookies()
                for c in cookies:
                    try:
                        qc = QNetworkCookie()
                        # Name and value are bytes
                        nm = (c.get("name") or "").encode("utf-8")
                        val = (c.get("value") or "").encode("utf-8")
                        qc.setName(nm)
                        qc.setValue(val)
                        if c.get("domain"):
                            qc.setDomain(c.get("domain"))
                        qc.setPath(c.get("path") or "/")
                        qc.setSecure(bool(c.get("secure")))
                        qc.setHttpOnly(bool(c.get("httponly")))
                        exp = c.get("expires")
                        if exp:
                            try:
                                if isinstance(exp, dt.datetime):
                                    secs = int(exp.timestamp())
                                else:
                                    secs = int(dt.datetime.fromisoformat(str(exp)).timestamp())
                                qdt = QDateTime.fromSecsSinceEpoch(secs)
                                qc.setExpirationDate(qdt)
                            except Exception:
                                pass
                        origin = c.get("origin") or (f"https://{(c.get('domain') or '').lstrip('.')}")
                        cookie_store.setCookie(qc, QUrl(origin))
                    except Exception as ie:
                        print(f"[Arc] Could not restore cookie {c.get('name')}: {ie}")
            except Exception as e:
                print(f"[Arc] Cookie restore failed: {e}")

            # Save cookies to DB when they're added/changed in the store
            try:
                def _on_cookie_added(qt_cookie):
                    try:
                        # extract fields
                        try:
                            name_b = bytes(qt_cookie.name())
                        except Exception:
                            name_b = qt_cookie.name()
                        try:
                            value_b = bytes(qt_cookie.value())
                        except Exception:
                            value_b = qt_cookie.value()
                        name = name_b.decode("latin1") if isinstance(name_b, (bytes, bytearray)) else str(name_b)
                        value = value_b.decode("latin1") if isinstance(value_b, (bytes, bytearray)) else str(value_b)
                        domain = qt_cookie.domain()
                        path = qt_cookie.path()
                        secure = 1 if qt_cookie.isSecure() else 0
                        httponly = 1 if qt_cookie.isHttpOnly() else 0
                        expires = None
                        try:
                            if qt_cookie.expirationDate().isValid():
                                expires = dt.datetime.fromtimestamp(int(qt_cookie.expirationDate().toSecsSinceEpoch()))
                        except Exception:
                            expires = None
                        origin = f"https://{domain.lstrip('.')}" if domain else None
                        dao.save_cookie(name, value, domain, path, secure, httponly, expires, origin)
                    except Exception as e:
                        print(f"[Arc] cookieAdded handler failed: {e}")

                # Connect the signal (Qt will call for existing cookies as well)
                try:
                    cookie_store.cookieAdded.connect(_on_cookie_added)
                except Exception:
                    # older/newer bindings may have different signal names, ignore if connect fails
                    pass
            except Exception as e:
                print(f"[Arc] Could not wire cookieAdded: {e}")
    except Exception:
        pass

    w = MainWindow(dao)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
