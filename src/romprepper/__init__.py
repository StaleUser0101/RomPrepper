"""RomPrepper desktop application."""

APP_NAME = "RomPrepper"
__version__ = "2.2.0"
RELEASE_STATUS = {
    "": "Stable Release",
    "rc": "Release Candidate",
}.get(__version__.partition("+")[0].partition("-")[2].partition(".")[0], "Development Build")
