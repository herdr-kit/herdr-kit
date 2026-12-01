# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Optional Herdr add-ons: plugins from GitHub and popup shortcuts.

The catalog (catalog.toml, shipped and updated with herdr-kit) lists recommended items; the user's
config picks which ones to have (`[plugins] install = [...]`) and may define its own `[[plugin]]`
items with the same fields. Sync only installs and upgrades; it never uninstalls on its own."""
import json
import re
import shutil
import tomllib

from . import herdr
from .reconcile import ROOT

KINDS = ("plugin", "popup")


def catalog():
    data = tomllib.loads((ROOT / "catalog.toml").read_text())
    return {i["id"]: i for i in data.get("item", [])}


def items(cfg):
    """Catalog merged with the user's own [[plugin]] items (same id = user wins)."""
    out = catalog()
    for i in cfg.custom_plugins:
        out[i["id"]] = {"kind": "plugin", **i}
    return out


def wanted(cfg):
    all_items = items(cfg)
    return [all_items[i] for i in cfg.plugins if i in all_items]


def validate(raw_items, install, errors):
    """Validation used by config.load (catalog ids + custom items)."""
    known = set(catalog())
    for n, i in enumerate(raw_items):
        where = f"plugin[{n}]"
        if not i.get("id"):
            errors.append(f"{where}: missing id")
            continue
        known.add(i["id"])
        kind = i.get("kind", "plugin")
        if kind not in KINDS:
            errors.append(f"plugin {i['id']!r}.kind = {kind!r}: use {' or '.join(KINDS)}")
        if kind == "plugin" and not i.get("source"):
            errors.append(f"plugin {i['id']!r}: missing source (GitHub owner/repo[/subdir])")
        for k in i.get("keys", []):
            if "key" not in k or not (k.get("action") or k.get("command")):
                errors.append(f"plugin {i['id']!r}: each keys entry needs key and action (or command for popups)")
    for i in install:
        if i != "recommended" and i not in known:
            errors.append(f"plugins.install: unknown item {i!r}; available: {', '.join(sorted(known))}")


def expand_install(install):
    """'recommended' in the install list stands for every recommended catalog item."""
    out = []
    for i in install:
        ids = [k for k, v in catalog().items() if v.get("recommended")] if i == "recommended" else [i]
        out += [x for x in ids if x not in out]
    return out


def installed():
    r = herdr.call(None, "plugin", "list", "--json", check=False)
    plugins = (r.get("result", {}) if isinstance(r, dict) else {}).get("plugins", [])
    return {p["plugin_id"]: p for p in plugins}


def vkey(ref):
    return tuple(int(x) for x in re.findall(r"\d+", ref or "")[:3])


def state(item, inst=None):
    """(state, detail): ok | missing | outdated | local | needs-tool for one wanted item."""
    if item.get("kind") == "popup":
        tool = item.get("requires")
        return ("ok", "") if not tool or shutil.which(tool) else ("needs-tool", tool)
    inst = installed() if inst is None else inst
    cur = inst.get(item["id"])
    if not cur:
        return "missing", ""
    src = cur.get("source") or {}
    if src.get("kind") == "local":
        return "local", "linked from a local folder; herdr-kit leaves it alone"
    have = src.get("requested_ref") or cur.get("version", "")
    want = item.get("ref")
    if want and have != want and (not vkey(have) or not vkey(want) or vkey(want) > vkey(have)):
        return "outdated", f"{have} -> {want}"
    return "ok", have


def install(item, log=print):
    args = ["plugin", "install", item["source"], "--yes"] + (["--ref", item["ref"]] if item.get("ref") else [])
    log(f"installing Herdr plugin {item['id']} {item.get('ref', '')} (may take a minute)…")
    try:
        herdr.call(None, *args, timeout=900)
        return True
    except herdr.HerdrError as e:
        log(f"  ! {item['id']}: {str(e)[:400]}")
        return False


def sync(cfg, log=print):
    """Install missing and upgrade outdated wanted plugins. Returns the number of failures."""
    inst = installed()
    failed = 0
    for item in wanted(cfg):
        st, detail = state(item, inst)
        if st in ("missing", "outdated"):
            failed += not install(item, log)
        elif st == "needs-tool":
            log(f"  {item['id']}: install `{detail}` to use its shortcut")
    return failed


def keybinding_entries(cfg):
    """(item id, key, toml lines) for every shortcut of the wanted items whose requirements are met."""
    out = []
    for item in wanted(cfg):
        for k in item.get("keys", []):
            if item.get("kind") == "popup":
                if item.get("requires") and not shutil.which(item["requires"]):
                    continue
                lines = ["[[keys.command]]", f"key = {json.dumps(k['key'])}", 'type = "popup"',
                         f"command = {json.dumps(k['command'])}", f"description = {json.dumps(k.get('description', item['id']))}"]
                lines += [f"{f} = {json.dumps(k[f])}" for f in ("width", "height") if f in k]
            else:
                lines = ["[[keys.command]]", f"key = {json.dumps(k['key'])}", 'type = "plugin_action"',
                         f"command = {json.dumps(item['id'] + '.' + k['action'])}",
                         f"description = {json.dumps(k.get('description', k['action']))}"]
            out.append((item["id"], k["key"], lines))
    return out
