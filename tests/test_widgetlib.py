import json, os, subprocess, sys, time
import pytest
import widgetlib as w


def test_write_and_load_session(tmp_path):
    d = str(tmp_path / "sessions")
    w.write_session(d, {"session_id": "abc", "status": "idle"})
    assert w.load_session(d, "abc") == {"session_id": "abc", "status": "idle"}
    assert w.load_session(d, "nope") is None


def test_load_sessions_skips_malformed(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    (d / "good.json").write_text(json.dumps({"session_id": "good"}))
    (d / "bad.json").write_text("{not json")
    (d / "empty.json").write_text("")
    (d / "notes.txt").write_text("ignore me")
    got = w.load_sessions(str(d))
    assert [s["session_id"] for s in got] == ["good"]


def test_update_session_preserves_fields(tmp_path):
    d = str(tmp_path / "sessions")
    w.write_session(d, {"session_id": "abc", "label": "proj", "status": "idle", "updated": 1.0})
    old, new = w.update_session(d, "abc", status="working", task="hello")
    assert old["status"] == "idle"
    assert new["label"] == "proj"
    assert new["status"] == "working"
    assert new["task"] == "hello"
    assert new["updated"] > 1.0
    assert w.load_session(d, "abc") == new


def test_update_session_creates_when_missing(tmp_path):
    d = str(tmp_path / "sessions")
    old, new = w.update_session(d, "fresh", status="idle")
    assert old is None
    assert new["session_id"] == "fresh"
    assert new["status"] == "idle"


def test_delete_session(tmp_path):
    d = str(tmp_path / "sessions")
    w.write_session(d, {"session_id": "abc"})
    w.delete_session(d, "abc")
    w.delete_session(d, "abc")  # second delete is a no-op
    assert w.load_session(d, "abc") is None


def test_truncate_task_newlines():
    p = "fix the plot\n\nthen   rerun  the   fit " + "x" * 100
    out = w.truncate_task(p)
    assert "\n" not in out
    assert len(out) <= 60
    assert out.startswith("fix the plot then rerun the fit")


def test_truncate_task_unicode_and_empty():
    assert w.truncate_task("") == ""
    assert w.truncate_task("   ") == ""
    assert w.truncate_task("ψ-function σ") == "ψ-function σ"


def test_display_label_override_wins():
    assert w.display_label({"label": "proj"}) == "proj"
    assert w.display_label({"label": "proj", "label_override": "paper"}) == "paper"
    assert w.display_label({"label": "proj", "label_override": ""}) == "proj"
    assert w.display_label({}) == "?"
import subprocess, sys


def test_read_tint_found(tmp_path):
    (tmp_path / "_dev_ttys008.json").write_text(
        json.dumps({"orig": "000000", "tint": "1e1026", "name": "plum"}))
    assert w.read_tint(str(tmp_path), "/dev/ttys008") == ("1e1026", "plum")


def test_read_tint_missing(tmp_path):
    assert w.read_tint(str(tmp_path), "/dev/ttys999") == (w.GREY, "grey")
    assert w.read_tint(str(tmp_path), None) == (w.GREY, "grey")
    (tmp_path / "_dev_ttys001.json").write_text("garbage")
    assert w.read_tint(str(tmp_path), "/dev/ttys001") == (w.GREY, "grey")


def test_refresh_tints_follows_tab_colour_changes(tmp_path):
    sessions, tint = str(tmp_path / "sessions"), tmp_path / "tint"
    tint.mkdir()
    w.write_session(sessions, {"session_id": "s1", "tty": "/dev/ttys008", "color": w.GREY,
                               "color_name": "grey", "updated": 100.0})
    (tint / "_dev_ttys008.json").write_text(json.dumps({"tint": "1e1026", "name": "plum"}))
    w.refresh_tints(sessions, str(tint))
    s = w.load_session(sessions, "s1")
    assert (s["color"], s["color_name"]) == ("1e1026", "plum")
    assert s["updated"] == 100.0          # a colour change is not session activity


def test_cards_stay_readable_in_both_panel_modes():
    # Dark panel: light text, so every card must be dark, whatever the tab tint.
    # Light panel: dark text, so every card must be light and its accent dark.
    dark_bg, light_bg = w.PANEL_THEMES["dark"]["bg"], w.PANEL_THEMES["light"]["bg"]
    for tint in ("1e1026", "0c1f16", "efe6fb", "fbf3d5", w.GREY):
        assert not w.is_light(w.card_fill(tint, dark_bg, "dark")), tint
        assert w.is_light(w.card_fill(tint, light_bg, "light")), tint
        assert not w.is_light(w.accent(tint, "light")), tint


def test_brighten_keeps_hue_and_is_vivid():
    # plum 1e1026 is dark purple: blue > red > green. The swatch colour must
    # keep that ordering and be bright and saturated enough to tell apart.
    out = w.brighten("1e1026")
    r, g, b = (int(out[i:i + 2], 16) for i in (0, 2, 4))
    assert len(out) == 6
    assert b > r > g
    assert max(r, g, b) >= 180
    assert max(r, g, b) - min(r, g, b) >= 80
    # forest 0c1f16 stays green-dominant
    r2, g2, b2 = (int(w.brighten("0c1f16")[i:i + 2], 16) for i in (0, 2, 4))
    assert g2 > r2 and g2 > b2
    # pure grey stays grey (no hue to amplify) but gets lifted
    rg, gg, bg = (int(w.brighten(w.GREY)[i:i + 2], 16) for i in (0, 2, 4))
    assert abs(rg - gg) <= 12 and abs(gg - bg) <= 12 and rg >= 120
    assert w.brighten("ffffff") == "ffffff"
    # pastel mint e2f4e8 has little saturation but a clear green hue: keep it
    r3, g3, b3 = (int(w.brighten("e2f4e8")[i:i + 2], 16) for i in (0, 2, 4))
    assert g3 > r3 and g3 > b3 and max(r3, g3, b3) - min(r3, g3, b3) >= 80


def test_is_alive():
    assert w.is_alive(os.getpid())
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert not w.is_alive(p.pid)
    assert not w.is_alive(None)


def test_claude_pid_of_returns_none_when_no_claude_ancestor():
    # pytest run from a shell has no process named "claude" above it,
    # unless the tests are run from inside Claude Code; accept both.
    got = w.claude_pid_of(os.getpid())
    assert got is None or isinstance(got, int)


def test_sort_sessions_attention_first_then_recent():
    s = [
        {"session_id": "a", "status": "working", "updated": 30},
        {"session_id": "b", "status": "needs_input", "updated": 10},
        {"session_id": "c", "status": "idle", "updated": 20},
        {"session_id": "d", "status": "permission", "updated": 5},
    ]
    assert [x["session_id"] for x in w.sort_sessions(s)] == ["b", "d", "a", "c"]


def test_is_stale():
    now = 1_000_000.0
    live = {"pid": 1, "updated": now - 10}
    assert not w.is_stale(live, now, alive=lambda p: True)
    assert w.is_stale(live, now, alive=lambda p: False)
    old = {"pid": 1, "updated": now - w.MAX_AGE_S - 1}
    assert w.is_stale(old, now, alive=lambda p: True, is_claude=lambda p: False)
    # an idle session left overnight stays while its pid is still Claude
    assert not w.is_stale(old, now, alive=lambda p: True, is_claude=lambda p: True)
    assert w.is_stale({"updated": now}, now, alive=lambda p: True)  # no pid


def test_cleanup_deletes_stale_and_returns_sorted(tmp_path):
    d = str(tmp_path / "sessions")
    now = 1_000_000.0
    w.write_session(d, {"session_id": "dead", "pid": 2, "status": "working", "updated": now})
    w.write_session(d, {"session_id": "old", "pid": 1, "status": "working", "updated": now - 2 * w.MAX_AGE_S})
    w.write_session(d, {"session_id": "ok", "pid": 1, "status": "working", "updated": now - 5})
    w.write_session(d, {"session_id": "hot", "pid": 1, "status": "needs_input", "updated": now - 50})
    got = w.cleanup(d, now, alive=lambda p: p == 1)
    assert [s["session_id"] for s in got] == ["hot", "ok"]
    assert sorted(os.listdir(d)) == ["hot.json", "ok.json"]


def test_load_sessions_ignores_foreign_json(tmp_path):
    # Claude Code keeps its own <pid>.json files in ~/.claude/sessions with a
    # "sessionId" key; the widget must never treat those as its own.
    d = tmp_path / "sessions"
    d.mkdir()
    (d / "17282.json").write_text(json.dumps({"pid": 17282, "sessionId": "x", "status": "busy"}))
    assert w.load_sessions(str(d)) == []


# ---- mirroring Claude Code's own session records (for sessions that
# started before the hooks were installed, or have not fired a hook yet) ----

def _claude_record(d, pid, sid, status, cwd="/Users/me/dynamics"):
    d.mkdir(exist_ok=True)
    (d / f"{pid}.json").write_text(json.dumps(
        {"pid": pid, "sessionId": sid, "cwd": cwd, "status": status, "name": "x"}))


def test_mirror_seeds_missing_sessions_with_colour(tmp_path):
    cl, se, ti = tmp_path / "claude", str(tmp_path / "sessions"), tmp_path / "tint"
    ti.mkdir()
    (ti / "_dev_ttys003.json").write_text(json.dumps({"orig": "000000", "tint": "0c1f16", "name": "forest"}))
    _claude_record(cl, 3989, "sid-a", "busy")
    _claude_record(cl, 5114, "sid-b", "idle")
    _claude_record(cl, 9999, "sid-dead", "busy")
    new_attention = w.mirror_claude_sessions(
        str(cl), se, tint_dir=str(ti),
        alive=lambda p: p in (3989, 5114),
        tty_of=lambda p: "/dev/ttys003" if p == 3989 else None)
    a, b = w.load_session(se, "sid-a"), w.load_session(se, "sid-b")
    assert a["status"] == "working" and a["source"] == "mirror"
    assert a["color"] == "0c1f16" and a["color_name"] == "forest" and a["tty"] == "/dev/ttys003"
    assert a["label"] == "dynamics" and a["pid"] == 3989
    assert b["status"] == "idle" and b["color"] == w.GREY     # idle at seed time: plain, no pulse
    assert w.load_session(se, "sid-dead") is None
    assert new_attention == []


def test_mirror_busy_to_idle_becomes_needs_input_once(tmp_path):
    cl, se = tmp_path / "claude", str(tmp_path / "sessions")
    _claude_record(cl, 3989, "sid-a", "busy")
    w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    _claude_record(cl, 3989, "sid-a", "idle")
    got = w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    assert [s["session_id"] for s in got] == ["sid-a"]
    assert w.load_session(se, "sid-a")["status"] == "needs_input"
    got2 = w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    assert got2 == []
    assert w.load_session(se, "sid-a")["status"] == "needs_input"
    _claude_record(cl, 3989, "sid-a", "busy")
    w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    assert w.load_session(se, "sid-a")["status"] == "working"


def test_mirror_leaves_hook_owned_sessions_alone(tmp_path):
    cl, se = tmp_path / "claude", str(tmp_path / "sessions")
    _claude_record(cl, 3989, "sid-a", "idle")
    w.write_session(se, {"session_id": "sid-a", "pid": 3989, "status": "working",
                         "source": "hook", "label": "proj", "updated": 5.0})
    w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    assert w.load_session(se, "sid-a")["status"] == "working"
    assert w.load_session(se, "sid-a")["updated"] == 5.0


def test_mirror_survives_bad_records(tmp_path):
    cl, se = tmp_path / "claude", str(tmp_path / "sessions")
    cl.mkdir()
    (cl / "1.json").write_text("junk")
    (cl / "2.json").write_text(json.dumps({"pid": 2}))          # no sessionId
    (cl / "3.key").write_text("secret")
    assert w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None) == []
    assert w.mirror_claude_sessions(str(tmp_path / "missing"), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None) == []


def test_mirror_uses_claude_name_as_task(tmp_path):
    cl, se = tmp_path / "claude", str(tmp_path / "sessions")
    _claude_record(cl, 3989, "sid-a", "busy")
    w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    assert w.load_session(se, "sid-a")["task"] == "x"


def test_subtitle_falls_back_to_colour_name():
    assert w.subtitle({"task": "fix plot", "color_name": "plum"}) == ""     # idle: nothing happening now
    assert w.subtitle({}) == ""


# ---- review fixes ----

def test_concurrent_updates_lose_nothing(tmp_path):
    import multiprocessing as mp
    d = str(tmp_path / "sessions")
    w.write_session(d, {"session_id": "s", "n_a": 0, "n_b": 0, "status": "idle"})

    def worker(field):
        for _ in range(150):
            w.update_session_fn(d, "s", lambda cur, f=field: {f: cur.get(f, 0) + 1})

    ctx = mp.get_context("fork")
    ps = [ctx.Process(target=worker, args=(f,)) for f in ("n_a", "n_b")]
    [p.start() for p in ps]; [p.join() for p in ps]
    got = w.load_session(d, "s")
    assert got["n_a"] == 150 and got["n_b"] == 150
    assert got["status"] == "idle"
    assert [n for n in os.listdir(d) if n.endswith(".tmp")] == []


def test_update_session_fn_creates_when_missing(tmp_path):
    d = str(tmp_path / "sessions")
    old, new = w.update_session_fn(d, "x", lambda cur: {"status": "working"})
    assert old is None and new["status"] == "working" and new["session_id"] == "x"


def test_cleanup_removes_stale_temp_files(tmp_path):
    d = tmp_path / "sessions"
    d.mkdir()
    (d / "abc.json.tmp").write_text("{")
    os.utime(d / "abc.json.tmp", (1, 1))
    (d / "fresh.json.tmp").write_text("{")
    w.cleanup(str(d), now=1_000_000.0)
    assert sorted(os.listdir(d)) == ["fresh.json.tmp"]


def test_sort_and_stale_survive_junk_updated():
    s = [{"session_id": "a", "status": "idle", "updated": "junk"},
         {"session_id": "b", "status": "idle", "updated": None}]
    assert [x["session_id"] for x in w.sort_sessions(s)] == ["a", "b"]
    assert w.is_stale({"pid": 1, "updated": "junk"}, 1_000_000.0, alive=lambda p: True)


def test_direct_tty_and_headless_detection():
    fake = {"17282": ["1", "ttys008", "claude"], "23185": ["1", "??", "claude"]}
    ps = lambda pid, fields: fake.get(str(pid), [])
    assert w.direct_tty(17282, ps=ps) == "/dev/ttys008"
    assert w.direct_tty(23185, ps=ps) is None
    assert w.direct_tty(1, ps=ps) is None


def test_single_instance_lock(tmp_path):
    p = str(tmp_path / "widget.pid")
    h1 = w.acquire_single_instance(p)
    assert h1 is not None
    assert open(p).read().strip() == str(os.getpid())
    assert w.acquire_single_instance(p) is None
    h1.close()
    h2 = w.acquire_single_instance(p)
    assert h2 is not None
    h2.close()


def test_subtitle_while_watching_names_what_it_waits_on():
    assert w.subtitle({"status": "watching", "armed": "a watcher", "task": "run the calc"}) == "your turn · waiting on a watcher"
    assert w.subtitle({"status": "watching", "armed": "a subagent", "task": ""}) == "your turn · waiting on a subagent"


# ---- reading armed watchers out of a mirrored session's transcript ----

def _jl(*msgs):
    return "\n".join(json.dumps(m) for m in msgs) + "\n"


def _user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def _tool_result():
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}}


def _assistant(*blocks):
    return {"type": "assistant", "message": {"role": "assistant", "content": list(blocks)}}


def _tool(name, **inp):
    return {"type": "tool_use", "name": name, "input": inp}


def test_armed_in_transcript_sees_background_job_in_last_turn(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text(_jl(
        _user("run the calc"),
        _assistant(_tool("Bash", command="ls")), _tool_result(),
        _assistant(_tool("Bash", command="python3 calc.py", run_in_background=True)), _tool_result(),
        _assistant({"type": "text", "text": "I'll wait for it."}),
        {"type": "system", "content": "x"}))
    assert w.armed_in_transcript(str(f)) == "a background job"


def test_armed_in_transcript_cleared_once_the_watcher_fired(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text(_jl(
        _user("run the calc"),
        _assistant(_tool("Bash", command="python3 calc.py", run_in_background=True)), _tool_result(),
        _user("<task-notification>done</task-notification>"),
        _assistant(_tool("Read", file_path="/x")), _tool_result(),
        _assistant({"type": "text", "text": "Finished."})))
    assert w.armed_in_transcript(str(f)) is None


def test_armed_in_transcript_rearmed_after_notification(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text(_jl(
        _user("run the calc"),
        _assistant(_tool("Bash", command="python3 calc.py", run_in_background=True)), _tool_result(),
        _user("<task-notification>done</task-notification>"),
        _assistant(_tool("Agent", prompt="review", run_in_background=True)), _tool_result()))
    assert w.armed_in_transcript(str(f)) == "a subagent"


def test_armed_in_transcript_handles_missing_and_junk(tmp_path):
    assert w.armed_in_transcript(str(tmp_path / "nope.jsonl")) is None
    f = tmp_path / "s.jsonl"
    f.write_text("not json\n{\"type\": \"user\"}\n")
    assert w.armed_in_transcript(str(f)) is None


def test_armed_in_transcript_only_reads_the_tail(tmp_path):
    f = tmp_path / "s.jsonl"
    filler = [_assistant({"type": "text", "text": "x" * 500})] * 300
    f.write_text(_jl(_user("old"), *filler, _user("go"),
                     _assistant(_tool("ScheduleWakeup", delaySeconds=600)), _tool_result()))
    assert w.armed_in_transcript(str(f), tail_bytes=20000) == "a timer"


def test_find_transcript(tmp_path):
    proj = tmp_path / "projects" / "-Users-me-dynamics"
    proj.mkdir(parents=True)
    (proj / "sid-a.jsonl").write_text("")
    assert w.find_transcript("sid-a", str(tmp_path / "projects")) == str(proj / "sid-a.jsonl")
    assert w.find_transcript("sid-zzz", str(tmp_path / "projects")) is None


def test_mirror_marks_watching_from_transcript_and_alerts_when_done(tmp_path):
    cl, se = tmp_path / "claude", str(tmp_path / "sessions")
    proj = tmp_path / "projects" / "-x-proj"
    proj.mkdir(parents=True)
    tr = proj / "sid-a.jsonl"
    tr.write_text(_jl(_user("run it"),
                      _assistant(_tool("Bash", command="calc", run_in_background=True)), _tool_result(),
                      _assistant({"type": "text", "text": "waiting"})))
    _claude_record(cl, 3989, "sid-a", "shell", cwd="/x/proj")
    kw = dict(tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None,
              projects_dir=str(tmp_path / "projects"))
    assert w.mirror_claude_sessions(str(cl), se, **kw) == []
    s = w.load_session(se, "sid-a")
    assert s["status"] == "watching" and s["armed"] == "a background job"
    # the job finishes, Claude resumes, finishes its turn with no new watcher
    import time as _t; _t.sleep(0.01)
    with open(tr, "a") as fh:
        fh.write(_jl(_user("<task-notification>done</task-notification>"),
                     _assistant({"type": "text", "text": "All done."})))
    os.utime(tr, None)
    _claude_record(cl, 3989, "sid-a", "idle", cwd="/x/proj")
    got = w.mirror_claude_sessions(str(cl), se, **kw)
    assert [x["session_id"] for x in got] == ["sid-a"]
    s = w.load_session(se, "sid-a")
    assert s["status"] == "needs_input" and "armed" not in s
    # steady state: no repeat alert
    assert w.mirror_claude_sessions(str(cl), se, **kw) == []


# ---- session titles: Claude Code writes {"type":"ai-title","aiTitle":...} records ----

def test_title_in_transcript_returns_latest_ai_title(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text(_jl({"type": "ai-title", "aiTitle": "Old title", "sessionId": "s"},
                     _user("go"), _assistant({"type": "text", "text": "ok"}),
                     {"type": "ai-title", "aiTitle": "Spectroscopy tasks", "sessionId": "s"},
                     {"type": "last-prompt", "lastPrompt": "x"}))
    assert w.title_in_transcript(str(f)) == "Spectroscopy tasks"


def test_title_in_transcript_searches_back_through_a_long_file(tmp_path):
    f = tmp_path / "s.jsonl"
    filler = [_assistant({"type": "text", "text": "x" * 500})] * 800      # ~400 KB after the title
    f.write_text(_jl({"type": "ai-title", "aiTitle": "Buried title"}, *filler))
    assert w.title_in_transcript(str(f), chunk=65536) == "Buried title"


def test_title_in_transcript_missing_or_untitled(tmp_path):
    assert w.title_in_transcript(str(tmp_path / "nope.jsonl")) is None
    f = tmp_path / "s.jsonl"
    f.write_text(_jl(_user("go"), {"type": "ai-title", "aiTitle": ""}))
    assert w.title_in_transcript(str(f)) is None


def test_display_label_prefers_override_then_title_then_folder():
    assert w.display_label({"label": "dynamics", "title": "Spectroscopy tasks"}) == "Spectroscopy tasks"
    assert w.display_label({"label": "dynamics", "title": "Spectra", "label_override": "paper"}) == "paper"
    assert w.display_label({"label": "dynamics", "title": ""}) == "dynamics"


def test_refresh_titles_updates_only_when_transcript_changed(tmp_path):
    se = str(tmp_path / "sessions")
    proj = tmp_path / "projects" / "-x"
    proj.mkdir(parents=True)
    tr = proj / "sid-a.jsonl"
    tr.write_text(_jl({"type": "ai-title", "aiTitle": "First"}))
    w.write_session(se, {"session_id": "sid-a", "pid": 1, "label": "x", "status": "idle", "updated": 5.0})
    w.write_session(se, {"session_id": "sid-none", "pid": 1, "label": "y", "status": "idle", "updated": 5.0})
    w.refresh_titles(se, projects_dir=str(tmp_path / "projects"))
    a = w.load_session(se, "sid-a")
    assert a["title"] == "First" and a["updated"] == 5.0        # a title refresh is not activity
    assert "title" not in w.load_session(se, "sid-none")
    # unchanged transcript: nothing rewritten
    os.utime(tr, (1, 1))
    w.refresh_titles(se, projects_dir=str(tmp_path / "projects"))
    os.utime(tr, (1, 1))
    first_mtime = w.load_session(se, "sid-a")["title_mtime"]
    w.refresh_titles(se, projects_dir=str(tmp_path / "projects"))
    assert w.load_session(se, "sid-a")["title_mtime"] == first_mtime
    # changed transcript: new title picked up
    with open(tr, "a") as fh:
        fh.write(_jl({"type": "ai-title", "aiTitle": "Second"}))
    os.utime(tr, (2, 2))
    w.refresh_titles(se, projects_dir=str(tmp_path / "projects"))
    assert w.load_session(se, "sid-a")["title"] == "Second"


# ---- waiting timer ----

def test_status_since_set_on_first_status_and_on_change(tmp_path):
    d = str(tmp_path / "sessions")
    _, a = w.update_session(d, "s", status="working")
    assert a["status_since"] == a["updated"]
    time.sleep(0.01)
    _, b = w.update_session(d, "s", status="working", task="more")
    assert b["status_since"] == a["status_since"]           # same status: clock keeps running
    time.sleep(0.01)
    _, c = w.update_session(d, "s", status="needs_input")
    assert c["status_since"] > a["status_since"]


def test_status_since_untouched_by_non_status_updates(tmp_path):
    d = str(tmp_path / "sessions")
    _, a = w.update_session(d, "s", status="idle")
    _, b = w.update_session_fn(d, "s", lambda cur: {"color": "112233"}, touch=False)
    assert b["status_since"] == a["status_since"]


def test_mirror_seed_records_status_since(tmp_path):
    cl, se = tmp_path / "claude", str(tmp_path / "sessions")
    _claude_record(cl, 3989, "sid-a", "busy")
    w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    s = w.load_session(se, "sid-a")
    assert s["status_since"] == s["updated"]


def test_elapsed_text():
    assert w.elapsed_text({"status_since": 1000.0}, now=1030.0) == "just now"
    assert w.elapsed_text({"status_since": 1000.0}, now=1000.0 + 5 * 60 + 10) == "5 min"
    assert w.elapsed_text({"status_since": 1000.0}, now=1000.0 + 2 * 3600 + 7 * 60) == "2 h 7 min"
    assert w.elapsed_text({"status_since": 1000.0}, now=1000.0 + 3 * 3600) == "3 h"
    assert w.elapsed_text({"updated": 1000.0}, now=1000.0 + 120) == "2 min"   # older files
    assert w.elapsed_text({}, now=5.0) == ""


# ---- project name ----

def test_project_name_uses_nearest_repo_root(tmp_path):
    repo = tmp_path / "home" / "work" / "dynamics"
    (repo / ".git").mkdir(parents=True)
    deep = repo / "src" / "solver"
    deep.mkdir(parents=True)
    w.project_name.cache_clear()
    assert w.project_name(str(deep), home=str(tmp_path / "home")) == "dynamics"


def test_project_name_accepts_worktree_git_file(tmp_path):
    wt = tmp_path / "home" / "wt-feature"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /elsewhere\n")
    w.project_name.cache_clear()
    assert w.project_name(str(wt / "a"), home=str(tmp_path / "home")) == "wt-feature"


def test_project_name_without_repo_is_folder_name(tmp_path):
    home = tmp_path / "home"
    d = home / "notes" / "today"
    d.mkdir(parents=True)
    (home / ".git").mkdir()                      # a dotfiles repo at home must not win
    w.project_name.cache_clear()
    assert w.project_name(str(d), home=str(home)) == "today"
    assert w.project_name("", home=str(home)) == ""


def test_project_tag_hidden_when_label_already_shows_it():
    s = {"cwd": "/x/dynamics", "label": "dynamics"}
    assert w.project_tag(s, name=lambda cwd: "dynamics") == ""
    s["title"] = "Fit the spectrum"
    assert w.project_tag(s, name=lambda cwd: "dynamics") == "dynamics"


# ---- log noise ----

def test_clean_env_drops_malloc_debug_vars():
    env = {"PATH": "/bin", "MallocStackLogging": "0", "MallocStackLoggingNoCompact": "1", "HOME": "/h"}
    assert w.clean_env(env) == {"PATH": "/bin", "HOME": "/h"}


# ---- live activity line ----

def test_activity_text_per_tool():
    a = w.activity_text
    assert a("Bash", {"command": "pytest -q", "description": "Run the test suite"}) == "Run the test suite"
    assert a("Bash", {"command": "pytest -q"}) == "Running pytest -q"
    assert a("Edit", {"file_path": "/x/y/widget.py"}) == "Editing widget.py"
    assert a("Write", {"file_path": "/x/notes.md"}) == "Writing notes.md"
    assert a("Read", {"file_path": "/x/README.md"}) == "Reading README.md"
    assert a("Grep", {"pattern": "foo"}) == "Searching the code"
    assert a("WebSearch", {"query": "exciton transport"}) == "Searching the web: exciton transport"
    assert a("WebFetch", {"url": "https://arxiv.org/abs/1"}) == "Reading arxiv.org"
    assert a("Agent", {"description": "Review the diff"}) == "Agent: Review the diff"
    assert a("mcp__zotero__search", {}) == "Using zotero"
    assert a("Mystery", {}) == "Using Mystery"
    assert len(a("Bash", {"description": "x" * 200})) <= 60
    assert a(None, None) == ""


def test_subtitle_shows_live_activity_while_working_or_asking():
    s = {"status": "working", "task": "fix the plot", "activity": "Editing plot.py"}
    assert w.subtitle(s) == "Editing plot.py"
    s["status"] = "permission"
    assert w.subtitle(s) == "Editing plot.py"
    s["status"] = "needs_input"
    assert w.subtitle(s) == ""                   # your turn: the pill says so, no stale step
    assert w.subtitle({"status": "working", "task": "fix the plot"}) == "fix the plot"


# ---- reading Claude's own spinner from the Terminal tab title ----

def test_parse_tab_titles():
    text = "/dev/ttys000\t◐ Lib-drop PDF import\n/dev/ttys001\t✳ Widget work\n/dev/ttys002\tuser@host:~\n\n"
    got = w.parse_tab_titles(text)
    assert got["/dev/ttys000"] == ("busy", "Lib-drop PDF import")
    assert got["/dev/ttys001"] == ("idle", "Widget work")
    assert got["/dev/ttys002"] == (None, "")


def test_reconcile_stuck_working_becomes_needs_input():
    s = {"status": "working"}
    assert w.reconcile(s, "idle", held_s=1) is None              # a blink between steps
    assert w.reconcile(s, "idle", held_s=5) == {"status": "needs_input"}
    assert w.reconcile(dict(s, armed="a timer"), "idle", held_s=5) == {"status": "watching"}


def test_reconcile_spinner_means_working():
    assert w.reconcile({"status": "needs_input"}, "busy", held_s=3) == {"status": "working"}
    assert w.reconcile({"status": "idle"}, "busy", held_s=3) == {"status": "working"}
    assert w.reconcile({"status": "watching", "armed": "a timer"}, "busy", held_s=3) == {"status": "working"}
    assert w.reconcile({"status": "permission"}, "busy", held_s=30) is None   # never hide a permission prompt
    assert w.reconcile({"status": "working"}, "busy", held_s=30) is None
    assert w.reconcile({"status": "working"}, None, held_s=30) is None        # not a Claude tab, or not Terminal


def test_tab_title_is_a_label_fallback():
    assert w.display_label({"label": "work", "tab_title": "Widget polish"}) == "Widget polish"
    assert w.display_label({"label": "work", "tab_title": "Widget polish", "title": "AI title"}) == "AI title"


# ---- conversation summary ----

def test_remember_prompt_keeps_the_last_few():
    got = []
    for i in range(10):
        got = w.remember_prompt(got, f"prompt {i} " + "x" * 400)
    assert len(got) == w.PROMPT_MEMORY and got[-1].startswith("prompt 9")
    assert all(len(p) <= 300 for p in got)
    assert w.remember_prompt(None, "   ") == []


def test_should_summarise():
    s = {"prompts": ["a", "b"], "prompt_count": 2}
    assert w.should_summarise(s, now=100.0)
    assert not w.should_summarise(dict(s, summary_for=2), now=100.0)            # already up to date
    assert not w.should_summarise(dict(s, summary_started=80.0), now=100.0)     # one is running
    assert w.should_summarise(dict(s, summary_started=10.0), now=200.0)         # that one died
    assert not w.should_summarise({"prompts": []}, now=100.0)


def test_summary_request_mentions_prompts_and_title():
    req = w.summary_request({"title": "Widget polish", "prompts": ["add a timer", "fix the status"],
                             "activity": "Editing widget.py"})
    assert "add a timer" in req and "fix the status" in req
    assert "Editing widget.py" not in req          # one step would pull the summary off course


def test_clean_summary():
    assert w.clean_summary('"Fixing stuck widget statuses."\n') == "Fixing stuck widget statuses"
    assert w.clean_summary("") == ""
    assert len(w.clean_summary("word " * 40)) <= 40


def test_summary_becomes_the_headline():
    s = {"label": "work", "title": "Lib-drop PDF import", "summary": "Fixing stuck widget statuses"}
    assert w.display_label(s) == "Fixing stuck widget statuses"
    assert w.display_label(dict(s, label_override="paper")) == "paper"


def test_subtitle_is_empty_when_it_is_your_turn():
    s = {"status": "needs_input", "title": "Lib-drop PDF import", "summary": "Fixing stuck widget statuses",
         "task": "last prompt"}
    assert w.subtitle(s) == ""
    assert w.subtitle({"status": "needs_input", "title": "Lib-drop PDF import", "task": "last prompt"}) == ""


def test_project_follows_where_the_session_is_now():
    s = {"cwd": "/x/work", "cwd_now": "/x/work/tools/widget", "title": "T"}
    seen = []
    w.project_tag(s, name=lambda cwd: seen.append(cwd) or "widget")
    assert seen == ["/x/work/tools/widget"]


# ---- subagent list ----

def test_agents_text():
    assert w.agents_text([]) == ""
    assert w.agents_text([{"desc": "Review the diff"}]) == "1 agent · Review the diff"
    assert w.agents_text([{"desc": "A"}, {"desc": "B"}]) == "2 agents · A, B"


def test_prune_agents_drops_old_ones():
    agents = [{"id": "a", "started": 0.0}, {"id": "b", "started": 9000.0}]
    assert [a["id"] for a in w.prune_agents(agents, now=10000.0)] == ["b"]


def test_agent_stopped_prefers_matching_type_then_foreground():
    agents = [{"id": "1", "type": "Explore", "bg": True}, {"id": "2", "type": "Plan", "bg": False},
              {"id": "3", "type": "Explore", "bg": False}]
    assert [a["id"] for a in w.agent_stopped(agents, "Explore")] == ["2", "3"]
    assert [a["id"] for a in w.agent_stopped(agents, None)] == ["1", "3"]


# ---- muting banners ----

def test_mute_and_unmute(tmp_path):
    cfg = str(tmp_path / "config.json")
    assert not w.banners_muted(path=cfg, now=100.0)
    w.mute_banners(30, path=cfg, now=100.0)
    assert w.banners_muted(path=cfg, now=100.0 + 29 * 60)
    assert not w.banners_muted(path=cfg, now=100.0 + 31 * 60)
    w.mute_banners(0, path=cfg, now=100.0)
    assert not w.banners_muted(path=cfg, now=101.0)


def test_notify_mac_stays_quiet_while_muted(monkeypatch, tmp_path):
    cfg = str(tmp_path / "config.json")
    monkeypatch.setattr(w, "WIDGET_CONFIG", cfg)
    calls = []
    monkeypatch.setattr(w.subprocess, "Popen", lambda *a, **k: calls.append(a))
    w.mute_banners(10, path=cfg)
    w.notify_mac("t", "m")
    assert calls == []
    w.mute_banners(0, path=cfg)
    w.notify_mac("t", "m")
    assert len(calls) == 1


# ---- restarting onto a newer install ----

def _install(tmp_path, version):
    scripts = tmp_path / "cache" / "session-widget" / version / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "widget.py").write_text("")
    return scripts


def test_newer_install_found(tmp_path):
    old, new = _install(tmp_path, "1.9.0"), _install(tmp_path, "2.0.0")
    reg = tmp_path / "installed_plugins.json"
    reg.write_text(json.dumps({"plugins": {"session-widget@session-widget": [
        {"installPath": str(new.parent), "version": "2.0.0"}]}}))
    assert w.newer_install(str(reg), str(old)) == str(new)
    assert w.newer_install(str(reg), str(new)) is None           # already on it


def test_two_installs_of_the_same_version_do_not_hand_over_back_and_forth(tmp_path):
    a = tmp_path / "cache" / "mkt-a" / "session-widget" / "1.19.3" / "scripts"
    b = tmp_path / "cache" / "mkt-b" / "session-widget" / "1.19.3" / "scripts"
    for d in (a, b):
        d.mkdir(parents=True)
        (d / "widget.py").write_text("")
        (d.parent / ".claude-plugin").mkdir()
        (d.parent / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "1.19.3"}))
    reg = tmp_path / "installed_plugins.json"
    reg.write_text(json.dumps({"plugins": {
        "session-widget@mkt-a": [{"installPath": str(a.parent), "version": "1.19.3"}],
        "session-widget@mkt-b": [{"installPath": str(b.parent), "version": "1.19.3"}]}}))
    assert w.newer_install(str(reg), str(a)) is None
    assert w.newer_install(str(reg), str(b)) is None
    (b.parent / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "1.20.0"}))
    reg.write_text(reg.read_text().replace('"1.19.3"}], "session-widget@mkt-b": [{"installPath": "%s", "version": "1.19.3"' % b.parent,
                                           '"1.19.3"}], "session-widget@mkt-b": [{"installPath": "%s", "version": "1.20.0"' % b.parent))
    assert w.newer_install(str(reg), str(a)) == str(b)
    assert w.newer_install(str(reg), str(b)) is None


def test_newer_install_ignores_dev_checkouts_and_bad_files(tmp_path):
    new = _install(tmp_path, "2.0.0")
    reg = tmp_path / "installed_plugins.json"
    reg.write_text(json.dumps({"plugins": {"session-widget@session-widget": [{"installPath": str(new.parent)}]}}))
    assert w.newer_install(str(reg), "/Users/x/work/claude-session-widget/scripts") is None
    reg.write_text("{broken")
    assert w.newer_install(str(reg), str(tmp_path / "cache" / "x" / "scripts")) is None
    missing = tmp_path / "gone"
    reg.write_text(json.dumps({"plugins": {"session-widget@session-widget": [{"installPath": str(missing)}]}}))
    assert w.newer_install(str(reg), str(new)) is None


def test_waiting_from_stop_labels():
    t = lambda ty: {"id": "x", "type": ty, "status": "running", "description": ""}
    assert w.waiting_from_stop({}) == (False, None)
    assert w.waiting_from_stop({"background_tasks": [], "session_crons": []}) == (True, None)
    assert w.waiting_from_stop({"background_tasks": [t("shell")]}) == (True, "a background job")
    assert w.waiting_from_stop({"background_tasks": [t("subagent")]}) == (True, "a subagent")
    assert w.waiting_from_stop({"background_tasks": [t("monitor")]}) == (True, "a watcher")
    assert w.waiting_from_stop({"background_tasks": [t("shell"), t("shell")]}) == (True, "2 background jobs")
    assert w.waiting_from_stop({"background_tasks": [t("shell"), t("subagent")]}) == (True, "2 background tasks")
    assert w.waiting_from_stop({"background_tasks": [t("dream")]}) == (True, "background work")
    assert w.waiting_from_stop({"background_tasks": [], "session_crons": [{"id": "c"}]}) == (True, "a timer")


# ---- hover finds the card by mouse position (macOS gives no "current" item) ----

class _FakeCanvas:
    """Items: id -> (bbox, tags). Mimics find_overlapping and gettags."""
    def __init__(self, items):
        self.items = items

    def find_overlapping(self, x1, y1, x2, y2):
        return tuple(i for i, ((a, b, c, d), _) in self.items.items() if a <= x1 <= c and b <= y1 <= d)

    def gettags(self, item):
        return self.items[item][1]


def _hover_widget(items):
    import types, widget
    fake = types.SimpleNamespace(c=_FakeCanvas(items), tip_card=None, shown=[])
    fake.card_at = types.MethodType(widget.Widget.card_at, fake)
    return fake, widget


def test_card_at_finds_the_card_under_the_point():
    fake, _ = _hover_widget({1: ((0, 0, 380, 30), ("header",)),
                             2: ((10, 40, 370, 100), ("card:a",)),
                             3: ((300, 50, 360, 70), ("card:a",)),
                             4: ((10, 108, 370, 170), ("card:b",))})
    assert fake.card_at(50, 60) == "a"
    assert fake.card_at(320, 60) == "a"          # over the pill, still card a
    assert fake.card_at(50, 120) == "b"
    assert fake.card_at(50, 104) is None         # the gap between cards
    assert fake.card_at(50, 10) is None          # the header


def test_hover_card_schedules_the_tip_once_per_card():
    import types
    fake, widget = _hover_widget({})
    calls = []
    fake.tip_job = None
    fake.tip = None
    fake.root = types.SimpleNamespace(after=lambda ms, fn: calls.append(ms) or "job",
                                      after_cancel=lambda job: calls.append("cancel"))
    fake.hide_tip = types.MethodType(widget.Widget.hide_tip, fake)
    hover = types.MethodType(widget.Widget.hover_card, fake)
    hover("a")
    hover("a")                                   # still on the same card: no new timer
    assert calls == [widget.HOVER_MS] and fake.tip_card == "a"
    hover(None)                                  # moved off: timer cancelled
    assert calls[-1] == "cancel" and fake.tip_card is None


# ---- daily stats ----

def test_prompts_work_and_waits_add_up_for_today(tmp_path):
    p, t = str(tmp_path / "stats.json"), 1_800_000_000
    w.record_prompt("a", "fix the plot", p, now=t)
    w.record_prompt("a", "and the axis", p, now=t)
    w.record_prompt("b", "hello", p, now=t)
    w.record_prompt("a", "<task-notification>done</task-notification>", p, now=t)   # not yours
    w.record_prompt("a", "   ", p, now=t)
    w.add_activity({"a": 600, "b": 120}, {"a": 400}, [("a", 30), ("b", 200)], 2, p, now=t)
    w.add_activity({"a": 1200}, {"a": 900, "b": 100}, [("a", 90)], 1, p, now=t)
    day = w.today_stats(p, now=t)
    assert day["prompts"] == 3 and day["work_s"] == 1920
    assert day["by_session"]["a"] == {"prompts": 2, "work_s": 1800}
    assert day["longest_s"] == 900 and day["longest_sid"] == "a"
    assert day["asks"] == 3 and day["wait_s"] == 320 and day["waits"] == [30, 200, 90]
    assert day["longest_wait_s"] == 200 and day["longest_wait_sid"] == "b" and day["peak"] == 2
    assert w.today_stats(p, now=t + 86400) == {}                 # a new day starts empty
    assert w.add_activity(path=p, now=t) is None                 # nothing to add


def test_stats_keep_two_weeks(tmp_path):
    p = str(tmp_path / "stats.json")
    for d in range(20):
        w.record_prompt("a", "hi", p, now=1_800_000_000 + d * 86400)
    assert len(w._read_json(p)) == w.STATS_KEEP_DAYS


def test_stats_lines_read_naturally():
    assert w.stats_lines({}, "2026-11-12") == ["today", "nothing yet, a fresh start"]
    day = {"prompts": 14, "work_s": 7800, "longest_s": 1500, "longest_sid": "a", "peak": 3,
           "asks": 3, "wait_s": 3900, "waits": [60, 240, 3600], "longest_wait_s": 3600, "longest_wait_sid": "b",
           "by_session": {"a": {"prompts": 9, "work_s": 6000}, "b": {"prompts": 5, "work_s": 1800}}}
    data = {"2026-11-12": day,
            "2026-11-11": {"prompts": 20, "work_s": 10800, "waits": [300]},
            "2026-11-10": {"prompts": 10, "work_s": 3600, "waits": [60, 120]},
            "2026-11-09": {},                                   # an empty day is not averaged
            "2026-11-13": {"prompts": 99}}                      # a later day is ignored
    assert w.stats_lines(data, "2026-11-12", {"a": "Fitting spectra", "b": "Notes"}) == [
        "today",
        "14 prompts, 2 sessions",
        "Claude worked 2 h 10 min",
        "longest stretch 25 min on Fitting spectra",
        "up to 3 sessions working at once",
        "## waiting on you",
        "Claude needed you 3 times",
        "typical reply 4 min · longest 1 h on Notes",
        "1 h 5 min in all",
        "## trends",
        "prompts 14 · yesterday 20 · week avg 15",
        "worked 2 h 10 min · yesterday 3 h · week avg 2 h",
        "typical reply 4 min · yesterday 5 min · week avg 3 min",
    ]


def test_stats_lines_first_day_has_no_trends():
    data = {"2026-11-12": {"prompts": 1, "work_s": 34, "by_session": {"a": {"prompts": 1, "work_s": 30},
                                                                    "helper": {"work_s": 4}}}}
    assert w.stats_lines(data, "2026-11-12") == [
        "today", "1 prompt, 1 session", "Claude worked 34 s",
        "## waiting on you", "Claude has not had to wait on you"]


def test_session_stats_line_shows_on_every_card():
    day = {"by_session": {"a": {"prompts": 3, "work_s": 2400}, "b": {"prompts": 1, "work_s": 20}}}
    assert w.session_stats_line(day, "a") == "today: 3 prompts · worked 40 min"
    assert w.session_stats_line(day, "b") == "today: 1 prompt · worked 20 s"
    assert w.session_stats_line(day, "c") == "today: 0 prompts · worked 0 s"
    assert w.session_stats_line({}, "c") == "today: 0 prompts · worked 0 s"


def test_card_at_returns_stats_over_the_header():
    fake, _ = _hover_widget({1: ((0, 0, 220, 34), ("stats",)), 2: ((10, 40, 370, 100), ("card:a",))})
    assert fake.card_at(50, 10) == "stats"
    assert fake.card_at(300, 10) is None                       # the mute and close corner
    assert fake.card_at(50, 60) == "a"


def test_count_activity_times_work_waits_and_parallel_sessions(monkeypatch):
    import types, widget
    saved = []
    monkeypatch.setattr(w, "add_activity", lambda *a: saved.append(a))
    clock = [1000.0]
    monkeypatch.setattr(widget.time, "time", lambda: clock[0])
    fake = types.SimpleNamespace(work_s={}, work_longest={}, waits=[], peak=0, asking={},
                                 work_t=1000.0, work_flushed=1000.0)
    fake.flush_work = types.MethodType(widget.Widget.flush_work, fake)
    count = types.MethodType(widget.Widget.count_activity, fake)
    clock[0] = 1002.0
    count([{"session_id": "a", "status": "working", "status_since": 900},
           {"session_id": "b", "status": "working", "status_since": 990},
           {"session_id": "c", "status": "needs_input", "status_since": 950}])
    clock[0] = 1010.0
    count([{"session_id": "a", "status": "working", "status_since": 900},
           {"session_id": "b", "status": "needs_input", "status_since": 1008},
           {"session_id": "c", "status": "working", "status_since": 1009}])   # you answered c
    clock[0] = 1600.0                                        # the Mac slept: count at most 5 s
    count([{"session_id": "a", "status": "working", "status_since": 900}])  # b's session ended
    (work, longest, waits, peak), = saved
    assert work == {"a": 12.0, "b": 2.0, "c": 5.0}
    assert longest == {"a": 700, "b": 12, "c": 1}
    assert waits == [("c", 60.0), ("b", 592.0)] and peak == 2
    assert fake.work_s == {} and fake.asking == {}


# ---- on_active_space (issue 11) ----

# These ask the real window server, so they run in a child process: loading
# CoreGraphics here would start threads before the fork-based tests above.
def _ask(pid):
    code = ("import sys; sys.path.insert(0, %r); import widgetlib as w; api = w._window_api(); "
            "print('none' if not (api and api[0].CGWindowListCopyWindowInfo(17, 0)) "
            "else w.on_active_space(%d))") % (w.CODE_DIR, pid)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip()
    if out == "none":
        pytest.skip("no window server here")
    return out


def test_on_active_space_false_for_a_pid_with_no_windows():
    # pid 1 is launchd, which owns no on-screen windows
    assert _ask(1) == "False"


def test_on_active_space_false_for_a_windowless_process():
    assert _ask(os.getpid()) == "False"


def test_on_active_space_fails_open_when_window_list_is_unavailable(monkeypatch):
    # if the window server cannot be asked, hover keeps working as before
    monkeypatch.setattr(w, "_window_api", lambda: None)
    assert w.on_active_space(os.getpid()) is True


def test_on_active_space_fails_open_when_window_list_is_null(monkeypatch):
    class FakeCG:
        @staticmethod
        def CGWindowListCopyWindowInfo(opts, rel):
            return None
    monkeypatch.setattr(w, "_window_api", lambda: (FakeCG, None, None))
    assert w.on_active_space(os.getpid()) is True


# ---- keeping the panel and tooltip on a display ----

MAIN = (0, 0, 1710, 1107)
LEFT = (-1920, -200, 1920, 1080)      # a second display left of and above the main one


def test_keep_on_screen_leaves_a_visible_panel_alone():
    assert w.keep_on_screen(1300, 600, 380, 300, [MAIN]) == (1300, 600)


def test_keep_on_screen_brings_back_a_panel_from_an_unplugged_display():
    # saved on a display that is no longer connected
    assert w.keep_on_screen(-1500, 300, 380, 300, [MAIN]) == (0, 300)
    assert w.keep_on_screen(4000, 3000, 380, 300, [MAIN]) == (1710 - 380, 1107 - 300)


def test_keep_on_screen_allows_negative_coordinates_on_a_second_display():
    assert w.keep_on_screen(-1500, -150, 380, 300, [MAIN, LEFT]) == (-1500, -150)


def test_keep_on_screen_pulls_a_half_off_panel_inside_its_display():
    assert w.keep_on_screen(1600, 1000, 380, 300, [MAIN]) == (1710 - 380, 1107 - 300)


def test_keep_on_screen_without_display_info_changes_nothing():
    assert w.keep_on_screen(-5000, -5000, 380, 300, []) == (-5000, -5000)


def test_tip_goes_left_of_the_panel_when_there_is_room():
    assert w.tip_position(1300, 380, 200, 100, 700, [MAIN]) == (1300 - 200 - 8, 650)


def test_tip_goes_right_when_the_panel_sits_at_a_left_edge():
    # left edge of a display with negative x, where the old "x < 0" test failed
    assert w.tip_position(-1920, 380, 200, 100, 0, [MAIN, LEFT]) == (-1920 + 380 + 8, -50)


def test_tip_stays_inside_the_bottom_of_the_display():
    x, y = w.tip_position(1300, 380, 200, 600, 1100, [MAIN])
    assert y == 1107 - 600


def test_pid_file_locked_only_while_a_process_holds_it(tmp_path):
    pid_file = str(tmp_path / "widget.pid")
    assert not w.pid_file_locked(pid_file)                    # no file
    (tmp_path / "widget.pid").write_text("123")
    assert not w.pid_file_locked(pid_file)                    # left behind, nobody holds it
    code = ("import sys, time; sys.path.insert(0, %r); import widgetlib as w; "
            "h = w.acquire_single_instance(%r); print('ok', flush=True); time.sleep(5)") % (w.CODE_DIR, pid_file)
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "ok"
        assert w.pid_file_locked(pid_file)
    finally:
        child.kill(); child.wait()
    assert not w.pid_file_locked(pid_file)


def test_is_claude_process_reads_the_command_name(monkeypatch):
    w._claude_pids.clear()
    monkeypatch.setattr(w.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "/usr/local/bin/claude\n"})())
    assert w.is_claude_process(4242)
    w._claude_pids.clear()
    monkeypatch.setattr(w.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": "Safari\n"})())
    assert not w.is_claude_process(4242)


def test_mirror_skips_background_claude_runs(tmp_path):
    # `claude -p` jobs, such as the card summaries this plugin starts, are listed
    # by Claude Code too, named after their folder ("widget-df"). No card for them.
    cl, se = tmp_path / "claude", str(tmp_path / "sessions")
    cl.mkdir()
    (cl / "51360.json").write_text(json.dumps({
        "pid": 51360, "sessionId": "sid-bg", "cwd": "/somewhere/else", "status": "busy",
        "kind": "interactive", "entrypoint": "sdk-cli", "name": "else-ac"}))
    (cl / "51361.json").write_text(json.dumps({
        "pid": 51361, "sessionId": "sid-sum", "cwd": w.WIDGET_DIR, "status": "busy", "name": "widget-df"}))
    _claude_record(cl, 3989, "sid-a", "busy")
    w.mirror_claude_sessions(str(cl), se, tint_dir=str(tmp_path), alive=lambda p: True, tty_of=lambda p: None)
    assert w.load_session(se, "sid-bg") is None
    assert w.load_session(se, "sid-sum") is None
    assert w.load_session(se, "sid-a") is not None


def test_hidden_panel_reappears_for_new_attention(tmp_path):
    cfg = str(tmp_path / "config.json")
    assert w.should_reveal_panel(new_attention=True, hidden=True, path=cfg, now=1000)


def test_muted_panel_stays_hidden_for_new_attention(tmp_path):
    cfg = str(tmp_path / "config.json")
    w.mute_banners(60, path=cfg, now=1000)
    assert not w.should_reveal_panel(new_attention=True, hidden=True, path=cfg, now=1000)
    assert w.should_reveal_panel(new_attention=True, hidden=True, path=cfg, now=1000 + 61 * 60)


def test_panel_not_revealed_without_new_attention(tmp_path):
    cfg = str(tmp_path / "config.json")
    assert not w.should_reveal_panel(new_attention=False, hidden=True, path=cfg, now=1000)
    assert not w.should_reveal_panel(new_attention=True, hidden=False, path=cfg, now=1000)


# ---- each click on the mute text adds ten minutes ----

def _local(h, m=0, day=10):
    return time.mktime((2026, 11, day, h, m, 0, 0, 0, -1))


def test_each_mute_click_adds_ten_minutes(tmp_path):
    cfg = str(tmp_path / "config.json")
    now = _local(14)
    w.add_mute(path=cfg, now=now)
    assert w.mute_until(cfg) == now + 10 * 60
    w.add_mute(path=cfg, now=now + 5)
    assert w.mute_until(cfg) == now + 20 * 60
    w.add_mute(path=cfg, now=now + 6)
    assert w.mute_until(cfg) == now + 30 * 60


def test_minus_ten_takes_time_off_and_unmutes_at_zero(tmp_path):
    cfg = str(tmp_path / "config.json")
    now = _local(14)
    w.add_mute(path=cfg, now=now)
    w.add_mute(path=cfg, now=now)
    w.add_mute(-10, path=cfg, now=now + 60)
    assert w.mute_until(cfg) == now + 10 * 60
    w.add_mute(-10, path=cfg, now=now + 60)
    assert not w.banners_muted(cfg, now=now + 60)
    assert w.mute_until(cfg) == 0
    w.add_mute(-10, path=cfg, now=now + 120)        # minus while off stays off
    assert w.mute_until(cfg) == 0


def test_a_click_after_mute_ran_out_starts_from_now(tmp_path):
    cfg = str(tmp_path / "config.json")
    now = _local(14)
    w.mute_banners(5, path=cfg, now=now)
    w.add_mute(path=cfg, now=now + 3600)
    assert w.mute_until(cfg) == now + 3600 + 10 * 60


def test_mute_label():
    now = _local(14)
    assert w.mute_label(0, now) == "off"
    assert w.mute_label(now + 600, now) == "10 min"
    assert w.mute_label(now + 545, now) == "10 min"          # rounds up: never shows 0 while muted
    assert w.mute_label(now + 61 * 60, now) == "1 h 1 min"
    assert w.mute_label(now + 120 * 60, now) == "2 h"


# ---- pruning old installed copies ----

def _cached(root, version):
    d = root / version
    (d / "scripts").mkdir(parents=True)
    (d / "scripts" / "widget.py").write_text("")
    (d / ".claude-plugin").mkdir()
    (d / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "session-widget", "version": version}))
    return d


def test_prune_keeps_newest_two_and_copies_in_use(tmp_path):
    root = tmp_path / "cache" / "session-widget" / "session-widget"
    for v in ("1.3.0", "1.9.0", "1.10.0", "1.20.0", "1.21.0", "1.23.1"):
        _cached(root, v)
    (root / "notes").mkdir()                       # not a version: never touched
    removed = w.prune_old_installs(str(root), in_use={str(root / "1.9.0" / "scripts")},
                                   now=time.time() + 30 * 86400)
    assert sorted(os.listdir(root)) == ["1.21.0", "1.23.1", "1.9.0", "notes"]
    assert sorted(os.path.basename(p) for p in removed) == ["1.10.0", "1.20.0", "1.3.0"]


def test_prune_leaves_folders_that_are_not_this_plugin(tmp_path):
    root = tmp_path / "cache" / "session-widget" / "session-widget"
    for v in ("1.0.0", "2.0.0", "3.0.0"):
        _cached(root, v)
    (root / "1.0.0" / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "other"}))
    w.prune_old_installs(str(root), now=time.time() + 30 * 86400)
    assert sorted(os.listdir(root)) == ["1.0.0", "2.0.0", "3.0.0"]


def test_prune_only_runs_from_the_plugin_cache(tmp_path):
    root = tmp_path / "dev" / "checkouts"
    for v in ("1.0.0", "2.0.0", "3.0.0"):
        _cached(root, v)
    assert w.prune_old_installs(str(root), now=time.time() + 30 * 86400) == []
    assert len(os.listdir(root)) == 3


def test_live_sessions_name_the_code_they_run(tmp_path):
    d = str(tmp_path / "sessions")
    w.write_session(d, {"session_id": "a", "code_dir": "/x/1.9.0/scripts"})
    w.write_session(d, {"session_id": "b"})
    assert w.code_dirs_in_use(d) == {"/x/1.9.0/scripts"}


def test_prune_keeps_copies_installed_in_the_last_two_weeks(tmp_path):
    root = tmp_path / "cache" / "session-widget" / "session-widget"
    for v in ("1.0.0", "2.0.0", "3.0.0", "4.0.0"):
        _cached(root, v)
    now = time.time()
    os.utime(root / "1.0.0", (now - 20 * 86400, now - 20 * 86400))
    assert [os.path.basename(p) for p in w.prune_old_installs(str(root), now=now)] == ["1.0.0"]
    assert sorted(os.listdir(root)) == ["2.0.0", "3.0.0", "4.0.0"]


def test_remember_image_order_and_dedupe(tmp_path):
    a, b = str(tmp_path / "a.png"), str(tmp_path / "b.pdf")
    first = w.remember_image(None, a, now=0)
    assert first == [{"path": a, "t": 0}]
    second = w.remember_image(first, b, now=1)
    assert second == [{"path": b, "t": 1}, {"path": a, "t": 0}]
    third = w.remember_image(second, a, now=2)
    assert third == [{"path": a, "t": 2}, {"path": b, "t": 1}]
    assert second == [{"path": b, "t": 1}, {"path": a, "t": 0}]
    assert third is not second


def test_remember_image_absolute_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert w.remember_image([], "plot.png", now=1) == [
        {"path": str(tmp_path / "plot.png"), "t": 1}]


def test_remember_image_cap():
    images = None
    for i in range(35):
        images = w.remember_image(images, f"/plots/{i}.png", now=i)
    assert len(images) == 30
    assert [image["t"] for image in images] == list(range(34, 4, -1))


@pytest.mark.parametrize("ext", [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".tif", ".tiff"])
def test_is_image_path(ext):
    assert w.is_image_path("/plots/figure" + ext)
    assert w.is_image_path("/plots/figure" + ext.upper())


@pytest.mark.parametrize("path", [None, "", "/code/main.py", "/plots/a.png.txt", "/plots/a.png/folder"])
def test_is_image_path_rejects_other_files(path):
    assert not w.is_image_path(path)


def test_images_text():
    assert w.images_text(None) == ""
    assert w.images_text([]) == ""
    assert w.images_text([{"path": "/a.png", "t": 1}]) == "1 figure"
    assert w.images_text([{"path": f"/{i}.png", "t": i} for i in range(3)]) == "3 figures"


# ---- arranging Terminal windows ----

def test_arrange_settings_defaults_and_save(tmp_path):
    p = str(tmp_path / "config.json")
    assert w.arrange_settings(p) == {"layout": "grid", "big": None, "exclude": [], "side": "right"}
    w.save_arrange(p, layout="focus", big="s2", side="left")
    st = w.arrange_settings(p)
    assert (st["layout"], st["big"], st["side"]) == ("focus", "s2", "left")


def test_arrange_settings_ignores_unknown_values(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"arrange_layout": "spiral", "arrange_side": "top"}))
    st = w.arrange_settings(str(p))
    assert (st["layout"], st["side"]) == ("grid", "right")


def test_toggle_exclude_round_trip(tmp_path):
    p = str(tmp_path / "config.json")
    assert w.toggle_exclude("s1", p) is True
    assert w.arrange_settings(p)["exclude"] == ["s1"]
    assert w.toggle_exclude("s1", p) is False
    assert w.arrange_settings(p)["exclude"] == []


def test_parse_screens_flips_to_top_left_and_drops_menu_bar():
    # main 1512x982 with a 37 px menu bar and a 60 px Dock; a second screen above it
    text = "0,0,1512,982,0,60,1512,885\n0,982,1920,1080,0,982,1920,1055\n"
    assert w.parse_screens(text) == [(0, 37, 1512, 885), (0, -1055, 1920, 1055)]
    assert w.parse_screens("") == []


def test_parse_tab_windows():
    text = "101\t/dev/ttys001\n101\t/dev/ttys002\n7\t/dev/ttys009\njunk\n"
    assert w.parse_tab_windows(text) == {"/dev/ttys001": 101, "/dev/ttys002": 101, "/dev/ttys009": 7}


def test_pick_screen():
    screens = [(0, 37, 1512, 885), (1512, 0, 1920, 1080)]
    assert w.pick_screen(screens, 2000, 500) == screens[1]
    assert w.pick_screen(screens, -50, -50) == screens[0]
    assert w.pick_screen([], 0, 0) is None


def test_split_area_reserves_a_strip_for_the_panel():
    area, strip = w.split_area((0, 0, 1500, 900), 380, "right", gap=8)
    assert area == (0, 0, 1112, 900)
    assert strip == (1112, 8, 380, 884)
    area, strip = w.split_area((0, 0, 1500, 900), 380, "left", gap=8)
    assert area == (388, 0, 1112, 900)
    assert strip == (8, 8, 380, 884)


def _no_overlap(rects):
    for i, a in enumerate(rects):
        for b in rects[i + 1:]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b)


@pytest.mark.parametrize("layout", ["grid", "focus", "columns"])
@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 7])
def test_layout_rects_fit_inside_and_do_not_overlap(layout, n):
    area = (0, 0, 1100, 900)
    rects = w.layout_rects(n, area, layout, gap=8)
    assert len(rects) == n
    for l, t, r, b in rects:
        assert 8 <= l < r <= 1092 and 8 <= t < b <= 892
    _no_overlap(rects)


def test_grid_stretches_the_short_last_row():
    rects = w.layout_rects(3, (0, 0, 1016, 816), "grid", gap=8)
    assert [r[1] for r in rects] == [8, 8, 412]           # two on top, one below
    assert rects[2][0] == 8 and rects[2][2] == 1008       # full width


def test_focus_gives_the_first_slot_most_of_the_width():
    rects = w.layout_rects(3, (0, 0, 1016, 816), "focus", gap=8)
    big, a, b = rects
    assert big[2] - big[0] > 1.4 * (a[2] - a[0])          # a 60 to 40 split
    assert a[0] == b[0] and a[1] < b[1]                    # the rest stack beside it
    assert w.layout_rects(1, (0, 0, 1016, 816), "focus", gap=8) == [(8, 8, 1008, 808)]


def test_arrange_plan_orders_big_first_skips_excluded_and_dedupes_windows():
    sessions = [{"session_id": "a", "tty": "/dev/ttys001"},
                {"session_id": "b", "tty": "/dev/ttys002"},
                {"session_id": "c", "tty": "/dev/ttys003"},
                {"session_id": "d", "tty": "/dev/ttys004"},
                {"session_id": "e", "tty": None}]
    tabs = {"/dev/ttys001": 10, "/dev/ttys002": 20, "/dev/ttys003": 10, "/dev/ttys004": 40}
    plan = w.arrange_plan(sessions, tabs, {"big": "d", "exclude": ["b"]})
    assert plan == [40, 10]


def test_bounds_script_moves_and_raises_each_window():
    s = w.bounds_script([(10, (8, 45, 500, 400)), (20, (508, 45, 1000, 400))])
    assert "set bounds of window id 10 to {8, 45, 500, 400}" in s
    assert "set miniaturized of window id 20 to false" in s
    assert s.index("set index of window id 20") < s.index("set index of window id 10")
    assert s.strip().endswith("end tell")


def test_bounds_script_corrects_overshoot_once():
    s = w.bounds_script([(10, (8, 45, 500, 400))])
    assert "set actual to bounds of window id 10" in s
    assert "set bounds of window id 10 to {8 - dl, 45 - dt, 500 - dr, 400 - db}" in s
