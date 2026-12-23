"""The canvas everything is drawn on, with areas that can be clicked and explained."""
import tkinter as tk
import tkinter.font

SURFACE, INK, INK_2, RULE = "#191919", "#efefef", "#9c9c9c", "#303030"
BUTTON, BUTTON_HOVER, TIP = "#262626", "#333333", "#3a3d44"
WIDTH, PAD = 252, 14
TIP_AFTER_MS = 450


class Surface:
    """A canvas drawn in logical units, with areas that can be clicked.

    It is redrawn every second, so clicks are matched against a list instead of
    bound to the drawn items: Tk never frees a binding's callback.
    """

    def __init__(self, window, background=SURFACE):
        self.window, self.scale = window, 1.0
        self.canvas = tk.Canvas(window, bg=background, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.areas = []  # (x0, y0, x1, y1, action, what the pointer highlights)
        self.tips = []  # (x0, y0, x1, y1, explanation)
        self.pointer = None
        self.on_move = self.on_wheel = None
        self.fonts = {}
        self._tip = self._timer = None  # the explanation in sight, and the wait for the next
        self.canvas.bind("<Motion>", self._move)
        self.canvas.bind("<Leave>", self._leave)
        self.canvas.bind("<ButtonRelease-1>", self._click)
        self.canvas.bind("<MouseWheel>", lambda event: self.on_wheel and self.on_wheel(-event.delta))

    def clear(self):
        self.canvas.delete("all")
        self.areas, self.tips = [], []

    def px(self, value):
        return round(value * self.scale)

    def height(self):
        return self.canvas.winfo_height() / self.scale

    def text(self, x, y, text, size=12, color=INK, weight="normal", anchor="nw", width=None):
        item = self.canvas.create_text(
            self.px(x), self.px(y), text=text, fill=color, anchor=anchor,
            font=("Segoe UI", -self.px(size), weight), width=self.px(width) if width else 0)
        return self.canvas.bbox(item)[3] / self.scale

    def box(self, x0, y0, x1, y1, fill):
        return self.canvas.create_rectangle(
            self.px(x0), self.px(y0), self.px(x1), self.px(y1), fill=fill, outline="")

    def font(self, size, weight="normal"):
        key = self.px(size), weight
        if key not in self.fonts:  # Making one takes longer than measuring with it.
            self.fonts[key] = tkinter.font.Font(root=self.canvas, font=("Segoe UI", -key[0], weight))
        return self.fonts[key]

    def measure(self, text, size, weight="normal"):
        return self.font(size, weight).measure(text) / self.scale

    def clip(self, text, size, width):
        """Shorten to one line that fits width."""
        text, font, most = " ".join(text.split()), self.font(size), self.px(width)
        if font.measure(text) <= most:
            return text
        fits, too_long = 0, len(text)
        while too_long - fits > 1:
            middle = (fits + too_long) // 2
            if font.measure(text[:middle] + "…") <= most:
                fits = middle
            else:
                too_long = middle
        return text[:fits] + "…"

    def tall(self, text, size, width, weight="normal"):
        """The height the text takes, wrapped to that width."""
        item = self.canvas.create_text(0, 0, text=text, anchor="nw", width=self.px(width), font=("Segoe UI", -self.px(size), weight))
        top, bottom = self.canvas.bbox(item)[1::2]
        self.canvas.delete(item)
        return (bottom - top) / self.scale

    def rule(self, y):
        self.canvas.create_line(self.px(PAD), self.px(y), self.px(WIDTH - PAD), self.px(y), fill=RULE)
        return y + 12

    def area(self, x0, y0, x1, y1, action, fill=None, tip=None, is_under=False):
        """A clickable area; fill draws it as a button; is_under puts it behind what is drawn already."""
        item = self.box(x0, y0, x1, y1, fill or self.canvas["bg"])
        if is_under:
            self.canvas.tag_lower(item)
        self.areas.append((x0, y0, x1, y1, action, item, fill or self.canvas["bg"]))
        if tip:
            self.tip(x0, y0, x1, y1, tip)
        self._highlight()

    def tip(self, x0, y0, x1, y1, text):
        """Explains what is there when the pointer rests on it."""
        self.tips.append((x0, y0, x1, y1, text))

    def button(self, x0, y, x1, label, action, height=30, size=12, tip=None, color=INK):
        self.area(x0, y, x1, y + height, action, BUTTON, tip)
        self.text((x0 + x1) / 2, y + height / 2, self.clip(label, size, x1 - x0 - 8), size=size, color=color, anchor="center")
        return y + height + 8

    def icon(self, x, y, status, color):
        """Pause bars, or a sign, about 14 units square."""
        if status in ("holding", "manual"):
            self.box(x + 1, y + 1, x + 5, y + 14, color)
            self.box(x + 8, y + 1, x + 12, y + 14, color)
        else:
            self.text(x, y - 3, "✓" if status == "ok" else "!", size=15, color=color, weight="bold")

    def finish(self):
        """Call once everything is drawn: the explanation in sight goes over it."""
        if self._tip and self._tip != self._under(self.tips, 4):
            self._tip = None
        self._draw_tip()

    def _under(self, areas, part=None):
        if self.pointer is None:
            return None
        x, y = self.pointer[0] / self.scale, self.pointer[1] / self.scale
        found = next((a for a in reversed(areas) if a[0] <= x < a[2] and a[1] <= y < a[3]), None)
        return found[part] if found and part is not None else found

    def _highlight(self):
        under = self._under(self.areas)
        for area in self.areas:
            self.canvas.itemconfigure(area[5], fill=BUTTON_HOVER if area is under else area[6])
        self.canvas.configure(cursor="hand2" if under else "")

    def _draw_tip(self):
        self.canvas.delete("tip")
        if not self._tip or self.pointer is None:
            return
        words = self.canvas.create_text(
            self.px(PAD + 2), 0, text=self._tip, fill=INK, anchor="nw", tags="tip",
            font=("Segoe UI", -self.px(11)), width=self.px(WIDTH - 2 * PAD - 4))
        height = self.canvas.bbox(words)[3]
        # Below the pointer, or above it where there is no room.
        top = self.pointer[1] + self.px(20)
        if top + height + self.px(12) > self.canvas.winfo_height():
            top = max(0, self.pointer[1] - height - self.px(20))
        self.canvas.move(words, 0, top + self.px(5))
        self.canvas.create_rectangle(self.px(PAD - 6), top, self.px(WIDTH - PAD + 6), top + height + self.px(10),
                                     fill=TIP, outline=INK_2, tags="tip")
        self.canvas.tag_raise(words)

    def _wait_for_tip(self):
        if self._timer:
            self.window.after_cancel(self._timer)
        self._timer = None
        under = self._under(self.tips, 4)
        if under == self._tip:
            return
        self._tip = None
        self._draw_tip()
        if under:
            self._timer = self.window.after(TIP_AFTER_MS, self._show_tip)

    def _show_tip(self):
        self._timer = None
        self._tip = self._under(self.tips, 4)
        self._draw_tip()

    def _move(self, event):
        self.pointer = (event.x, event.y)
        self._highlight()
        self._wait_for_tip()
        if self.on_move:
            self.on_move()

    def _leave(self, _event):
        self.pointer = None
        self._highlight()
        self._wait_for_tip()
        if self.on_move:
            self.on_move()

    def _click(self, event):
        self.pointer = (event.x, event.y)
        self._tip = None
        under = self._under(self.areas)
        if under:
            under[4]()
