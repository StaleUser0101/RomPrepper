"""Linux storage and bundled application resources."""

import os
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    config: Path
    data: Path
    state: Path

    @classmethod
    def from_environment(cls):
        home = Path.home()

        def root(variable, fallback):
            candidate = Path(os.environ.get(variable, ""))
            return (candidate if candidate.is_absolute() else home / fallback) / "romprepper"

        return cls(
            root("XDG_CONFIG_HOME", ".config"),
            root("XDG_DATA_HOME", ".local/share"),
            root("XDG_STATE_HOME", ".local/state"),
        )

    @property
    def lists(self):
        return self.data / "lists"


def icon_bytes():
    return files("romprepper").joinpath("rp.png").read_bytes()


def application_icon():
    from PySide6.QtCore import QBuffer, QIODevice, QSize
    from PySide6.QtGui import QIcon, QImageReader, QPixmap

    source = QBuffer()
    source.setData(icon_bytes())
    source.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(source, b"PNG")
    # Keep enough pixels for the 64-logical-pixel About icon at 4×, without
    # retaining a full 1254×1254 raster in every running application.
    reader.setScaledSize(QSize(256, 256))
    artwork = reader.read()
    if artwork.isNull():
        raise ValueError("The bundled RomPrepper icon could not be decoded.")
    return QIcon(QPixmap.fromImage(artwork))
