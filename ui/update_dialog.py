"""In-app Software Update dialog for Bemudex.

Matches ConfirmDialog's frameless theme-aware styling and mirrors BitChord's
seamless update flow: release notes, background resumable download progress,
checksum verification, and one-click install & restart.
"""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from services.app_updater import format_bytes
from ui.icon_provider import get_pixmap
from ui.themes import DEFAULT_THEME_ID, get_theme


class UpdateAvailableDialog(QDialog):
    """Theme-aware frameless popup card for Bemudex self-updates."""

    download_requested = pyqtSignal()
    cancel_requested = pyqtSignal()
    install_requested = pyqtSignal()
    open_release_requested = pyqtSignal()

    def __init__(self, info: dict, parent=None, theme_id: str = DEFAULT_THEME_ID):
        super().__init__(parent)
        self.info = info or {}
        self.theme = get_theme(theme_id)
        self._state = "available"
        self._error_message = ""
        self._can_download = (
            self.info.get("install_mode") in ("appimage", "deb")
            and bool(self.info.get("asset_url"))
        )

        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(480)

        self._init_ui()
        self.set_state("available")

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        self.card = QFrame()
        self.card.setObjectName("updateCard")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(24, 22, 24, 22)
        card_layout.setSpacing(14)

        # Header row: icon badge + title block + close button
        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        self.icon_badge = QLabel()
        self.icon_badge.setFixedSize(42, 42)
        self.icon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(self.icon_badge)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)

        self.lbl_title = QLabel("Software Update")
        self.lbl_title.setStyleSheet(
            f"font-size: 16px; font-weight: 700; color: {self.theme.text_primary};"
        )
        title_col.addWidget(self.lbl_title)

        self.lbl_subtitle = QLabel()
        self.lbl_subtitle.setWordWrap(True)
        self.lbl_subtitle.setStyleSheet(
            f"font-size: 12.5px; color: {self.theme.text_secondary};"
        )
        title_col.addWidget(self.lbl_subtitle)

        top_row.addLayout(title_col, 1)

        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.hide)
        self.btn_close.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {self.theme.text_muted};
                border: none;
                font-size: 13px;
                border-radius: 6px;
            }}
            QPushButton:hover {{
                color: {self.theme.text_primary};
                background: {self.theme.accent_subtle};
            }}
        """)
        top_row.addWidget(self.btn_close, 0, Qt.AlignmentFlag.AlignTop)
        card_layout.addLayout(top_row)

        # Download progress section (hidden until active)
        self.progress_wrap = QFrame()
        self.progress_wrap.setStyleSheet("background: transparent; border: none;")
        prog_layout = QVBoxLayout(self.progress_wrap)
        prog_layout.setContentsMargins(0, 2, 0, 2)
        prog_layout.setSpacing(6)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setStyleSheet(f"""
            QProgressBar {{
                background-color: {self.theme.progress_bg};
                border: none;
                border-radius: 3px;
            }}
            QProgressBar::chunk {{
                background-color: {self.theme.accent};
                border-radius: 3px;
            }}
        """)
        prog_layout.addWidget(self.progress_bar)

        self.lbl_progress = QLabel("")
        self.lbl_progress.setStyleSheet(
            f"font-size: 11.5px; color: {self.theme.text_muted};"
        )
        prog_layout.addWidget(self.lbl_progress)
        self.progress_wrap.hide()
        card_layout.addWidget(self.progress_wrap)

        # Error message label (hidden unless failed)
        self.lbl_error = QLabel("")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setStyleSheet(
            f"font-size: 12px; color: {self.theme.error}; "
            f"background-color: {self.theme.error_bg}; "
            f"border-radius: 8px; padding: 8px 10px;"
        )
        self.lbl_error.hide()
        card_layout.addWidget(self.lbl_error)

        # Release notes ("What's New")
        notes = (self.info.get("notes") or "").strip()
        if notes:
            lbl_whats_new = QLabel("WHAT'S NEW")
            lbl_whats_new.setStyleSheet(
                f"font-size: 10.5px; font-weight: 700; letter-spacing: 0.6px; "
                f"color: {self.theme.text_muted}; margin-top: 2px;"
            )
            card_layout.addWidget(lbl_whats_new)

            self.notes_browser = QTextBrowser()
            self.notes_browser.setOpenExternalLinks(True)
            self.notes_browser.setMarkdown(notes)
            self.notes_browser.setFixedHeight(190)
            self.notes_browser.setStyleSheet(f"""
                QTextBrowser {{
                    background-color: {self.theme.bg_input};
                    border: 1px solid {self.theme.border};
                    border-radius: 10px;
                    color: {self.theme.text_secondary};
                    font-size: 12.5px;
                    padding: 10px 12px;
                }}
            """)
            card_layout.addWidget(self.notes_browser)

        # Footer action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_secondary = QPushButton("Later")
        self.btn_secondary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_secondary.setFixedHeight(36)
        self.btn_secondary.setStyleSheet(f"""
            QPushButton {{
                background-color: {self.theme.btn_secondary_bg};
                border: 1px solid {self.theme.border};
                color: {self.theme.btn_secondary_text};
                font-size: 12.5px;
                font-weight: 600;
                border-radius: 8px;
                padding: 0 18px;
            }}
            QPushButton:hover {{
                background-color: {self.theme.btn_secondary_hover};
                color: {self.theme.text_primary};
                border-color: {self.theme.border_focus};
            }}
        """)
        self.btn_secondary.clicked.connect(self._on_secondary_clicked)

        self.btn_primary = QPushButton("Update Now")
        self.btn_primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_primary.setFixedHeight(36)
        self.btn_primary.setStyleSheet(f"""
            QPushButton {{
                background-color: {self.theme.accent};
                border: 1px solid {self.theme.accent};
                color: {self.theme.accent_text};
                font-size: 12.5px;
                font-weight: 600;
                border-radius: 8px;
                padding: 0 20px;
            }}
            QPushButton:hover {{
                background-color: {self.theme.accent_hover};
            }}
            QPushButton:disabled {{
                opacity: 0.6;
            }}
        """)
        self.btn_primary.clicked.connect(self._on_primary_clicked)

        btn_row.addStretch()
        btn_row.addWidget(self.btn_secondary)
        btn_row.addWidget(self.btn_primary)
        card_layout.addLayout(btn_row)

        self.card.setStyleSheet(f"""
            QFrame#updateCard {{
                background-color: {self.theme.bg_card};
                border: 1px solid {self.theme.border_focus};
                border-radius: 14px;
            }}
        """)

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setColor(QColor(0, 0, 0, 160))
        shadow.setOffset(0, 8)
        self.card.setGraphicsEffect(shadow)

        outer.addWidget(self.card)

    def _set_badge(self, icon_name: str, color: str, bg: str, border: str):
        self.icon_badge.setPixmap(get_pixmap(icon_name, color, 22))
        self.icon_badge.setStyleSheet(
            f"QLabel {{ background-color: {bg}; border: 1px solid {border}; border-radius: 10px; }}"
        )

    def set_progress(self, downloaded: int, total: int, fraction: float):
        """Updates progress bar and byte counter while downloading."""
        if total > 0:
            self.progress_bar.setRange(0, 100)
            pct = max(0, min(100, int(round(fraction * 100))))
            self.progress_bar.setValue(pct)
            self.lbl_progress.setText(
                f"{format_bytes(downloaded)} / {format_bytes(total)}  ({pct}%)"
            )
        else:
            self.progress_bar.setRange(0, 0)
            self.lbl_progress.setText(f"{format_bytes(downloaded)} downloaded...")

    def set_state(self, state: str, message: str = ""):
        """Transitions dialog UI between available, downloading, ready, installing, and failed."""
        self._state = state
        self._error_message = message
        ver = self.info.get("latest_version", "")
        mode = self.info.get("install_mode", "source")

        self.lbl_error.hide()
        self.btn_primary.setEnabled(True)
        self.btn_secondary.setEnabled(True)
        self.btn_secondary.show()
        self.btn_close.setEnabled(True)

        if state == "available":
            self.progress_wrap.hide()
            self._set_badge(
                "download",
                self.theme.accent,
                self.theme.accent_subtle,
                self.theme.border,
            )
            size = self.info.get("asset_size")
            size_txt = f" • {format_bytes(size)}" if size else ""
            if self._can_download:
                pkg = "AppImage" if mode == "appimage" else ".deb package"
                self.lbl_subtitle.setText(f"Bemudex {ver} is ready to download ({pkg}{size_txt}).")
                self.btn_primary.setText("Update Now")
            else:
                self.lbl_subtitle.setText(f"Bemudex {ver} is available on GitHub Releases.")
                self.btn_primary.setText("Open Release Page")
            self.btn_secondary.setText("Later")

        elif state == "downloading":
            self.progress_wrap.show()
            self._set_badge(
                "download",
                self.theme.accent,
                self.theme.accent_subtle,
                self.theme.border,
            )
            self.lbl_subtitle.setText(f"Downloading Bemudex {ver} in the background...")
            self.btn_primary.setText("Hide")
            self.btn_secondary.setText("Cancel")

        elif state == "ready":
            self.progress_wrap.show()
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(100)
            self.lbl_progress.setText("Verified (SHA-256) • Ready to install")
            self._set_badge(
                "check-circle",
                self.theme.success,
                self.theme.success_bg,
                "rgba(16, 185, 129, 0.35)",
            )
            self.lbl_subtitle.setText(f"Bemudex {ver} is downloaded and verified.")
            self.btn_primary.setText("Restart && Update" if mode == "appimage" else "Install && Restart")
            self.btn_secondary.setText("Later")

        elif state == "installing":
            self.progress_wrap.show()
            self.progress_bar.setRange(0, 0)
            self.lbl_progress.setText(
                "Replacing AppImage..." if mode == "appimage" else "Waiting for installer..."
            )
            self._set_badge(
                "refresh",
                self.theme.accent,
                self.theme.accent_subtle,
                self.theme.border,
            )
            self.lbl_subtitle.setText(f"Installing Bemudex {ver}...")
            self.btn_primary.setText("Installing...")
            self.btn_primary.setEnabled(False)
            self.btn_secondary.hide()
            self.btn_close.setEnabled(False)

        elif state == "failed":
            self.progress_wrap.hide()
            self._set_badge(
                "alert-triangle",
                self.theme.error,
                self.theme.error_bg,
                "rgba(239, 68, 68, 0.35)",
            )
            self.lbl_subtitle.setText(f"Could not complete update to {ver}.")
            self.lbl_error.setText(message or "An unexpected error occurred.")
            self.lbl_error.show()
            if self._can_download:
                self.btn_primary.setText("Retry")
                self.btn_secondary.setText("Open Release Page")
            else:
                self.btn_primary.setText("Open Release Page")
                self.btn_secondary.setText("Close")

    def _on_primary_clicked(self):
        if self._state == "available":
            if self._can_download:
                self.download_requested.emit()
            else:
                self.open_release_requested.emit()
                self.hide()
        elif self._state == "downloading":
            self.hide()
        elif self._state == "ready":
            self.install_requested.emit()
        elif self._state == "failed":
            if self._can_download:
                self.download_requested.emit()
            else:
                self.open_release_requested.emit()
                self.hide()

    def _on_secondary_clicked(self):
        if self._state == "downloading":
            self.cancel_requested.emit()
        elif self._state == "failed" and self._can_download:
            self.open_release_requested.emit()
            self.hide()
        else:
            self.hide()

    def center_on_parent(self):
        parent = self.parentWidget()
        if parent:
            geo = parent.geometry()
            self.adjustSize()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + (geo.height() - self.height()) // 2
            self.move(max(0, x), max(0, y))
