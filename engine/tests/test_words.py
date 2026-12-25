import ast
import re
import sys
import unittest
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from governor import REASONS  # noqa: E402
from words import ES, Words  # noqa: E402


def said():
    """The literal texts the panel passes to say(), tip= and switch()."""
    for name in ("views.py", "panel.py"):
        for node in ast.walk(ast.parse((ENGINE / name).read_text("utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = getattr(node.func, "attr", getattr(node.func, "id", ""))
            parts = list(node.args) if called in ("say", "switch") else []
            parts += [keyword.value for keyword in node.keywords if keyword.arg == "tip"]
            for part in parts:
                for leaf in ast.walk(part) if not isinstance(part, ast.Call) else []:
                    if isinstance(leaf, ast.Constant) and isinstance(leaf.value, str) and " " in leaf.value:
                        yield leaf.value


class WordsTest(unittest.TestCase):
    def test_everything_said_has_a_translation(self):
        from views import MEANINGS, METER_TIPS, OPTION_LABELS, ROOM_TIP, STATES, WATTS_TIP
        texts = {*said(), *(set(OPTION_LABELS.values()) - {"GPU"}), ROOM_TIP, WATTS_TIP, "full", *REASONS.values(), *METER_TIPS.values(), *MEANINGS.values(), *(title for title, _ in STATES.values())}
        self.assertGreater(len(texts), 60)
        self.assertEqual(sorted(text for text in texts if text not in ES), [])

    def test_translations_keep_the_gaps(self):
        gaps = lambda text: sorted(re.findall(r"{(\w+)}", text))
        self.assertEqual([text for text, spanish in ES.items() if gaps(text) != gaps(spanish)], [])

    def test_language(self):
        words = Words({"language": "auto"})
        for system, expected in ((0x0A, "Opciones"), (0x09, "Options")):
            words.system = system
            self.assertEqual(words("Options"), expected)
        self.assertEqual(Words({"language": "en"})("Options"), "Options")


if __name__ == "__main__":
    unittest.main()
