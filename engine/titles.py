"""A readable name for a session, from the end of its Claude Code transcript."""
import json
import os
import re
import threading
import time

from activity import long_path

TAIL_BYTES = 1024 * 1024
REFRESH_S = 60.0
# Line type -> the field that holds the title.
TITLE_FIELDS = {"custom-title": "customTitle", "ai-title": "aiTitle"}


def read_title(path):
    """The last title in the file's final TAIL_BYTES, or None."""
    with open(long_path(path), "rb") as handle:
        start = max(0, handle.seek(0, os.SEEK_END) - TAIL_BYTES)
        handle.seek(start)
        lines = handle.read(TAIL_BYTES).split(b"\n")
    if start:
        del lines[0]  # Cut in the middle.
    for line in reversed(lines):
        if b"-title" not in line:
            continue
        try:
            entry = json.loads(line.decode("utf-8", "replace"))
            title = entry[TITLE_FIELDS[entry["type"]]].strip()
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        if title:
            return title
    return None


def _last_part(folder):
    return re.split(r"[\\/]+", str(folder or "").rstrip("\\/"))[-1]


class Titles:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self._titles = {}  # session -> last title found
        self._tried = {}   # session -> when its file was last read
        self._paths = {}   # session -> transcript last given
        self._folders = {}  # session -> folder last given

    def name(self, session, transcript=None, folder=None):
        """Asking again with only the session uses what was given before."""
        try:
            if transcript:
                self._paths[session] = str(transcript)
            if folder:
                self._folders[session] = str(folder)
            path = self._paths.get(session)
            if path and path.lower().endswith(".jsonl"):
                self._refresh(session, path)
            return self._titles.get(session) or _last_part(self._folders.get(session))
        except Exception:  # A name is never worth breaking the panel for.
            return ""

    def _refresh(self, session, path):
        now = self.clock()
        with self.lock:
            tried = self._tried.get(session)
            if tried is not None and now - tried < REFRESH_S:
                return
            self._tried[session] = now
        # Read outside the lock: a slow disk must not hold up other sessions.
        try:
            title = read_title(path) if os.path.isfile(long_path(path)) else None
        except (OSError, ValueError):
            return
        if title:  # The file may have grown past the last title; keep the one known.
            self._titles[session] = title
