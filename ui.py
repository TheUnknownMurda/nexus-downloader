"""Look of the graphical interface: colours, fonts, ttk styles, number formats, and the few widgets Tk lacks."""
from __future__ import annotations

import base64
import math
import struct
import tkinter as tk
import zlib
from tkinter import font as tkfont
from tkinter import ttk

DARK = {
    "bg": "#15171a", "surface": "#1e2125", "raised": "#2a2e34", "hover": "#353a42", "border": "#383d45",
    "text": "#f0f1f3", "muted": "#a0a8b2", "accent": "#e39543", "accent_hover": "#efa75c", "on_accent": "#1d1204",
    "ok": "#52c98f", "warn": "#f2b84b", "error": "#ff7b7b",
}
LIGHT = {
    "bg": "#f3f4f6", "surface": "#ffffff", "raised": "#eceef1", "hover": "#dfe3e8", "border": "#cfd4da",
    "text": "#1a1d21", "muted": "#59626d", "accent": "#b3560e", "accent_hover": "#c96717", "on_accent": "#ffffff",
    "ok": "#157347", "warn": "#8a5a00", "error": "#b42318",
}
GUTTER = 14  # width kept for a scroll bar
# Glyphs of the icon font that ships with Windows 10 and 11.
SEARCH, DOWN, BACK, CLOSE, GEAR, USER, FOLDER = "\ue721", "\ue896", "\ue72b", "\ue711", "\ue713", "\ue77b", "\ue8b7"
CHECK, WARNING, PAUSE, CHEVRON, RIGHT, WEB, LIST = "\ue73e", "\ue7ba", "\ue769", "\ue70d", "\ue76c", "\ue8a7", "\ue8fd"


def dark_mode() -> bool:
    """Whether Windows apps are set to dark."""
    try:
        import winreg
        path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except (ImportError, OSError):
        return True


def dark_title_bar(window: tk.Misc) -> None:
    try:
        import ctypes
        window.update_idletasks()
        handle = ctypes.windll.user32.GetParent(window.winfo_id())
        ctypes.windll.dwmapi.DwmSetWindowAttribute(handle, 20, ctypes.byref(ctypes.c_int(1)), 4)
    except (ImportError, AttributeError, OSError):
        pass


def size(n: float) -> str:
    """Bytes, readable: "2,7 Mo"."""
    for unit, name in ((1e9, "Go"), (1e6, "Mo"), (1e3, "Ko")):
        if n >= unit:
            digits = 2 if unit == 1e9 else 1 if unit == 1e6 and n < 1e7 else 0
            return f"{n / unit:.{digits}f} {name}".replace(".", ",")
    return f"{n:.0f} octets"


def duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes >= 60:
        return f"{minutes // 60} h {minutes % 60:02d}"
    return f"{minutes} min" if minutes else "moins d'une minute"


def count(n: int) -> str:
    """Large number, readable: "27,1 M"."""
    if n >= 1e6:
        return f"{n / 1e6:.1f} M".replace(".", ",")
    return f"{n:,}".replace(",", "\u202f")


def plural(n: int, word: str) -> str:
    """"1 fichier", "3 fichiers"."""
    return f"{count(n)} {word}{'s' if n > 1 else ''}"


def _rgb(colour: str) -> tuple[int, ...]:
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def _mix(a: tuple[int, ...], b: tuple[int, ...], share: float) -> tuple[float, ...]:
    """`share` (0 to 1) of colour b in colour a."""
    return tuple(x + (y - x) * share for x, y in zip(a, b))


def _stretch(items: list, length: int) -> list:
    """Make a list longer by repeating its middle item."""
    middle = len(items) // 2
    return items[:middle] + [items[middle]] * (length - len(items) + 1) + items[middle + 1:]


def _png(width: int, height: int, rows: list[bytes]) -> str:
    """PNG (base64) made of rows of RGB pixels."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"".join(b"\0" + row for row in rows))
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", pixels)
                            + chunk(b"IEND", b"")).decode()


def _clamp(v: float) -> float:
    return min(max(v, 0.0), 1.0)


class Theme:
    """Applies the look to a window; theme["accent"] is a colour, theme.px(10) a scaled length."""

    def __init__(self, root: tk.Tk, dark: bool, scale: float) -> None:
        self.root, self.dark, self.scale = root, dark, scale
        self.colours = DARK if dark else LIGHT
        families = set(tkfont.families(root))
        icons = "Segoe Fluent Icons" if "Segoe Fluent Icons" in families else "Segoe MDL2 Assets"
        self.body = tkfont.Font(root, family="Segoe UI", size=10)
        self.small = tkfont.Font(root, family="Segoe UI", size=9)
        self.bold = tkfont.Font(root, family="Segoe UI Semibold", size=10)
        self.field = tkfont.Font(root, family="Segoe UI", size=12)
        self.title = tkfont.Font(root, family="Segoe UI Semibold", size=16)
        self.icon = tkfont.Font(root, family=icons, size=11)
        self.big_icon = tkfont.Font(root, family=icons, size=15)
        self._images: list[tk.PhotoImage] = []  # Tk forgets an image once Python does
        root.configure(bg=self["bg"])
        for widget in ("Listbox", "Text", "Menu"):  # the ones ttk styles don't reach
            for option, value in (("font", self.body), ("background", self["raised"]), ("foreground", self["text"]),
                                  ("selectBackground", self["accent"]), ("selectForeground", self["on_accent"]),
                                  ("activeBackground", self["accent"]), ("activeForeground", self["on_accent"]),
                                  ("insertBackground", self["text"]), ("borderWidth", 0), ("highlightThickness", 0)):
                root.option_add(f"*{widget}.{option}", value)
        self._style(ttk.Style(root))

    def __getitem__(self, name: str) -> str:
        return self.colours[name]

    def px(self, n: float) -> int:
        return round(n * self.scale)

    # ---- drawing ------------------------------------------------------------------------

    def _box(self, fill: str, border: str | None = None, back: str = "bg", radius: float = 6, width: int = 240,
             height: int = 30, tick: bool = False) -> tk.PhotoImage:
        """Rounded rectangle over the `back` colour, that ttk stretches by its middle; `tick` draws a check mark.

        Opaque and large: ttk fills an element by repeating the middle of its image, and Tk is
        slow at drawing many of them, or transparent ones.
        """
        w, h, r, line = self.px(width), self.px(height), self.px(radius), max(1.0, self.scale)
        across, down = min(2 * r + 3, w), min(2 * r + 3, h)  # enough to show every corner
        if tick:
            across, down = w, h
        behind, edge, inner, ink = map(_rgb, (self[back], border or fill, fill, self["on_accent"]))
        mark = [(0.24 * h, 0.52 * h), (0.43 * h, 0.70 * h), (0.77 * h, 0.32 * h)]

        def pixel(x: float, y: float) -> bytes:
            dx = max(abs(x - across / 2) - (across / 2 - r), 0)
            dy = max(abs(y - down / 2) - (down / 2 - r), 0)
            outside = math.hypot(dx, dy) - r if dx and dy else -min(x, y, across - x, down - y)
            colour = _mix(edge, inner, _clamp(0.5 - outside - line))
            if tick:
                near = min(_to_segment(x, y, a, b) for a, b in zip(mark, mark[1:]))
                colour = _mix(colour, ink, _clamp(0.055 * h + 0.5 - near))
            return bytes(map(round, _mix(behind, colour, _clamp(0.5 - outside))))

        rows = [b"".join(_stretch([pixel(x + 0.5, y + 0.5) for x in range(across)], w)) for y in range(down)]
        image = tk.PhotoImage(master=self.root, data=_png(w, h, _stretch(rows, h)))
        self._images.append(image)
        return image

    # ---- styles -------------------------------------------------------------------------

    def _style(self, style: ttk.Style) -> None:
        c, px = self.colours, self.px
        style.theme_use("clam")
        style.configure(".", background=c["bg"], foreground=c["text"], font=self.body, borderwidth=0,
                        troughcolor=c["bg"], selectbackground=c["accent"], selectforeground=c["on_accent"],
                        insertcolor=c["text"])
        style.map(".", foreground=[("disabled", c["muted"])])

        for name, colour, font in (("Muted", "muted", self.body), ("Small", "muted", self.small),
                                   ("Bold", "text", self.bold), ("Title", "text", self.title),
                                   ("Icon", "muted", self.icon), ("Ok", "ok", self.body),
                                   ("Warn", "warn", self.body), ("Error", "error", self.body)):
            style.configure(f"{name}.TLabel", foreground=c[colour], font=font)
            style.configure(f"Card.{name}.TLabel", background=c["surface"])
        style.configure("Card.TLabel", background=c["surface"])
        style.configure("Inner.TFrame", background=c["surface"])

        def element(name: str, normal: tk.PhotoImage, *states, border: float, least: tuple[float, float] | None = None,
                    sticky: str = "nswe") -> None:
            """Image element; `least` is the size it asks for, by default just its borders."""
            width, height = least or (2 * border, 2 * border)
            style.element_create(name, "image", normal, *states, border=px(border), padding=0, sticky=sticky,
                                 width=px(width), height=px(height))

        for name, edge in (("Card", "border"), ("CardHot", "accent")):
            element(f"{name}.frame", self._box(c["surface"], c[edge], radius=8, width=400, height=100), border=10)
            style.layout(f"{name}.TFrame", [(f"{name}.frame", {"sticky": "nswe"})])

        # (name, fill, fill under the mouse, border, text, font)
        kinds = (("Accent", c["accent"], c["accent_hover"], None, c["on_accent"], self.bold),
                 ("Plain", c["raised"], c["hover"], c["border"], c["text"], self.body),
                 ("Quiet", None, c["hover"], None, c["text"], self.body))  # no frame until the mouse is over it
        for where, back in (("", "bg"), ("Card.", "surface")):
            for kind, fill, hover, border, text, font in kinds:
                name, fill = f"{where}{kind}", fill or c[back]
                element(f"{name}.button", self._box(fill, border, back),
                        ("disabled", self._box(c[back] if kind == "Quiet" else c["raised"], back=back)),
                        ("pressed", self._box(fill, c["accent"], back)),
                        ("active", self._box(hover, back=back)),
                        ("focus", self._box(fill, c["muted"] if kind == "Quiet" else c["text"], back)), border=8)
                style.layout(f"{name}.TButton", [(f"{name}.button", {"sticky": "nswe", "children": [
                    ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})]})])
                style.configure(f"{name}.TButton", background=c[back], foreground=text, font=font, anchor="center",
                                padding=(px(8), px(5)) if kind == "Quiet" else (px(14), px(6)))
                style.map(f"{name}.TButton", foreground=[("disabled", c["muted"])], background=[])
            style.configure(f"{where}Quiet.TButton", width=0)
            style.configure(f"Icon.{where}Quiet.TButton", foreground=c["muted"], font=self.icon, padding=(px(8), px(8)))
            style.map(f"Icon.{where}Quiet.TButton", foreground=[("active", c["text"])])
            style.layout(f"{where}Link.TButton", [("Button.padding", {"sticky": "nswe", "children": [
                ("Button.label", {"sticky": "nswe"})]})])  # text only, so that it lines up with its surroundings
            style.configure(f"{where}Link.TButton", background=c[back], foreground=c["accent"], padding=(0, px(3)), width=0)
            style.map(f"{where}Link.TButton", background=[], foreground=[
                ("disabled", c["muted"]), ("active", c["text"]), ("focus", c["text"])])
        for name, font in (("Brand", self.bold), ("Item", self.body)):  # a list where everything is a link stays sober
            style.configure(f"{name}.Link.TButton", font=font, foreground=c["text"])
            style.map(f"{name}.Link.TButton", foreground=[("disabled", c["muted"]), ("active", c["accent"]),
                                                          ("focus", c["accent"])])

        element("Round.field", self._box(c["raised"], c["border"], radius=8, width=400, height=40),
                ("focus", self._box(c["raised"], c["accent"], radius=8, width=400, height=40)), border=10)
        style.layout("TEntry", [("Round.field", {"sticky": "nswe", "children": [
            ("Entry.padding", {"sticky": "nswe", "children": [("Entry.textarea", {"sticky": "nswe"})]})]})])
        style.configure("TEntry", foreground=c["text"], padding=(px(12), px(9)))

        for back, where in (("bg", ""), ("surface", "Card.")):
            name, shape = f"{where}TCheckbutton", {"back": back, "radius": 4, "width": 18, "height": 18}
            element(f"{where}Check.indicator", self._box(c[back], c["muted"], **shape),
                    ("selected", "disabled", self._box(c["muted"], tick=True, **shape)),
                    ("disabled", self._box(c["raised"], **shape)),
                    ("selected", self._box(c["accent"], tick=True, **shape)),
                    ("active", self._box(c["raised"], c["accent"], **shape)), border=0, least=(26, 18), sticky="w")
            style.layout(name, [("Checkbutton.padding", {"sticky": "nswe", "children": [
                (f"{where}Check.indicator", {"side": "left", "sticky": "w"}),
                ("Checkbutton.focus", {"side": "left", "sticky": "", "children": [
                    ("Checkbutton.label", {"sticky": "nswe"})]})]})])
            style.configure(name, background=c[back], focuscolor=c["muted"], padding=(0, px(4)))
            style.map(name, background=[])

        bar = {"back": "surface", "radius": 3, "width": 400, "height": 6}
        for part, colour in (("trough", "raised"), ("pbar", "accent")):
            element(f"Bar.{part}", self._box(c[colour], **bar), border=3)
        style.layout("Horizontal.TProgressbar", [("Bar.trough", {"sticky": "nswe", "children": [
            ("Bar.pbar", {"side": "left", "sticky": "ns"})]})])
        style.configure("Horizontal.TProgressbar", background=c["surface"])

        thumb = {"radius": 4, "width": 8, "height": 200}
        element("Thin.trough", self._box(c["bg"], radius=0, width=8, height=200), border=2, least=(8, 8))
        element("Thin.thumb", self._box(c["border"], **thumb), ("active", self._box(c["muted"], **thumb)), border=4,
                least=(8, 24))
        style.layout("Vertical.TScrollbar", [("Thin.trough", {"sticky": "ns", "children": [
            ("Thin.thumb", {"expand": 1, "sticky": "nswe"})]})])


def _to_segment(x: float, y: float, a: tuple[float, float], b: tuple[float, float]) -> float:
    """Distance from a point to the segment a-b."""
    (ax, ay), (bx, by) = a, b
    t = _clamp(((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2))
    return math.hypot(x - ax - t * (bx - ax), y - ay - t * (by - ay))


class Elided(ttk.Label):
    """One-line label that ends in "…" when its text doesn't fit the room it is given."""

    def __init__(self, parent: tk.Misc, text: str = "", font: tkfont.Font | None = None, **kw) -> None:
        super().__init__(parent, width=1, **kw)  # asks for nothing: the layout decides
        self._font = font or tkfont.nametofont(str(ttk.Style(parent).lookup(self["style"] or "TLabel", "font")),
                                               root=parent)
        self._full = text
        self.bind("<Configure>", lambda e: self._fit())

    def show(self, text: str) -> None:
        if text != self._full:
            self._full = text
            self._fit()

    def _fit(self) -> None:
        text, room = self._full, self.winfo_width() - 2
        if room > 1 and self._font.measure(text) > room:
            low, high = 0, len(text)
            while low < high:
                middle = (low + high + 1) // 2
                if self._font.measure(text[:middle].rstrip() + "…") <= room:
                    low = middle
                else:
                    high = middle - 1
            text = text[:low].rstrip() + "…"
        if self["text"] != text:
            self["text"] = text


class Wrapped(ttk.Label):
    """Label that wraps its text to the width it is given."""

    def __init__(self, parent: tk.Misc, text: str, **kw) -> None:
        super().__init__(parent, text=text, justify="left", **kw)
        self.bind("<Configure>", lambda e: self.configure(wraplength=e.width))


class Scrollable(ttk.Frame):
    """Frame whose `body` scrolls when it is taller than the room it gets.

    The scroll bar has a GUTTER of its own at the right, there or not: were the body to change
    width with it, texts would wrap differently and could need, or stop needing, the bar for ever.
    """

    def __init__(self, parent: tk.Misc, theme: Theme) -> None:
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.columnconfigure(1, minsize=theme.px(GUTTER))
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=theme["bg"], highlightthickness=0, bd=0, width=1, height=1,
                                yscrollincrement=theme.px(8))
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self._bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas["yscrollcommand"] = self._scrolled
        self.body = ttk.Frame(self.canvas)
        self.body.columnconfigure(0, weight=1)
        item = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(item, width=e.width))
        self.body.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=(0, 0, e.width, e.height)))

    def _scrolled(self, first: str, last: str) -> None:
        self._bar.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self._bar.grid_remove()
        else:
            self._bar.grid(row=0, column=1, sticky="nse")

    def scroll(self, steps: int) -> None:
        if self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(steps, "units")

    def top(self) -> None:
        self.canvas.yview_moveto(0)


def scroll_under_mouse(event: tk.Event) -> None:
    """<MouseWheel> handler: scrolls the innermost Scrollable below the pointer."""
    widget = event.widget
    if isinstance(widget, str):  # a popup Tk made itself
        return
    widget = widget.winfo_containing(event.x_root, event.y_root)
    while widget is not None and not isinstance(widget, Scrollable):
        widget = widget.master
    if widget is not None:
        widget.scroll(-round(event.delta / 120 * 8) or (-1 if event.delta > 0 else 1))


class Hint(ttk.Label):
    """Grey text shown in an entry for as long as it is empty."""

    def __init__(self, entry: ttk.Entry, variable: tk.StringVar, text: str, theme: Theme) -> None:
        super().__init__(entry, text=text, background=theme["raised"], foreground=theme["muted"],
                         font=entry.cget("font") or theme.body, cursor="xterm")
        self._place = {"x": theme.px(13), "rely": 0.5, "anchor": "w"}
        self.bind("<Button-1>", lambda e: entry.focus_set())
        variable.trace_add("write", lambda *_: self._refresh(variable))
        self._refresh(variable)

    def _refresh(self, variable: tk.StringVar) -> None:
        if variable.get():
            self.place_forget()
        else:
            self.place(self._place)


def edit_menu(entry: tk.Misc) -> None:
    """Right-click menu with cut, copy and paste, which Tk's fields don't have."""
    def show(event: tk.Event) -> None:
        entry.focus_set()
        menu = tk.Menu(entry, tearoff=False)
        for label, action in (("Couper", "<<Cut>>"), ("Copier", "<<Copy>>"), ("Coller", "<<Paste>>")):
            menu.add_command(label=label, command=lambda a=action: entry.event_generate(a))
        menu.tk_popup(event.x_root, event.y_root)

    entry.bind("<Button-3>", show)


def clickable(widget: tk.Misc, action, hover=None) -> None:
    """Make a widget and everything in it act as one button; hover(True/False) follows the mouse."""
    def enter(_e) -> None:
        if hover:
            hover(True)

    def leave(e) -> None:
        inside = widget.winfo_containing(e.x_root, e.y_root)
        if hover and not str(inside or "").startswith(str(widget)):
            hover(False)

    def bind(w: tk.Misc) -> None:
        w.configure(cursor="hand2")
        w.bind("<Button-1>", lambda e: action())
        w.bind("<Enter>", enter)
        w.bind("<Leave>", leave)
        for child in w.winfo_children():
            bind(child)

    bind(widget)
    widget.configure(takefocus=True)
    widget.bind("<Return>", lambda e: action())
    widget.bind("<space>", lambda e: action())
    if hover:
        widget.bind("<FocusIn>", lambda e: hover(True))
        widget.bind("<FocusOut>", lambda e: hover(False))


class Dialog(tk.Toplevel):
    """Modal window in the application's style; fill `body`, then call show()."""

    def __init__(self, app: tk.Tk, theme: Theme, title: str) -> None:
        super().__init__(app, bg=theme["bg"])
        self.withdraw()
        self.app, self.theme = app, theme
        self.title(title)
        self.resizable(False, False)
        self.transient(app)
        self.body = ttk.Frame(self, padding=theme.px(20))
        self.body.pack(fill="both", expand=True)
        self.bind("<Escape>", lambda e: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)

    def text(self, text: str, style: str = "TLabel", width: int = 460, **pack) -> ttk.Label:
        label = ttk.Label(self.body, text=text, style=style, wraplength=self.theme.px(width), justify="left")
        label.pack(anchor="w", **pack)
        return label

    def buttons(self, *specs: tuple[str, str, object]) -> list[ttk.Button]:
        """Bottom row of (label, style, action), the main one first."""
        row = ttk.Frame(self.body)
        row.pack(anchor="e", pady=(self.theme.px(18), 0))
        made = [ttk.Button(row, text=label, style=f"{style}.TButton", command=action) for label, style, action in specs]
        for button in made:
            button.pack(side="left", padx=(self.theme.px(8), 0))
        return made

    def show(self) -> None:
        self.update_idletasks()
        x = self.app.winfo_rootx() + (self.app.winfo_width() - self.winfo_reqwidth()) // 2
        y = self.app.winfo_rooty() + (self.app.winfo_height() - self.winfo_reqheight()) // 3
        self.geometry(f"+{x}+{y}")
        if self.theme.dark:
            dark_title_bar(self)
        self.deiconify()
        self.update_idletasks()
        self.grab_set()
        self.focus_set()

    def close(self) -> None:
        self.destroy()


def ask(app: tk.Tk, theme: Theme, title: str, text: str, yes: str, no: str = "Annuler") -> bool:
    """Question in the application's style: whether the user chose `yes`."""
    dialog, answer = Dialog(app, theme, title), []
    dialog.text(text)
    dialog.buttons((yes, "Accent", lambda: (answer.append(True), dialog.close())), (no, "Plain", dialog.close))
    dialog.show()
    app.wait_window(dialog)
    return bool(answer)
