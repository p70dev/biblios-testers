"""Bible and look groups of the App Store capture driver (Biblios 2.0.5 and later).

`capture.py` registers these groups. Each one restarts the app with its own seeded
state, so they run in any order. Labels come from app/(tabs)/bible.tsx,
app/bible/ and components/bible/ of the app.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from capture import Element, Session

log = logging.getLogger("store-shots")

SAVED = [("JHN", 3, 16), ("PSA", 23, 4), ("ISA", 40, 31), ("PHP", 4, 6), ("ROM", 8, 28), ("MAT", 11, 28)]
READ = {
    "GEN": list(range(1, 13)), "ACT": list(range(1, 17)), "MRK": list(range(1, 6)), "1SA": list(range(1, 17)),
    "PSA": [1, 2, 3, 4, 5, 8, 16, 19, 22], "LUK": list(range(1, 15)),
}
# Chapters whose end offers a story: the reviewer picks the best one.
STORY_CHAPTERS = ["Psalm 23", "1 Samuel 17", "Luke 15", "Genesis 16", "Mark 5"]


def bible_state(**extra: Any) -> dict[str, dict[str, Any]]:
    """Genesis read up to 12, chapter 13 open; the last chapter read has not lit up yet, so its road lights it."""
    seen = {book: chapters[:-1] if book == "GEN" else chapters for book, chapters in READ.items()}
    now = int(time.time() * 1000)
    reader = {"last": {"book": "GEN", "chapter": 13}, "read": READ, "seen": seen, "textSize": 1, "mode": "page", "views": {}}
    saved = [{"book": b, "chapter": c, "verse": v, "label": str(v), "savedAt": now - n * 60_000} for n, (b, c, v) in enumerate(SAVED)]
    return {"bible-reader-storage": {**reader, **extra}, "saved-verses-storage": {"saved": saved}}


def open_place(s: Session, place: str) -> None:
    """Opens a book ("Genesis") or a chapter ("Psalm 23") through the search of the Bible tab."""
    s.home()
    s.tap("Bible", last=True)
    s.tap("Search the Bible")
    s.type_text(place)
    time.sleep(2)
    els = s.elements()
    field = s.find("Search the Bible", els=els)
    below = field["frame"]["y"] + field["frame"]["height"] if field else 150
    hits = [e for e in els if e["label"] == place and e["frame"]["y"] >= below]
    if not hits:
        raise RuntimeError(f"the Bible search does not offer {place!r}")
    s.tap_element(hits[0])
    time.sleep(4)


def scroll_to(s: Session, texts: tuple[str, ...], tries: int = 40) -> Element:
    """Scrolls down until one of the texts is in the middle of the screen, or in view where the page ends."""
    width, height = s.screen_points()
    before = None
    for _ in range(tries):
        hits = [(_middle(e), e) for e in s.elements() if any(t in e["label"] for t in texts)]
        for middle, element in hits:
            if height * 0.25 < middle < height * 0.72:
                return element
        now = [middle for middle, _element in hits]
        if hits and now == before and hits[0][0] < height * 0.95:  # the last swipe moved nothing: the page ends here
            return hits[0][1]
        before = now
        s.swipe(width // 2, height * 7 // 10, width // 2, height * 4 // 10, 0.4)
    raise RuntimeError(f"never on screen: {texts}")


def _middle(element: Element) -> float:
    return element["frame"]["y"] + element["frame"]["height"] / 2


def g_bible(s: Session) -> None:
    """B01-B09: the tab, the roads, the maps, the reader and the saved verses."""
    s.restart(bible_state())
    s.tap("Bible", last=True)
    s.shot("B01-bible-tab", 4)
    s.tap("New", exact=False)
    s.shot("B01b-bible-tab-new", 3)

    def journey(book: str, view: str, sid: str) -> Callable[[], None]:
        def step() -> None:
            open_place(s, book)
            s.tap(view)
            s.shot(sid, 7)
            if sid == "B02-road-genesis":  # the header lets a story card show through: two lower positions to choose from
                width, height = s.screen_points()
                for name, part in (("B02d-road-genesis-lower", 0.13), ("B02e-road-genesis-lowest", 0.05)):
                    s.swipe(width // 2, round(height * 0.45), width // 2, round(height * (0.45 + part)), 1.5)
                    s.shot(name, 3)
        return step

    s.attempt("road-genesis", journey("Genesis", "Road", "B02-road-genesis"))
    s.attempt("road-mark", journey("Mark", "Road", "B02b-road-mark"))
    s.attempt("road-psalms", journey("Psalms", "Road", "B02c-road-psalms"))
    s.attempt("map-genesis", journey("Genesis", "Map", "B03-map-genesis"))
    s.attempt("map-acts", journey("Acts", "Map", "B03b-map-acts"))
    s.attempt("map-luke", journey("Luke", "Map", "B03c-map-luke"))

    def chapter(place: str) -> Callable[[], None]:
        slug = place.lower().replace(" ", "-")

        def step() -> None:
            open_place(s, place)
            s.shot(f"B04-page-{slug}", 3)
            scroll_to(s, ("as a story", "Hear the story"))
            s.shot(f"B05-story-{slug}", 3)
        return step

    for place in STORY_CHAPTERS:
        s.attempt(f"chapter-{place}", chapter(place))

    def verse_mode() -> None:
        open_place(s, "Psalm 23")
        s.tap("Scroll")
        s.shot("B06-verse-mode", 4)
        s.tap("Page")

    def saved() -> None:
        s.home()
        s.tap("Bible", last=True)
        s.tap_if_found("Clear search")
        s.tap("Saved verses", exact=False)
        s.shot("B07-saved-verses", 4)

    s.attempt("verse-mode", verse_mode)
    s.attempt("saved-verses", saved)


def g_bibleclips(s: Session) -> None:
    """V10-V13: raw clips for the previews and the promo video."""
    s.restart(bible_state())
    width, height = s.screen_points()

    def road() -> None:
        with s.clip("V10-bible-road"):
            time.sleep(2)
            s.tap("Bible", last=True)
            time.sleep(4)
            s.tap("Genesis,", exact=False)
            time.sleep(9)
            for _ in range(3):
                s.swipe(width // 2, height * 7 // 10, width // 2, height * 4 // 10, 1.2)
            time.sleep(3)

    def story() -> None:
        open_place(s, "Psalm 23")
        with s.clip("V11-psalm-to-story"):
            time.sleep(4)
            scroll_to(s, ("Hear the story", "as a story"))
            time.sleep(3)
            s.tap("Hear the story", exact=False)
            s.wait_for("Seek progress bar", 60)
            time.sleep(12)

    def maps() -> None:
        open_place(s, "Acts")
        with s.clip("V12-map-acts"):
            time.sleep(3)
            s.tap("Map")
            time.sleep(12)

    def verses() -> None:
        open_place(s, "Psalm 23")
        with s.clip("V13-verse-mode"):
            time.sleep(3)
            s.tap("Scroll")
            time.sleep(4)
            for _ in range(3):
                s.swipe(width // 2, height * 8 // 10, width // 2, height * 2 // 10, 0.2)  # a flick: a slower one snaps back
                time.sleep(3)
            s.tap("Save ", exact=False)
            time.sleep(3)
        s.tap_if_found("Page")

    for name, step in (("clip-road", road), ("clip-story", story), ("clip-map", maps), ("clip-verses", verses)):
        s.attempt(name, step)


def g_looks(s: Session) -> None:
    """L01-L05: the look picker in the player, and the same screens in Cinematic."""
    def picker() -> None:
        s.restart()
        s.open_story("In the Darkest Valley")
        s.tap("Playback settings")
        s.shot("L01-player-settings", 3)
        s.tap("Appearance", exact=False)
        s.shot("L02-player-appearance", 4)

    def library(sid: str) -> None:
        s.tap("Library", last=True)
        time.sleep(3)  # "Keep your library safe" comes up a moment later
        s.dismiss_alerts()
        s.shot(sid, 5)

    def paper() -> None:
        s.restart()
        library("L03-library-paper")

    def cinematic() -> None:
        s.restart({**bible_state(), "theme-storage": {"coverStyle": "photo"}})
        library("L04-library-cinematic")
        s.attempt("road-cinematic", lambda: (open_place(s, "Genesis"), s.tap("Road"), s.shot("L05-road-cinematic", 7)) and None)
        s.attempt("player-cinematic", lambda: (s.home(), s.open_story("In the Darkest Valley"), s.seek(0.55), s.shot("L06-player-cinematic", 5)) and None)

    for name, step in (("look-picker", picker), ("look-paper", paper), ("look-cinematic", cinematic)):
        s.attempt(name, step)


def g_storyclips(s: Session) -> None:
    """V14-V15: the insights read top to bottom, and the look changing while the story plays."""
    width, height = s.screen_points()

    def insights() -> None:
        s.restart()
        s.open_story("In the Darkest Valley")
        s.seek(0.55)
        time.sleep(4)
        with s.clip("V14-insights"):
            time.sleep(2)
            s.tap("Story insights")
            time.sleep(4)
            for _ in range(2):
                s.swipe(width // 2, height * 7 // 10, width // 2, height * 4 // 10, 1.2)
                time.sleep(2)

    def looks() -> None:
        s.restart()
        s.open_story("In the Darkest Valley")
        s.seek(0.55)
        s.tap("Playback settings")
        s.tap("Appearance", exact=False)
        time.sleep(3)
        with s.clip("V15-looks"):
            time.sleep(2)
            for choice in ("Night", "Cedar theme", "Cinematic illustrations", "Day", "Lavender theme"):
                s.tap(choice, exact=choice in ("Day", "Night"))
                time.sleep(3)
            s.tap("Done", last=True)
            time.sleep(4)

    for name, step in (("clip-insights", insights), ("clip-looks", looks)):
        s.attempt(name, step)


GROUPS: dict[str, Callable[[Session], None]] = {"bible": g_bible, "bibleclips": g_bibleclips, "looks": g_looks, "storyclips": g_storyclips}
