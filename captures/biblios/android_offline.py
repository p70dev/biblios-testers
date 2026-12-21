"""Biblios "offline" clip on the Android emulator (android-clip workflow).

Deterministic, no agent. Records one take of the real app:
  1. the player of story 001, tap Download, wait for "Downloaded";
  2. Quick Settings pulled down and airplane mode switched on for real
     (`cmd connectivity airplane-mode enable`), so the status bar shows the plane;
  3. Library > Downloads, tap the story, and it plays with no connection.
Controls are found by text / content-desc in `uiautomator dump`. Every step leaves a
screenshot in results/offline/steps/, failures also the UI tree in failed/.
Output: results/offline/clip.mp4 (+ steps, trees, log.txt).

Env: APP_ID (package), STORY_TITLE (default "In the Darkest Valley").
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Optional
import os

Element = dict[str, Any]

APP = os.environ.get("APP_ID", "com.p70dev.christianbiblemotivation")
TITLE = os.environ.get("STORY_TITLE", "In the Darkest Valley")
# Same seeded state as the iOS store-shots run (captures/biblios/capture.py).
THEME = {"themeId": "midnight", "mode": "night"}
OUT = Path("results/offline")
DB = f"/data/data/{APP}/databases/RKStorage"
DISMISS = ("Allow", "ALLOW", "Not Now", "Not now", "Don't allow", "Don’t allow", "OK", "Close offer", "While using the app", "Wait")

log = logging.getLogger("android-offline")


def adb(*args: str, timeout: int = 60, raw: bool = False) -> Any:
    try:
        r = subprocess.run(["adb", *args], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        log.warning("adb timed out: %s", " ".join(args[:4]))
        return b"" if raw else ""
    if r.returncode:
        log.warning("adb failed (%s): %s %s", r.returncode, " ".join(args[:4]), r.stderr.decode(errors="replace")[-200:])
    return r.stdout if raw else r.stdout.decode("utf-8", "replace")


def sh(cmd: str, timeout: int = 60) -> str:
    return adb("shell", cmd, timeout=timeout)


# ---------- screen ----------

def elements() -> list[Element]:
    for attempt in range(4):
        out = sh("uiautomator dump /sdcard/ui.xml", timeout=40)
        if "dumped" in out:
            break
        log.warning("uiautomator dump failed (%s): %s", attempt + 1, out.strip()[-120:])
        time.sleep(1)
    xml = adb("exec-out", "cat", "/sdcard/ui.xml")
    try:
        root = ET.fromstring(xml[xml.find("<"):])
    except ET.ParseError:
        return []
    found: list[Element] = []
    for n in root.iter("node"):
        b = re.findall(r"\d+", n.get("bounds", ""))
        if len(b) != 4:
            continue
        x1, y1, x2, y2 = map(int, b)
        found.append({
            "text": (n.get("text") or "").strip(), "desc": (n.get("content-desc") or "").strip(),
            "id": n.get("resource-id") or "", "cls": n.get("class") or "", "pkg": n.get("package") or "",
            "click": n.get("clickable") == "true", "box": (x1, y1, x2, y2)})
    return found


def mentions(e: Element, text: str) -> bool:
    """Case-insensitive match on the visible text or the accessibility label."""
    return text.lower() in f'{e["text"]} {e["desc"]}'.lower()


def find(text: str, exact: bool = True, els: Optional[list[Element]] = None, last: bool = False) -> Optional[Element]:
    els = els if els is not None else elements()
    if exact:
        hits = [e for e in els if text in (e["text"], e["desc"], e["id"])]
    else:
        hits = [e for e in els if mentions(e, text)]
    hits = [e for e in hits if e["box"][2] > e["box"][0] and e["box"][3] > e["box"][1]]
    if not hits:
        return None
    return hits[-1] if last else hits[0]


def centre(e: Element) -> tuple[int, int]:
    x1, y1, x2, y2 = e["box"]
    return (x1 + x2) // 2, (y1 + y2) // 2


def tap_xy(x: int, y: int, settle: float = 1.0) -> None:
    sh(f"input tap {x} {y}")
    time.sleep(settle)


def tap(text: str, exact: bool = True, last: bool = False, timeout: int = 25) -> Element:
    end = time.time() + timeout
    while True:
        e = find(text, exact, last=last)
        if e:
            tap_xy(*centre(e))
            log.info("tap %r at %s", text, centre(e))
            return e
        if time.time() > end:
            raise RuntimeError(f"cannot tap {text!r}")
        time.sleep(1)


def wait_for(text: str, timeout: int = 60, exact: bool = True) -> Element:
    end = time.time() + timeout
    while time.time() < end:
        e = find(text, exact)
        if e:
            return e
        time.sleep(1.5)
    raise RuntimeError(f"not found: {text!r}")


def arrive(name: str, ready: Callable[[list[Element]], bool], tries: int = 4, wait: float = 10) -> None:
    """Tap a remembered spot until the next screen reads as ready. The emulator's software GPU drops taps
    while it renders, so one tap is not enough; outside the player the screen can be read."""
    for attempt_no in range(1, tries + 1):
        replay(name, settle=1)
        end = time.time() + wait
        while time.time() < end:
            if ready(elements()):
                return
            time.sleep(1)
        log.warning("%s not reached after tap %d", name, attempt_no)
    raise RuntimeError(f"{name}: screen never changed")


def download_rows(els: list[Element]) -> list[Element]:
    return [e for e in els if e["click"] and e["id"].startswith("downloaded-variant-")
            and not e["id"].endswith(("-remove", "-language"))]


def dismiss() -> None:
    els = elements()
    for word in DISMISS:
        e = find(word, els=els)
        if e and e["click"]:
            tap_xy(*centre(e))
            log.info("dismissed %r", word)


STEP = [0]


def evidence(png_path: Path, tree_path: Path) -> None:
    """Screenshot plus the UI tree of the current screen."""
    png = adb("exec-out", "screencap", "-p", raw=True)
    png_path.write_bytes(png[png.find(b"\x89PNG"):] if b"\x89PNG" in png else png)
    tree_path.write_text(json.dumps(elements(), indent=1))


def snap(name: str) -> None:
    STEP[0] += 1
    evidence(OUT / "steps" / f"{STEP[0]:02d}-{name}.png", OUT / "trees" / f"{STEP[0]:02d}-{name}.json")
    log.info("snap %s", name)


def failed(name: str, error: BaseException) -> None:
    log.error("%s failed: %s", name, error)
    evidence(OUT / "failed" / f"{name}.png", OUT / "failed" / f"{name}.json")


# ---------- app ----------

def launch(wait: int = 15, read_screen: bool = True) -> None:
    sh(f"monkey -p {APP} -c android.intent.category.LAUNCHER 1")
    time.sleep(wait)
    if read_screen:
        dismiss()


def stop() -> None:
    sh(f"am force-stop {APP}")
    time.sleep(2)


def merge(store: dict[str, str], key: str, state: dict[str, Any]) -> None:
    old: dict[str, Any] = {}
    if store.get(key):
        try:
            old = json.loads(store[key]).get("state", {})
        except (ValueError, AttributeError) as error:
            log.warning("%s unreadable, replaced: %s", key, error)
    store[key] = json.dumps({"state": {**old, **state}, "version": 0})


def seed() -> None:
    """Writes the persisted Zustand stores into AsyncStorage's SQLite file (needs adb root)."""
    local = Path("/tmp/rk")
    local.mkdir(exist_ok=True)
    for f in local.glob("RKStorage*"):
        f.unlink()
    for suffix in ("", "-wal", "-shm", "-journal"):
        adb("pull", DB + suffix, str(local / f"RKStorage{suffix}"))
    db = local / "RKStorage"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS catalystLocalStorage (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    if not db.with_name("RKStorage-wal").exists() and con.execute("PRAGMA user_version").fetchone()[0] == 0:
        con.execute("PRAGMA user_version = 1")
    rows = dict(con.execute("SELECT key, value FROM catalystLocalStorage").fetchall())
    log.info("RKStorage had %d keys: %s", len(rows), sorted(rows)[:30])
    merge(rows, "settings-storage", {"hasSeenOnboarding": True})
    merge(rows, "theme-storage", THEME)
    for key in ("settings-storage", "theme-storage"):
        con.execute("INSERT OR REPLACE INTO catalystLocalStorage (key, value) VALUES (?, ?)", (key, rows[key]))
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("PRAGMA journal_mode = DELETE")
    con.close()
    owner = sh(f"stat -c %u:%g /data/data/{APP}").strip()
    sh(f"mkdir -p /data/data/{APP}/databases; rm -f {DB}-wal {DB}-shm {DB}-journal")
    adb("push", str(db), DB)
    sh(f"chown -R {owner} /data/data/{APP}/databases; restorecon -R /data/data/{APP}/databases")
    log.info("seeded (owner %s)", owner)


# Coordinates of every control, learnt in the mapping pass (animations off, so `uiautomator dump`
# can read the screen) and replayed in the recorded pass (animations on, dumps fail there).
# Measured on pixel_7 at 1080x2348 by map_pass (runs 50858571796 and 50870088892). While a story plays the
# karaoke line never lets the screen go idle, so `uiautomator dump` fails there even with animations off;
# the recorded take therefore replays these fixed positions and watches the audio file on disk.
SPOTS: dict[str, tuple[int, int]] = {
    "explore": (417, 2273), "search": (578, 398), "result": (540, 801), "download": (509, 1693),
    "close": (105, 212), "library": (663, 2273), "downloads": (346, 404), "row": (650, 669)}
AUDIO: dict[str, Any] = {"path": f"/data/data/{APP}/files/audio/audio_001__en__milo.mp3"}


def spot(name: str, text: str, exact: bool = True, last: bool = False, timeout: int = 25) -> None:
    """Taps a control by label and remembers where it was."""
    SPOTS[name] = centre(tap(text, exact, last, timeout))


def replay(name: str, settle: float = 1.5) -> None:
    log.info("replay %s at %s", name, SPOTS[name])
    tap_xy(*SPOTS[name], settle=settle)


def set_motion(on: bool) -> None:
    """Animator scales; 0 also turns on the system's reduced motion, which the app follows."""
    scale = "1" if on else "0"
    sh(f"settings put global window_animation_scale {scale}; settings put global transition_animation_scale {scale}; "
       f"settings put global animator_duration_scale {scale}")


def type_title() -> None:
    sh("input text " + TITLE.replace(" ", "%s"))
    time.sleep(4)
    sh("input keyevent 111")  # hide the keyboard (ESCAPE)
    time.sleep(1.5)


def audio_files() -> dict[str, int]:
    """Files over 200 KB the app wrote after the marker, with their sizes."""
    out = sh(f"find /data/data/{APP} /sdcard/Android/data/{APP} -type f -newer /data/local/tmp/clip-mark "
             "-size +200k -exec stat -c '%s %n' {} + 2>/dev/null")
    files: dict[str, int] = {}
    for line in out.splitlines():
        size, _, name = line.strip().partition(" ")
        if size.isdigit() and name:
            files[name] = int(size)
    return files


def map_pass() -> None:
    """Animations off: walk the whole flow once by label, remembering positions and the audio file."""
    dismiss()
    spot("explore", "Explore", last=True)
    time.sleep(2)
    field = find("Search stories", exact=False) or next((e for e in elements() if e["cls"].endswith("EditText")), None)
    if not field:
        raise RuntimeError("no search field")
    SPOTS["search"] = centre(field)
    replay("search")
    type_title()
    hits = [e for e in elements() if mentions(e, TITLE) and e["box"][1] > 300 and not e["cls"].endswith("EditText")]
    if not hits:
        raise RuntimeError(f"no search result for {TITLE!r}")
    SPOTS["result"] = centre(hits[0])
    replay("result")
    wait_for("Seek progress bar", 60)
    time.sleep(3)
    dismiss()
    snap("map-player")
    sh("touch /data/local/tmp/clip-mark")
    spot("download", "Download", timeout=15)
    wait_for("Downloaded", 120)
    files = audio_files()
    log.info("files written by the download: %s", files)
    if not files:
        raise RuntimeError("the download wrote no file")
    AUDIO["path"], AUDIO["size"] = max(files.items(), key=lambda item: item[1])
    snap("map-downloaded")
    for label in ("Close player", "Go back"):
        if find(label):
            spot("close", label)
            break
    else:
        raise RuntimeError("no close control on the player")
    time.sleep(1.5)
    spot("library", "Library", last=True)
    time.sleep(2)
    dismiss()
    spot("downloads", "Downloads")
    time.sleep(2)
    snap("map-downloads")
    # The title is plain text: the playable part is the language / narrator line under it.
    rows = [e for e in elements() if e["click"] and e["id"].startswith("downloaded-variant-")
            and not e["id"].endswith(("-remove", "-language"))]
    if not rows:
        raise RuntimeError("story not listed under Downloads")
    SPOTS["row"] = centre(rows[0])
    # Undo the download through the app, so the recorded pass starts from scratch.
    replay("row", settle=3)
    wait_for("Seek progress bar", 60)
    tap("Downloaded", timeout=15)
    wait_for("Download", 30)
    if sh(f"ls {AUDIO['path']} 2>/dev/null").strip():
        raise RuntimeError("the audio file is still there after removing the download")
    log.info("mapped: %s, audio %s", SPOTS, AUDIO)
    (OUT / "spots.json").write_text(json.dumps({"spots": SPOTS, "audio": AUDIO}, indent=1))


def wait_download(timeout: int = 180) -> None:
    """The audio file exists and its size has stopped growing for two seconds."""
    end, last, steady = time.time() + timeout, -1, 0
    while time.time() < end:
        out = sh(f"stat -c %s {AUDIO['path']} 2>/dev/null").strip()
        size = int(out) if out.isdigit() else -1
        steady = steady + 1 if size > 1_000_000 and size == last else 0
        if steady >= 4:
            log.info("audio on disk: %s bytes", size)
            return
        last = size
        time.sleep(0.5)
    raise RuntimeError("download did not finish")


class Recording:
    """adb screenrecord of the whole take (stops by itself at 180 s)."""

    def __enter__(self) -> "Recording":
        sh("rm -f /sdcard/clip.mp4")
        self.proc = subprocess.Popen(["adb", "shell", "screenrecord", "--bit-rate", "12000000", "--time-limit", "180",
                                      "/sdcard/clip.mp4"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
        log.info("recording")
        return self

    def __exit__(self, *exc: object) -> None:
        sh("pkill -INT screenrecord")
        try:
            self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        time.sleep(3)
        adb("pull", "/sdcard/clip.mp4", str(OUT / "clip.mp4"), timeout=120)
        log.info("saved clip.mp4 (%s bytes)", (OUT / "clip.mp4").stat().st_size if (OUT / "clip.mp4").exists() else 0)


def shot(name: str) -> None:
    """Screenshot only: no UI dump while the animations run."""
    STEP[0] += 1
    png = adb("exec-out", "screencap", "-p", raw=True)
    (OUT / "steps" / f"{STEP[0]:02d}-{name}.png").write_bytes(png[png.find(b"\x89PNG"):] if b"\x89PNG" in png else png)


def take() -> None:
    """The flow from the remembered positions, recorded."""
    replay("explore", settle=2)
    replay("search")
    type_title()
    replay("result", settle=8)
    shot("take-player")
    marks: dict[str, float] = {}
    t0 = time.time()

    def mark(name: str) -> None:
        marks[name] = round(time.time() - t0, 2)
        log.info("mark %s at %.2fs", name, marks[name])

    with Recording():
        t0 = time.time()
        time.sleep(2.5)
        mark("download-tap")
        replay("download", settle=0.2)
        wait_download()
        mark("downloaded")
        time.sleep(12)  # the chip trails the file on disk by several seconds on this emulator
        shot("take-downloaded")
        sh("cmd statusbar expand-settings")
        mark("quick-settings")
        time.sleep(2.5)
        sh("cmd connectivity airplane-mode enable")
        mark("airplane-on")
        time.sleep(3)
        shot("take-airplane")
        sh("cmd statusbar collapse")
        time.sleep(2)
        mark("leave-player")
        sh("input keyevent 4")  # back closes the player; the chevron tap was dropped in run 50874318049
        time.sleep(3)
        arrive("library", lambda els: find("Your Library", els=els) is not None)
        mark("library")
        time.sleep(1.5)
        arrive("downloads", lambda els: bool(download_rows(els)))
        mark("downloads-tab")
        time.sleep(2)
        shot("take-downloads")
        rows = download_rows(elements())
        if rows:
            SPOTS["row"] = centre(rows[0])
        replay("row", settle=0.5)
        mark("play-offline")
        time.sleep(10)
        shot("take-playing-offline")
        mark("end")
    (OUT / "marks.json").write_text(json.dumps(marks, indent=1))


def attempt(name: str, step: Callable[[], None]) -> bool:
    try:
        step()
        return True
    except Exception as error:  # noqa: BLE001 - evidence saved by failed()
        failed(name, error)
        return False


def main() -> int:
    for sub in ("steps", "trees", "failed"):
        (OUT / sub).mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(OUT / "log.txt")])
    adb("root")
    time.sleep(3)
    adb("wait-for-device")
    # The emulator is short of CPU: the home launcher stops answering and its "isn't responding" dialog
    # covers the app. The app is started by command, so the launcher is not needed.
    sh("pm disable-user --user 0 com.google.android.apps.nexuslauncher")
    sh("settings put global hide_error_dialogs 1")
    sh("cmd uimode night yes")
    sh("settings put system show_touches 0")
    sh("wm size 1080x2348")  # the site's phone frame is 540x1174
    sh("cmd connectivity airplane-mode disable")
    sh(f"rm -f {AUDIO['path']}")
    # Quick settings show the airplane tile first instead of the emulator's debug tiles.
    sh("settings put secure sysui_qs_tiles airplane,wifi,cell,bt,flashlight,dnd")
    # Animations stay off for the whole run: with them on, the emulator's software GPU dies within a minute
    # of the app opening (run 50872713697, all three takes); with them off it played audio for minutes.
    set_motion(False)
    launch(20, read_screen=False)
    shot("first-launch")
    stop()
    if not attempt("seed", seed):
        return 1
    if os.environ.get("MAP_PASS") == "1":  # re-measure SPOTS on another device profile
        set_motion(False)
        launch(20)
        if not attempt("map", map_pass):
            return 1
        stop()
    sh("service call notification 1")  # clear notifications from the status bar
    launch(25, read_screen=False)
    shot("take-launch")
    ok = attempt("take", take)
    sh("cmd connectivity airplane-mode disable")
    log.info("done, ok=%s", ok)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
