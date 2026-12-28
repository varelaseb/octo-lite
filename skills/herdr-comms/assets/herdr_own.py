"""The processes a close ends, proven by what each one shows
(spec/domains/herdr-transport.spec.html#transport-close-own), for herdr-close:
one line each, its pid, what proves it, and its command. No command: not
executable, so the installer links it nowhere.

herdr_own.py TAG=ID ROOT... -- FOLDER...  those of the agents in tab or space ID,
                                          in the caller's Herdr session, their
                                          scratch folders FOLDER
herdr_own.py --leftovers ROOT...          those of agents no open pane holds;
                                          fails, printing none, when Herdr does
                                          not say which are open

Each scratch folder on the box is in a ROOT.
It reads the process table once, before it asks Herdr what is open, so an agent
started meanwhile never reads as closed."""

import json
import os
import re
import subprocess
import sys
from functools import cached_property, lru_cache
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import octo_handoffs  # noqa: E402


class Process:
    def __init__(self, pid, parent, cgroup):
        self.pid, self.parent = int(pid), int(parent)
        # The systemd unit it runs in, the innermost.
        self.unit = (re.findall(r"[^/]+\.(?:service|scope)(?=/|$)", cgroup) or [""])[-1]
        try:
            lines = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="surrogateescape").split("\0")
        except OSError:  # another user's, or gone
            lines = []
        self.env = dict(line.split("=", 1) for line in lines if "=" in line)
        self.tagged = "HERDR_TAB_ID" in self.env
        self.session = self.env.get("HERDR_SESSION", "")

    @cached_property
    def files(self):
        """What it holds open."""
        found = []
        try:
            for fd in os.scandir(f"/proc/{self.pid}/fd"):
                try:
                    found.append(os.readlink(fd.path))
                except OSError:  # closed since
                    pass
        except OSError:
            pass
        return found

    @property
    def places(self):
        try:
            yield os.readlink(f"/proc/{self.pid}/cwd")
        except OSError:
            pass
        yield self.env.get("TMPDIR", "")
        yield from self.files

    @property
    def command(self):
        try:
            argv = Path(f"/proc/{self.pid}/cmdline").read_bytes().decode(errors="replace")
            return " ".join(argv.replace("\0", " ").split())
        except OSError:
            return ""


def table():
    rows = subprocess.run(["ps", "-ww", "-eo", "pid=,ppid=,cgroup="], capture_output=True, text=True, check=True).stdout
    return {p.pid: p for p in (Process(*row.split(None, 2)) for row in rows.splitlines())}


def within(session):
    """The environment that selects Herdr session, "" the default one."""
    env = {k: v for k, v in os.environ.items() if k not in ("HERDR_SESSION", "HERDR_SOCKET_PATH")}
    return env | ({"HERDR_SESSION": session} if session else {})


def herdr(session, *args):
    """Herdr's answer in session; fails on an error, or on none."""
    return json.loads(subprocess.run(["herdr", *args], env=within(session), capture_output=True, text=True,
                                     check=True).stdout)


def servers(procs, sessions):
    """The pid of each running session's Herdr server, known by the socket it
    holds; fails when one has none."""
    inodes = {}
    for row in Path("/proc/net/unix").read_text(errors="replace").splitlines()[1:]:
        *_, inode, path = (row + " -").split(None, 7)  # an unnamed one has no path
        inodes.setdefault(path.removesuffix(" -"), set()).add(f"socket:[{inode}]")
    found = set()
    for session in (s for s in sessions if s["running"]):
        held = {p.pid for p in procs.values() if not inodes.get(session["socket_path"], set()).isdisjoint(p.files)}
        if not held:
            raise ValueError(f"no server found of Herdr session {session['name']}")
        found |= held
    if not found:
        raise ValueError("Herdr lists no running session")
    return found


def state(session, *args):
    return subprocess.run([SCRIPTS / "octo-lite-state", *args], env=within(session), capture_output=True, text=True,
                          check=True).stdout.splitlines()


def held_open(sessions, closing):
    """The open tabs, each (session, tab), a stopped session's as (session,
    None), and the scratch folder of each agent an open pane holds: one Herdr
    lists, one its running record names, or one a parked line does. A pane or
    agent row of a session that closing says is being closed counts as closed.
    A stopped session starts again with its panes, so each it recorded counts."""
    tabs, folders = set(), set()
    for listed in sessions:
        session = "" if listed["name"] == "default" else listed["name"]
        panes, names = None, set()
        if listed["running"]:
            panes = {p["pane_id"]: p["tab_id"] for p in herdr(session, "pane", "list")["result"]["panes"]
                     if not closing(session, p)}
            names = {a.get("name") for a in herdr(session, "agent", "list")["result"]["agents"]
                     if not closing(session, a)}
        tabs |= {(session, tab) for tab in ([None] if panes is None else panes.values())}
        folder = Path(state(session)[0])
        for record in folder.glob("running/*"):
            if panes is None or record.name in panes:
                names.add(json.loads(record.read_text())["name"])
        for log in folder.glob("lanes/*.handoffs.jsonl"):
            for line in (piece for pieces in octo_handoffs.read(log) for piece in pieces if isinstance(piece, dict)):
                if line.get("kind") == "parked" and (panes is None or line.get("pane") in panes):
                    names.add(line.get("name") or log.name.removesuffix(".handoffs.jsonl"))
        if names := names - {None}:
            folders |= set(state(session, "--scratch", *sorted(names)))
    return tabs, folders


def main(what, *paths):
    leftovers = what == "--leftovers"
    split = len(paths) if leftovers else paths.index("--")
    roots, folders = paths[:split], paths[split + 1:]
    # A close's tab or space; --leftovers matches none.
    tag, _, tag_id = what.partition("=")
    own_session = os.environ.get("HERDR_SESSION", "")

    def closing(session, row):
        """True when Herdr's row of session is in what the close closes."""
        return session == own_session and row.get(tag.removeprefix("HERDR_").lower()) == tag_id

    procs = table()
    herdrs, tabs, held = set(), None, set()
    try:
        sessions = herdr("", "session", "list", "--json")["sessions"]
        herdrs = servers(procs, sessions)
        tabs, held = held_open(sessions, closing)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as e:
        if leftovers:
            sys.exit(f"herdr-close: Herdr did not say which agents are open; nothing ended: {e!r}")
        # What is open unknown in one session or all, only a tag and descent prove a process.
        folders = ()
    scratch = re.compile(rf"((?:{'|'.join(map(re.escape, roots))})/[0-9a-f]+)(?:/.*| \(deleted\))?", re.S)

    def folder_of(path):
        """The scratch folder path is in, or is."""
        found = scratch.fullmatch(path)
        return found and found[1]

    def closed(p):
        return p.tagged and p.env.get(tag) == tag_id and p.session == own_session

    # A pane Herdr moved is open, though its shell still names the tab it left.
    if tabs is not None:
        tabs |= {(p.session, p.env["HERDR_TAB_ID"]) for p in procs.values()
                 if p.tagged and p.parent in herdrs and not closed(p)}

    def open_elsewhere(p):
        """True when p names an open tab, or, Herdr not saying, any tab."""
        return p.tagged and not closed(p) and (
            tabs is None or not tabs.isdisjoint({(p.session, p.env["HERDR_TAB_ID"]), (p.session, None)}))

    # The folders of open agents, one named again after a closed one included.
    held |= {folder_of(p.env.get("TMPDIR", "")) for p in procs.values() if open_elsewhere(p)}
    held.discard(None)
    units = {procs[pid].unit for pid in herdrs}

    @lru_cache(None)
    def proof(pid):
        """What proves process pid the closed agent's; False when it is someone
        else's, as is all under it, None when nothing says."""
        p = procs.get(pid)
        # What a server or a service manager starts is not of its own.
        if p is None or pid == 1 or pid in herdrs or p.unit == "init.scope":
            return None
        if herdrs and p.unit not in units and re.fullmatch(r".*\.service|session-.*\.scope", p.unit):
            return False
        if closed(p):
            return what
        if open_elsewhere(p):
            return False
        above = proof(p.parent)
        if above is not None:
            return above
        shown = [folder for folder in map(folder_of, p.places) if folder]
        if not held.isdisjoint(shown):
            return False
        return next((folder for folder in shown if leftovers or folder in folders), None)

    callers, pid = set(), os.getpid()
    while pid in procs:
        callers.add(pid)
        pid = procs[pid].parent
    for pid in sorted(procs.keys() - callers):
        if proof(pid):
            print(pid, proof(pid), procs[pid].command)


sys.setrecursionlimit(100_000)
sys.stdout.reconfigure(errors="replace")
main(*sys.argv[1:])
