"""Release test widgets on the QApplication thread at fixture teardown."""

from PySide6.QtCore import QCoreApplication, QEvent


def dispose_widget(widget):
    widget.deleteLater()
    # Tests pump events without running QApplication.exec(), so a posted
    # DeferredDelete can otherwise leave a closed window alive across tests.
    QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
