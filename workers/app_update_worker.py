"""Background QThread workers for Bemudex application self-updates."""

from PyQt6.QtCore import QThread, pyqtSignal

from services.app_updater import AppUpdater


class AppUpdateCheckWorker(QThread):
    """Checks GitHub Releases for a newer version of Bemudex."""
    checked = pyqtSignal(dict)

    def __init__(self, updater: AppUpdater | None = None, parent=None):
        super().__init__(parent)
        self.updater = updater or AppUpdater()

    def run(self):
        result = self.updater.check_for_update()
        self.checked.emit(result)


class AppUpdateDownloadWorker(QThread):
    """Downloads and SHA-256 verifies a Bemudex update asset with progress reporting."""
    progress = pyqtSignal(int, int, float)
    finished_download = pyqtSignal(dict)

    def __init__(self, info: dict, updater: AppUpdater | None = None, parent=None):
        super().__init__(parent)
        self.info = info
        self.updater = updater or AppUpdater()
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        result = self.updater.download_update(
            self.info,
            progress_cb=lambda done, total, frac: self.progress.emit(done, total, frac),
            is_cancelled=lambda: self._cancelled,
        )
        self.finished_download.emit(result)


class AppUpdateInstallWorker(QThread):
    """Applies a verified AppImage swap or runs pkexec dpkg -i off the UI thread."""
    installed = pyqtSignal(dict)

    def __init__(self, downloaded_path: str, updater: AppUpdater | None = None, parent=None):
        super().__init__(parent)
        self.downloaded_path = downloaded_path
        self.updater = updater or AppUpdater()

    def run(self):
        result = self.updater.install_update(self.downloaded_path)
        self.installed.emit(result)
