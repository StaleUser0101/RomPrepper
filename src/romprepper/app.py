"""CLI and Qt application lifecycle."""

import argparse

from . import APP_NAME, __version__


def create_application():
    from PySide6.QtWidgets import QApplication

    from .platform import application_icon

    app = QApplication([])
    app.setStyle("Fusion")
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("romprepper")
    app.setWindowIcon(application_icon())
    return app


def main(argv=None):
    parser = argparse.ArgumentParser(prog="romprepper", description="RomPrepper desktop application")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.parse_args(argv)

    from .config import SettingsStore
    from .diagnostics import configure_logging
    from .platform import AppPaths
    from .processing.cancellation import Cancellation
    from .processing.list_migration import migrate_legacy_lists
    from .systems import development_legacy_path
    from .window import MainWindow

    app = create_application()
    paths = AppPaths.from_environment()
    logger = configure_logging(paths.state)
    store = SettingsStore(paths.config / "settings.json")
    legacy = development_legacy_path()
    store.migrate_legacy_systems(legacy)
    if legacy is not None:
        migration = migrate_legacy_lists(legacy.parent / "lists", paths.lists, Cancellation())
        if migration.copied or migration.conflicts or migration.errors:
            logger.info("Legacy list migration: %s copied, %s existing conflicts, %s errors",
                        migration.copied, migration.conflicts, migration.errors)
    window = MainWindow(store, paths)
    window.show()
    try:
        return app.exec()
    finally:
        window.shutdown_workers()
