"""Tab-switch stress run: how often does a tab come up empty?

Switches tabs TAB_SWITCHES times (default 120), half of them in quick pairs, takes a
screenshot after each one and counts the screens whose middle is a single flat colour.
Never fails the job: the count in results/<device>/tabstress.json is the result.
"""
from __future__ import annotations

import json
import logging
import os
import random
import time
from typing import TYPE_CHECKING, Callable

from PIL import Image

if TYPE_CHECKING:
    from capture import Session

log = logging.getLogger("store-shots")

TABS = ("Home", "Explore", "Library", "Bible", "Settings")
FLAT = 6  # widest difference between the darkest and lightest grey of an empty screen


def is_blank(image: Image.Image) -> bool:
    """True when the area between the header and the tab bar is one flat colour."""
    width, height = image.size
    middle = image.convert("L").crop((width // 20, height // 5, width - width // 20, height * 3 // 4)).resize((120, 240))
    low, high = middle.getextrema()
    return high - low <= FLAT


def g_tabstress(s: Session) -> None:
    s.restart()
    els = s.elements()
    places = {}
    for name in TABS:
        found = s.find(name, last=True, els=els)
        if found:
            frame = found["frame"]
            places[name] = (round(frame["x"] + frame["width"] / 2), round(frame["y"] + frame["height"] / 2))
    log.info("tabs: %s", places)
    if len(places) < 3:
        raise RuntimeError("the tab bar was not found")

    for name in places:  # first visit loads the content: not counted
        s.tap_xy(*places[name])
        time.sleep(5)
    s.dismiss_alerts()

    rng = random.Random(7)  # the same route before and after a fix
    total = int(os.environ.get("TAB_SWITCHES", "120"))
    current, blanks = list(places)[-1], []
    path = s.out / "shots" / "tab.png"
    for n in range(total):
        hops = 2 if n % 2 else 1
        for _ in range(hops):
            current = rng.choice([name for name in places if name != current])
            s.axe("tap", "-x", str(places[current][0]), "-y", str(places[current][1]))
        time.sleep(1.5)
        if not s.screenshot(path):
            continue
        with Image.open(path) as image:
            blank = is_blank(image)
        if blank:
            time.sleep(3)  # still empty later: not a slow first frame
            kept = s.out / "shots" / f"blank-{n:03d}-{current}.png"
            s.screenshot(kept)
            with Image.open(kept) as image:
                blank = is_blank(image)
        if blank:
            blanks.append({"switch": n, "tab": current, "quick": hops == 2})
            log.info("BLANK at switch %d: %s", n, current)
    path.unlink(missing_ok=True)
    (s.out / "tabstress.json").write_text(json.dumps({"switches": total, "blank": len(blanks), "cases": blanks}, indent=1))
    log.info("tab switches: %d, blank: %d", total, len(blanks))


GROUPS: dict[str, Callable[[Session], None]] = {"tabstress": g_tabstress}
