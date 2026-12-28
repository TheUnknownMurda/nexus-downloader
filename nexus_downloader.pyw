"""Graphical interface: find any mod or collection of Nexus Mods, download it, hand it to Vortex.

Double-click this file (Windows runs .pyw files without a console window), or run
    python nexus_downloader.pyw
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from collections import OrderedDict
from ctypes import wintypes
from tkinter import messagebox, ttk

TITLE = "Nexus Downloader"
CREDIT = "Made by TheUnknownMurda"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)  # whatever launched us (shortcut, file association, runpy)
LOCAL, OLD = (os.path.join(os.environ["LOCALAPPDATA"], name) for name in (TITLE, "Nexus Mocodo"))
if os.path.isdir(OLD) and not os.path.exists(LOCAL):  # version 1.0.0 had another name
    with contextlib.suppress(OSError):
        os.rename(OLD, LOCAL)
# cookies.txt, the settings and the hash cache live in the current folder: the one of the scripts,
# or one of the user's own when the application was installed.
DATA = LOCAL if getattr(sys, "frozen", False) else HERE
os.makedirs(DATA, exist_ok=True)
os.chdir(DATA)

import catalog  # noqa: E402
import download_mods as dm  # noqa: E402
import login  # noqa: E402
import nexus  # noqa: E402
import ui  # noqa: E402
import vortex  # noqa: E402
from dialogs import AccountDialog, GameDialog, SettingsDialog  # noqa: E402
from downloads import Download, Panel  # noqa: E402
from pages import CollectionPage, Home, Message, ModPage, Page, Results  # noqa: E402

try:
    import io

    from PIL import Image, ImageDraw, ImageTk
except ImportError:  # no pictures then: Nexus serves them as WEBP, which Tk can't read
    Image = None

ICON = os.path.join(HERE, "nexus_downloader.ico")
SETTINGS_FILE = "gui_settings.json"
DEFAULTS = {"game": None, "adult": False, "folders": {}, "base_folder": "", "workers": 4, "to_vortex": False,
            "downloads": []}
KEPT_PAGES = 12
CLOSING_TIME = 5000  # ms the downloads get to stop when the window closes


def load_settings() -> dict:
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            settings = {**DEFAULTS, **json.load(f)}
    except (OSError, ValueError, TypeError):
        return dict(DEFAULTS)
    settings["workers"] = min(max(int(settings["workers"]), 1), 8)
    return settings


def windows_downloads() -> str:
    """The user's Downloads folder, wherever they moved it."""
    try:
        import winreg
        path = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return os.path.expandvars(winreg.QueryValueEx(key, "{374DE290-123F-4565-9164-39C4925E467B}")[0])
    except (ImportError, OSError):
        return os.path.join(os.path.expanduser("~"), "Downloads")


class Pictures:
    """Mods' pictures, fetched in the background and kept for a while."""

    def __init__(self, app: App) -> None:
        self.app, self.pool = app, dm.Pool(4)
        self.kept: OrderedDict[tuple[str, int], tk.PhotoImage] = OrderedDict()
        self.blank: dict[int, tk.PhotoImage] = {}

    def label(self, parent: tk.Misc, mod: dict, width: int) -> ttk.Label:
        """Label that shows a mod's picture (blurred for adult ones) as soon as it is there."""
        label = ttk.Label(parent, style="Card.TLabel" if width < 200 else "TLabel")
        if not Image:
            return label
        url = mod["thumbnailBlurredUrl"] if mod["adultContent"] else mod["thumbnailUrl"]
        size = self.app.theme.px(width), self.app.theme.px(width * 9 / 16)
        if width not in self.blank:
            self.blank[width] = ImageTk.PhotoImage(self._rounded(Image.new("RGB", size, self.app.theme["raised"])))
        label["image"] = self.kept.get((url, width), self.blank[width])
        if url and (url, width) not in self.kept:
            def show(image) -> None:
                self.kept[url, width] = picture = ImageTk.PhotoImage(image)
                while len(self.kept) > 300:
                    self.kept.popitem(last=False)
                if label.winfo_exists():
                    label["image"] = label.picture = picture  # Tk forgets an image once Python does
            self.pool.submit(0, self._fetch, url, size, lambda image: self.app.post(self.app, show, image))
        else:
            label.picture = label["image"]
        return label

    def _fetch(self, url: str, size: tuple[int, int], done) -> None:  # worker thread
        r = self.app.web.get(url, timeout=30)
        r.raise_for_status()
        with Image.open(io.BytesIO(r.content)) as image:
            done(self._rounded(image.convert("RGB").resize(size, Image.LANCZOS)))

    def _rounded(self, image: Image.Image) -> Image.Image:
        mask = Image.new("L", (image.width * 4, image.height * 4), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, *mask.size), self.app.theme.px(6) * 4, fill=255)
        image.putalpha(mask.resize(image.size, Image.LANCZOS))
        return image


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.withdraw()
        self.title(TITLE)
        self.theme = ui.Theme(self, ui.dark_mode(), self.winfo_fpixels("1i") / 96)  # 1.5 at a display scaling of 150 %
        self.settings = load_settings()
        self.web = nexus.make_session(retries=1)  # for what needs no account
        self.pool = dm.Pool(self.settings["workers"])
        self.pictures = Pictures(self)
        self.closing = threading.Event()
        self.signed_in_at = float("-inf")
        self.account = "in" if "nexusmods_session" in nexus.load_cookies() else "out"  # or "expired"
        self.pages: list[Page] = []
        self._connection = None
        self._events: queue.Queue = queue.Queue()
        self._was_downloading = False
        self._build()
        self._show_account()
        self.show(Home(self))
        for saved in self.settings["downloads"]:
            self._restore(saved)

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind_all("<MouseWheel>", ui.scroll_under_mouse)
        self.bind_all("<<Paste>>", self._pasted_anywhere)
        self.bind("<Alt-Left>", lambda e: self.back())
        for keys in ("<Control-l>", "<Control-f>"):
            self.bind(keys, lambda e: self._focus_search())
        self.run(self, vortex.recover, lambda _: None)
        self._poll()
        self._refresh_downloads()

    def _build(self) -> None:
        px = self.theme.px
        width, height = min(px(980), self.winfo_screenwidth() - px(40)), min(px(780), self.winfo_screenheight() - px(90))
        x, y = (self.winfo_screenwidth() - width) // 2, max((self.winfo_screenheight() - height) // 2 - px(20), 0)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(px(760), px(580))
        margin = 0, px(ui.GUTTER)  # the scroll bars are in the right margin of the rest
        main = ttk.Frame(self, padding=(px(20), px(10), px(20 - ui.GUTTER), px(8)))
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(2, weight=1)

        head = ttk.Frame(main)
        head.grid(row=0, column=0, sticky="ew", padx=margin)
        brand = ttk.Button(head, text=TITLE, style="Brand.Link.TButton", command=self.home)
        brand.pack(side="left")
        if Image and os.path.exists(ICON):
            size = (px(22), px(22))
            brand.image = ImageTk.PhotoImage(Image.open(ICON).convert("RGBA").resize(size, Image.LANCZOS))
            brand.configure(image=brand.image, compound="left", text=f"  {TITLE}")
        ttk.Button(head, text=ui.GEAR, style="Icon.Quiet.TButton", command=lambda: SettingsDialog(self)).pack(side="right")
        self._account_button = ttk.Button(head, style="Quiet.TButton", command=self.sign_in)
        self._account_button.pack(side="right")
        self._account_dot = ttk.Label(head, text="●")
        self._account_dot.pack(side="right")

        search = ttk.Frame(main)
        search.grid(row=1, column=0, sticky="ew", pady=(px(6), px(14)), padx=margin)
        search.columnconfigure(0, weight=1)
        self.query = tk.StringVar()
        self._entry = ttk.Entry(search, textvariable=self.query, font=self.theme.field)
        self._entry.grid(row=0, column=0, sticky="ew")
        ui.Hint(self._entry, self.query, "Collez un lien Nexus ou tapez le nom d'un mod", self.theme)
        ui.edit_menu(self._entry)
        self._entry.bind("<Return>", lambda e: self.go())
        self._entry.bind("<<Paste>>", lambda e: self.after_idle(self._pasted))
        self._entry.bind("<FocusIn>", lambda e: self._entry.selection_range(0, "end"))
        self._game_button = ttk.Button(search, style="Plain.TButton", command=lambda: GameDialog(self))
        self._game_button.grid(row=0, column=1, sticky="ns", padx=px(8))
        ttk.Button(search, text="Rechercher", style="Accent.TButton", command=self.go).grid(row=0, column=2, sticky="ns")
        self._show_game()

        self.stage = ttk.Frame(main)
        self.stage.grid(row=2, column=0, sticky="nsew")
        self.stage.columnconfigure(0, weight=1)
        self.stage.rowconfigure(0, weight=1)
        self.panel = Panel(self, main)
        self.panel.grid(row=3, column=0, sticky="ew")
        self.panel.grid_remove()
        ttk.Label(main, text=CREDIT, style="Small.TLabel").grid(row=4, column=0, pady=(px(8), 0), padx=margin)

    # ---- background work ----------------------------------------------------------------

    def run(self, owner: tk.Misc, work, done, failed=None) -> None:
        """Call work() in a thread, then done(result) or failed(error) here if `owner` is still on screen."""
        def thread() -> None:
            try:
                result = work()
            except Exception as e:
                if failed:
                    self.post(owner, failed, e)
            else:
                self.post(owner, done, result)

        threading.Thread(target=thread, daemon=True).start()

    def post(self, owner: tk.Misc, action, *args) -> None:
        """Have the window call action(*args), from any thread."""
        self._events.put((owner, action, args))

    def _poll(self) -> None:
        self.after(40, self._poll)
        for _ in range(self._events.qsize()):
            owner, action, args = self._events.get()
            if owner.winfo_exists():
                try:
                    action(*args)
                except Exception:
                    self.report_callback_exception(*sys.exc_info())

    def _refresh_downloads(self) -> None:
        self.after(250, self._refresh_downloads)
        self.panel.refresh()
        downloading = self.panel.downloading
        if self._was_downloading and not downloading:
            self._flash()
        self._was_downloading = downloading

    # ---- pages --------------------------------------------------------------------------

    def show(self, page: Page, replace: bool = False) -> None:
        """Put a page on top of the others, or in place of the current one."""
        if self.pages:
            self.pages[-1].grid_remove()
        if replace:
            self.pages.pop().destroy()
        if len(self.pages) >= KEPT_PAGES:
            self.pages.pop(1).destroy()
        if self.pages:
            page.add_back_button()
        self.pages.append(page)
        page.grid(row=0, column=0, sticky="nsew")

    def back(self) -> None:
        if len(self.pages) > 1:
            self.pages.pop().destroy()
            self.pages[-1].grid()
            self._renew()

    def home(self) -> None:
        while len(self.pages) > 1:
            self.pages.pop().destroy()
        self.pages[0].grid()
        self._renew()

    def _renew(self) -> None:
        """Rebuild the current page if the game or the adult setting changed since it was made."""
        page = self.pages[-1]
        if page.again and page.made_for != (self.settings["game"], self.settings["adult"]):
            self.show(page.again(), replace=True)

    def go(self) -> None:
        """Open the link, the file or the name in the search field."""
        text = self.query.get().strip().strip('"')
        if not text:
            self.home()
        elif catalog.looks_like_link(text):
            self.query.set("")
            self.open_link(text)
        elif text.lower().endswith(".json"):
            self.query.set("")
            self.show(CollectionPage(self, text))
        elif len(text) < 2:
            self.show(Message(self, "Tapez au moins deux lettres."))
        else:
            self.show(Results(self, text))

    def open_link(self, text: str) -> None:
        link = catalog.parse_link(text)
        if not link:  # maybe a short one, which only the site can translate
            waiting = Message(self, "Ouverture du lien…")
            self.show(waiting)

            def ready(found: catalog.Link | None) -> None:
                if self.pages[-1] is not waiting:
                    return
                page = self._page_of(found) if found else Message(
                    self, "Ce lien ne mène ni à un mod ni à une collection. Ouvrez la page du mod et copiez son adresse.")
                self.show(page, replace=True)

            self.run(waiting, lambda: catalog.resolve_link(self.web, text), ready, lambda e: ready(None))
        else:
            self.show(self._page_of(link))

    def _page_of(self, link: catalog.Link) -> Page:
        if link.kind == "mod":
            return ModPage(self, link.domain, link.id, link.part)
        return CollectionPage(self, link)

    def open_mod(self, game: str | int, mod_id: int, file_id: int | None = None) -> None:
        self.show(ModPage(self, game, mod_id, file_id))

    def _pasted(self) -> None:
        if catalog.looks_like_link(self.query.get()):
            self.go()

    def _pasted_anywhere(self, event: tk.Event) -> None:
        if isinstance(event.widget, (tk.Entry, tk.Text)) or self.grab_current():
            return
        try:
            text = self.clipboard_get()
        except tk.TclError:  # not text
            return
        if catalog.looks_like_link(text):
            self.open_link(text)

    def _focus_search(self) -> None:
        self._entry.focus_set()
        self._entry.selection_range(0, "end")

    # ---- settings -----------------------------------------------------------------------

    def remember(self, **settings) -> None:
        self.settings.update(settings)
        try:
            with open(SETTINGS_FILE + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=2, ensure_ascii=False)
            os.replace(SETTINGS_FILE + ".tmp", SETTINGS_FILE)
        except OSError:
            pass

    def set_game(self, game: dict | None) -> None:
        self.remember(game=game)
        self._show_game()
        if not isinstance(self.pages[-1], Results):
            self.home()
        self._renew()

    def _show_game(self) -> None:
        game = self.settings["game"]
        name = game["name"] if game else "Tous les jeux"
        self._game_button["text"] = (name if len(name) < 28 else name[:26].rstrip() + "…") + "  ▾"

    def set_adult(self, adult: bool) -> None:
        self.remember(adult=adult)
        self._renew()

    def base_folder(self) -> str:
        return self.settings["base_folder"] or os.path.join(windows_downloads(), "Nexus Mods")

    def place(self, domain: str, name: str) -> tuple[str, bool]:
        """Folder for the downloads of a game, and whether Vortex manages that game."""
        managed, folder = vortex.manages(domain), self.settings["folders"].get(domain)
        if not folder:
            folder = vortex.downloads_folder(domain)
            if not (folder and (managed or os.path.isdir(folder))):
                folder = os.path.join(self.base_folder(), nexus.safe_name(name))
        return folder, managed

    # ---- account ------------------------------------------------------------------------

    def _show_account(self) -> None:
        text, colour = {"in": ("Connecté", "Ok"), "out": ("Se connecter", "Muted"),
                        "expired": ("Session expirée", "Warn")}[self.account]
        self._account_button["text"] = text
        self._account_dot["style"] = f"{colour}.TLabel"

    def sign_in(self, then=None) -> None:
        AccountDialog(self, then)

    def signed_in(self, cookies: dict[str, str]) -> None:
        nexus.save_cookies(cookies)
        self.account, self._connection = "in", None
        self.signed_in_at = time.monotonic()
        self._show_account()
        self.panel.resume_refused()

    def sign_out(self) -> None:
        if os.path.exists("cookies.txt"):
            os.remove("cookies.txt")
        self.account, self._connection = "out", None
        self._show_account()
        self.run(self, login.forget, lambda _: None)

    def session_expired(self) -> None:
        self.account, self._connection = "expired", None
        self._show_account()

    def connect(self):
        """(session, get_link) for the downloads, from their threads."""
        if self._connection is None:
            try:
                self._connection = dm.connect("cookies", 8)
            except ValueError:
                raise nexus.Refused("signed out") from None
        return self._connection

    # ---- downloads ----------------------------------------------------------------------

    def start(self, download: Download) -> None:
        if self.account == "in":
            self.panel.add(download)
            self.save_downloads()
        else:
            self.sign_in(lambda: self.start(download))

    def _restore(self, saved: dict) -> None:
        """List a download that was not finished when the window closed."""
        try:
            path = saved["collection"] if isinstance(saved["collection"], str) else None
            collection = dm.load_collection(path) if path else saved["collection"]
            self.panel.add(Download(self, collection, saved["dest"], saved["skip_optional"], path, saved["to_vortex"]),
                           start=False)
        except (OSError, ValueError, KeyError, TypeError):
            pass  # its collection.json is gone

    def save_downloads(self) -> None:
        self.remember(downloads=self.panel.saved())

    # ---- window -------------------------------------------------------------------------

    def tell(self, text: str) -> None:
        dialog = ui.Dialog(self, self.theme, TITLE)
        dialog.text(text)
        dialog.buttons(("Fermer", "Accent", dialog.close))
        dialog.show()

    def browse(self, url: str) -> None:
        if url.startswith(("https://", "http://")):  # links written by mod authors: only ever the browser
            webbrowser.open(url)

    def show_folder(self, path: str) -> None:
        if os.path.isdir(path):
            os.startfile(path)
        else:
            self.tell("Ce dossier n'existe plus.")

    def _flash(self) -> None:
        """Blink in the taskbar when the downloads end while the user is elsewhere."""
        class Info(ctypes.Structure):
            _fields_ = [("size", wintypes.UINT), ("window", wintypes.HWND), ("flags", wintypes.DWORD),
                        ("count", wintypes.UINT), ("timeout", wintypes.DWORD)]

        info = Info(ctypes.sizeof(Info), int(self.wm_frame(), 16), 15, 0, 0)  # until the window comes to the front
        if ctypes.windll.user32.GetForegroundWindow() != info.window:
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))

    def on_close(self) -> None:
        if self.panel.downloading and not ui.ask(
                self, self.theme, "Quitter", "Un téléchargement est en cours. Il reprendra où il en était quand vous le "
                "relancerez au prochain démarrage.", "Quitter", "Continuer"):
            return
        self.closing.set()
        self.panel.stop()
        self.withdraw()
        self._close_when_idle(CLOSING_TIME)

    def _close_when_idle(self, patience: int) -> None:
        if self.panel.busy and patience > 0:
            self.after(100, self._close_when_idle, patience - 100)
        else:
            self.save_downloads()
            self.destroy()

    def report_callback_exception(self, exc, val, tb) -> None:
        messagebox.showerror("Erreur inattendue", "".join(traceback.format_exception(exc, val, tb))[-2000:])


def already_open() -> bool:
    """Whether the application is running; its window comes to the front then."""
    global _mutex  # held for as long as the program runs
    kernel, user = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.windll.user32
    _mutex = kernel.CreateMutexW(None, False, TITLE)
    window = user.FindWindowW("TkTopLevel", TITLE) if ctypes.get_last_error() == 183 else 0  # ERROR_ALREADY_EXISTS
    deadline = time.monotonic() + 10
    while window and not user.IsWindowVisible(window) and time.monotonic() < deadline:  # just starting, or closing
        time.sleep(0.1)
        window = user.FindWindowW("TkTopLevel", TITLE)
    if window:
        if user.IsIconic(window):
            user.ShowWindow(window, 9)  # SW_RESTORE
        user.SetForegroundWindow(window)
    return bool(window)


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on high-DPI screens
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NexusDownloader")  # its own taskbar button
        if already_open():
            return
    except (AttributeError, OSError):
        pass
    app = App()
    if getattr(sys, "frozen", False):  # what PyInstaller set up for us is not for Vortex and the browser we open
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        for name in ("TCL_LIBRARY", "TK_LIBRARY"):
            os.environ.pop(name, None)
    if os.path.exists(ICON):
        app.iconbitmap(default=ICON)
    if app.theme.dark:
        ui.dark_title_bar(app)
    app.deiconify()
    app._focus_search()
    app.mainloop()


if __name__ == "__main__":
    main()
