"""The sign a browser tab shows while AgentOS is driving it.

In a browser the user can see (attach mode, or managed with ``headless =
false``) nothing tells them which tab the agent is working in. A marked tab
carries a prefix on its title, so it stands out in the tab strip, and a frame
with a label over the page.

It is drawn by a script in the page. A real Chrome tab group is out of reach:
the DevTools protocol has no command for one, only an extension can make it.

The sign takes itself down when nothing renews it for :data:`MARK_TTL_MS`, so a
gateway that died mid-turn leaves no tab claiming to be under control.

This module only holds the scripts and the title prefix;
:mod:`agentos.tools.agent_browser` runs them.
"""

from __future__ import annotations

import base64
import json
from typing import Any

#: In front of the page's own title. The word joiner (U+2060, invisible) after
#: the name keeps ordinary page text that says "🤖 AgentOS · " from matching.
TITLE_PREFIX = "🤖 AgentOS⁠ · "

#: Longer than a model usually thinks between two actions; the end of the turn
#: takes the sign down sooner.
MARK_TTL_MS = 120_000

# Styles are set through the CSSOM and text through textContent, so a page's
# CSP or Trusted Types policy does not block them. The host is aria-hidden with
# a closed shadow root: it is in neither the accessibility snapshot nor
# innerText, and pointer events pass through it. A page that keeps putting its
# own title back wins after `budget` rounds instead of looping with us.
#
# Several AgentOS sessions can work in one tab of a shared Chrome, so the sign
# keeps a timer per owner and comes down with the last one. It answers with its
# own random id: a session that gets another id than last time has moved to
# another page or tab.
_MARK_JS = """((PREFIX, TTL, OWNER) => {
  const KEY = "__agentosControl";
  if (window[KEY]) return window[KEY].renew(OWNER);
  const id = Math.random().toString(36).slice(2);
  const owners = new Map();
  const strip = (title) => title.split(PREFIX).join("");
  const host = document.createElement("div");
  host.setAttribute("aria-hidden", "true");
  host.style.cssText = "all:initial;position:fixed;inset:0;z-index:2147483647;"
    + "pointer-events:none;box-sizing:border-box;border:3px solid #39ff14";
  const label = document.createElement("div");
  label.textContent = "AgentOS is controlling this tab";
  label.style.cssText = "position:absolute;left:50%;bottom:10px;"
    + "transform:translateX(-50%);padding:5px 12px;border-radius:999px;"
    + "background:#111;color:#39ff14;font:600 12px system-ui,sans-serif;white-space:nowrap";
  host.attachShadow({mode: "closed"}).append(label);
  let budget = 0;
  const tag = () => {
    if (document.title.startsWith(PREFIX) || budget-- <= 0) return;
    document.title = PREFIX + strip(document.title);
  };
  const observer = new MutationObserver(tag);
  const clear = (owner) => {
    clearTimeout(owners.get(owner));
    if (!owners.delete(owner) || owners.size) return;
    observer.disconnect();
    host.remove();
    document.title = strip(document.title);
    delete window[KEY];
  };
  const hide = () => { host.style.visibility = "hidden"; };
  const renew = (owner) => {
    clearTimeout(owners.get(owner));
    owners.set(owner, setTimeout(clear, TTL, owner));
    budget = 50;
    host.style.visibility = "visible";
    if (!host.isConnected) document.documentElement.append(host);
    tag();
    return id;
  };
  Object.defineProperty(window, KEY, {value: {id, renew, clear, hide}, configurable: true});
  renew(OWNER);
  observer.observe(document.head || document.documentElement,
    {subtree: true, childList: true, characterData: true});
  return id;
})"""


def _eval_args(script: str) -> list[str]:
    # base64: the engine may be a .cmd shim on Windows, which mangles quotes.
    return ["--base64", base64.b64encode(script.encode()).decode()]


def mark_args(owner: str) -> list[str]:
    """``eval`` arguments that put *owner*'s sign up, or renew it; answers the sign's id."""
    return _eval_args(f"{_MARK_JS}({json.dumps(TITLE_PREFIX)}, {MARK_TTL_MS}, {json.dumps(owner)})")


def clear_js(owner: str, *, keep: str = "") -> str:
    """A script that takes *owner*'s sign down, unless it is the sign with id *keep*."""
    return (
        "((owner, keep) => { const sign = window.__agentosControl;"
        " if (sign && sign.id !== keep) sign.clear(owner); return true; })"
        f"({json.dumps(owner)}, {json.dumps(keep)})"
    )


def clear_args(owner: str) -> list[str]:
    """``eval`` arguments that take *owner*'s sign down."""
    return _eval_args(clear_js(owner))


#: ``eval`` arguments that hide the frame, whoever it belongs to, until it is renewed.
HIDE_ARGS = _eval_args("(() => { window.__agentosControl?.hide(); return true; })()")


def strip_title_prefix(value: Any) -> Any:
    """*value* (an engine answer) with our title prefix taken out of every string."""
    if isinstance(value, str):
        return value.replace(TITLE_PREFIX, "")
    if isinstance(value, dict):
        return {key: strip_title_prefix(item) for key, item in value.items()}
    if isinstance(value, list):
        return [strip_title_prefix(item) for item in value]
    return value
