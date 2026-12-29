"""Biblios screens on the Android emulator, for the Google Play listing (android-shots workflow).

The groups and the seeded state are the iOS ones (capture.py, bible.py): this file only changes how the
screen is read, touched and photographed. Frames are in dp, so the groups' distances mean the same on both.
The screen is read with uiautomator2: plain `uiautomator dump` waits for the screen to be still, and it
never is while a story plays.

Env: APP_ID (package), DEVICE_NAME ("phone" or "tablet"), GROUPS (comma-separated),
STEPS (comma-separated names of the steps to run in those groups; empty runs them all).
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

import uiautomator2

import capture

log = logging.getLogger("store-shots")

# Screen of each device: pixels and density (dpi). 160 dpi is one pixel per dp.
SCREENS = {"phone": ("1080x2400", 420), "tablet": ("1600x2560", 320)}
KINDS = {"TextView": "StaticText", "Button": "Button", "EditText": "TextField"}
STEPS = {name.strip() for name in os.environ.get("STEPS", "").split(",") if name.strip()}
CTRL_LEFT, KEY_A, KEY_DELETE, KEY_ESCAPE = "113", "29", "67", "111"


class AndroidSession(capture.Session):
    """The same session, on the only emulator `adb` sees."""

    def __init__(self, udid: str, app: str, device: str) -> None:
        super().__init__(udid, app, device)
        size, dpi = SCREENS[device]
        self.scale = dpi / 160
        self.width, self.height = (round(int(n) / self.scale) for n in size.split("x"))
        self.db = f"/data/data/{app}/databases/RKStorage"
        self._prepare(size, dpi)
        self.reader = uiautomator2.connect()
        self.reader.jsonrpc.setConfigurator({"waitForIdleTimeout": 0})

    def adb(self, *args: str, timeout: int = 90) -> str:
        return self.run("adb", *args, timeout=timeout).stdout

    def sh(self, command: str) -> str:
        return self.adb("shell", command)

    def _prepare(self, size: str, dpi: int) -> None:
        self.adb("root")
        self.adb("wait-for-device")
        # The launcher runs out of CPU on this emulator and its "isn't responding" dialog covers the app.
        self.sh("pm disable-user --user 0 com.google.android.apps.nexuslauncher")
        self.sh("settings put global hide_error_dialogs 1")
        self.sh(f"wm size {size}; wm density {dpi}")
        # Animations off: with them on, the software GPU dies within a minute of the app opening.
        for name in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            self.sh(f"settings put global {name} 0")
        self._clean_status_bar()

    def _clean_status_bar(self) -> None:
        """09:41, full signal and battery, no notifications (Android's demo mode)."""
        self.sh("settings put global sysui_demo_allowed 1")
        for command in ("enter", "clock -e hhmm 0941", "battery -e level 100 -e plugged false",
                        "network -e wifi show -e level 4 -e fully true", "network -e mobile show -e datatype none -e level 4 -e fully true",
                        "notifications -e visible false"):
            self.sh(f"am broadcast -a com.android.systemui.demo -e command {command}")

    # ---------- screen ----------

    def tree(self) -> Any:
        for attempt in range(3):
            try:
                return ET.fromstring(self.reader.dump_hierarchy())
            except Exception as error:  # noqa: BLE001 - the library raises its own family; the screen is read again
                log.warning("screen not read (%d): %s", attempt + 1, str(error)[:160])
                time.sleep(2)
        return ET.Element("hierarchy")

    def elements(self) -> list[capture.Element]:
        found: list[capture.Element] = []
        for node in self.tree().iter("node"):
            box = [int(n) / self.scale for n in re.findall(r"-?\d+", node.get("bounds", ""))]
            text, label = (node.get("text") or "").strip(), (node.get("content-desc") or "").strip()
            if len(box) != 4 or box[2] <= box[0] or box[3] <= box[1] or not (text or label):
                continue
            kind = KINDS.get((node.get("class") or "").rsplit(".", 1)[-1], "Button" if node.get("clickable") == "true" else "Other")
            found.append({"label": label or text, "value": text, "type": kind,
                          "frame": {"x": box[0], "y": box[1], "width": box[2] - box[0], "height": box[3] - box[1]}})
        return found

    def screen_points(self) -> tuple[int, int]:
        return self.width, self.height

    def screenshot(self, path: Path) -> bool:
        remote = "/sdcard/shot.png"
        self.sh(f"screencap -p {remote}")
        return self.run("adb", "pull", remote, str(path)).returncode == 0

    def attempt(self, name: str, step: Callable[[], None]) -> None:
        """STEPS keeps a run short: a tablet emulator dies after some fifteen minutes of heavy screens."""
        if STEPS and not name.startswith(("group-", "restart-")) and name not in STEPS:
            return
        super().attempt(name, step)

    def failed(self, name: str, error: BaseException) -> None:
        """Also keeps the crash log: an app that closes by itself only shows as "cannot tap"."""
        super().failed(name, error)
        for suffix, flags in (("crash", ("-b", "crash")), ("log", ("-t", "4000"))):
            (self.out / "failed" / f"{name}-{suffix}.txt").write_text(self.adb("logcat", "-d", *flags), encoding="utf-8")

    # ---------- gestures ----------

    def _px(self, *points: float) -> str:
        return " ".join(str(round(p * self.scale)) for p in points)

    def tap_xy(self, x: int, y: int) -> None:
        self.sh(f"input tap {self._px(x, y)}")
        time.sleep(1.5)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> None:
        self.sh(f"input swipe {self._px(x1, y1, x2, y2)} {round(duration * 1000)}")
        time.sleep(1.5)

    def type_text(self, text: str) -> None:
        self.sh(f"input keycombination {CTRL_LEFT} {KEY_A}; input keyevent {KEY_DELETE}")
        self.sh("input text " + text.replace(" ", "%s"))
        time.sleep(2)
        self.sh(f"input keyevent {KEY_ESCAPE}")  # hides the keyboard
        time.sleep(1.5)

    def clip(self, name: str) -> capture.Clip:
        return AndroidClip(self, name)

    # ---------- app ----------

    def launch(self, wait: int = 10) -> None:
        self.sh(f"monkey -p {self.app} -c android.intent.category.LAUNCHER 1")
        time.sleep(wait + 10)  # the software GPU is slow to draw the first screen
        self._clean_status_bar()
        self.dismiss_alerts()

    def terminate(self) -> None:
        self.sh(f"am force-stop {self.app}")
        time.sleep(2)

    def _pull_db(self) -> Path:
        local = Path("/tmp/rk")
        local.mkdir(exist_ok=True)
        for old in local.glob("RKStorage*"):
            old.unlink()
        for suffix in ("", "-wal", "-shm", "-journal"):
            if self.sh(f"ls {self.db}{suffix} 2>/dev/null").strip():
                self.adb("pull", self.db + suffix, str(local / f"RKStorage{suffix}"))
        return local / "RKStorage"

    def read_store(self) -> dict[str, Any]:
        with sqlite3.connect(self._pull_db()) as con:
            con.execute("CREATE TABLE IF NOT EXISTS catalystLocalStorage (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            return dict(con.execute("SELECT key, value FROM catalystLocalStorage").fetchall())

    def write_store(self, store: dict[str, Any]) -> None:
        """Writes into the copy read_store() pulled, and puts it back with the app as its owner."""
        local = Path("/tmp/rk/RKStorage")
        con = sqlite3.connect(local)
        if con.execute("PRAGMA user_version").fetchone()[0] == 0:
            con.execute("PRAGMA user_version = 1")  # AsyncStorage's version, on a database it has not made yet
        con.executemany("INSERT OR REPLACE INTO catalystLocalStorage (key, value) VALUES (?, ?)", store.items())
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("PRAGMA journal_mode = DELETE")
        con.close()
        folder = self.db.rsplit("/", 1)[0]
        owner = self.sh(f"stat -c %u:%g /data/data/{self.app}").strip()
        self.sh(f"mkdir -p {folder}; rm -f {self.db}-wal {self.db}-shm {self.db}-journal")
        self.adb("push", str(local), self.db)
        self.sh(f"chown -R {owner} {folder}; restorecon -R {folder}")


class AndroidClip(capture.Clip):
    """Records with `screenrecord`, which stops by itself after three minutes."""

    REMOTE = "/sdcard/clip.mp4"

    def __enter__(self) -> AndroidClip:
        self.proc = subprocess.Popen(["adb", "shell", "screenrecord", "--bit-rate", "16000000", self.REMOTE])
        time.sleep(2)
        log.info("recording %s", self.path.name)
        return self

    def __exit__(self, *exc: object) -> None:
        self.session.run("adb", "shell", "pkill -INT screenrecord")
        time.sleep(4)
        self.session.run("adb", "pull", self.REMOTE, str(self.path))
        log.info("saved %s", self.path.name)


if __name__ == "__main__":
    sys.exit(capture.main(AndroidSession))
