"""Exercise the native icon renderer without changing desktop settings."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
OMARCHY = Path("/usr/share/omarchy")


@unittest.skipUnless((OMARCHY / "bin/omarchy-theme-icon-palette").is_file(),
                     "Requires the Omarchy icon renderer")
class LauncherThemeTests(unittest.TestCase):
    def test_native_icons(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            current = home / ".local/state/omarchy/current"
            current.mkdir(parents=True)
            data = home / ".local/share"
            icon = data / "icons/hicolor/scalable/apps/romprepper.svg"
            env = dict(os.environ, HOME=directory, OMARCHY_PATH=str(home),
                       PATH=f"{OMARCHY}/bin:{os.environ['PATH']}",
                       XDG_DATA_HOME=str(data), XDG_STATE_HOME=str(home / ".local/state"),
                       XDG_CONFIG_HOME=str(home / ".config"), XDG_CACHE_HOME=str(home / ".cache"))

            def render(name, theme):
                (current / "icons.name").write_text(name)
                (current / "theme").unlink(missing_ok=True)
                (current / "theme").symlink_to(OMARCHY / "themes" / theme)
                subprocess.run([OMARCHY / "bin/omarchy-theme-set-icons"], env=env, check=True)

            for name in ("arcade", "papercraft"):
                target = home / "icons" / name
                target.mkdir(parents=True)
                shutil.copy(ROOT / "assets/romprepper.svg.tpl", target)
                render(name, "catppuccin")
                dark = icon.read_bytes()
                ElementTree.fromstring(dark)
                self.assertNotIn(b"{{", dark)
                render(name, "catppuccin-latte")
                self.assertNotEqual(dark, icon.read_bytes())
                override = home / ".config/omarchy/icons" / name / icon.name
                override.parent.mkdir(parents=True)
                override.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
                render(name, "catppuccin")
                self.assertEqual(override.read_bytes(), icon.read_bytes())
                render("original", "catppuccin")
                self.assertFalse(icon.exists() or icon.is_symlink())
