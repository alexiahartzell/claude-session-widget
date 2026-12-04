"""Pure helpers shared by the session hook and the widget. No tkinter here."""
import ctypes, fcntl, functools, json, math, os, re, shutil, subprocess, tempfile, time

HOME = os.path.expanduser("~")
CODE_DIR = os.path.dirname(os.path.abspath(__file__))
# Runtime state lives apart from the code, so the code can sit in a read-only plugin cache.
WIDGET_DIR = os.environ.get("CLAUDE_WIDGET_HOME") or os.path.join(HOME, ".claude", "widget")
SESSIONS_DIR = os.path.join(WIDGET_DIR, "sessions")
TINT_DIR = os.path.join(HOME, ".claude", "tint-state")

ATTENTION = {"needs_input", "permission"}
GREY = "3c3c3c"
MAX_AGE_S = 12 * 3600


def session_path(sessions_dir, session_id):
    return os.path.join(sessions_dir, session_id + ".json")


def write_session(sessions_dir, data):
    os.makedirs(sessions_dir, exist_ok=True)
    path = session_path(sessions_dir, data["session_id"])
    fd, tmp = tempfile.mkstemp(prefix=".", suffix=".json.tmp", dir=sessions_dir)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except Exception:
        try: os.remove(tmp)
        except OSError: pass
        raise


def _read_json(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def load_session(sessions_dir, session_id):
    return _read_json(session_path(sessions_dir, session_id))


def load_sessions(sessions_dir):
    out = []
    try:
        names = sorted(os.listdir(sessions_dir))
    except FileNotFoundError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        data = _read_json(os.path.join(sessions_dir, name))
        if data and data.get("session_id"):
            out.append(data)
    return out


def _lock(sessions_dir, session_id):
    os.makedirs(sessions_dir, exist_ok=True)
    f = open(os.path.join(sessions_dir, ".lock"), "a+")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def update_session_fn(sessions_dir, session_id, fn, touch=True):
    """Locked read-modify-write: fn(current) -> fields to merge; a None value
    removes that field. Returns (old, new). touch=False keeps `updated` as is
    (for bookkeeping that is not session activity)."""
    lock = _lock(sessions_dir, session_id)
    try:
        old = load_session(sessions_dir, session_id)
        new = dict(old or {"session_id": session_id})
        new.update(fn(dict(new)) or {})
        new = {k: v for k, v in new.items() if v is not None}
        new["session_id"] = session_id
        now = time.time()
        if touch or "updated" not in new:
            new["updated"] = now
        if new.get("status") != (old or {}).get("status") or "status_since" not in new:
            new["status_since"] = now          # the waiting timer restarts on a new status
        write_session(sessions_dir, new)
    finally:
        lock.close()
    return old, new


def update_session(sessions_dir, session_id, **fields):
    return update_session_fn(sessions_dir, session_id, lambda cur: fields)


def delete_session(sessions_dir, session_id):
    try:
        os.remove(session_path(sessions_dir, session_id))
    except FileNotFoundError:
        pass


def truncate_task(prompt, n=60):
    text = re.sub(r"\s+", " ", prompt or "").strip()
    return text[:n]


def display_label(session):
    """Manual name, else the summary of what the session is doing now, else
    Claude Code's own title for the chat (from the transcript, or from the
    Terminal tab when no transcript is found), else the folder."""
    return (session.get("label_override") or session.get("summary") or session.get("title")
            or session.get("tab_title") or session.get("label") or "?")


def subtitle(session):
    """Second line of a card: what is happening right now. The step Claude is
    on while it works, what it waits on while watching, any job still running
    when it is your turn, and nothing otherwise. The title above says what the session is about."""
    status = session.get("status")
    waiting = session.get("armed") or session.get("background")
    if status == "watching" and waiting:
        # Both are true: you can reply, and Claude resumes on its own when it ends.
        return f"your turn · waiting on {waiting}"
    if status == "needs_input" and waiting:
        return f"{waiting} still running"
    if status in ("working", "permission"):
        return session.get("activity") or (session.get("task") or "").strip()
    return ""


# ---- Claude's own spinner, read from the Terminal tab title ----
# Claude Code puts a spinning half-circle in front of the tab title while it
# works and a ✳ while it waits. That is the most direct busy signal there is,
# and it keeps working when a hook is missed (Escape, reloaded hooks).

TAB_BUSY = set("◐◓◑◒")
TAB_IDLE = "✳"
IDLE_HOLD_S = 4        # spinner gone this long before a working card flips
BUSY_HOLD_S = 2        # spinner running this long before a waiting card flips


def parse_tab_titles(text):
    """'tty<TAB>title' lines -> {tty: (state, title)}; state is busy, idle or None."""
    out = {}
    for line in (text or "").splitlines():
        tty, _, title = line.partition("\t")
        if not tty.startswith("/dev/"):
            continue
        title = title.strip()
        head = title[:1]
        if head in TAB_BUSY:
            out[tty] = ("busy", title[1:].strip())
        elif head == TAB_IDLE:
            out[tty] = ("idle", title[1:].strip())
        else:
            out[tty] = (None, "")
    return out


def reconcile(session, state, held_s):
    """Fields that bring a card in line with the tab's spinner, or None."""
    status = session.get("status")
    if state == "idle" and held_s >= IDLE_HOLD_S and status == "working":
        # Only a wait set up since the last prompt means Claude carries on alone.
        return {"status": "watching"} if session.get("armed") else {"status": "needs_input"}
    if state == "busy" and held_s >= BUSY_HOLD_S:
        if status in ("idle", "needs_input", "watching"):
            # Keep "armed": a busy tab while watching can be a blocked Stop resuming the
            # turn, not the job ending. Only a new prompt clears it.
            return {"status": "working"}
    return None


# ---- a short summary of the conversation, written by a small model ----

PROMPT_MEMORY = 6
SUMMARY_RETRY_S = 120


def remember_prompt(prompts, prompt):
    text = re.sub(r"\s+", " ", prompt or "").strip()[:300]
    out = list(prompts or [])
    if text:
        out.append(text)
    return out[-PROMPT_MEMORY:]


def should_summarise(session, now=None):
    now = time.time() if now is None else now
    if not session.get("prompts"):
        return False
    if session.get("summary_for") == session.get("prompt_count"):
        return False
    started = session.get("summary_started")
    return not started or now - _num(started) > SUMMARY_RETRY_S


def summary_request(session):
    lines = [
        "Below are the most recent requests a user typed into a coding assistant session, oldest first.",
        "Write a title of at most five words (under 30 characters) naming the overall piece of work the session is on now.",
        "Weigh the latest requests most. Name the goal, not a single small step.",
        "Start with a verb ending in -ing. No quotes, no final full stop. Reply with the line only.",
        "",
    ]
    for i, p in enumerate(session.get("prompts") or [], 1):
        lines.append(f"Request {i}: {p}")
    return "\n".join(lines)


WIDGET_CONFIG = os.path.join(WIDGET_DIR, "config.json")


def summaries_enabled(path=None):
    return (_read_json(path or WIDGET_CONFIG) or {}).get("summaries", True)


def set_summaries(on, path=None):
    path = path or WIDGET_CONFIG
    cfg = _read_json(path) or {}
    cfg["summaries"] = bool(on)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(cfg, f)


def _config(path):
    return _read_json(path or WIDGET_CONFIG) or {}


def _save_config_field(path, **fields):
    path = path or WIDGET_CONFIG
    cfg = dict(_config(path), **fields)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(cfg, f)


def mute_banners(minutes, path=None, now=None):
    """Silence macOS banners for this many minutes; 0 unmutes. Cards still pulse."""
    now = time.time() if now is None else now
    _save_config_field(path, mute_until=now + minutes * 60 if minutes > 0 else 0)


def mute_until(path=None):
    return _num(_config(path).get("mute_until"))


def banners_muted(path=None, now=None):
    return mute_until(path) > (time.time() if now is None else now)


MUTE_STEP_MIN = 10       # each click on the mute text adds this much


def add_mute(minutes=MUTE_STEP_MIN, path=None, now=None):
    """The +10 and -10 buttons: move the end of the mute by this many minutes,
    counting from now when no mute is running. A mute that would end now or
    earlier is turned off."""
    now = time.time() if now is None else now
    until = max(mute_until(path), now) + minutes * 60
    _save_config_field(path, mute_until=until if until > now else 0)


def mute_label(until, now=None):
    """The words between the mute buttons: "off", or the minutes left."""
    now = time.time() if now is None else now
    if until <= now:
        return "off"
    h, m = divmod(-(-int(until - now) // 60), 60)        # minutes left, rounded up
    return " ".join(p for p in (f"{h} h" if h else "", f"{m} min" if m else "") if p)


def should_reveal_panel(new_attention, hidden, path=None, now=None):
    """Bring a hidden panel back when a session newly needs attention,
    unless banners are muted. Mute means no pop-ups of any kind."""
    return bool(new_attention and hidden and not banners_muted(path, now))


# ---- figures ----

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".tif", ".tiff")


def is_image_path(path):
    return isinstance(path, str) and path.lower().endswith(IMAGE_EXTS)


def remember_image(images, path, now=None):
    """Keep the last 30 figures, most recently read first, without changing the input."""
    path = os.path.abspath(os.path.expanduser(path))
    out = [{"path": path, "t": time.time() if now is None else now}]
    out.extend(dict(image) for image in (images or []) if image["path"] != path)
    return out[:30]


def images_text(images):
    n = len(images or [])
    return f"{n} figure{'s' if n != 1 else ''}" if n else ""


# ---- subagents ----

AGENT_TOOLS = ("Agent", "Task")
AGENT_MAX_AGE_S = 2 * 3600


def agent_started(agents, tool_use_id, inp, now=None):
    inp = inp if isinstance(inp, dict) else {}
    out = [a for a in (agents or []) if a.get("id") != tool_use_id]
    out.append({"id": tool_use_id or f"agent-{time.time()}", "desc": _short(inp.get("description") or "working", 50),
                "type": inp.get("subagent_type") or "", "bg": bool(inp.get("run_in_background")),
                "started": time.time() if now is None else now})
    return out


def agent_returned(agents, tool_use_id):
    return [a for a in (agents or []) if a.get("id") != tool_use_id]


def agent_stopped(agents, agent_type):
    """SubagentStop does not say which call it was. Drop the oldest agent of the
    same type, else the oldest foreground one, else the oldest of all."""
    agents = list(agents or [])
    pick = ([a for a in agents if agent_type and a.get("type") == agent_type]
            or [a for a in agents if not a.get("bg")] or agents)
    if pick:
        agents.remove(pick[0])
    return agents


def prune_agents(agents, now=None):
    now = time.time() if now is None else now
    return [a for a in (agents or []) if now - _num(a.get("started")) < AGENT_MAX_AGE_S]


def agents_text(agents):
    agents = agents or []
    if not agents:
        return ""
    n = len(agents)
    return f"{n} agent{'s' if n > 1 else ''} · " + ", ".join(a.get("desc", "") for a in agents)


def clean_summary(text):
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    line = line.strip().strip('"\'`').rstrip(".").strip()
    return _short(line, 40)


def _short(text, n=60):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def activity_text(tool_name, tool_input):
    """A short plain-words line for the tool call Claude is about to make."""
    if not tool_name:
        return ""
    inp = tool_input if isinstance(tool_input, dict) else {}
    base = lambda key: os.path.basename(str(inp.get(key) or "").rstrip("/"))
    if tool_name == "Bash":
        if inp.get("description"):
            return _short(inp["description"])
        return _short("Running " + str(inp.get("command") or "a command"))
    if tool_name in ("Edit", "MultiEdit", "NotebookEdit"):
        return _short("Editing " + (base("file_path") or base("notebook_path") or "a file"))
    if tool_name == "Write":
        return _short("Writing " + (base("file_path") or "a file"))
    if tool_name == "Read":
        return _short("Reading " + (base("file_path") or "a file"))
    if tool_name in ("Grep", "Glob"):
        return "Searching the code"
    if tool_name == "WebSearch":
        return _short("Searching the web: " + str(inp.get("query") or ""))
    if tool_name == "WebFetch":
        host = re.sub(r"^[a-z]+://", "", str(inp.get("url") or "")).split("/")[0]
        return _short("Reading " + (host or "a web page"))
    if tool_name in ("Agent", "Task"):
        return _short("Agent: " + str(inp.get("description") or "working"))
    if tool_name == "Skill":
        return _short("Using skill " + str(inp.get("skill") or ""))
    if tool_name.startswith("mcp__"):
        return _short("Using " + tool_name.split("__")[1])
    return _short("Using " + tool_name)


def elapsed_text(session, now=None):
    """How long the session has been in its current status, in plain words."""
    since = session.get("status_since") or session.get("updated")
    if not since:
        return ""
    secs = max(0, (time.time() if now is None else now) - _num(since))
    mins = int(secs // 60)
    if mins < 1:
        return "just now"
    if mins < 60:
        return f"{mins} min"
    h, m = divmod(mins, 60)
    return f"{h} h {m} min" if m else f"{h} h"


@functools.lru_cache(maxsize=256)
def project_name(cwd, home=HOME):
    """The project a folder belongs to: the nearest enclosing git checkout
    (a .git folder or worktree file), else the folder's own name. A repo at
    home itself, such as dotfiles, does not count."""
    if not cwd:
        return ""
    path = os.path.abspath(cwd)
    home = os.path.abspath(home)
    cur = path
    while True:
        if cur == home or cur == os.path.dirname(cur):
            break
        if os.path.exists(os.path.join(cur, ".git")):
            return os.path.basename(cur)
        cur = os.path.dirname(cur)
    return os.path.basename(path.rstrip("/")) or path


def project_tag(session, name=None):
    """Project name for the card, or '' when the card's title already is that name."""
    tag = (name or project_name)(session.get("cwd_now") or session.get("cwd") or "")
    return "" if not tag or tag == display_label(session) else tag


def clean_env(env=None):
    """A copy of the environment without macOS malloc debugging switches,
    which make every child Python print a harmless warning into the log."""
    env = dict(os.environ if env is None else env)
    return {k: v for k, v in env.items() if not k.startswith("Malloc")}


def read_tint(tint_dir, tty):
    if not tty:
        return GREY, "grey"
    path = os.path.join(tint_dir, tty.replace("/", "_") + ".json")
    data = _read_json(path)
    if not data or not data.get("tint"):
        return GREY, "grey"
    return data["tint"], data.get("name", "tint")


def refresh_tints(sessions_dir, tint_dir=None):
    """Pick up tab colour changes, such as /tint shuffle, without waiting for a hook."""
    tint_dir = tint_dir or TINT_DIR
    for s in load_sessions(sessions_dir):
        color, name = read_tint(tint_dir, s.get("tty"))
        if (color, name) != (s.get("color"), s.get("color_name")):
            update_session_fn(sessions_dir, s["session_id"],
                              lambda cur: {"color": color, "color_name": name}, touch=False)


def brighten(h, value=0.82, min_sat=0.55):
    """Lift a dark muted tab tint to a vivid swatch colour with the same hue."""
    import colorsys
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    hue, sat, val = colorsys.rgb_to_hsv(r, g, b)
    if sat < 0.03:                                 # no hue to amplify
        if val >= 0.95:
            return h                               # already light, leave it
        return "".join(f"{int(max(val, 0.5) * 255):02x}" for _ in range(3))
    sat = max(sat, min_sat)
    val = max(val, value)
    return "".join(f"{int(round(c * 255)):02x}" for c in colorsys.hsv_to_rgb(hue, sat, val))


def _mix(a, b, t):
    """Blend two 'rrggbb' colours; t=0 gives a, t=1 gives b."""
    pa = [int(a[i:i + 2], 16) for i in (0, 2, 4)]
    pb = [int(b[i:i + 2], 16) for i in (0, 2, 4)]
    return "".join(f"{int(round(x + (y - x) * t)):02x}" for x, y in zip(pa, pb))


def is_light(h):
    """True when a hex colour is light enough to need dark text."""
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.299 * r + 0.587 * g + 0.114 * b > 140


# ---- colour scheme and light/dark mode, shared with tint.py ----

CONFIG_PATH = os.path.join(TINT_DIR, "scheme.json")
SCHEME_NAMES = ("muted", "jewel", "dusk", "ocean", "colourblind",
                "forest", "ember", "aurora", "desert", "berry",
                "nordic", "autumn", "neon", "galaxy", "tropical",
                "green", "sunset", "synthwave", "spectral", "candy",
                "patina", "regatta", "botanical", "terminal", "dracula", "crewtractor")
MODES = ("auto", "dark", "light")

# Panel colours per mode: background, outline, text, secondary text.
PANEL_THEMES = {
    "dark":  {"bg": "15171e", "outline": "2a2d3a", "fg": "f2f0f7", "dim": "9a9db0"},
    "light": {"bg": "f6f5f9", "outline": "d9d7e2", "fg": "1d1f27", "dim": "6a6d7e"},
}


def load_config(path=None):
    """{"scheme", "mode"} from the saved choice, with defaults for anything missing."""
    data = _read_json(path or CONFIG_PATH) or {}
    scheme, mode = data.get("scheme"), data.get("mode")
    if scheme == "pastel":                         # pastel became the light mode of muted
        scheme, mode = "muted", mode or "light"
    return {"scheme": scheme if scheme in SCHEME_NAMES else "muted",
            "mode": mode if mode in MODES else "auto"}


def save_config(path=None, **fields):
    path = path or CONFIG_PATH
    cfg = dict(load_config(path), **fields)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(cfg, f)
    return cfg


_system_mode_cache = [0.0, "dark"]


def system_mode(max_age=5.0):
    """'dark' or 'light' from the macOS appearance setting, checked at most every few seconds."""
    now = time.time()
    if now - _system_mode_cache[0] > max_age:
        try:
            out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"],
                                 capture_output=True, text=True).stdout
            _system_mode_cache[1] = "dark" if "Dark" in out else "light"
        except Exception:
            pass
        _system_mode_cache[0] = now
    return _system_mode_cache[1]


def effective_mode(cfg=None):
    mode = (cfg or load_config())["mode"]
    return system_mode() if mode == "auto" else mode


def _hsv(h):
    import colorsys
    return colorsys.rgb_to_hsv(*(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)))


def _hex(hue, sat, val):
    import colorsys
    return "".join(f"{int(round(c * 255)):02x}" for c in colorsys.hsv_to_rgb(hue, sat, val))


def _dark_of(h):
    """Undo tint.py's light_of: the dark tab colour a light-mode tab colour came from,
    so a scheme's character reads the same in both modes."""
    import colorsys
    hue, light, sat = colorsys.rgb_to_hls(*(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)))
    r, g, b = colorsys.hls_to_rgb(hue, min(1.0, max(0.0, (1 - light) / 0.55)), sat)
    return "".join(f"{int(round(c * 255)):02x}" for c in (r, g, b))


def _character(tint):
    """(hue, saturation, value) of the dark version of a tab colour."""
    return _hsv(_dark_of(tint) if is_light(tint) else tint)


def card_fill(tint, panel_bg, mode="dark"):
    """Card background for a tab tint, readable with the panel's text in this mode.
    A richer tab colour gives a richer card, so schemes keep their character."""
    if mode == "light":
        hue, sat, _ = _character(tint)
        if sat < 0.03:
            return _mix("e9e9ee", panel_bg, 0.3)
        return _mix(_hex(hue, 0.05 + 0.28 * min(sat, 1.0), 0.96), panel_bg, 0.2)
    if is_light(tint):
        return _mix(brighten(tint), panel_bg, 0.78)
    return _mix(tint, panel_bg, 0.25)


def accent(tint, mode="dark"):
    """Outline and status colour for a card. It keeps the tab colour's own
    saturation and depth: quiet schemes get soft accents, bright ones vivid ones."""
    hue, sat, val = _character(tint)
    if sat < 0.03:
        return "707070" if mode == "light" else brighten(tint)
    s = min(1.0, max(0.2, 0.15 + 0.9 * sat))
    if mode == "light":
        v = min(0.68, max(0.42, 0.75 - 1.2 * (val - 0.1)))
        out = _hex(hue, s, v)
        while is_light(out) and v > 0.2:          # bright yellows need darkening to read
            v -= 0.03
            out = _hex(hue, s, v)
        return out
    return _hex(hue, s, min(1.0, max(0.62, 0.45 + 2.0 * val)))


def _ps(pid, fields):
    try:
        return subprocess.check_output(
            ["ps", "-o", fields, "-p", str(pid)], text=True).split(None, 2)
    except Exception:
        return []


def tty_of_pid(pid, ps=None):
    ps = ps or _ps
    for _ in range(12):
        out = ps(pid, "ppid=,tty=")
        if len(out) < 2:
            return None
        ppid, tty = out[0], out[1]
        if tty.startswith("ttys"):
            return "/dev/" + tty
        if ppid in ("0", "1"):
            return None
        pid = ppid
    return None


def direct_tty(pid, ps=None):
    """The tty of this exact process (no walking up), or None for '??'."""
    out = (ps or _ps)(pid, "ppid=,tty=")
    if len(out) < 2 or not out[1].startswith("ttys"):
        return None
    return "/dev/" + out[1]


def pid_file_locked(pid_file):
    """True while a running panel holds the lock on its pid file. A pid alone
    can belong to another program after a reboot; the lock cannot."""
    try:
        f = open(pid_file)
    except OSError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


def acquire_single_instance(pid_file):
    """Lock the pid file for this process. Returns the open handle (keep it), or None if taken."""
    os.makedirs(os.path.dirname(pid_file), exist_ok=True)
    f = open(pid_file, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    f.seek(0); f.truncate(); f.write(str(os.getpid())); f.flush()
    return f


@functools.lru_cache(maxsize=1)
def _window_api():
    """CoreGraphics and CoreFoundation through ctypes, set up once, plus the
    kCGWindowOwnerPID key. None where they cannot be loaded."""
    try:
        cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
        cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFNumberGetValue.restype = ctypes.c_bool
        cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        key = ctypes.c_void_p.in_dll(cg, "kCGWindowOwnerPID").value
        return cg, cf, key
    except (OSError, AttributeError, ValueError):
        return None


class _Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double),
                ("w", ctypes.c_double), ("h", ctypes.c_double)]


def display_bounds():
    """Each connected display as (x, y, width, height) in the same top-left
    coordinates Tk uses, the main display first. Empty if unknown."""
    api = _window_api()
    if api is None:
        return []
    cg = api[0]
    try:
        cg.CGDisplayBounds.restype = _Rect
        cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        ids, n = (ctypes.c_uint32 * 16)(), ctypes.c_uint32()
        if cg.CGGetActiveDisplayList(16, ids, ctypes.byref(n)) != 0:
            return []
        main = cg.CGMainDisplayID()
        order = sorted(ids[:n.value], key=lambda d: d != main)
        out = []
        for d in order:
            r = cg.CGDisplayBounds(d)
            out.append((int(r.x), int(r.y), int(r.w), int(r.h)))
        return [b for b in out if b[2] > 0 and b[3] > 0]
    except (AttributeError, ValueError, OSError):
        return []


def _overlap(x, y, w, h, d):
    dx, dy, dw, dh = d
    return max(0, min(x + w, dx + dw) - max(x, dx)) * max(0, min(y + h, dy + dh) - max(y, dy))


def _clamp(v, lo, size, span):
    return max(lo, min(v, lo + span - size)) if size <= span else lo


def keep_on_screen(x, y, w, h, displays):
    """Move a w x h window at (x, y) the least distance that puts it wholly on
    the display it mostly covers. A window on no display, such as one saved on
    a monitor that is now unplugged, goes to the main display."""
    if not displays:
        return x, y
    d = max(displays, key=lambda d: _overlap(x, y, w, h, d))
    if _overlap(x, y, w, h, d) == 0:
        d = displays[0]
    dx, dy, dw, dh = d
    return _clamp(x, dx, w, dw), _clamp(y, dy, h, dh)


def tip_position(panel_x, panel_w, tip_w, tip_h, pointer_y, displays, gap=8):
    """Where a tooltip goes: left of the panel if it fits on that display,
    otherwise right of it, centred on the pointer and kept on the display."""
    d = max(displays, key=lambda d: _overlap(panel_x, pointer_y, panel_w, 1, d)) if displays else None
    left, top, right, bottom = (d[0], d[1], d[0] + d[2], d[1] + d[3]) if d else (0, 0, 10 ** 6, 10 ** 6)
    x = panel_x - tip_w - gap
    if x < left:
        x = panel_x + panel_w + gap
        if x + tip_w > right:
            x = max(left, right - tip_w)
    y = pointer_y - tip_h // 2
    y = max(top, min(y, bottom - tip_h))
    return x, y


def on_active_space(pid):
    """True if a window owned by pid is on screen in the Space the user is looking at.
    Tk reports a window as shown even while its Space is out of view, so the
    hover poll asks the window server instead. If the window server cannot be
    asked, this answers True so hover works as it did before."""
    api = _window_api()
    if api is None:
        return True
    cg, cf, key = api
    windows = cg.CGWindowListCopyWindowInfo(1 | 16, 0)   # on screen only, no desktop elements
    if not windows:
        return True
    try:
        owner = ctypes.c_int()
        for i in range(cf.CFArrayGetCount(windows)):
            num = cf.CFDictionaryGetValue(cf.CFArrayGetValueAtIndex(windows, i), key)
            if num and cf.CFNumberGetValue(num, 9, ctypes.byref(owner)) and owner.value == pid:  # 9 = kCFNumberIntType
                return True
        return False
    finally:
        cf.CFRelease(windows)


PLUGIN_REGISTRY = os.path.join(HOME, ".claude", "plugins", "installed_plugins.json")


def _version(v):
    """'1.19.3' as (1, 19, 3), or None."""
    try:
        return tuple(int(x) for x in str(v).split("."))
    except (TypeError, ValueError):
        return None


def _installed_version(scripts_dir):
    data = _read_json(os.path.join(os.path.dirname(scripts_dir), ".claude-plugin", "plugin.json")) or {}
    return _version(data.get("version"))


def newer_install(registry=PLUGIN_REGISTRY, code_dir=CODE_DIR):
    """The scripts folder of a newer installed copy of this plugin, or None.
    Only a copy running from the plugin cache restarts itself; a development
    checkout is left alone. Two copies of the same version, from two
    marketplaces, stay put rather than handing over to each other forever."""
    if os.sep + "cache" + os.sep not in code_dir:
        return None
    mine = _installed_version(code_dir)
    best, best_v = None, mine
    data = _read_json(registry) or {}
    for key, entries in (data.get("plugins") or {}).items():
        if not key.startswith("session-widget@") or not entries:
            continue
        path = os.path.join(entries[0].get("installPath") or "", "scripts")
        if (not os.path.isfile(os.path.join(path, "widget.py"))
                or os.path.realpath(path) == os.path.realpath(code_dir)):
            continue
        v = _version(entries[0].get("version")) or _installed_version(path)
        if mine is None and best is None:
            best, best_v = path, v          # our own version is unknown: take any other copy
        elif v and (best_v is None or v > best_v):
            best, best_v = path, v
    return best


def code_dirs_in_use(sessions_dir):
    """The scripts folders that open sessions' hooks run from."""
    return {s["code_dir"] for s in load_sessions(sessions_dir) if s.get("code_dir")}


PRUNE_GRACE_S = 14 * 86400


def prune_old_installs(versions_dir, in_use=(), keep=2, now=None):
    """Delete old copies of this plugin from the plugin cache. Keeps the
    newest `keep` versions, any copy whose scripts folder is in `in_use`, and
    any copy installed in the last two weeks, as a session open since then
    may still run its hooks from it without saying so.
    Only folders named like a version that hold this plugin are touched, and
    only inside the plugin cache. Returns the folders removed."""
    if os.sep + "cache" + os.sep not in versions_dir + os.sep:
        return []
    try:
        names = os.listdir(versions_dir)
    except OSError:
        return []
    ours = []
    for n in names:
        path = os.path.join(versions_dir, n)
        meta = _read_json(os.path.join(path, ".claude-plugin", "plugin.json")) or {}
        if _version(n) and meta.get("name") == "session-widget" and not os.path.islink(path):
            ours.append((_version(n), path))
    ours.sort(reverse=True)
    busy = {os.path.realpath(p) for p in in_use}
    now = time.time() if now is None else now
    removed = []
    for _, path in ours[keep:]:
        if os.path.realpath(os.path.join(path, "scripts")) in busy:
            continue
        try:
            if now - os.path.getmtime(path) < PRUNE_GRACE_S:
                continue
        except OSError:
            continue
        try:
            shutil.rmtree(path)
            removed.append(path)
        except OSError:
            pass
    return removed


def claude_pid_of(pid, ps=None):
    ps = ps or _ps
    for _ in range(12):
        out = ps(pid, "ppid=,comm=")
        if len(out) < 2:
            return None
        ppid, comm = out[0], out[1]
        if os.path.basename(comm) == "claude":
            return int(pid)
        if ppid in ("0", "1"):
            return None
        pid = ppid
    return None


def notify_mac(title, msg):
    """Post a macOS banner, unless banners are muted. Fire and forget."""
    if banners_muted():
        return
    q = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.Popen(["osascript", "-e",
                      f'display notification "{q(msg)}" with title "{q(title)}"'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def attention_message(session):
    """(title, body) for a banner about a session that needs attention."""
    title = f"{display_label(session)} ({session.get('color_name', 'grey')})"
    word = "needs permission" if session.get("status") == "permission" else "needs input"
    return title, f"{word}: {session.get('task') or ''}".rstrip(": ")


def is_alive(pid):
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def sort_sessions(sessions):
    return sorted(
        sessions,
        key=lambda s: (0 if s.get("status") in ATTENTION else 1, -_num(s.get("updated"))))


_claude_pids = {}         # pid -> (checked at, is claude)


def is_claude_process(pid, ttl=60):
    """True if pid is running a program called claude. Cached for ttl seconds,
    since it starts ps."""
    now = time.time()
    hit = _claude_pids.get(pid)
    if hit and now - hit[0] < ttl:
        return hit[1]
    try:
        out = subprocess.run(["ps", "-o", "comm=", "-p", str(int(pid))],
                             capture_output=True, text=True, timeout=2).stdout
        ok = os.path.basename(out.strip()) == "claude"
    except Exception:
        ok = False
    _claude_pids[pid] = (now, ok)
    return ok


def is_stale(session, now, alive=is_alive, is_claude=is_claude_process):
    """A session is gone when its process is. One quiet for MAX_AGE_S is kept
    only while its pid still runs Claude, so an idle session left overnight
    stays, and one whose pid was reused by another program goes."""
    pid = session.get("pid")
    if not pid or not alive(pid):
        return True
    return now - _num(session.get("updated")) > MAX_AGE_S and not is_claude(pid)


def _sweep_temp_files(sessions_dir, now):
    try:
        names = os.listdir(sessions_dir)
    except FileNotFoundError:
        return
    for n in names:
        if n.endswith(".tmp"):
            p = os.path.join(sessions_dir, n)
            try:
                if now - os.path.getmtime(p) > 60:
                    os.remove(p)
            except OSError:
                pass


def cleanup(sessions_dir, now=None, alive=is_alive):
    now = time.time() if now is None else now
    _sweep_temp_files(sessions_dir, now)
    keep = []
    for s in load_sessions(sessions_dir):
        if is_stale(s, now, alive):
            delete_session(sessions_dir, s["session_id"])
        else:
            keep.append(s)
    return sort_sessions(keep)


# ---- mirroring Claude Code's own session records ----
# Claude Code keeps ~/.claude/sessions/<pid>.json with {pid, sessionId, cwd,
# status: busy|idle|shell}. Sessions that have not fired one of our hooks yet
# (started before the hooks were installed, or idle since) are mirrored from
# there so the widget still shows every terminal. A hook-written file
# (source == "hook") always wins.

CLAUDE_SESSIONS_DIR = os.path.join(HOME, ".claude", "sessions")
CLAUDE_PROJECTS_DIR = os.path.join(HOME, ".claude", "projects")
MIRROR_STATUS = {"busy": "working", "idle": "idle", "shell": "idle"}

# Tools that leave Claude waiting on something other than the user.
ARMING_TOOLS = {"Monitor": "a watcher", "ScheduleWakeup": "a timer", "CronCreate": "a timer",
                "Agent": "a subagent", "Workflow": "a workflow", "Bash": "a background job"}


def armed_by_tool(name, inp):
    """What a tool use leaves Claude waiting on, or None."""
    inp = inp or {}
    if name not in ARMING_TOOLS:
        return None
    if name in ("Bash", "Agent") and not inp.get("run_in_background"):
        return None                     # it finished before Claude stopped
    if name == "ScheduleWakeup" and inp.get("stop"):
        return None
    return ARMING_TOOLS[name]


# Stop payloads list in-flight background work and scheduled wakeups. That
# covers work from earlier turns too, which "armed" (this turn only) misses.
TASK_TYPES = {"shell": ("a background job", "background jobs"), "subagent": ("a subagent", "subagents"),
              "monitor": ("a watcher", "watchers"), "workflow": ("a workflow", "workflows")}


def waiting_from_stop(payload):
    """(known, label). known is False when the payload has no background lists
    (older Claude Code). label names what Claude waits on, or is None."""
    if "background_tasks" not in payload and "session_crons" not in payload:
        return False, None
    tasks = [t for t in payload.get("background_tasks") or [] if isinstance(t, dict)]
    crons = payload.get("session_crons") or []
    if tasks:
        kinds = {t.get("type") for t in tasks}
        one, many = (TASK_TYPES.get(kinds.pop(), ("background work", "background tasks"))
                     if len(kinds) == 1 else ("background work", "background tasks"))
        return True, one if len(tasks) == 1 else f"{len(tasks)} {many}"
    if crons:
        return True, "a timer"
    return True, None


def find_transcript(session_id, projects_dir=CLAUDE_PROJECTS_DIR):
    import glob
    hits = glob.glob(os.path.join(projects_dir, "*", session_id + ".jsonl"))
    return hits[0] if hits else None


def title_in_transcript(path, chunk=262144, max_bytes=8 * 1024 * 1024):
    """Latest {"type":"ai-title","aiTitle":...} record, searching back from the end."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            end = size
            while end > 0 and size - end < max_bytes:
                start = max(0, end - chunk)
                f.seek(start)
                data = f.read(end - start)
                lines = data.decode("utf-8", "replace").splitlines()
                if start > 0:
                    lines = lines[1:]
                for line in reversed(lines):
                    if '"ai-title"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if d.get("type") == "ai-title":
                        t = (d.get("aiTitle") or "").strip()
                        if t:
                            return t
                        return None
                end = start
    except OSError:
        return None
    return None


def refresh_titles(sessions_dir, projects_dir=CLAUDE_PROJECTS_DIR):
    """Pull each session's AI title from its transcript when the transcript changed."""
    for s in load_sessions(sessions_dir):
        tr = find_transcript(s["session_id"], projects_dir)
        if not tr:
            continue
        try:
            mtime = os.path.getmtime(tr)
        except OSError:
            continue
        if s.get("title_mtime") == mtime:
            continue
        title = title_in_transcript(tr)
        update_session_fn(sessions_dir, s["session_id"],
                          lambda cur: {"title": title, "title_mtime": mtime}, touch=False)


def armed_in_transcript(path, tail_bytes=262144):
    """Scan the last turn of a transcript. Returns what Claude is waiting on, or None.
    A turn starts at any user message that is not just tool results (a prompt,
    or the notification that a watcher fired)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - tail_bytes))
            data = f.read()
    except OSError:
        return None
    lines = data.decode("utf-8", "replace").splitlines()
    if size > tail_bytes:
        lines = lines[1:]                     # drop the partial first line
    armed = None
    for line in lines:
        try:
            d = json.loads(line)
        except Exception:
            continue
        if not isinstance(d, dict):
            continue
        content = (d.get("message") or {}).get("content") if isinstance(d.get("message"), dict) else None
        if d.get("type") == "user":
            if isinstance(content, list) and content and all(
                    isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
                continue
            armed = None                      # a new turn begins
        elif d.get("type") == "assistant" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    armed = armed_by_tool(b.get("name"), b.get("input")) or armed
    return armed


def _mirror_status(rec_status, sid, ours, projects_dir):
    """(status, armed, transcript_mtime) for a mirrored session."""
    status = MIRROR_STATUS.get(rec_status, "idle")
    if status == "working":
        return status, None, None
    tr = find_transcript(sid, projects_dir)
    try:
        mtime = os.path.getmtime(tr) if tr else None
    except OSError:
        mtime = None
    if ours and ours.get("transcript_mtime") == mtime and mtime is not None:
        armed = ours.get("armed")
    else:
        armed = armed_in_transcript(tr) if tr else None
    return ("watching" if armed else "idle"), armed, mtime


def _background_run(rec):
    """A `claude -p` job rather than a terminal session: one started through
    the SDK entry point, or a card summary this plugin runs in its own folder.
    Claude Code lists these too, named after the folder ("widget-df")."""
    return (str(rec.get("entrypoint") or "").startswith("sdk")
            or os.path.realpath(rec.get("cwd") or "/") == os.path.realpath(WIDGET_DIR))


def mirror_claude_sessions(claude_dir, sessions_dir, tint_dir=TINT_DIR,
                           alive=is_alive, tty_of=tty_of_pid, projects_dir=CLAUDE_PROJECTS_DIR):
    """Seed/update mirror sessions. Returns sessions that just became needs_input."""
    newly_attention = []
    try:
        names = os.listdir(claude_dir)
    except FileNotFoundError:
        return newly_attention
    for name in names:
        if not name.endswith(".json"):
            continue
        rec = _read_json(os.path.join(claude_dir, name))
        if not rec or not rec.get("sessionId") or not rec.get("pid"):
            continue
        pid, sid = rec["pid"], rec["sessionId"]
        if not alive(pid) or _background_run(rec):
            continue
        ours = load_session(sessions_dir, sid)
        if ours is not None and ours.get("source") != "mirror":
            continue
        status, armed, mtime = _mirror_status(rec.get("status"), sid, ours, projects_dir)
        if ours is None:
            tty = tty_of(pid)
            color, cname = read_tint(tint_dir, tty)
            cwd = rec.get("cwd") or ""
            data = {
                "session_id": sid, "pid": pid, "tty": tty, "color": color,
                "color_name": cname, "cwd": cwd,
                "label": os.path.basename(cwd.rstrip("/")) or cwd or "?",
                "task": rec.get("name") or "", "status": status, "source": "mirror",
                "armed": armed, "transcript_mtime": mtime, "updated": time.time()}
            data["status_since"] = data["updated"]
            write_session(sessions_dir, {k: v for k, v in data.items() if v is not None})
            continue
        was = ours.get("status")
        if status == "idle" and was in ("working", "watching", "needs_input"):
            status = "needs_input"            # it was doing something and has now stopped
        changed = (status != was or armed != ours.get("armed")
                   or mtime != ours.get("transcript_mtime"))
        if changed:
            _, new = update_session(sessions_dir, sid, status=status, armed=armed,
                                    transcript_mtime=mtime)
            if status == "needs_input" and was != "needs_input":
                newly_attention.append(new)
    return newly_attention


# ---- daily stats, shown when you hover the panel header ----
# Hooks count prompts; the widget adds the time each session spends working.

STATS_PATH = os.path.join(WIDGET_DIR, "stats.json")
STATS_KEEP_DAYS = 14


def today(now=None):
    return time.strftime("%Y-%m-%d", time.localtime(time.time() if now is None else now))


def _update_stats(fn, path=None, now=None):
    """Locked read-modify-write of today's stats. fn(day) changes day in place."""
    path = path or STATS_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read_json(path) or {}
        key = today(now)
        day = data.setdefault(key, {})
        fn(day)
        for old in sorted(data)[:-STATS_KEEP_DAYS]:
            del data[old]
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".stats-")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    return day


def _by(day, sid):
    return day.setdefault("by_session", {}).setdefault(sid, {})


def record_prompt(sid, prompt, path=None, now=None):
    """Count a prompt you sent. Task notifications are Claude's own wake-ups, not yours."""
    text = (prompt or "").lstrip()
    if not sid or not text or text.startswith("<task-notification>"):
        return None

    def fn(day):
        day["prompts"] = day.get("prompts", 0) + 1
        b = _by(day, sid)
        b["prompts"] = b.get("prompts", 0) + 1
    return _update_stats(fn, path, now)


WAITS_KEPT = 300          # reply times kept per day, for the typical (median) reply


def add_activity(work=None, longest=None, waits=(), peak=0, path=None, now=None):
    """Fold what the panel saw into today's stats.
    work: {sid: seconds working}. longest: {sid: longest unbroken working stretch}.
    waits: [(sid, seconds)] for each time Claude needed you, ended by your reply.
    peak: the most sessions working at once."""
    work, longest = work or {}, longest or {}
    if not (work or longest or waits or peak):
        return None

    def fn(day):
        for sid, secs in work.items():
            day["work_s"] = day.get("work_s", 0) + secs
            b = _by(day, sid)
            b["work_s"] = b.get("work_s", 0) + secs
        for sid, secs in longest.items():
            if secs > day.get("longest_s", 0):
                day["longest_s"], day["longest_sid"] = secs, sid
        for sid, secs in waits:
            day["asks"] = day.get("asks", 0) + 1
            day["wait_s"] = day.get("wait_s", 0) + secs
            day["waits"] = (day.get("waits", []) + [round(secs)])[-WAITS_KEPT:]
            if secs > day.get("longest_wait_s", 0):
                day["longest_wait_s"], day["longest_wait_sid"] = round(secs), sid
        if peak > day.get("peak", 0):
            day["peak"] = peak
    return _update_stats(fn, path, now)


def read_stats(path=None):
    return _read_json(path or STATS_PATH) or {}


def today_stats(path=None, now=None):
    return read_stats(path).get(today(now), {})


def duration_text(secs):
    secs = secs or 0
    if secs < 60:
        return f"{int(secs)} s" if secs >= 1 else "0 s"
    mins = int(secs // 60)
    if mins < 60:
        return f"{mins} min"
    h, m = divmod(mins, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _plural(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def _median(xs):
    xs = sorted(xs or [])
    if not xs:
        return None
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2


def _sessions(day):
    """Sessions you used today. Brief background runs (no prompt, under a
    minute of work, such as the summary helper) do not count."""
    return sum(1 for b in (day.get("by_session") or {}).values() if b.get("prompts") or b.get("work_s", 0) >= 60)


def _active(day):
    return bool(day.get("prompts") or day.get("work_s") or day.get("asks"))


def _week(data, key):
    """The up-to-seven active days before `key`, newest first."""
    return [data[k] for k in sorted((k for k in data if k < key), reverse=True) if _active(data[k])][:7]


def _avg(days, fn):
    vals = [v for v in (fn(d) for d in days) if v is not None]
    return sum(vals) / len(vals) if vals else None


def _trend(label, today_v, yday_v, week_v, fmt):
    parts = [f"{label} {fmt(today_v)}"]
    if yday_v is not None:
        parts.append(f"yesterday {fmt(yday_v)}")
    if week_v is not None:
        parts.append(f"week avg {fmt(week_v)}")
    return " · ".join(parts)


def stats_lines(data, key=None, labels=None):
    """Tooltip lines for the header. A line starting with "## " is a section head.
    data is the whole stats file, key the day to show (today by default)."""
    key = key or today()
    labels = labels or {}
    day = data.get(key, {})
    if not _active(day):
        return ["today", "nothing yet, a fresh start"]
    name = lambda sid: f" on {labels[sid]}" if sid in labels else ""
    lines = ["today",
             f"{_plural(day.get('prompts', 0), 'prompt')}, {_plural(_sessions(day), 'session')}",
             f"Claude worked {duration_text(day.get('work_s', 0))}"]
    if day.get("longest_s", 0) >= 60:
        lines.append(f"longest stretch {duration_text(day['longest_s'])}{name(day.get('longest_sid'))}")
    if day.get("peak", 0) > 1:
        lines.append(f"up to {day['peak']} sessions working at once")

    lines.append("## waiting on you")
    if day.get("asks"):
        lines.append(f"Claude needed you {_plural(day['asks'], 'time')}")
        lines.append(f"typical reply {duration_text(_median(day.get('waits')))}"
                     f" · longest {duration_text(day.get('longest_wait_s', 0))}{name(day.get('longest_wait_sid'))}")
        lines.append(f"{duration_text(day.get('wait_s', 0))} in all")
    else:
        lines.append("Claude has not had to wait on you")

    yday = data.get(time.strftime("%Y-%m-%d", time.localtime(time.mktime(time.strptime(key, "%Y-%m-%d")) - 43200)))
    yday = yday if yday and _active(yday) else None
    week = _week(data, key)
    if yday or week:
        lines.append("## trends")
        get = lambda d, k: (d or {}).get(k, 0) if d else None
        lines.append(_trend("prompts", day.get("prompts", 0), get(yday, "prompts"),
                            _avg(week, lambda d: d.get("prompts", 0)), lambda v: str(round(v))))
        lines.append(_trend("worked", day.get("work_s", 0), get(yday, "work_s"),
                            _avg(week, lambda d: d.get("work_s", 0)), duration_text))
        if day.get("waits"):
            lines.append(_trend("typical reply", _median(day["waits"]),
                                _median(yday.get("waits")) if yday else None,
                                _avg(week, lambda d: _median(d.get("waits"))), duration_text))
    return lines


def session_stats_line(day, sid):
    """One line for a card's tooltip: this session's share of today. Every card
    gets it, zeros included, so cards are easy to compare."""
    b = (day.get("by_session") or {}).get(sid) or {}
    return f"today: {_plural(b.get('prompts', 0), 'prompt')} · worked {duration_text(b.get('work_s', 0))}"


# ---- arranging Terminal windows ----
# The panel's arrange button tiles each session's Terminal window on the panel's
# display and docks the panel in a strip beside them. These helpers are pure:
# the AppleScript and the screen query live in widget.py.

ARRANGE_LAYOUTS = {"grid": "Grid", "focus": "One big, the rest beside it", "columns": "Side by side"}
ARRANGE_SIDES = ("right", "left")
ARRANGE_GAP = 8
FOCUS_SHARE = 0.6        # width the big window takes in the focus layout


def arrange_settings(path=None):
    """Saved arrange choices with defaults filled in."""
    cfg = _config(path)
    layout = cfg.get("arrange_layout")
    side = cfg.get("arrange_side")
    return {"layout": layout if layout in ARRANGE_LAYOUTS else "grid",
            "big": cfg.get("arrange_big") or None,
            "exclude": list(cfg.get("arrange_exclude") or []),
            "side": side if side in ARRANGE_SIDES else "right"}


def save_arrange(path=None, **fields):
    """Save any of layout, big, exclude, side."""
    _save_config_field(path, **{"arrange_" + k: v for k, v in fields.items()})


def toggle_exclude(session_id, path=None):
    """Leave a session out of arranging, or put it back. Returns True if now left out."""
    ex = arrange_settings(path)["exclude"]
    out = session_id not in ex
    ex = ex + [session_id] if out else [x for x in ex if x != session_id]
    save_arrange(path, exclude=ex)
    return out


def parse_screens(text):
    """JXA output, one 'frame x,y,w,h,visible x,y,w,h' line per screen in Cocoa
    coordinates (origin bottom left of the main screen, which comes first) ->
    usable area of each screen as (x, y, w, h) with the origin top left, as Tk
    and Terminal use. The usable area leaves out the menu bar and the Dock."""
    rows = []
    for line in text.strip().splitlines():
        try:
            nums = [float(v) for v in line.split(",")]
        except ValueError:
            continue
        if len(nums) == 8:
            rows.append(nums)
    if not rows:
        return []
    main_h = rows[0][3]
    return [(int(vx), int(main_h - vy - vh), int(vw), int(vh)) for *_, vx, vy, vw, vh in rows]


def parse_tab_windows(text):
    """'window id<TAB>tty' lines -> {tty: window id}."""
    out = {}
    for line in text.splitlines():
        wid, _, tty = line.strip().partition("\t")
        if wid.isdigit() and tty.startswith("/dev/"):
            out[tty] = int(wid)
    return out


def pick_screen(screens, x, y):
    """The screen holding point (x, y), else the first one."""
    for s in screens:
        if s[0] <= x < s[0] + s[2] and s[1] <= y < s[1] + s[3]:
            return s
    return screens[0] if screens else None


def split_area(screen, panel_w, side="right", gap=ARRANGE_GAP):
    """(area for the windows, strip for the panel), each (x, y, w, h)."""
    x, y, wd, h = screen
    strip = panel_w + 2 * gap
    if side == "left":
        return (x + strip - gap, y, wd - strip + gap, h), (x + gap, y + gap, panel_w, h - 2 * gap)
    return (x, y, wd - strip + gap, h), (x + wd - strip + gap, y + gap, panel_w, h - 2 * gap)


def _rows(n, area, gap):
    """n cells in rows that fill the area; a short last row stretches across.
    A wide area gets more columns, a tall one more rows."""
    x, y, wd, h = area
    if n <= 0:
        return []
    side = math.ceil(math.sqrt(n))
    cols = side if wd >= h else math.ceil(n / side)
    rows = math.ceil(n / cols)
    ch = (h - gap * (rows - 1)) / rows
    cells = []
    for r in range(rows):
        k = cols if r < rows - 1 else n - cols * (rows - 1)
        cw = (wd - gap * (k - 1)) / k
        for c in range(k):
            cells.append((x + c * (cw + gap), y + r * (ch + gap), cw, ch))
    return cells


def layout_rects(n, area, layout="grid", gap=ARRANGE_GAP):
    """n window rectangles inside area, as integer (left, top, right, bottom).
    The first rectangle is the big one in the focus layout."""
    x, y, wd, h = area
    inner = (x + gap, y + gap, wd - 2 * gap, h - 2 * gap)
    if n <= 0:
        return []
    if layout == "columns":
        cw = (inner[2] - gap * (n - 1)) / n
        cells = [(inner[0] + i * (cw + gap), inner[1], cw, inner[3]) for i in range(n)]
    elif layout == "focus" and n > 1:
        bw = inner[2] * FOCUS_SHARE
        rest = (inner[0] + bw + gap, inner[1], inner[2] - bw - gap, inner[3])
        cells = [(inner[0], inner[1], bw, inner[3])] + _rows(n - 1, rest, gap)
    else:
        cells = _rows(n, inner, gap)
    return [(round(cx), round(cy), round(cx + cw), round(cy + ch)) for cx, cy, cw, ch in cells]


def arrange_plan(sessions, tab_windows, settings):
    """Which Terminal windows to tile, in slot order: the chosen big session first,
    then the panel's order (sessions that need you are already at the top).
    Left-out sessions and sessions with no Terminal window are skipped, and a
    window holding several sessions as tabs gets one slot."""
    exclude = set(settings.get("exclude") or [])
    chosen = [s for s in sessions if s["session_id"] not in exclude]
    big = settings.get("big")
    chosen.sort(key=lambda s: s["session_id"] != big)      # stable: big first, rest as shown
    windows = []
    for s in chosen:
        wid = tab_windows.get(s.get("tty"))
        if wid is not None and wid not in windows:
            windows.append(wid)
    return windows


def bounds_script(moves):
    """AppleScript that restores and moves each (window id, (l, t, r, b)), then
    brings those windows forward. Terminal sizes a window in whole character
    cells and may round it larger than asked, so each window is measured after
    the move and moved once more, smaller by however much it overshot. A window
    that has closed meanwhile is skipped."""
    lines = ['tell application "Terminal"']
    for wid, (l, t, r, b) in moves:
        win = f"window id {int(wid)}"
        lines += ["try",
                  f"set miniaturized of {win} to false",
                  f"set bounds of {win} to {{{l}, {t}, {r}, {b}}}",
                  f"set actual to bounds of {win}",
                  f"set dl to (item 1 of actual) - {l}",
                  f"set dt to (item 2 of actual) - {t}",
                  f"set dr to (item 3 of actual) - {r}",
                  f"set db to (item 4 of actual) - {b}",
                  "if dl is not 0 or dt is not 0 or dr is not 0 or db is not 0 then",
                  f"set bounds of {win} to {{{l} - dl, {t} - dt, {r} - dr, {b} - db}}",
                  "end if",
                  "end try"]
    for wid, _ in reversed(moves):          # arranged windows above any others
        lines += ["try", f"set index of window id {int(wid)} to 1", "end try"]
    lines += ["activate", "end tell"]
    return "\n".join(lines)
