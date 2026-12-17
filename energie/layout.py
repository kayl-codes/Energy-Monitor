# Copyright (c) 2026 kayl-codes. Alle Rechte vorbehalten, siehe LICENSE.
"""Versionsordner: eine Installation im alten Aufbau nach `releases/<version>/` übernehmen.

Die Dateien werden kopiert, nicht verschoben: Ein Abbruch lässt die laufende Installation, wie
sie war. `app.py` im Installationsordner gibt danach an den Starter (`run.py`) ab. Entwurf:
`docs/VERSIONSORDNER.md`.
"""

import filecmp
import json
import logging
import os
import shutil
import stat
import tempfile

import run as starter

from .about import VERSION

LOG = logging.getLogger("energie")

STATE_DIR = ".update"  # Download und Zwischenordner
PACKAGE_DIR = "energie"
STARTER_FILE = "run.py"
# Was zum Programm gehört. Alles andere im Installationsordner (Daten, venv) bleibt, wo es ist.
PROGRAM_NAMES = (
    starter.APP_NAME,
    PACKAGE_DIR,
    "static",
    "tests",
    "docs",
    "README.md",
    "CHANGELOG.md",
    "LICENSE",
    "ruff.toml",
    "config.example.json",
    "energie.service",
    STARTER_FILE,
)
# Stände des bisherigen Updaters in `.update/`; sie haben im neuen Aufbau keine Bedeutung
OLD_SWAP_PLAN = "swap.json"
OLD_STATE_NAMES = ("pending.json", "failed.json", OLD_SWAP_PLAN)
OLD_UNFINISHED_SWAP = ("swapping", "restoring")
# in `state.json`: zuletzt aus dem Installationsordner übernommene Version
ADOPTED_KEY = "adopted"


def _raise(error):
    raise error


def flush_to_disk(tree):
    """Vor dem Umbenennen: Die Dateien einer Fassung liegen auf der Platte, bevor etwas auf sie zeigt."""
    mode = (
        "rb" if starter.POSIX else "rb+"
    )  # Windows sichert nur über ein Schreib-Handle
    # ohne `onerror` übergeht os.walk einen Ordner, der sich nicht lesen lässt
    for folder, _dirs, files in os.walk(tree, onerror=_raise):
        for name in files:
            with open(os.path.join(folder, name), mode) as fh:
                os.fsync(fh.fileno())
        starter.sync_directory(folder)


def _make_folders_writable(tree):
    for folder, _dirs, _files in os.walk(tree, onerror=_raise):
        os.chmod(folder, os.stat(folder).st_mode | stat.S_IWUSR)


def is_release_folder(folder):
    """Ist `folder` eine Fassung, also `releases/<version>`?

    Der Ordner darüber reicht nicht: Auch ein Installationsordner kann unter `releases/` liegen.
    """
    parent, name = os.path.split(folder)
    if os.path.basename(parent) != starter.RELEASES_NAME:
        return False
    return starter.version_key(name) is not None


def is_checkout(folder):
    """Ein Git-Checkout wird nie umgestellt (in einem Worktree ist `.git` eine Datei)."""
    return os.path.exists(os.path.join(folder, ".git"))


def release_folder(root, name):
    return os.path.join(root, starter.RELEASES_NAME, name)


def _old_swap_unfinished(root):
    """Hat der bisherige Updater einen Dateitausch halb liegen gelassen? Unlesbar gilt als ja."""
    try:
        with open(os.path.join(root, STATE_DIR, OLD_SWAP_PLAN), encoding="utf-8") as fh:
            plan = json.load(fh)
    except FileNotFoundError:
        return False
    except (ValueError, RecursionError):
        return True
    return not isinstance(plan, dict) or plan.get("state") in OLD_UNFINISHED_SWAP


def _newer_by_hand(root, state):
    """Wurde das Programm im Installationsordner von Hand auf eine neuere Fassung gebracht?

    Ein Ordner `releases/<VERSION>` allein sagt nichts: Er bleibt auch nach einem Abbruch vor dem
    Schreiben von `state.json` liegen. Übernommen ist erst, was dort unter `adopted` steht.
    """
    current = starter.version_key(state.get("current"))
    mine = starter.version_key(VERSION)
    return bool(
        current
        and mine > current
        and state.get(ADOPTED_KEY) != VERSION
        and VERSION not in starter.failed_releases(state)
    )


def _needed(root):
    """(Kopieren?, Stand aus `state.json`)."""
    state = starter.read_state(root)
    if starter.active_release(root, state) is None:
        return True, state
    return _newer_by_hand(root, state), state


def copy_program(root, name):
    """Programm aus `root` als Fassung `name` ablegen; erst vollständig, dann umbenennen."""
    target = release_folder(root, name)
    work_dir = os.path.join(root, STATE_DIR)
    os.makedirs(work_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="adopt-", dir=work_dir)
    try:
        tree = os.path.join(work, name)
        os.mkdir(tree)
        for entry in PROGRAM_NAMES:
            source = os.path.join(root, entry)
            if os.path.isdir(source):
                shutil.copytree(
                    source,
                    os.path.join(tree, entry),
                    ignore=shutil.ignore_patterns("__pycache__"),
                    copy_function=shutil.copyfile,  # ohne Schreibschutz der Vorlage
                )
            elif os.path.isfile(source):
                shutil.copyfile(source, os.path.join(tree, entry))
        _make_folders_writable(tree)  # copytree übernimmt deren Schreibschutz
        os.makedirs(os.path.dirname(target), exist_ok=True)
        flush_to_disk(tree)
        if os.path.lexists(target):  # Rest eines Abbruchs
            shutil.rmtree(target)
        os.rename(tree, target)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def adopt(root):
    """Das Programm in `root` als Fassung übernehmen, wenn keine neuere dort liegt.

    True, wenn eine Fassung angelegt wurde. Ein Fehler steht im Log und lässt alles, wie es war:
    Das Programm läuft dann weiter aus dem Installationsordner.
    """
    complete = os.path.isfile(os.path.join(root, STARTER_FILE)) and os.path.isdir(
        os.path.join(root, PACKAGE_DIR)
    )
    if not complete or starter.version_key(VERSION) is None:
        return False
    try:
        needed, state = _needed(root)
        if not needed:
            return False
        if _old_swap_unfinished(root):
            LOG.error(
                "Ein früheres Update ist halb eingespielt (%s): keine Umstellung auf Versionsordner",
                os.path.join(STATE_DIR, OLD_SWAP_PLAN),
            )
            return False
        previous = state.get("current")
        copy_program(root, VERSION)
        adopted = {**state, "current": VERSION, "previous": None, ADOPTED_KEY: VERSION}
        adopted.pop("pending", None)
        if starter.complete(root, previous) and previous != VERSION:
            # von Hand eingespielt: überwacht starten, mit Rückfall auf die bisherige
            adopted.update(previous=previous, pending={"attempts": 0})
        if not starter.write_state(root, adopted):
            return False
    except OSError:
        LOG.exception("Umstellung auf Versionsordner nicht möglich")
        return False
    remove_old_state(root)
    LOG.info("Fassung %s liegt jetzt unter %s", VERSION, release_folder(root, VERSION))
    return True


def remove_old_state(root):
    for name in OLD_STATE_NAMES:
        try:
            os.remove(os.path.join(root, STATE_DIR, name))
        except FileNotFoundError:
            continue
        except OSError as exc:
            LOG.warning("Alter Update-Stand bleibt liegen: %s", exc)


def refresh_starter(root, name):
    """`run.py` im Installationsordner auf den Stand der bestätigten Fassung bringen.

    In einem Schritt (`os.replace`); wirksam beim nächsten Start des Starters. OSError an den
    Aufrufer.
    """
    source = os.path.join(release_folder(root, name), STARTER_FILE)
    target = os.path.join(root, STARTER_FILE)
    if not os.path.isfile(source):
        return
    if os.path.isfile(target) and filecmp.cmp(source, target, shallow=False):
        return
    temp = f"{target}.tmp"
    shutil.copyfile(source, temp)
    with open(
        temp, "rb+"
    ) as fh:  # sonst kann ein Stromausfall einen leeren Starter hinterlassen
        os.fsync(fh.fileno())
    shutil.copystat(source, temp)
    os.replace(temp, target)
    starter.sync_directory(root)
    LOG.info("Starter auf den Stand von %s gebracht", name)
