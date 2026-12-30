"""WorkBuddy 桌面版随附的 CodeBuddy CLI，以及单独安装的命令行。"""
import os
import re
import shutil
from pathlib import Path

from chengtai.agent_claude import arguments, parse


def _windows_roots():
    import winreg

    uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            key = winreg.OpenKey(hive, uninstall)
        except OSError:
            continue
        with key:
            for index in range(winreg.QueryInfoKey(key)[0]):
                try:
                    with winreg.OpenKey(key, winreg.EnumKey(key, index)) as entry:
                        title = winreg.QueryValueEx(entry, "DisplayName")[0]
                        if not str(title).startswith("WorkBuddy"):
                            continue
                        icon = winreg.QueryValueEx(entry, "DisplayIcon")[0]
                        if isinstance(icon, str) and icon:
                            yield Path(icon.rsplit(",", 1)[0].strip('"')).parent
                except OSError:
                    continue
    if local := os.environ.get("LOCALAPPDATA"):
        yield Path(local) / "Programs/WorkBuddy"
    if programs := os.environ.get("ProgramFiles"):
        yield Path(programs) / "WorkBuddy"


def _bundles(root: Path):
    entry = "resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs"
    versions = root / "versions"
    try:
        releases = [p for p in versions.iterdir() if re.fullmatch(r"\d+(?:\.\d+)*", p.name)]
    except OSError:
        releases = []
    for release in sorted(releases, key=lambda p: tuple(map(int, p.name.split("."))), reverse=True):
        yield release / entry
    yield root / entry


def candidates():
    yield shutil.which("codebuddy")
    if os.name == "nt":
        for root in _windows_roots():
            yield from _bundles(root)
    else:
        for root in (Path("/Applications"), Path.home() / "Applications"):
            yield root / "WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/dist/codebuddy-lite-wb.mjs"
    yield shutil.which("workbuddy")
    yield shutil.which("cbc")
