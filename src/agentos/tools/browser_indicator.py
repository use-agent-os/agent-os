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
_MARK_JS = (
    """((PREFIX, TTL) => {
  const KEY = "__agentosControl";
  if (window[KEY]) { window[KEY].renew(); return true; }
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
  let budget = 0, timer = 0;
  const tag = () => {
    if (document.title.startsWith(PREFIX) || budget-- <= 0) return;
    document.title = PREFIX + strip(document.title);
  };
  const observer = new MutationObserver(tag);
  const clear = () => {
    clearTimeout(timer);
    observer.disconnect();
    host.remove();
    document.title = strip(document.title);
    delete window[KEY];
  };
  const renew = () => {
    clearTimeout(timer);
    timer = setTimeout(clear, TTL);
    budget = 50;
    if (!host.isConnected) document.documentElement.append(host);
    tag();
  };
  Object.defineProperty(window, KEY, {value: {renew, clear}, configurable: true});
  renew();
  observer.observe(document.head || document.documentElement,
    {subtree: true, childList: true, characterData: true});
  return true;
})"""
    + f"({json.dumps(TITLE_PREFIX)}, {MARK_TTL_MS})"
)

_CLEAR_JS = "(() => { window.__agentosControl?.clear(); return true; })()"


def _eval_args(script: str) -> list[str]:
    # base64: the engine may be a .cmd shim on Windows, which mangles quotes.
    return ["--base64", base64.b64encode(script.encode()).decode()]


#: Arguments of the engine's ``eval`` that put the sign up (or renew it) / take it down.
MARK_ARGS = _eval_args(_MARK_JS)
CLEAR_ARGS = _eval_args(_CLEAR_JS)


def strip_title_prefix(value: Any) -> Any:
    """*value* (an engine answer) with our title prefix taken out of every string."""
    if isinstance(value, str):
        return value.replace(TITLE_PREFIX, "")
    if isinstance(value, dict):
        return {key: strip_title_prefix(item) for key, item in value.items()}
    if isinstance(value, list):
        return [strip_title_prefix(item) for item in value]
    return value
