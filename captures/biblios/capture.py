"""Biblios App Store capture driver for the iOS simulator (store-shots workflow).

Deterministic: finds controls by accessibility label in `axe describe-ui`, taps
their centre, saves full-resolution PNGs with `simctl io screenshot` and raw
clips with `simctl io recordVideo`. Every step that fails leaves a screenshot and
the accessibility tree in results/<device>/failed/, and the run carries on with
the next group; the exit code is 1 when any group or step failed.
Output: results/<device>/shots/<ID>.png, clips/<ID>.mp4, trees/<ID>.json, log.txt.

Env: UDID, APP_ID, DEVICE_NAME, GROUPS (optional, comma-separated).
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

import bible
import tabstress

Element = dict[str, Any]

# Seeded state. The store sets are Lavender by day since 2026-12-05; `diorama` is the Paper illustration style.
THEME = {"themeId": "lavender", "mode": "day", "coverStyle": "diorama"}
FAVORITES = ["001", "002", "003", "004", "006", "008", "009", "012"]
PLAYLISTS = [
    ("For hard days", ["001", "004", "005", "012", "002"]),
    ("Before sleep", ["010", "003", "006", "011"]),
    ("Courage", ["002", "009", "007"]),
]
# Order of the feeling picker carousel (it differs from the Home row).
PICKER = ["Overwhelmed", "Afraid", "Heartbroken", "Forgiveness", "Lost", "Hold On", "Fresh Start", "Grateful"]
FEELINGS = ["Overwhelmed", "Afraid", "Hold On", "Heartbroken", "Forgiveness", "Lost", "Fresh Start", "Grateful"]
# Story pages: (shot id, clip id, story id, title, premium). Premium stories stop at 90 s.
STORIES = [
    ("C11", "V04", "001", "In the Darkest Valley", False),
    ("C12", "V05", "004", "When Everything Falls Apart", False),
    ("C13", "V06", "002", "When Fear Paralyzes You", False),
    ("C14", "V07", "008", "When You Need a Miracle", True),
    ("C15", "V08", "017", "The Prodigal Son", True),
    ("C16", "V09", "013", "Radical Transformation", False),
]
# What can lie over the tabs, outermost first.
COVERS = ("Close offer", "Close insights", "Close playback settings", "Close player", "Go back", "Back")
ALERT_BUTTONS = ("Allow", "Not Now", "Not now", "NOT NOW", "Don’t Allow", "Don't Allow", "OK")

log = logging.getLogger("store-shots")


class Session:
    """One simulator, one app, one output folder."""

    def __init__(self, udid: str, app: str, device: str) -> None:
        self.udid, self.app = udid, app
        self.out = Path("results") / re.sub(r"[^A-Za-z0-9]+", "-", device).strip("-")
        for sub in ("shots", "clips", "trees", "failed"):
            (self.out / sub).mkdir(parents=True, exist_ok=True)
        self.errors = 0

    # ---------- processes ----------

    def run(self, *args: str, timeout: int = 90) -> subprocess.CompletedProcess[str]:
        try:
            result = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            log.warning('command timed out after %ss: %s', timeout, ' '.join(args[:4]))
            return subprocess.CompletedProcess(list(args), 124, '', 'timeout')
        if result.returncode:
            log.warning("command failed (%s): %s %s", result.returncode, " ".join(args[:4]), result.stderr.strip()[-200:])
        return result

    def axe(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Sends one input. AXe may refuse it without sending anything: only then is it repeated."""
        for wait in (1, 3, 6, 0):
            result = self.run("axe", *args, "--udid", self.udid)
            refused = "No input was sent" in result.stderr
            if not refused or not wait:
                break
            time.sleep(wait)
        if refused:
            raise RuntimeError(f"AXe refused the input four times: {' '.join(args[:5])}")  # never shoot the wrong screen
        return result

    # ---------- accessibility tree ----------

    def tree(self) -> Any:
        try:
            return json.loads(self.run("axe", "describe-ui", "--udid", self.udid, timeout=180).stdout)
        except json.JSONDecodeError:
            log.warning("describe-ui returned no JSON")
            return []

    def elements(self) -> list[Element]:
        acc: list[Element] = []
        _flatten(self.tree(), acc)
        return acc

    def find(self, text: str, exact: bool = True, last: bool = False, els: Optional[list[Element]] = None) -> Optional[Element]:
        els = els if els is not None else self.elements()
        if exact:
            hits = [e for e in els if text in (e["label"], e["value"])]
        else:
            hits = [e for e in els if text.lower() in (e["label"] + " " + e["value"]).lower()]
        if not hits:
            return None
        return hits[-1] if last else hits[0]

    def wait_for(self, text: str, timeout: int = 30, exact: bool = True) -> Element:
        end = time.time() + timeout
        while time.time() < end:
            found = self.find(text, exact)
            if found:
                return found
            time.sleep(1)
        raise RuntimeError(f"not found: {text!r}")

    def screen_points(self) -> tuple[int, int]:
        root = self.tree()
        root = root[0] if isinstance(root, list) and root else root
        frame = (root or {}).get("frame") or {}
        return int(frame.get("width", 430)), int(frame.get("height", 932))

    # ---------- gestures ----------

    def tap_xy(self, x: int, y: int) -> None:
        self.axe("tap", "-x", str(x), "-y", str(y))
        time.sleep(1)

    def tap_element(self, element: Element) -> None:
        self.tap_xy(*_centre(element))

    def tap_if_found(self, text: str, exact: bool = True, last: bool = False) -> Optional[Element]:
        found = self.find(text, exact, last)
        if found:
            self.tap_xy(*_centre(found))
            log.info("tap %r at %s", text, _centre(found))
        return found

    def tap(self, text: str, exact: bool = True, last: bool = False, timeout: int = 20) -> Element:
        end = time.time() + timeout
        while True:
            found = self.tap_if_found(text, exact, last)
            if found:
                return found
            if time.time() > end:
                raise RuntimeError(f"cannot tap {text!r}")
            time.sleep(1)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> None:
        self.axe("swipe", "--start-x", str(x1), "--start-y", str(y1), "--end-x", str(x2), "--end-y", str(y2),
                 "--duration", str(duration))
        time.sleep(1)

    def type_text(self, text: str) -> None:
        self.axe("key-combo", "--modifiers", "227", "--key", "4")  # Cmd+A
        self.axe("key", "42")  # delete
        subprocess.run(["xcrun", "simctl", "pbcopy", self.udid], input=text, text=True, check=True)
        self.axe("key-combo", "--modifiers", "227", "--key", "25")  # Cmd+V
        time.sleep(1)

    # ---------- capture ----------

    def clip(self, name: str) -> Clip:
        return Clip(self, name)

    def screenshot(self, path: Path) -> bool:
        return self.run("xcrun", "simctl", "io", self.udid, "screenshot", "--type=png", str(path)).returncode == 0

    def shot(self, name: str, settle: float = 3.0) -> None:
        time.sleep(settle)
        if not self.screenshot(self.out / "shots" / f"{name}.png"):
            raise RuntimeError(f"screenshot failed: {name}")
        (self.out / "trees" / f"{name}.json").write_text(json.dumps(self.elements(), indent=1))
        log.info("shot %s", name)

    def failed(self, name: str, error: BaseException) -> None:
        self.errors += 1
        log.error("%s failed: %s", name, error)
        self.screenshot(self.out / "failed" / f"{name}.png")
        (self.out / "failed" / f"{name}.json").write_text(json.dumps(self.elements(), indent=1))

    def attempt(self, name: str, step: Callable[[], None]) -> None:
        """Runs one step; a failure is recorded and the run goes on."""
        try:
            step()
        except Exception as error:  # noqa: BLE001 - every failure is logged with evidence in failed()
            self.failed(name, error)

    # ---------- app ----------

    def launch(self, wait: int = 10) -> None:
        self.run("xcrun", "simctl", "launch", self.udid, self.app, timeout=300)
        time.sleep(wait)
        self.dismiss_alerts()

    def terminate(self) -> None:
        self.run("xcrun", "simctl", "terminate", self.udid, self.app)
        time.sleep(2)

    def dismiss_alerts(self) -> None:
        els = self.elements()
        for word in ALERT_BUTTONS:
            found = self.find(word, els=els)
            if found and found["type"] == "Button":
                self.tap_xy(*_centre(found))
                log.info("alert dismissed: %s", word)

    def _manifest(self) -> Path:
        """AsyncStorage's iOS file."""
        data = Path(self.run("xcrun", "simctl", "get_app_container", self.udid, self.app, "data").stdout.strip())
        hits = list(data.rglob("RCTAsyncLocalStorage_V1/manifest.json"))
        return hits[0] if hits else data / "Library/Application Support" / self.app / "RCTAsyncLocalStorage_V1/manifest.json"

    def read_store(self) -> dict[str, Any]:
        """What the app has saved in AsyncStorage."""
        manifest = self._manifest()
        return json.loads(manifest.read_text()) if manifest.exists() else {}

    def write_store(self, store: dict[str, Any]) -> None:
        manifest = self._manifest()
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(store))

    def seed(self, extra: Optional[dict[str, dict[str, Any]]] = None) -> None:
        """Writes the persisted Zustand stores; `extra` is laid over the default state."""
        current = self.read_store()
        log.info("the app had %d keys: %s", len(current), sorted(k.split(':')[0] for k in current)[:30])
        now_ms = int(time.time() * 1000)
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        _merge(current, "settings-storage", {"hasSeenOnboarding": True})
        _merge(current, "theme-storage", THEME)
        _merge(current, "favorites-storage", {
            "favorites": FAVORITES, "syncMeta": {sid: now_ms - n * 1000 for n, sid in enumerate(FAVORITES)}})
        _merge(current, "playlist-storage", {"playlists": [
            {"id": f"store-capture-{n + 1}", "name": name, "trackIds": ids, "createdAt": now, "updatedAt": now,
             "isAutoGenerated": False} for n, (name, ids) in enumerate(PLAYLISTS)], "deletedPlaylists": {}})
        for key, state in (extra or {}).items():
            _merge(current, key, state)
        self.write_store(current)
        log.info("seeded")

    def restart(self, extra: Optional[dict[str, dict[str, Any]]] = None) -> None:
        """Relaunches the app on the default state plus `extra`."""
        self.terminate()
        self.seed(extra)
        self.launch(12)

    def home(self) -> None:
        """Back to the Home tab with nothing on top."""
        self.dismiss_alerts()
        for _ in range(6):
            els = self.elements()
            cover = next((e for label in COVERS if (e := self.find(label, els=els))), None)
            if not cover:
                break
            self.tap_element(cover)
        self.tap("Home", last=True)
        time.sleep(2)

    def open_story(self, title: str) -> None:
        self.tap("Explore", last=True)
        self.tap("Search stories")
        self.type_text(title)
        time.sleep(3)
        hits = [e for e in self.elements() if title.lower() in e["label"].lower() and e["frame"]["y"] > 150]
        if not hits:
            raise RuntimeError(f"no search result for {title!r}")
        self.tap_xy(*_centre(hits[0]))
        self.wait_for("Seek progress bar", 60)
        time.sleep(5)
        self.dismiss_alerts()

    def seek(self, fraction: float) -> None:
        frame = self.wait_for("Seek progress bar", 30)["frame"]
        self.tap_xy(round(frame["x"] + frame["width"] * fraction), round(frame["y"] + frame["height"] / 2))


class Clip:
    """Records the simulator screen while the `with` block runs."""

    def __init__(self, session: Session, name: str) -> None:
        self.session, self.path = session, session.out / "clips" / f"{name}.mp4"
        self.proc: Optional[subprocess.Popen[bytes]] = None

    def __enter__(self) -> Clip:
        self.proc = subprocess.Popen(
            ["xcrun", "simctl", "io", self.session.udid, "recordVideo", "--codec=h264", "--force", str(self.path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
        log.info("recording %s", self.path.name)
        return self

    def __exit__(self, *exc: object) -> None:
        assert self.proc is not None
        self.proc.send_signal(signal.SIGINT)
        try:
            self.proc.wait(timeout=180)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            log.warning("recorder killed: %s may be truncated", self.path.name)
        log.info("saved %s", self.path.name)


# ---------- helpers ----------

def _flatten(node: Any, acc: list[Element]) -> None:
    if isinstance(node, list):
        for child in node:
            _flatten(child, acc)
        return
    if not isinstance(node, dict):
        return
    frame = node.get("frame") or {}
    label = (node.get("AXLabel") or node.get("title") or "").strip()
    value = str(node.get("AXValue") or "").strip()
    kind = (node.get("type") or node.get("role_description") or "").strip()
    if frame and frame.get("width", 0) > 0 and (label or value):
        acc.append({"label": label, "value": value, "type": kind, "frame": frame})
    _flatten(node.get("children") or [], acc)


def _env_list(name: str) -> list[str]:
    """A comma-separated environment variable as a list, blanks dropped."""
    return [part.strip() for part in os.environ.get(name, "").split(",") if part.strip()]


def _centre(element: Element) -> tuple[int, int]:
    frame = element["frame"]
    return round(frame["x"] + frame["width"] / 2), round(frame["y"] + frame["height"] / 2)


def _merge(store: dict[str, Any], key: str, state: dict[str, Any]) -> None:
    old: dict[str, Any] = {}
    if store.get(key):
        try:
            old = json.loads(store[key]).get("state", {})
        except (ValueError, AttributeError) as error:
            log.warning("%s unreadable, replaced: %s", key, error)
    store[key] = json.dumps({"state": {**old, **state}, "version": 0})


# ---------- groups ----------

def g_home(s: Session) -> None:
    s.shot("C01-home", 4)
    width, height = s.screen_points()

    def feeling_tile(feeling: str) -> Optional[Element]:
        """The tile of the Home row, scrolled above the tab bar: the free stories push it down since 2.0.5."""
        tile = s.find(f"Feeling {feeling}")
        if tile and _centre(tile)[1] > height - 140:
            s.swipe(width // 2, height * 3 // 5, width // 2, height // 4, 0.5)
            tile = s.find(f"Feeling {feeling}")
        return tile

    def feeling_page(n: int, feeling: str) -> Callable[[], None]:
        def step() -> None:
            tile = feeling_tile(feeling)
            if tile and _centre(tile)[0] < width - 20:
                s.tap_xy(*_centre(tile))
            else:  # off-screen in the Home row: open the picker and swipe its carousel
                feeling_tile("Overwhelmed")
                s.tap("Feeling Overwhelmed")
                for _ in range(PICKER.index(feeling)):
                    s.swipe(width * 4 // 5, height // 3, width // 5, height // 3, 0.3)
                    time.sleep(1)
                if not [e for e in s.elements() if e["label"] == feeling and e["type"] == "StaticText"
                        and 0 < _centre(e)[0] < width]:
                    raise RuntimeError(f"picker did not reach {feeling}")
            s.shot(f"C02-feeling-{feeling.lower().replace(' ', '-')}", 4)
            s.tap("Show me these stories")
            s.shot(f"C{17 + n:02d}-category-{feeling.lower().replace(' ', '-')}", 5)
        return step

    only = _env_list("FEELINGS_ONLY")
    for n, feeling in enumerate(FEELINGS):
        if only and feeling not in only:
            continue
        s.attempt(f"feeling-{feeling}", feeling_page(n, feeling))
        s.attempt(f"home-after-{feeling}", s.home)

    with s.clip("V01-home-to-player"):
        time.sleep(3)
        feeling_tile("Overwhelmed")
        s.tap("Feeling Overwhelmed")
        time.sleep(3)
        s.tap("Show me these stories")
        time.sleep(4)
        s.tap("In the Darkest Valley", exact=False)
        time.sleep(20)


def g_player(s: Session) -> None:
    s.open_story("In the Darkest Valley")
    for fraction, name in ((0.06, "player-001-early"), (0.55, "C03-player-001-mid"), (0.88, "player-001-late")):
        s.seek(fraction)
        s.shot(name, 4)

    # Narration (karaoke) and Insights: exact labels are confirmed from this run's tree dumps.
    def panel(label: str, sid: str, clip: Optional[str]) -> Callable[[], None]:
        def step() -> None:
            s.tap(label)
            s.shot(sid, 4)
            if sid == "C06-insights":  # a phone shows only the verses until the sheet is scrolled
                width, height = s.screen_points()
                time.sleep(12)  # a slow emulator is still raising the sheet when the first shot is taken
                for _ in range(2):
                    s.swipe(width // 2, height * 7 // 10, width // 2, height * 3 // 10, 0.6)
                    time.sleep(3)
                s.shot("C06b-insights-scrolled", 10)
            if clip:
                with s.clip(clip):
                    time.sleep(20)
            if not s.tap_if_found("Close insights"):
                s.tap_if_found(label)  # the karaoke checkbox toggles back off
        return step

    s.attempt("narration", panel("Karaoke", "C05-narration", "V02-narration"))
    s.attempt("insights", panel("Story insights", "C06-insights", None))

    def background_sound() -> None:
        s.tap("Playback settings")
        s.shot("playback-settings", 2)
        s.tap("Background sound:", exact=False)
        s.tap_if_found("Soft Piano", exact=False)
        s.shot("C08-background-sound", 3)
        if not s.tap_if_found("Done", last=True):
            s.tap_if_found("Close playback settings")
        time.sleep(2)

    def sleep_timer() -> None:
        s.tap_if_found("Close playback settings")
        s.tap("Sleep timer")
        s.tap_if_found("30 min", exact=False)
        s.shot("C10-sleep-timer", 3)

    s.attempt("background-sound", background_sound)
    s.attempt("sleep-timer", sleep_timer)


def g_stories(s: Session) -> None:
    only = _env_list("STORIES_ONLY")
    for sid, cid, story, title, premium in STORIES:
        if only and story not in only:
            continue
        def step(sid: str = sid, cid: str = cid, story: str = story, title: str = title, premium: bool = premium) -> None:
            s.home()
            s.open_story(title)
            s.seek(0.05 if premium else 0.30)
            s.shot(f"{sid}-player-{story}", 5)
            with s.clip(f"{cid}-player-{story}"):
                time.sleep(40)
        s.attempt(f"story-{story}", step)


def g_explore(s: Session) -> None:
    s.home()
    s.tap("Explore", last=True)
    s.shot("C07-explore", 4)
    width, height = s.screen_points()
    with s.clip("V03-explore-library"):
        s.swipe(width // 2, height * 3 // 4, width // 2, height // 4, 0.8)
        time.sleep(2)
        s.swipe(width // 2, height // 4, width // 2, height * 3 // 4, 0.8)
        s.tap("Search stories")
        s.type_text("anxiety")
        time.sleep(3)
        s.shot("C04-search-anxiety", 1)
        s.tap("Library", last=True)
        time.sleep(3)
        s.dismiss_alerts()
        s.shot("C09-library-favorites", 1)
        s.tap_if_found("Playlists", last=True)
        time.sleep(3)
        s.shot("C09b-library-playlists", 1)


GROUPS: dict[str, Callable[[Session], None]] = {
    "home": g_home, "player": g_player, "stories": g_stories, "explore": g_explore, **bible.GROUPS}
ON_REQUEST: dict[str, Callable[[Session], None]] = {**GROUPS, **tabstress.GROUPS}  # not part of a full capture


def main(session: type[Session] = Session) -> int:
    s = session(os.environ.get("UDID", ""), os.environ["APP_ID"], os.environ.get("DEVICE_NAME", "device"))
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(s.out / "log.txt")])
    s.launch(15)
    s.shot("00-first-launch", 0)
    s.terminate()
    s.seed()
    s.launch(15)
    s.shot("00-seeded-launch", 0)
    wanted = _env_list("GROUPS") or list(GROUPS)
    for name in wanted:
        log.info("== %s", name)
        s.attempt(f"group-{name}", lambda name=name: ON_REQUEST[name](s))
        s.attempt(f"restart-after-{name}", s.restart)  # the next group starts from the default look
    log.info("done with %d failed steps", s.errors)
    return 1 if s.errors else 0


if __name__ == "__main__":
    sys.exit(main())
