#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Minimal stand-in for the `herdr` CLI: state in $FAKE_HERDR_STATE (JSON), calls logged to $FAKE_HERDR_LOG."""
import json
import os
import sys

state_path = os.environ["FAKE_HERDR_STATE"]
state = json.load(open(state_path))
args = sys.argv[1:]
session = os.environ.get("HERDR_SESSION", "default")
with open(os.environ["FAKE_HERDR_LOG"], "a") as fh:
    fh.write(json.dumps({"session": session, "args": args}) + "\n")


def out(result):
    print(json.dumps({"id": "x", "result": result}))


def save():
    json.dump(state, open(state_path, "w"))


if args[:2] == ["plugin", "list"]:
    print(json.dumps({"id": "x", "result": {"plugins": state.get("plugins", [])}}))
    sys.exit(0)
if args[:2] == ["plugin", "install"]:
    ref = args[args.index("--ref") + 1] if "--ref" in args else ""
    pid = args[2].split("/")[-1]
    state["plugins"] = [p for p in state.get("plugins", []) if p["plugin_id"] != pid] + [
        {"plugin_id": pid, "source": {"kind": "github", "requested_ref": ref}}]
    save_path = state_path
    json.dump(state, open(save_path, "w"))
    print(json.dumps({"id": "x", "result": {}}))
    sys.exit(0)
if args == ["agent", "read", "--help"]:
    print(state.get("read_help", "      --format <FORMAT>\n          [possible values: text, ansi]"))
    sys.exit(0)
s = state["sessions"].setdefault(session, {"running": True, "workspaces": [], "agents": []})
cmd = args[:2]
if args[:2] == ["session", "list"]:
    print(json.dumps({"sessions": [{"name": n, "running": v["running"]} for n, v in state["sessions"].items()]}))
elif cmd == ["workspace", "list"]:
    out({"workspaces": [{"workspace_id": w["id"], "label": w["label"]} for w in s["workspaces"]]})
elif cmd == ["workspace", "create"]:
    wid = f"w{len(s['workspaces']) + 1}"
    label = args[args.index("--label") + 1]
    s["workspaces"].append({"id": wid, "label": label, "tabs": [{"tab_id": f"{wid}:t1", "label": "1"}],
                            "panes": [{"pane_id": f"{wid}:p1", "tab_id": f"{wid}:t1"}]})
    save()
    out({"tab": {"tab_id": f"{wid}:t1"}, "root_pane": {"pane_id": f"{wid}:p1"}})
elif cmd == ["tab", "rename"]:
    for w in s["workspaces"]:
        for t in w["tabs"]:
            if t["tab_id"] == args[2]:
                t["label"] = args[3]
    save()
    out({})
elif cmd == ["tab", "list"]:
    w = next(w for w in s["workspaces"] if w["id"] == args[args.index("--workspace") + 1])
    out({"tabs": w["tabs"]})
elif cmd == ["tab", "close"]:
    for w in s["workspaces"]:
        w["tabs"] = [t for t in w["tabs"] if t["tab_id"] != args[2]]
        w["panes"] = [p for p in w["panes"] if p["tab_id"] != args[2]]
    save()
    out({})
elif cmd == ["tab", "create"]:
    w = next(w for w in s["workspaces"] if w["id"] == args[args.index("--workspace") + 1])
    tid = f"{w['id']}:t{len(w['tabs']) + 1}"
    pid = f"{w['id']}:p{len(w['panes']) + 1}"
    w["tabs"].append({"tab_id": tid, "label": args[args.index("--label") + 1]})
    w["panes"].append({"pane_id": pid, "tab_id": tid})
    save()
    out({"tab": {"tab_id": tid}, "root_pane": {"pane_id": pid}})
elif cmd == ["pane", "list"]:
    w = next(w for w in s["workspaces"] if w["id"] == args[args.index("--workspace") + 1])
    out({"panes": w["panes"]})
elif cmd == ["pane", "split"]:
    wid = args[2].split(":")[0]
    w = next(w for w in s["workspaces"] if w["id"] == wid)
    tab = next(p["tab_id"] for p in w["panes"] if p["pane_id"] == args[2])
    pid = f"{wid}:p{len(w['panes']) + 1}"
    w["panes"].append({"pane_id": pid, "tab_id": tab})
    save()
    out({"pane": {"pane_id": pid}})
elif cmd == ["pane", "rename"]:
    for w in s["workspaces"]:
        for p in w["panes"]:
            if p["pane_id"] == args[2]:
                p["label"] = args[3]
    save()
    out({})
elif cmd == ["agent", "get"]:
    out({"agent": next((a for a in s["agents"] if args[2] in (a["name"], a["pane_id"])), None)})
elif cmd == ["workspace", "get"]:
    w = next((w for w in s["workspaces"] if w["id"] == args[2]), None)
    out({"workspace": {"workspace_id": w["id"], "label": w["label"]}} if w else {})
elif cmd == ["pane", "process-info"]:
    pane = args[args.index("--pane") + 1]
    a = next((a for a in s["agents"] if a["pane_id"] == pane), {})
    out({"process_info": {"foreground_process_group_id": a.get("pgid"), "foreground_processes": [{"name": "zsh"}]}})
elif cmd == ["tab", "get"]:
    t = next(t for w in s["workspaces"] for t in w["tabs"] if t["tab_id"] == args[2])
    out({"tab": t})
elif cmd == ["agent", "list"]:
    out({"agents": s["agents"]})
elif cmd == ["agent", "rename"] and state.get("rename_fails"):
    state["rename_fails"] -= 1
    save()
    print(json.dumps({"error": {"code": "agent_not_found", "message": "no such agent"}, "id": "x"}))
    sys.exit(1)
elif cmd == ["agent", "rename"]:
    for a in s["agents"]:
        if args[2] in (a.get("name"), a["pane_id"]):
            a["name"] = None if args[3] == "--clear" else args[3]
    save()
    out({})
elif cmd == ["agent", "read"]:
    print(next((a.get("screen", "") for a in s["agents"] if args[2] in (a["name"], a["pane_id"])), ""))
elif cmd == ["agent", "start"] and state.get("start_timeouts"):
    state["start_timeouts"] -= 1                # the typed command was lost, e.g. eaten by a shell prompt
    save()
    print(json.dumps({"error": {"code": "timeout", "message": "timed out waiting for agent startup"}, "id": "x"}))
    sys.exit(1)
elif cmd == ["agent", "start"] and state.get("start_slow"):
    pane = args[args.index("--pane") + 1]       # the agent runs, but Herdr gave up waiting and dropped its name
    s["agents"].append({"name": None, "agent": args[args.index("--kind") + 1], "pane_id": pane,
                        "agent_status": state["start_slow"], "workspace_id": pane.split(":")[0]})
    save()
    print(json.dumps({"error": {"code": "timeout", "message": "timed out waiting for agent startup"}, "id": "x"}))
    sys.exit(1)
elif cmd == ["agent", "start"]:
    pane = args[args.index("--pane") + 1]
    s["agents"].append({"name": args[2], "pane_id": pane, "agent_status": "idle", "workspace_id": pane.split(":")[0]})
    for w in s["workspaces"]:
        for p in w["panes"]:
            if p["pane_id"] == pane:
                p["agent"] = args[args.index("--kind") + 1]
    save()
    out({})
else:
    out({})
