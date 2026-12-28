"""Pages of the graphical interface: home, search results, a mod and its files, a collection and its mods."""
from __future__ import annotations

import json
import os
import threading
import time
import tkinter as tk
from tkinter import filedialog, ttk
from urllib.parse import urlparse

import catalog
import download_mods as dm
import fetch_collection
import nexus
import ui
import vortex
from downloads import Download

MONTHS = "janv. févr. mars avr. mai juin juil. août sept. oct. nov. déc.".split()
CATEGORIES = {"MAIN": "Fichiers principaux", "UPDATE": "Mises à jour", "OPTIONAL": "Fichiers optionnels",
              "MISCELLANEOUS": "Divers"}
OLD_BATCH, MODS_BATCH = 20, 50


def date(timestamp: int) -> str:
    t = time.localtime(timestamp)
    return f"{t.tm_mday} {MONTHS[t.tm_mon - 1]} {t.tm_year}"


def shorten(text: str, length: int) -> str:
    return text if len(text) <= length else text[:length].rsplit(" ", 1)[0].rstrip(" ,;:.") + "…"


class Page(ttk.Frame):
    """What shows between the search field and the downloads: a scrolling body, and a footer on some pages."""

    again = None  # makes the page anew, for those that depend on the settings in `made_for`

    def __init__(self, app) -> None:
        super().__init__(app.stage)
        self.app, self.theme, self.px = app, app.theme, app.theme.px
        self.made_for = app.settings["game"], app.settings["adult"]
        self.gone = threading.Event()  # tells its background work that nobody is waiting any more
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.scroll = ui.Scrollable(self, self.theme)
        self.scroll.grid(row=1, column=0, sticky="nsew")
        self.body = self.scroll.body

    def destroy(self) -> None:
        self.gone.set()
        super().destroy()

    def add_back_button(self) -> None:
        ttk.Button(self, text="←  Retour", style="Link.TButton", command=self.app.back).grid(
            row=0, column=0, sticky="w", pady=(0, self.px(6)))

    def heading(self, text: str, parent: tk.Misc | None = None) -> None:
        ui.Wrapped(parent or self.body, text, style="Title.TLabel").pack(fill="x", pady=(0, self.px(4)))

    def section(self, text: str, parent: tk.Misc | None = None) -> None:
        ttk.Label(parent or self.body, text=text, style="Bold.TLabel").pack(anchor="w", pady=(self.px(16), self.px(6)))

    def note(self, text: str, colour: str = "Muted", parent: tk.Misc | None = None) -> ttk.Label:
        label = ui.Wrapped(parent or self.body, text, style=f"{colour}.TLabel")
        label.pack(fill="x", pady=self.px(3))
        return label

    def link(self, text: str, action, parent: tk.Misc | None = None) -> ttk.Button:
        button = ttk.Button(parent or self.body, text=text, style="Link.TButton", command=action)
        button.pack(anchor="w", pady=self.px(2))
        return button

    def table(self, rows: list[tuple]) -> None:
        """One line each: a name, what a click on it does (None for nothing), and a word about it."""
        table = ttk.Frame(self.body)
        table.pack(fill="x")
        table.columnconfigure(1, weight=1)
        for row, (name, action, about) in enumerate(rows):
            button = ttk.Button(table, text=shorten(name, 60), style="Link.TButton", command=action)
            button.state(["!disabled" if action else "disabled"])
            button.grid(row=row, column=0, sticky="w")
            ui.Elided(table, about, style="Muted.TLabel").grid(row=row, column=1, sticky="ew", padx=(self.px(8), 0))

    def load(self, work, done, parent: tk.Misc | None = None) -> None:
        """Run work() in the background, then done(result); says so if it fails, and offers to try again."""
        waiting = self.note("Chargement…", parent=parent)

        def ready(result) -> None:
            waiting.destroy()
            done(result)

        def failed(error: Exception) -> None:
            waiting.destroy()
            label = self.note(self.problem(error), "Warn", parent)
            if isinstance(error, (nexus.requests.RequestException, RuntimeError)) and not isinstance(error, nexus.NotFound):
                again = self.link("Réessayer", lambda: (label.destroy(), again.destroy(), self.load(work, done, parent)),
                                  parent)

        self.app.run(self, work, ready, failed)

    def problem(self, error: Exception) -> str:
        """What to tell when loading failed."""
        if isinstance(error, nexus.requests.RequestException):
            return "Nexus Mods est injoignable. Vérifiez votre connexion Internet."
        return f"Nexus Mods a répondu par une erreur : {shorten(str(error), 200)}"


class ModList(ttk.Frame):
    """Cards of the mods a search finds, most downloaded first, twenty at a time."""

    def __init__(self, page: Page, text: str, domain: str | None, empty=None) -> None:
        super().__init__(page.body)
        self.page, self.app, self.text, self.domain, self.empty = page, page.app, text, domain, empty
        self.count = 0
        self.pack(fill="x")
        self.more()

    def more(self) -> None:
        self.page.load(lambda: catalog.search(self.app.web, self.text, self.domain, self.app.settings["adult"],
                                              self.count), self.show, self)

    def show(self, found: dict) -> None:
        page, first = self.page, not self.count
        if first and self.text:
            page.note(ui.plural(found["total"], "mod") + "." if found["total"] else "Aucun mod ne porte ce nom.",
                      parent=self)
        if first and found["hidden"] and self.text:
            page.link(f"{ui.plural(found['hidden'], 'mod')} pour adultes non affichés. Les afficher",
                      lambda: self.app.set_adult(True), self)
        if first and not found["total"] and self.empty:
            self.empty()
        for mod in found["mods"]:
            self.card(mod).pack(fill="x", pady=(0, page.px(8)))
        self.count += len(found["mods"])
        if found["mods"] and self.count < found["total"]:
            more = ttk.Button(self, text="Afficher plus de mods", style="Plain.TButton",
                              command=lambda: (more.destroy(), self.more()))
            more.pack(pady=self.page.px(6))

    def card(self, mod: dict) -> ttk.Frame:
        px = self.page.px
        card = ttk.Frame(self, style="Card.TFrame", padding=px(10))
        card.columnconfigure(1, weight=1)
        self.app.pictures.label(card, mod, 132).grid(row=0, column=0, rowspan=3, padx=(0, px(14)))
        about = [f"par {mod['author'] or 'inconnu'}", f"{ui.count(mod['downloads'])} téléchargements"]
        if not self.domain:
            about.insert(0, mod["game"]["name"])
        for row, (text, style) in enumerate(((mod["name"], "Bold"), (" · ".join(about), "Muted"),
                                             (catalog.plain(mod["summary"]), "Small"))):
            ui.Elided(card, text, style=f"Card.{style}.TLabel").grid(row=row, column=1, sticky="ew")
        ui.clickable(card, lambda: self.app.open_mod(mod["game"]["domainName"], mod["modId"]),
                     lambda on: card.configure(style="CardHot.TFrame" if on else "Card.TFrame"))
        return card


class Home(Page):
    def __init__(self, app) -> None:
        super().__init__(app)
        self.heading("Que voulez-vous télécharger ?")
        self.note("Collez le lien d'un mod ou d'une collection Nexus dans le champ ci-dessus, ou tapez le nom d'un mod.")
        self.own = ttk.Frame(self.body)
        self.own.pack(fill="x")
        self.link("Ouvrir un fichier collection.json…", self.browse)
        game = app.settings["game"]
        self.section(f"Mods populaires · {game['name']}" if game else "Mods populaires, tous jeux confondus")
        ModList(self, "", game and game["domainName"])
        app.run(self, vortex.find_collections, self.show_collections)

    def again(self) -> Home:
        return Home(self.app)

    def show_collections(self, found: list[dict]) -> None:
        if not found:
            ttk.Frame(self.own).pack()  # a frame keeps its height until something else is packed in it
            return
        self.section("Vos collections Vortex", self.own)
        for c in found[:6]:
            card = ttk.Frame(self.own, style="Card.TFrame", padding=(self.px(14), self.px(10)))
            card.columnconfigure(0, weight=1)
            ui.Elided(card, c["name"], style="Card.Bold.TLabel").grid(row=0, column=0, sticky="ew")
            if c["revision"]:
                ttk.Label(card, text=f"révision {c['revision']}", style="Card.Muted.TLabel").grid(row=0, column=1)
            card.pack(fill="x", pady=(0, self.px(8)))
            ui.clickable(card, lambda path=c["path"]: self.app.show(CollectionPage(self.app, path)),
                         lambda on, card=card: card.configure(style="CardHot.TFrame" if on else "Card.TFrame"))

    def browse(self) -> None:
        path = filedialog.askopenfilename(parent=self.app, title="Choisir collection.json",
                                          filetypes=[("Collection", "*.json"), ("Tous les fichiers", "*.*")])
        if path:
            self.app.show(CollectionPage(self.app, os.path.normpath(path)))


class Results(Page):
    def __init__(self, app, text: str) -> None:
        super().__init__(app)
        self.text, game = text, app.settings["game"]
        self.heading(f"Résultats pour « {text} »" + (f" dans {game['name']}" if game else ""))
        ModList(self, text, game and game["domainName"], self.offer_every_game if game else None)

    def again(self) -> Results:
        return Results(self.app, self.text)

    def offer_every_game(self) -> None:
        self.link("Chercher dans tous les jeux", lambda: self.app.set_game(None))


class Message(Page):
    def __init__(self, app, text: str) -> None:
        super().__init__(app)
        self.note(text, "Warn")


class Footer(ttk.Frame):
    """Where the files go, whether Vortex then installs them, and the button that starts the download."""

    def __init__(self, page: Page, info: dict, folder: str, installs, action) -> None:
        """`installs(folder)` tells whether Vortex can install what is downloaded in a folder."""
        px, app = page.px, page.app
        super().__init__(page, padding=(0, px(10), px(ui.GUTTER), 0))
        self.app, self.domain, self.folder, self.installs = app, info["domainName"], folder, installs
        self.columnconfigure(1, weight=1)
        ttk.Label(self, text="Enregistrer dans", style="Muted.TLabel").grid(row=0, column=0)
        self.where = ui.Elided(self, folder)
        self.where.grid(row=0, column=1, sticky="ew", padx=px(8))
        ttk.Button(self, text="Changer…", style="Link.TButton", command=self.browse).grid(row=0, column=2)
        self.button = ttk.Button(self, style="Accent.TButton", command=action)
        self.button.grid(row=0, column=3, rowspan=2, padx=(px(16), 0))
        self.to_vortex = tk.BooleanVar()
        self.box = ttk.Checkbutton(self, text="Installer dans Vortex une fois téléchargé", variable=self.to_vortex,
                                   command=lambda: app.remember(to_vortex=self.to_vortex.get()))
        self.box.grid(row=1, column=0, columnspan=3, sticky="w")
        self.offer_vortex()
        self.grid(row=2, column=0, sticky="ew")
        page.footer = self

    def offer_vortex(self) -> None:
        offered = self.installs(self.folder)
        self.to_vortex.set(offered and self.app.settings["to_vortex"])
        self.box.grid() if offered else self.box.grid_remove()

    def browse(self) -> None:
        there = self.folder if os.path.isdir(self.folder) else os.path.dirname(self.folder)
        path = filedialog.askdirectory(parent=self.app, title="Dossier de téléchargement", initialdir=there)
        if path:
            self.folder = os.path.normpath(path)
            self.where.show(self.folder)
            self.offer_vortex()
            self.app.remember(folders={**self.app.settings["folders"], self.domain: self.folder})

    def label(self, text: str, enabled: bool = True) -> None:
        self.button.configure(text=text)
        self.button.state(["!disabled" if enabled else "disabled"])


class ModPage(Page):
    def __init__(self, app, game: str | int, mod_id: int, file_id: int | None = None) -> None:
        super().__init__(app)
        self.file_id, self.chosen = file_id, {}  # file id -> (file, its variable)
        self.load(lambda: self.fetch(game, mod_id), self.fill)

    def fetch(self, game: str | int, mod_id: int) -> tuple[dict, str, bool]:  # in the background
        mod = catalog.load_mod(self.app.web, game, mod_id)
        return mod, *self.app.place(mod["game"]["domainName"], mod["game"]["name"])

    def problem(self, error: Exception) -> str:
        if isinstance(error, nexus.NotFound):
            return "Ce mod n'existe pas, ou son auteur l'a masqué."
        return super().problem(error)

    def fill(self, result: tuple[dict, str, bool]) -> None:
        px, (self.mod, folder, managed) = self.px, result
        mod, domain = self.mod, self.mod["game"]["domainName"]
        head = ttk.Frame(self.body)
        head.pack(fill="x")
        head.columnconfigure(1, weight=1)
        self.app.pictures.label(head, mod, 256).grid(row=0, column=0, sticky="n", padx=(0, px(18)))
        about = ttk.Frame(head)
        about.grid(row=0, column=1, sticky="new")
        self.heading(mod["name"], about)
        details = [f"par {mod['author'] or 'inconnu'}", mod["game"]["name"]]
        if mod["version"]:
            details.append(f"version {mod['version']}")
        self.note(" · ".join([*details, f"{ui.count(mod['downloads'])} téléchargements"]), parent=about)
        if summary := catalog.plain(mod["summary"]):
            ui.Wrapped(about, shorten(summary, 400)).pack(fill="x", pady=px(3))
        page = f"https://www.nexusmods.com/{domain}/mods/{mod['modId']}"
        self.link("Voir sa page sur Nexus Mods", lambda: self.app.browse(page), about)
        if mod["status"] != "published":
            self.note("Ce mod n'est plus proposé sur Nexus : son auteur ou Nexus l'a retiré.", "Warn")
            return
        if mod["requires"]:
            self.show_requirements()
        self.show_files()
        if self.chosen:
            Footer(self, mod["game"], folder, lambda _: managed, self.download)
            self.refresh_button()

    def show_requirements(self) -> None:
        self.section("Ce mod a besoin de")
        rows = []
        for need in self.mod["requires"]:
            action = (lambda url=need["url"]: self.app.browse(url)) if need["externalRequirement"] else (
                lambda n=need: self.app.open_mod(n["gameId"], int(n["modId"])))
            rows.append((need["modName"] or need["url"] or "", action, catalog.plain(need["notes"])))
        self.table(rows)

    def show_files(self) -> None:
        files = self.mod["files"]
        picked = [f["fileId"] for f in catalog.default_files(self.mod, self.file_id)]
        if self.file_id and not picked:
            self.section("Fichiers")
            self.note("Le fichier de ce lien n'est plus sur Nexus. Voici ceux qui y sont encore.", "Warn")
        for category, title in CATEGORIES.items():
            if group := [f for f in files if f["category"] == category]:
                self.section(title)
                for f in group:
                    self.add_file(f, self.body, f["fileId"] in picked)
        old = [f for f in files if f["category"] in catalog.OLD]
        if old:
            self.old = ttk.Frame(self.body)
            self.old.pack(fill="x", pady=(self.px(12), 0))
            linked = [f for f in old if f["fileId"] in picked]
            if linked:
                self.section("Ancienne version demandée", self.old)
                self.add_file(linked[0], self.old, True)
            rest = [f for f in old if f not in linked]
            if rest:
                self.offer_old(rest, f"Afficher les anciennes versions ({len(rest)})")
        if not files:
            self.section("Fichiers")
            self.note("Ce mod ne propose aucun fichier.")

    def offer_old(self, files: list[dict], label: str) -> None:
        def show() -> None:
            button.destroy()
            for f in files[:OLD_BATCH]:
                self.add_file(f, self.old, False)
            if files[OLD_BATCH:]:
                self.offer_old(files[OLD_BATCH:], f"Afficher la suite ({len(files) - OLD_BATCH})")

        button = self.link(label, show, self.old)

    def add_file(self, f: dict, parent: tk.Misc, picked: bool) -> None:
        px, blocked = self.px, f["scannedV2"] == "QUARANTINED"
        card = ttk.Frame(parent, style="Card.TFrame", padding=(px(14), px(8)))
        card.pack(fill="x", pady=(0, px(6)))
        card.columnconfigure(0, weight=1)
        variable = tk.BooleanVar(value=picked and not blocked)
        self.chosen[f["fileId"]] = f, variable
        box = ttk.Checkbutton(card, text=shorten(f["name"], 90), variable=variable, style="Card.TCheckbutton",
                              command=self.refresh_button)
        box.grid(row=0, column=0, sticky="w")
        details = [f"version {f['version']}"] if f["version"] else []
        details += [ui.size(file_size(f))] * bool(file_size(f)) + [date(f["date"])]
        ttk.Label(card, text=" · ".join(details), style="Card.Muted.TLabel").grid(row=0, column=1, padx=(px(10), 0))
        text, style = shorten(catalog.plain(f["description"]), 240), "Card.Small.TLabel"
        if blocked:
            box.state(["disabled"])
            text, style = "En quarantaine : l'antivirus de Nexus l'a signalé.", "Card.Warn.TLabel"
        if text:
            ui.Wrapped(card, text, style=style).grid(row=1, column=0, columnspan=2, sticky="ew", padx=(px(26), 0))

    def selection(self) -> list[dict]:
        return [f for f, variable in self.chosen.values() if variable.get()]

    def refresh_button(self) -> None:
        files = self.selection()
        total = sum(map(file_size, files))
        what = "Télécharger" if len(files) < 2 else f"Télécharger {len(files)} fichiers"
        self.footer.label(what + (f" ({ui.size(total)})" if total else "") if files else "Choisissez un fichier",
                          bool(files))

    def download(self) -> None:
        self.app.start(Download(self.app, catalog.as_collection(self.mod, self.selection()), self.footer.folder,
                                to_vortex=self.footer.to_vortex.get()))


def file_size(f: dict) -> int:
    return int(f["sizeInBytes"] or (f["size"] or 0) * 1024)


class CollectionPage(Page):
    """A collection, from its collection.json or from its link."""

    def __init__(self, app, source: str | catalog.Link) -> None:
        super().__init__(app)
        self.load(lambda: self.fetch(source), self.fill)

    def fetch(self, source: str | catalog.Link) -> tuple[str, dict, str, bool, str]:  # in the background
        path = source if isinstance(source, str) else self.find(source)
        collection = dm.load_collection(path)
        domain = collection["info"]["domainName"]
        try:
            game = catalog.find_game(self.app.web, domain)["name"]
        except Exception:  # only a nicer name
            game = domain
        return path, collection, *self.app.place(domain, game), game

    def find(self, link: catalog.Link) -> str:
        """Path of the collection.json of a link, preferably Vortex's: it has the MD5s."""
        mine = {c["revision"]: c["path"] for c in vortex.find_collections() if c["slug"] == link.id}
        if link.part in mine:
            return mine[link.part]
        collection = fetch_collection.fetch_collection(link.id, link.part, link.domain)
        revision = collection["info"]["revision"]
        if revision in mine:
            return mine[revision]
        os.makedirs("collections", exist_ok=True)
        path = os.path.abspath(os.path.join("collections", f"{link.id}-{revision}.json"))
        with open(path, "w", encoding="utf-8") as f:
            json.dump(collection, f, indent=2, ensure_ascii=False)
        return path

    def problem(self, error: Exception) -> str:
        if isinstance(error, OSError) and not isinstance(error, nexus.requests.RequestException):
            return "Ce fichier est introuvable ou illisible."
        if isinstance(error, (KeyError, TypeError, ValueError)):
            return "Ce fichier n'est pas une collection Vortex."
        if isinstance(error, nexus.NotFound) or "not found" in str(error):
            return "Cette collection n'existe pas, ou elle n'est plus publiée."
        return super().problem(error)

    def fill(self, result: tuple[str, dict, str, bool, str]) -> None:
        self.path, self.collection, folder, _, game = result
        info, mods = self.collection["info"], self.collection["mods"]
        info.setdefault("gameName", game)
        self.mods = [m for m in mods if dm.fetchable(m)]
        self.heading(info["name"])
        details = [f"par {info['author']}"] if info.get("author") else []
        details += [f"révision {info['revision']}"] if info.get("revision") else []
        self.note(" · ".join([*details, game]))
        optional = sum(1 for m in mods if m.get("optional"))
        self.note(ui.plural(len(mods), "mod") + (f" dont {ui.plural(optional, 'optionnel')}" if optional else "")
                  + f" · {ui.size(sum(map(dm.size_of, mods)))}")
        self.skip = tk.BooleanVar(value=False)
        if optional:
            ttk.Checkbutton(self.body, text="Laisser de côté les mods optionnels", variable=self.skip,
                            command=self.refresh_button).pack(anchor="w")
        self.check_button = self.link("Vérifier ce qui est déjà téléchargé", self.check)
        self.checked = self.note("")
        self.checked.pack_forget()
        if len(self.mods) < len(mods):
            self.show_others([m for m in mods if not dm.fetchable(m)])
        self.section("Mods de la collection")
        self.list = ttk.Frame(self.body)
        self.list.pack(fill="x")
        self.list.columnconfigure(0, weight=1)
        self.show_mods(0)
        Footer(self, info, folder, lambda f: vortex.takes_collection(self.path, f, info["domainName"]), self.download)
        self.refresh_button()

    def show_others(self, mods: list[dict]) -> None:
        self.section("Ce que l'application ne télécharge pas")
        rows = []
        for m in mods:
            url = dm.mod_url(m)
            if m["source"]["type"] == "bundle":
                about = "inclus dans la collection, Vortex l'installe avec elle"
            else:
                about = f"à prendre sur {urlparse(url).netloc.removeprefix('www.')}" if url else (
                    "à prendre à la main : voyez la page de la collection")
            rows.append((m["name"], (lambda url=url: self.app.browse(url)) if url else None,
                         about + (" · optionnel" if m.get("optional") else "")))
        self.table(rows)

    def show_mods(self, start: int) -> None:
        mods = self.mods
        for row, m in enumerate(mods[start:start + MODS_BATCH], start):
            source = m["source"]
            name = ttk.Button(self.list, text=shorten(m["name"], 80), style="Item.Link.TButton")
            name.grid(row=row, column=0, sticky="w")
            if source.get("modId"):
                name.configure(command=lambda m=m, s=source: self.app.open_mod(m["domainName"], s["modId"], s["fileId"]))
            elif source.get("url"):
                name.configure(command=lambda s=source: self.app.browse(s["url"]))
            else:
                name.state(["disabled"])
            ttk.Label(self.list, text="optionnel" if m.get("optional") else "", style="Muted.TLabel").grid(row=row, column=1)
            ttk.Label(self.list, text=ui.size(dm.size_of(m)) if dm.size_of(m) else "", style="Muted.TLabel").grid(
                row=row, column=2, sticky="e", padx=(self.px(14), self.px(6)))
        left = len(mods) - start - MODS_BATCH
        if left > 0:
            more = ttk.Button(self.list, text=f"Afficher la suite ({left})", style="Link.TButton",
                              command=lambda: (more.destroy(), self.show_mods(start + MODS_BATCH)))
            more.grid(row=start + MODS_BATCH, column=0, sticky="w")

    def refresh_button(self) -> None:
        mods = [m for m in self.mods if not (self.skip.get() and m.get("optional"))]
        self.footer.label(f"Télécharger {ui.plural(len(mods), 'mod')} ({ui.size(sum(map(dm.size_of, mods)))})" if mods else
                          "Rien à télécharger", bool(mods))

    def tell(self, text: str, colour: str = "Muted") -> None:
        self.checked.configure(text=text, style=f"{colour}.TLabel")
        self.checked.pack(fill="x", after=self.check_button)

    def check(self) -> None:
        folder, skip = self.footer.folder, self.skip.get()
        self.check_button.state(["disabled"])
        self.tell("Recherche dans le dossier… La première fois, cela peut prendre quelques minutes.")

        def work() -> dm.Job:
            job = dm.Job(self.collection, folder, skip, self.gone)
            job.finish()
            return job

        def show(job: dm.Job) -> None:
            self.check_button.state(["!disabled"])
            left = [f"{len(job.todo)} à télécharger ({ui.size(job.total)})"] if job.todo else []
            left += [f"{len(job.manual)} à prendre à la main"] if job.manual else []
            self.tell(", ".join([f"{ui.plural(job.have, 'fichier')} déjà là", *left]) + "." if left else
                      "Tout est déjà dans le dossier.", "Muted" if left else "Ok")

        def failed(error: Exception) -> None:
            self.check_button.state(["!disabled"])
            self.tell(f"Vérification impossible : {error}", "Warn")

        if os.path.isdir(folder):
            self.app.run(self, work, show, failed)
        else:
            self.check_button.state(["!disabled"])
            self.tell("Rien n'est encore téléchargé : ce dossier n'existe pas.")

    def download(self) -> None:
        self.app.start(Download(self.app, self.collection, self.footer.folder, self.skip.get(), self.path,
                                self.footer.to_vortex.get()))
