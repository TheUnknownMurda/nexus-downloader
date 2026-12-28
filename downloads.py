"""Downloads of the graphical interface: what each one is up to, and the panel that lists them."""
from __future__ import annotations

import os
import shutil
import threading
import time
from collections import deque
from tkinter import ttk

import download_mods as dm
import nexus
import ui
import vortex

VISIBLE_ROWS = 3  # the panel scrolls beyond that
RATE_WINDOW = 10  # seconds the speed is averaged over
# After signing in, how long a refusal can't be blamed on an expired session.
FRESH_SESSION = 600
INSTALL_RESULTS = {
    "success": ("Installé dans Vortex.", "Ok"),
    "canceled": ("Installation annulée dans Vortex. Le fichier reste dans le dossier.", "Warn"),
    "failed": ("Vortex n'a pas réussi à installer ce mod. Le fichier reste dans le dossier.", "Error"),
    "": ("Vortex a reçu le fichier : voyez son onglet Downloads.", "Muted"),
}
COLLECTION_RESULTS = {
    "success": ("Collection ajoutée. Dans Vortex, cliquez sur « Install Now » : il reprendra les fichiers déjà là.", "Ok"),
    "present": ("Cette collection est déjà dans Vortex. S'il lui manque des mods, cliquez sur « Resume » dans "
                "l'onglet Collections.", "Ok"),
    "canceled": ("Ajout annulé dans Vortex. Les fichiers restent dans le dossier.", "Warn"),
    "failed": ("Vortex n'a pas réussi à ajouter la collection : voyez pourquoi dans sa fenêtre.", "Error"),
    "": ("Vortex n'a pas encore ajouté la collection : voyez ce qu'il demande dans sa fenêtre.", "Warn"),
}


def explain(error: object) -> str:
    """Plain-French reading of the (English, technical) error messages."""
    known = {3: "ce dossier est introuvable, son disque est peut-être débranché", 5: "Windows interdit l'accès à ce dossier"}
    if french := known.get(getattr(error, "winerror", None)):
        return french
    text = str(error)
    for needle, french in (
        ("No space left", "il n'y a plus de place sur le disque"),
        ("corrupt download", "fichier corrompu (empreinte ou taille différente)"),
        ("incomplete download", "téléchargement incomplet"),
        ("withdrawn from Nexus", "fichier retiré de Nexus"),
        ("GenerateDownloadUrl", "Nexus a refusé le lien de téléchargement"),
        ("timed out", "le serveur ne répond pas"),
        ("onnection", "connexion interrompue"),
        ("Max retries", "le serveur est injoignable"),
    ):
        if needle in text:
            return french
    return text


class Download:
    """Files of a mod, or a whole collection, on their way to a folder.

    `state` is "checking" or "running" while its thread is at work, then "paused", "done", "failed"
    or "refused" (signed out). The thread only touches plain attributes, which the window reads.
    """

    def __init__(self, app, collection: dict, dest: str, skip_optional: bool = False,
                 path: str | None = None, to_vortex: bool = False) -> None:
        self.app, self.collection, self.dest = app, collection, dest
        self.skip_optional, self.path, self.to_vortex = skip_optional, path, to_vortex
        self.mods = [m for m in collection["mods"] if not (skip_optional and m.get("optional"))]
        self.state, self.text, self.colour = "paused", "En pause.", "Muted"
        self.thread: threading.Thread | None = None
        self.cancelled = self.installing = self.installable = self.for_vortex = False
        self.missing: list[dict] = []
        self._stop = threading.Event()
        self._job: dm.Job | None = None
        self._got: dict[int, int] = {}  # id(mod) -> bytes received
        self._trouble: dict[int, str] = {}  # id(mod) -> why it is waiting for another try
        self._samples: deque[tuple[float, int]] = deque()

    @property
    def title(self) -> str:
        name = self.collection["info"]["name"]
        return name if self.path or len(self.mods) == 1 else f"{name} ({len(self.mods)} fichiers)"

    def same_as(self, other: Download) -> bool:
        def key(d: Download):
            return os.path.normcase(os.path.abspath(d.dest)), {dm.file_key(m) for m in d.mods}
        return key(self) == key(other)

    # ---- running ------------------------------------------------------------------------

    def start(self) -> None:
        """Begin, or resume, in a thread of its own."""
        if self.thread:
            return
        self._stop, self._job, self.state = threading.Event(), None, "checking"
        self.installable = self.for_vortex = False
        self._samples.clear()
        self._trouble.clear()
        self.thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self.thread.start()

    def pause(self) -> None:
        self._stop.set()

    def cancel(self) -> None:
        """Stop for good and drop the unfinished files; the panel removes it once that is done."""
        self.cancelled = True
        if self.thread:
            self._stop.set()
        else:
            dm.discard(self.mods, self.dest)

    def partial(self) -> int:
        return sum(dm.partial_size(m, self.dest) for m in self.mods)

    def _run(self, stop: threading.Event) -> None:  # worker thread
        try:
            job = dm.Job(self.collection, self.dest, self.skip_optional, stop)
            if job.todo and not stop.is_set():
                self._got = {id(m): dm.partial_size(m, self.dest) for m in job.todo}
                needed, room = job.total - sum(self._got.values()), shutil.disk_usage(self.dest).free
                if needed > room:
                    raise OSError(f"pas assez de place : il faut {ui.size(needed)}, il reste {ui.size(room)}")
                self._job, self.state = job, "running"
                session, get_link = self.app.connect()
                job.download(session, get_link, self.app.pool, self._event, priority=1 if self.path else 0)
            missing = job.finish()
        except Exception as e:
            self.app.post(self.app, self._ended, None, [], e)
        else:
            self.app.post(self.app, self._ended, job, missing, None)

    def _event(self, kind: str, mod: dict | None, **info) -> None:  # worker threads
        if kind == "progress":
            self._got[id(mod)] = info["got"]
            self._trouble.pop(id(mod), None)
        elif kind == "done":
            self._got[id(mod)] = dm.size_of(mod) or self._got[id(mod)]
        elif kind == "retry":
            self._trouble[id(mod)] = explain(info["error"])

    def _ended(self, job: dm.Job | None, missing: list[dict], error: Exception | None) -> None:
        self.thread, self._job, self.missing = None, job, missing
        if self.cancelled:
            dm.discard(self.mods, self.dest)
        else:
            self._conclude(job, missing, error)
        self.app.save_downloads()

    def _conclude(self, job: dm.Job | None, missing: list[dict], error: Exception | str | None) -> None:
        manual = len(job.manual) if job else 0
        failed = len(missing) - manual
        gave_up = job.tally.gave_up if job else "refused" if isinstance(error, nexus.Refused) else ""
        if gave_up == "refused" and time.monotonic() - self.app.signed_in_at < FRESH_SESSION:
            gave_up, error = "", "Nexus refuse de donner ce fichier alors que vous êtes connecté"
        if gave_up == "refused":
            self._result("refused", "Votre session Nexus a expiré. Reconnectez-vous pour continuer.", "Warn")
            self.app.session_expired()
        elif error:
            self._result("failed", f"Échec : {explain(error)}.", "Error")
        elif failed and self._stop.is_set() and not gave_up:
            rest = sum(map(dm.size_of, missing)) - self.partial()
            self._result("paused", "En pause." + (f" Il reste {ui.size(rest)} à télécharger." if rest > 0 else ""))
        elif failed:
            why = next((explain(r) for r in job.reasons.values()), "téléchargement interrompu")
            self._result("failed", f"Échec : {why}." if len(self.mods) == 1 else
                         f"{ui.plural(failed, 'fichier')} sur {job.expected} en échec : {why}.", "Error")
            # A mod withdrawn from Nexus must not keep Vortex from the rest of the collection.
            self.installable = bool(self.path and job.files) and self._can_install()
        else:
            self._done(job, manual)

    def _result(self, state: str, text: str, colour: str = "Muted") -> None:
        self.state, self.text, self.colour = state, text, colour

    def _done(self, job: dm.Job, manual: int) -> None:
        names = [os.path.basename(path) for path in job.files.values()]
        text = "Terminé" if job.todo else "Déjà dans le dossier"
        text += f" : {names[0]}" if len(names) == 1 else f" : {ui.plural(len(names), 'fichier')}."
        self.for_vortex, self.installable = bool(self.path and job.for_vortex), self._can_install()
        if self.for_vortex:
            text += (" Vortex peut installer la collection sans rien retélécharger." if self.installable else
                     " Dans Vortex, installez la collection : rien ne sera retéléchargé.")
        if manual:  # Vortex opens their pages itself while it installs the collection
            text += (f" Il vous guidera pour {ui.plural(manual, 'mod')} hors de Nexus." if self.for_vortex else
                     f" {ui.plural(manual, 'mod')} à prendre à la main, hors de Nexus.")
        self._result("done", text, "Warn" if manual else "Ok")
        if self.to_vortex and self.installable:
            self.install()

    # ---- Vortex -------------------------------------------------------------------------

    def _can_install(self) -> bool:
        domain = self.collection["info"]["domainName"]
        if self.path:
            return vortex.takes_collection(self.path, self.dest, domain)
        return bool(self._archives()) and vortex.manages(domain)

    def _archives(self) -> list[str]:
        paths = (self._job.files.get(id(m), "") for m in self.mods)
        return [p for p in paths if os.path.splitext(p)[1].lower() in nexus.ARCHIVE_EXTS]

    def install(self) -> None:
        self.installing = True
        domain, archives, closing = self.collection["info"]["domainName"], self._archives(), self.app.closing

        def work() -> str:
            if self.path:
                return vortex.install_collection(*vortex.collection_id(self.path), domain, closing)
            outcomes = [vortex.install(path, domain, closing) for path in archives]
            return next((o for o in ("failed", "canceled", "") if o in outcomes), "success")

        self._result(self.state, "Vortex s'ouvre pour ajouter la collection. S'il vous demande de vous connecter, "
                                 "faites-le dans sa fenêtre." if self.path else
                     "Vortex s'ouvre pour installer le mod. S'il pose des questions, répondez dans sa fenêtre.")
        self.app.run(self.app, work, self._installed, self._not_installed)

    def _installed(self, outcome: str) -> None:
        self.installing, self.installable = False, outcome not in ("success", "present")
        results = COLLECTION_RESULTS if self.path else INSTALL_RESULTS
        self._result(self.state, *results.get(outcome, results[""]))

    def _not_installed(self, error: Exception) -> None:
        self.installing = False
        if isinstance(error, vortex.OtherGame):
            game = self.collection["info"].get("gameName") or "le bon"
            text = f"Vortex est ouvert sur un autre jeu. Passez-y sur {game} (onglet Games), puis réessayez ici."
        elif isinstance(error, FileNotFoundError):
            text = "Vortex ou le fichier est introuvable."
        elif self.path:
            text = "Vortex n'a pas répondu. Les fichiers restent dans le dossier : réessayez quand il sera ouvert."
        else:
            text = "Vortex n'a pas pris le fichier. Il reste dans le dossier : installez-le depuis Vortex, onglet Mods."
        self._result(self.state, text, "Warn")

    # ---- what its row shows -------------------------------------------------------------

    def status(self) -> tuple[str, str, float | None]:
        """(text, colour, progress from 0 to 1 or None)."""
        if not self.thread:
            return self.text, self.colour, None
        got, total = sum(self._got.values()), self._job.total if self._job else 0
        progress = min(got / total, 1) if total else 0
        if self.cancelled or self._stop.is_set() and not (self._job and self._job.tally.gave_up):
            return "Annulation…" if self.cancelled else "Mise en pause…", "Muted", progress
        if self.state == "checking" or not self._job:
            return "Recherche des fichiers déjà présents…", "Muted", progress
        rate = self._rate(got)
        if not rate:
            trouble = next(iter(list(self._trouble.values())), "")
            return f"Nouvel essai dans un instant : {trouble}." if trouble else "En attente…", "Muted", progress
        parts = [f"{ui.size(got)} sur {ui.size(total)}" if total else ui.size(got), f"{ui.size(rate)}/s"]
        if total > got:
            parts.append(f"reste {ui.duration((total - got) / rate)}")
        if len(self._job.todo) > 1:
            parts.insert(0, f"{len(self._job.files)} fichiers sur {self._job.expected}")
        return " · ".join(parts), "Muted", progress

    def _rate(self, got: int) -> float:
        """Bytes per second over the last few seconds."""
        now = time.monotonic()
        self._samples.append((now, got))
        while now - self._samples[0][0] > RATE_WINDOW:
            self._samples.popleft()
        since, before = self._samples[0]
        return max(got - before, 0) / (now - since) if now - since > 0.5 else 0

    def show_missing(self) -> None:
        self._job.write_report(self.missing)
        os.startfile(os.path.abspath(dm.MISSING_FILE))

    def saved(self) -> dict:
        """What it takes to list it again at the next start."""
        return {"collection": self.path or self.collection, "dest": self.dest, "skip_optional": self.skip_optional,
                "to_vortex": self.to_vortex}


class Row(ttk.Frame):
    """A download in the panel: title, status, progress, and what can be done about it."""

    def __init__(self, panel: Panel, download: Download) -> None:
        px = panel.app.theme.px
        super().__init__(panel.list.body, style="Card.TFrame", padding=(px(14), px(9), px(8), px(9)))
        self.panel, self.download = panel, download
        self.columnconfigure(0, weight=1)
        ui.Elided(self, download.title, style="Card.Bold.TLabel").grid(row=0, column=0, sticky="ew")
        self._status = ui.Wrapped(self, "", style="Card.Muted.TLabel")
        self._status.grid(row=1, column=0, sticky="ew")
        self._buttons = ttk.Frame(self, style="Inner.TFrame")
        self._buttons.grid(row=0, column=1, rowspan=2, padx=(px(12), 0))
        self._bar = ttk.Progressbar(self, maximum=1)
        self._shown: list[str] = []
        self.refresh()

    def refresh(self) -> None:
        text, colour, progress = self.download.status()
        style = f"Card.{colour}.TLabel"
        if (self._status["text"], str(self._status["style"])) != (text, style):
            self._status.configure(text=text, style=style)
        if progress is None:
            self._bar.grid_remove()
        else:
            self._bar.configure(value=progress)
            self._bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(self.panel.app.theme.px(7), 0))
        actions = self._actions()
        labels = [label for label, _, _ in actions]
        if labels != self._shown:
            self._shown = labels
            for button in self._buttons.winfo_children():
                button.destroy()
            for label, look, action in actions:
                ttk.Button(self._buttons, text=label, style=f"{look}.TButton", command=action).pack(
                    side="left", padx=(self.panel.app.theme.px(6), 0))

    def _actions(self) -> list[tuple[str, str, object]]:
        d, app = self.download, self.panel.app
        close = ui.CLOSE, "Icon.Card.Quiet", lambda: self.panel.remove(self)
        if d.cancelled:
            return []
        if d.thread:
            return [("Pause", "Card.Plain", d.pause), close]
        if d.state == "paused":
            return [("Reprendre", "Card.Accent", lambda: app.start(d)), close]
        if d.state == "refused":
            return [("Se reconnecter", "Card.Accent", lambda: app.sign_in()), close]
        actions = []
        if d.installing:
            close = ()
        elif d.state == "failed":
            actions.append(("Réessayer", "Card.Accent", lambda: app.start(d)))
            if d.installable:
                actions.append(("Installer dans Vortex", "Card.Plain", d.install))
        elif d.installable:
            actions.append(("Installer dans Vortex", "Card.Accent", d.install))
        elif d.for_vortex:
            actions.append(("Ouvrir Vortex", "Card.Accent", self.panel.open_vortex))
        if len(d.missing) == 1 and (url := dm.mod_url(d.missing[0])):
            actions.append(("Voir sa page", "Card.Plain", lambda: app.browse(url)))
        elif d.missing:
            actions.append(("Voir la liste", "Card.Plain", d.show_missing))
        if d.state == "done":
            actions.append(("Ouvrir le dossier", "Card.Plain", lambda: app.show_folder(d.dest)))
        return actions + ([close] if close else [])


class Panel(ttk.Frame):
    """The list of downloads at the bottom of the window, newest first; hidden while it is empty."""

    def __init__(self, app, parent) -> None:
        super().__init__(parent)
        self.app, self.rows = app, []
        self.columnconfigure(0, weight=1)
        head = ttk.Frame(self)
        head.grid(row=0, column=0, sticky="ew", pady=(app.theme.px(10), app.theme.px(4)), padx=(0, app.theme.px(ui.GUTTER)))
        ttk.Label(head, text="Téléchargements", style="Bold.TLabel").pack(side="left")
        self._clear = ttk.Button(head, text="Effacer les terminés", style="Link.TButton", command=self.clear)
        self.list = ui.Scrollable(self, app.theme)
        self.list.grid(row=1, column=0, sticky="ew")
        self.list.body.bind("<Configure>", lambda e: self._fit(), add="+")

    def _fit(self) -> None:
        """Take the height of the rows, up to a few of them."""
        beyond = self.rows[VISIBLE_ROWS:]
        self.list.canvas.configure(height=beyond[0].winfo_y() if beyond else self.list.body.winfo_height())

    @property
    def downloading(self) -> bool:
        return any(row.download.thread for row in self.rows)

    @property
    def busy(self) -> bool:
        return self.downloading or any(row.download.installing for row in self.rows)

    def add(self, download: Download, start: bool = True) -> None:
        """List a download, or go back to the one already listed for the same files and folder."""
        row = next((r for r in self.rows if r.download.same_as(download)), None)
        if row and not row.download.cancelled:
            row.download.to_vortex = download.to_vortex
        else:
            row = Row(self, download)
            self.rows.insert(0, row)
            row.pack(fill="x", pady=(0, self.app.theme.px(6)), **({"before": self.rows[1]} if self.rows[1:] else {}))
        self.grid()
        if start and not row.download.installing:
            row.download.start()
        self.list.top()
        self.refresh()

    def remove(self, row: Row) -> None:
        d = row.download
        partial = d.partial() if d.state != "done" else 0
        if partial and not ui.ask(
                self.app, self.app.theme, "Annuler le téléchargement",
                f"Annuler « {d.title} » ? Les {ui.size(partial)} déjà reçus et incomplets seront supprimés."
                + (" Les fichiers terminés restent dans le dossier." if len(d.mods) > 1 else ""),
                "Annuler le téléchargement", "Continuer"):
            return
        if d.state != "done":
            d.cancel()
        else:
            d.cancelled = True
        self.refresh()

    def clear(self) -> None:
        for row in self.rows:
            if row.download.state == "done" and not row.download.installing:
                row.download.cancelled = True
        self.refresh()

    def refresh(self) -> None:
        """Bring the rows up to date; called several times a second."""
        for row in [r for r in self.rows if r.download.cancelled and not r.download.thread]:
            self.rows.remove(row)
            row.destroy()
        if not self.rows:
            self.grid_remove()
            return
        for row in self.rows:
            row.refresh()
        if any(r.download.state == "done" and not r.download.installing for r in self.rows):
            self._clear.pack(side="right")
        else:
            self._clear.pack_forget()

    def resume_refused(self) -> None:
        for row in self.rows:
            if row.download.state == "refused":
                row.download.start()

    def stop(self) -> None:
        for row in self.rows:
            row.download.pause()

    def saved(self) -> list[dict]:
        return [r.download.saved() for r in reversed(self.rows) if r.download.state != "done"]

    def open_vortex(self) -> None:
        self.app.run(self.app, vortex.show, lambda _: None, lambda e: self.app.tell("Vortex est introuvable."))
