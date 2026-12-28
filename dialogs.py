"""Dialogs of the graphical interface: choice of a game, Nexus account, settings."""
from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import filedialog, ttk

import catalog
import login
import nexus
import ui

COOKIE_HELP = (
    "1. Dans votre navigateur, connecté à Nexus Mods, ouvrez nexusmods.com et appuyez sur F12.\n"
    "2. Onglet « Network » (Réseau), puis F5 pour recharger la page.\n"
    "3. Cliquez sur la première requête, puis Headers → Request Headers.\n"
    "4. Clic droit sur la ligne « cookie » → Copy value, puis collez ci-dessous.\n"
    "Un « Copy as cURL » complet ou un export cookies.txt fonctionnent aussi."
)
TERMS = ("Avec un compte gratuit, automatiser les téléchargements va à l'encontre des conditions d'utilisation "
         "de Nexus Mods : c'est votre compte qui est exposé.")


class GameDialog(ui.Dialog):
    """Pick the game that searches are about, or all of them."""

    popular: list[dict] = []  # kept for the next time it opens

    def __init__(self, app) -> None:
        super().__init__(app, app.theme, "Choisir un jeu")
        px = app.theme.px
        self.query, self.games, self._due = tk.StringVar(), [], None
        entry = ttk.Entry(self.body, textvariable=self.query, width=46)
        entry.pack(fill="x")
        ui.Hint(entry, self.query, "Nom du jeu", app.theme)
        ui.edit_menu(entry)
        frame = ttk.Frame(self.body)
        frame.pack(fill="both", expand=True, pady=(px(10), 0))
        self.list = tk.Listbox(frame, height=14, activestyle="none", exportselection=False)
        self.list.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(frame, orient="vertical", command=self.list.yview)
        bar.pack(side="right", fill="y", padx=(px(4), 0))
        self.list["yscrollcommand"] = bar.set
        self.status = self.text("", "Muted.TLabel", pady=(px(8), 0))
        self.list.bind("<ButtonRelease-1>", lambda e: self.choose())
        for widget in (entry, self.list):
            widget.bind("<Return>", lambda e: self.choose())
        entry.bind("<Down>", lambda e: self._move(1))
        entry.bind("<Up>", lambda e: self._move(-1))
        self.query.trace_add("write", lambda *_: self._typed())
        self.fill(self.popular)
        self.look_up()
        self.show()
        entry.focus_set()

    def _typed(self) -> None:
        if self._due:
            self.after_cancel(self._due)
        self._due = self.after(250, self.look_up)

    def _move(self, step: int) -> str:
        now = (self.list.curselection() or (0,))[0]
        self.list.selection_clear(0, "end")
        self.list.selection_set(min(max(now + step, 0), self.list.size() - 1))
        self.list.see(self.list.curselection())
        return "break"

    def look_up(self) -> None:
        text = self.query.get().strip()
        self.status["text"] = "" if self.games else "Chargement…"

        def ready(games: list[dict]) -> None:
            if len(text) < 2:
                GameDialog.popular = games
            if text == self.query.get().strip():  # nothing typed in the meantime
                self.status["text"] = "" if games else "Aucun jeu de ce nom sur Nexus Mods."
                self.fill(games)

        self.app.run(self, lambda: catalog.games(self.app.web, text), ready, lambda e: self.status.configure(
            text="Nexus Mods est injoignable. Vérifiez votre connexion Internet."))

    def fill(self, games: list[dict]) -> None:
        everything = [] if len(self.query.get().strip()) > 1 and games else [None]
        self.games = everything + games
        self.list.delete(0, "end")
        for game in self.games:
            self.list.insert("end", f"  {game['name']}  ·  {ui.plural(game['modCount'], 'mod')}" if game else "  Tous les jeux")
        self.list.selection_set(0)

    def choose(self) -> None:
        if picked := self.list.curselection():
            game = self.games[picked[0]]
            self.close()
            self.app.set_game(game and {"name": game["name"], "domainName": game["domainName"]})


class AccountDialog(ui.Dialog):
    """Sign in to Nexus Mods, or out; calls then() once signed in."""

    def __init__(self, app, then=None) -> None:
        super().__init__(app, app.theme, "Compte Nexus Mods")
        self.then, self.stop = then, threading.Event()
        if app.account == "in" and not then:
            self.signed_in_view()
        else:
            self.sign_in_view()
        self.show()

    def close(self) -> None:
        self.stop.set()  # closes the browser window it opened
        super().close()

    def _start_over(self) -> None:
        for child in self.body.winfo_children():
            child.destroy()

    def signed_in_view(self) -> None:
        self.text("Vous êtes connecté à Nexus Mods.")
        self.text("Se déconnecter efface la session de cet ordinateur ; il faudra vous reconnecter pour télécharger.",
                  "Muted.TLabel", pady=(self.theme.px(6), 0))
        self.buttons(("Fermer", "Accent", self.close), ("Se déconnecter", "Plain", self.sign_out))

    def sign_in_view(self, problem: str = "") -> None:
        self._start_over()
        px = self.theme.px
        if self.app.account == "expired":
            self.text("Votre session Nexus a expiré.", "Warn.TLabel", pady=(0, px(8)))
        self.text("Nexus Mods ne donne ses fichiers qu'aux personnes connectées. Une fenêtre de navigateur va s'ouvrir "
                  "sur sa page de connexion officielle : cette application ne voit pas votre mot de passe.")
        self.text(TERMS, "Muted.TLabel", pady=(px(10), 0))
        if problem:
            self.text(problem, "Error.TLabel", pady=(px(10), 0))
        ttk.Button(self.body, text="Coller mes cookies à la place", style="Link.TButton",
                   command=self.cookies_view).pack(anchor="w", pady=(px(10), 0))
        self.buttons(("Se connecter", "Accent", self.sign_in), ("Annuler", "Plain", self.close))[0].focus_set()

    def sign_in(self) -> None:
        self._start_over()
        self.stop = threading.Event()
        self.text("Connectez-vous dans la fenêtre du navigateur. Elle se fermera toute seule.")
        self.buttons(("Annuler", "Plain", self.close))
        self.app.run(self, lambda: login.sign_in(self.stop), self.finished, lambda error: self.sign_in_view(
            "La fenêtre de connexion ne s'est pas ouverte. Fermez-la si elle est déjà ouverte, puis réessayez, "
            "ou collez vos cookies."))

    def finished(self, cookies: dict[str, str] | None) -> None:
        if cookies:
            self.accept(cookies)
        else:
            self.sign_in_view("La fenêtre a été fermée avant la fin de la connexion.")

    def accept(self, cookies: dict[str, str]) -> None:
        self.close()
        self.app.signed_in(cookies)
        self.app.lift()
        if self.then:
            self.then()

    def cookies_view(self) -> None:
        self._start_over()
        px = self.theme.px
        self.text(COOKIE_HELP, width=560)
        field = tk.Text(self.body, width=70, height=8, wrap="char", padx=px(8), pady=px(8))
        field.pack(fill="both", expand=True, pady=(px(10), 0))
        ui.edit_menu(field)
        problem = self.text("", "Error.TLabel", pady=(px(6), 0))

        def save() -> None:
            cookies = nexus.parse_cookies(field.get("1.0", "end").strip())
            if "nexusmods_session" in cookies:
                self.accept(cookies)
            elif cookies:
                problem["text"] = "Il manque le cookie « nexusmods_session » : copiez la ligne « cookie » entière, en étant connecté."
            else:
                problem["text"] = "Aucun cookie reconnu dans ce texte."

        self.buttons(("Enregistrer", "Accent", save), ("Retour", "Plain", self.sign_in_view))
        field.focus_set()

    def sign_out(self) -> None:
        self.close()
        self.app.sign_out()


class SettingsDialog(ui.Dialog):
    """Settings, applied as they change."""

    def __init__(self, app) -> None:
        super().__init__(app, app.theme, "Réglages")
        px = app.theme.px
        self.body.columnconfigure(1, weight=1, minsize=px(380))
        ttk.Label(self.body, text="Téléchargements simultanés").grid(row=0, column=0, sticky="w")
        steps = ttk.Frame(self.body)
        steps.grid(row=0, column=1, sticky="w", padx=(px(16), 0))
        ttk.Button(steps, text="−", style="Quiet.TButton", command=lambda: self.change_workers(-1)).pack(side="left")
        self.workers = ttk.Label(steps, text=str(app.settings["workers"]), style="Bold.TLabel", width=3, anchor="center")
        self.workers.pack(side="left")
        ttk.Button(steps, text="+", style="Quiet.TButton", command=lambda: self.change_workers(1)).pack(side="left")

        ttk.Label(self.body, text="Dossier des jeux sans Vortex").grid(row=1, column=0, sticky="w", pady=px(12))
        where = ttk.Frame(self.body)
        where.grid(row=1, column=1, sticky="ew", padx=(px(16), 0))
        where.columnconfigure(0, weight=1)
        self.folder = ui.Elided(where, app.base_folder())
        self.folder.grid(row=0, column=0, sticky="ew")
        ttk.Button(where, text="Changer…", style="Link.TButton", command=self.browse).grid(row=0, column=1)

        self.adult = tk.BooleanVar(value=app.settings["adult"])
        ttk.Checkbutton(self.body, text="Afficher les mods pour adultes (images floutées)", variable=self.adult,
                        command=lambda: app.set_adult(self.adult.get())).grid(row=2, column=0, columnspan=2, sticky="w")
        ttk.Button(self.body, text="Fermer", style="Accent.TButton", command=self.close).grid(
            row=3, column=1, sticky="e", pady=(px(18), 0))
        self.show()

    def change_workers(self, step: int) -> None:
        workers = min(max(self.app.settings["workers"] + step, 1), 8)
        self.workers["text"] = str(workers)
        self.app.pool.resize(workers)
        self.app.remember(workers=workers)

    def browse(self) -> None:
        path = filedialog.askdirectory(parent=self, title="Dossier de téléchargement",
                                       initialdir=self.app.base_folder() if os.path.isdir(self.app.base_folder()) else None)
        if path:
            self.app.remember(base_folder=os.path.normpath(path))
            self.folder.show(self.app.base_folder())
