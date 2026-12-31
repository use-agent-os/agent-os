// Real-browser UI audit of the Control UI (overhaul-control-ui task 10.2).
//
// Driven by tests/functional/test_webui_ui_audit.py, which boots two real
// `agentos gateway run` processes (default and custom base path) and passes:
//   AUDIT_BASE_URL      e.g. http://127.0.0.1:PORT/control
//   AUDIT_ALT_BASE_URL  e.g. http://127.0.0.1:PORT/ops/agentos
//   AUDIT_OUT_DIR       screenshots + results.json (default <os temp dir>/agentos-ui-audit)
//   AUDIT_ONLY          optional comma list of check groups to run
// It prints one JSON summary line last; pytest asserts on it.
"use strict";

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");
const { AxeBuilder } = require("@axe-core/playwright");

const BASE = process.env.AUDIT_BASE_URL.replace(/\/+$/, "");
const ALT_BASE = (process.env.AUDIT_ALT_BASE_URL || "").replace(/\/+$/, "");
const OUT =
  process.env.AUDIT_OUT_DIR || path.join(os.tmpdir(), "agentos-ui-audit");
const ONLY = new Set((process.env.AUDIT_ONLY || "").split(",").filter(Boolean));
const runs = (group) => ONLY.size === 0 || ONLY.has(group);

const ALL_VIEWPORTS = [
  { name: "360", width: 360, height: 780 },
  { name: "768", width: 768, height: 1024 },
  { name: "1280", width: 1280, height: 800 },
];
const VP_FILTER = new Set(
  (process.env.AUDIT_VIEWPORTS || "").split(",").filter(Boolean),
);
const VIEWPORTS = ALL_VIEWPORTS.filter(
  (v) => VP_FILTER.size === 0 || VP_FILTER.has(v.name),
);
const [PHONE, , DESKTOP] = ALL_VIEWPORTS;
const THEMES = ["light", "dark"];
const SESSION = "/chat/main/webchat/ui-audit";
// The session that the seeded approval belongs to.
const ASKING_SESSION = "/chat/main/webchat/ui-audit-a";

// Every row of design.md Appendix A, mapped to the routes that carry it.
const ROUTES = [
  { id: "home", path: "/home", rows: ["Overview"] },
  // /chat resumes the most recent (or default) session.
  {
    id: "chat-index",
    path: "/chat",
    rows: ["Chat"],
    lands: /^\/chat\/main\/webchat\/[^/]+$/,
  },
  { id: "chat-session", path: SESSION, rows: ["Chat"] },
  { id: "new", path: "/new", rows: ["Chat"] },
  { id: "sessions", path: "/sessions", rows: ["Sessions"] },
  { id: "automations", path: "/automations", rows: ["Cron"] },
  { id: "usage", path: "/usage", rows: ["Usage"] },
  { id: "inbox", path: "/inbox", rows: ["Inbox", "Approvals"] },
  { id: "settings", path: "/settings", rows: ["Settings / Setup"] },
  { id: "settings-setup", path: "/settings/setup", rows: ["Settings / Setup"] },
  {
    id: "settings-appearance",
    path: "/settings/appearance",
    rows: ["Settings / Setup"],
  },
  {
    id: "settings-notifications",
    path: "/settings/notifications",
    rows: ["Shell globals"],
  },
  { id: "settings-gateway", path: "/settings/gateway", rows: ["Overview"] },
  { id: "settings-channels", path: "/settings/channels", rows: ["Channels"] },
  { id: "settings-agents", path: "/settings/agents", rows: ["Agents"] },
  {
    id: "settings-models",
    path: "/settings/models",
    rows: ["Settings / Setup"],
  },
  {
    id: "settings-search",
    path: "/settings/search",
    rows: ["Settings / Setup"],
  },
  { id: "settings-skills", path: "/settings/skills", rows: ["Skills"] },
  { id: "settings-mcp", path: "/settings/mcp", rows: ["MCP"] },
  { id: "settings-memory", path: "/settings/memory", rows: ["Memory"] },
  { id: "settings-media", path: "/settings/media", rows: ["Settings / Setup"] },
  {
    id: "settings-approvals",
    path: "/settings/approvals",
    rows: ["Approvals"],
  },
  { id: "settings-environment", path: "/settings/environment", rows: ["Env"] },
  { id: "settings-health", path: "/settings/health", rows: ["Health"] },
  { id: "settings-logs", path: "/settings/logs", rows: ["Logs"] },
  { id: "settings-advanced", path: "/settings/advanced", rows: ["Config"] },
  { id: "settings-debug", path: "/settings/debug", rows: ["Shell globals"] },
  {
    id: "settings-updates",
    path: "/settings/updates",
    rows: ["Shell globals"],
  },
  { id: "settings-about", path: "/settings/about", rows: ["Shell globals"] },
  {
    id: "mcp-oauth-callback",
    path: "/mcp/oauth/callback?error=access_denied",
    rows: ["MCP"],
  },
];

// Legacy URL -> expected current path (search included when it matters).
const LEGACY = [
  ["/overview", "/home"],
  ["/cron", "/automations"],
  ["/health", "/settings/health"],
  ["/channels", "/settings/channels"],
  ["/channels?view=setup", "/settings/channels?setup=1"],
  ["/mcp", "/settings/mcp"],
  ["/skills", "/settings/skills"],
  ["/memory", "/settings/memory"],
  ["/agents", "/settings/agents"],
  ["/env", "/settings/environment"],
  ["/logs", "/settings/logs"],
  ["/approvals", "/settings/approvals"],
  ["/config", "/settings/advanced"],
  ["/setup", "/settings/setup"],
  ["/settings?step=channels", "/settings/channels?setup=1"],
  [
    "/chat?session=agent:main:webchat:legacy-link",
    "/chat/main/webchat/legacy-link",
  ],
  ["/", /^\/chat\/main\/webchat\/[^/]+$/],
];

// Requests the console is expected to see fail with 4xx in a fresh state dir.
const EXPECTED_HTTP = [
  // A fresh install has never registered a push subscription.
];

const results = {
  base: BASE,
  altBase: ALT_BASE,
  startedAt: new Date().toISOString(),
  matrix: [],
  axe: [],
  keyboard: [],
  cramped: [],
  reducedMotion: [],
  forcedColors: [],
  deepLinks: [],
  legacy: [],
  basePath: [],
  touchTargets: [],
  fineTargets: [],
  failures: [],
};

function fail(group, detail) {
  results.failures.push({ group, ...detail });
}

function attachDiagnostics(page) {
  const diag = {
    consoleErrors: [],
    pageErrors: [],
    badResponses: [],
    requestFailures: [],
  };
  page.on("console", (m) => {
    if (m.type() === "error") diag.consoleErrors.push(m.text());
  });
  page.on("pageerror", (e) =>
    diag.pageErrors.push(String(e && e.stack ? e.stack : e)),
  );
  page.on("response", (r) => {
    if (r.status() >= 400 && !EXPECTED_HTTP.some((re) => re.test(r.url()))) {
      diag.badResponses.push(
        `${r.status()} ${r.request().method()} ${r.url()}`,
      );
    }
  });
  page.on("requestfailed", (r) => {
    const err = r.failure()?.errorText || "failed";
    // Navigations away abort in-flight fetches; that is not a defect.
    if (err === "net::ERR_ABORTED") return;
    diag.requestFailures.push(`${err} ${r.url()}`);
  });
  return diag;
}

async function newContext(
  browser,
  { width, height, theme, reducedMotion, forcedColors },
) {
  const context = await browser.newContext({
    viewport: { width, height },
    colorScheme: theme,
    reducedMotion: reducedMotion || "no-preference",
    forcedColors: forcedColors || "none",
    hasTouch: width < 768,
  });
  await context.addInitScript((t) => {
    try {
      localStorage.setItem("agentos-theme", t);
    } catch {
      /* storage blocked */
    }
  }, theme);
  return context;
}

/** Wait until the destination rendered: a main landmark and no route spinner. */
async function settle(page) {
  await page.waitForLoadState("domcontentloaded");
  await page.locator('main, [role="main"]').first().waitFor({ timeout: 15000 });
  await page
    .waitForFunction(
      () =>
        !document.querySelector(
          '[data-route-pending], [aria-busy="true"]:not(button)',
        ),
      null,
      { timeout: 6000 },
    )
    .catch(() => {});
  await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {});
  await page.waitForTimeout(400);
}

async function pageMetrics(page) {
  return page.evaluate(() => {
    const doc = document.documentElement;
    return {
      path: location.pathname + location.search,
      theme: doc.getAttribute("data-theme"),
      horizontalScroll: doc.scrollWidth > window.innerWidth + 1,
      scrollWidth: doc.scrollWidth,
      innerWidth: window.innerWidth,
      // The shell is the viewport and only its panes scroll: a document
      // taller than the window (an absolutely positioned sr-only caption
      // with no positioned ancestor) let the wheel slide the whole app up.
      verticalScroll:
        document.scrollingElement.scrollHeight > window.innerHeight + 1,
      scrollHeight: document.scrollingElement.scrollHeight,
      innerHeight: window.innerHeight,
      notFound: /page not found|not found/i.test(document.title),
      // Content clipped away: a scroll/clip box squeezed to 0 px around real content.
      collapsed: [...document.querySelectorAll("body *")]
        .filter((el) => {
          const st = getComputedStyle(el);
          if (st.display === "none" || st.visibility === "hidden") return false;
          if (!/(auto|scroll|hidden|clip)/.test(st.overflowY + st.overflowX))
            return false;
          const zeroH = el.clientHeight === 0 && el.scrollHeight > 24;
          const zeroW = el.clientWidth === 0 && el.scrollWidth > 24;
          return (zeroH || zeroW) && (el.textContent || "").trim().length > 0;
        })
        .map(
          (el) =>
            `${el.tagName.toLowerCase()}.${String(el.className).slice(0, 60)} ${el.clientWidth}x${el.clientHeight} of ${el.scrollWidth}x${el.scrollHeight}`,
        )
        .slice(0, 5),
      title: document.title,
    };
  });
}

/**
 * Wheel past the end of every scroll pane: nothing in the shell may move and
 * the document must stay at 0,0. Pane offsets are restored afterwards so the
 * screenshot shows the page as loaded.
 */
async function shellWheelDefects(page) {
  const panes = await page.evaluate(() => {
    const out = [];
    window.__auditPaneTops = [];
    for (const el of document.querySelectorAll("body *")) {
      const st = getComputedStyle(el);
      if (
        !/(auto|scroll)/.test(st.overflowY) ||
        el.scrollHeight <= el.clientHeight + 1
      )
        continue;
      const r = el.getBoundingClientRect();
      if (
        r.width < 40 ||
        r.height < 40 ||
        r.bottom <= 0 ||
        r.top >= innerHeight
      )
        continue;
      window.__auditPaneTops.push([el, el.scrollTop]);
      el.scrollTop = el.scrollHeight;
      out.push({
        x: r.left + r.width / 2,
        y: Math.max(r.top, 0) + Math.min(r.height, innerHeight) / 2,
      });
    }
    return out;
  });
  const shell = () =>
    page.evaluate(() => {
      const root = document.getElementById("app")?.firstElementChild;
      const main = document.querySelector("main");
      const top = (el) =>
        el ? Math.round(el.getBoundingClientRect().top) : null;
      const d = document.scrollingElement;
      return {
        root: top(root),
        main: top(main),
        docTop: d.scrollTop,
        docLeft: d.scrollLeft,
      };
    });
  const before = await shell();
  for (const p of panes.slice(0, 6)) {
    await page.mouse.move(p.x, p.y);
    for (let i = 0; i < 3; i++) await page.mouse.wheel(0, 800);
  }
  await page.waitForTimeout(150);
  const after = await shell();
  await page.evaluate(() => {
    for (const [el, top] of window.__auditPaneTops || []) el.scrollTop = top;
    delete window.__auditPaneTops;
  });
  const moved = Object.keys(before).filter((k) => before[k] !== after[k]);
  return moved.map((k) => `${k} ${before[k]}->${after[k]}`);
}

function axeSummary(violations) {
  return violations.map((v) => ({
    id: v.id,
    impact: v.impact,
    help: v.help,
    nodes: v.nodes.slice(0, 6).map((n) => ({
      target: n.target.join(" "),
      summary: (n.failureSummary || "").split("\n").slice(0, 3).join(" | "),
    })),
    count: v.nodes.length,
  }));
}

async function runAxe(page) {
  const res = await new AxeBuilder({ page })
    .withTags([
      "wcag2a",
      "wcag2aa",
      "wcag21a",
      "wcag21aa",
      "wcag22aa",
      "best-practice",
    ])
    .analyze();
  return axeSummary(res.violations);
}

const CONTROL_SELECTOR = [
  "a[href]",
  "button",
  "input:not([type=hidden])",
  "select",
  "textarea",
  "[role=button]",
  "[role=tab]",
  "[role=switch]",
  "[role=checkbox]",
  "[role=menuitem]",
  "[role=option]",
  "[role=link]",
  '[tabindex]:not([tabindex="-1"])',
].join(",");

/**
 * Interactive controls whose box leaves the viewport sideways, or is cut by a
 * clipping ancestor (overflow hidden/clip), e.g. a Send button pushed past
 * the composer's edge on a phone. Controls inside a strip that scrolls
 * horizontally on purpose (tab strips, wide tables) are skipped: they can be
 * scrolled into view. Vertical overflow is normal (the page scrolls).
 */
async function offViewportControls(page) {
  return page.evaluate((sel) => {
    const visible = (el) => {
      const r = el.getBoundingClientRect();
      if (r.width <= 1 || r.height <= 1) return false;
      const s = getComputedStyle(el);
      if (
        s.visibility === "hidden" ||
        s.display === "none" ||
        Number(s.opacity) === 0
      )
        return false;
      if (s.clipPath && s.clipPath.startsWith("inset(50%")) return false;
      if (s.clip && s.clip !== "auto") return false;
      return true;
    };
    // A strip meant to scroll sideways (tabs, a wide table). Not <main> or a pane
    // that scrolls vertically: those overflowing sideways is the defect itself
    // (the Send button hid inside <main>'s horizontal overflow).
    const scrollsSideways = (el) => {
      for (
        let a = el.parentElement;
        a && a !== document.body;
        a = a.parentElement
      ) {
        if (a.tagName === "MAIN") return false;
        const st = getComputedStyle(a);
        if (
          !/(auto|scroll)/.test(st.overflowX) ||
          a.scrollWidth <= a.clientWidth + 1
        )
          continue;
        if (
          a.scrollHeight > a.clientHeight + 1 &&
          /(auto|scroll)/.test(st.overflowY)
        )
          continue;
        return true;
      }
      return false;
    };
    const clipper = (el) => {
      for (
        let a = el.parentElement;
        a && a !== document.body;
        a = a.parentElement
      ) {
        const st = getComputedStyle(a);
        if (/(hidden|clip)/.test(st.overflowX)) return a;
      }
      return null;
    };
    const describe = (el) => {
      const name =
        el.getAttribute("aria-label") ||
        el.getAttribute("title") ||
        (el.textContent || "").trim().slice(0, 40) ||
        "";
      return `${el.tagName.toLowerCase()}[${el.getAttribute("role") || ""}] "${name}"`;
    };
    const out = [];
    for (const el of document.querySelectorAll(sel)) {
      if (!visible(el) || scrollsSideways(el)) continue;
      const r = el.getBoundingClientRect();
      let left = 0;
      let right = window.innerWidth;
      const clip = clipper(el);
      if (clip) {
        const c = clip.getBoundingClientRect();
        left = Math.max(left, c.left);
        right = Math.min(right, c.right);
      }
      if (r.left < left - 1 || r.right > right + 1) {
        out.push(
          `${describe(el)} x ${Math.round(r.left)}..${Math.round(r.right)} outside ${Math.round(left)}..${Math.round(right)}`,
        );
      }
    }
    return out.slice(0, 8);
  }, CONTROL_SELECTOR);
}

/**
 * Layout defects seen in screenshot reviews:
 * - a page header description squeezed into a narrow column beside the
 *   actions on a phone (below `sm`, a wrapping one must keep >= 60% of the
 *   viewport);
 * - a segmented item whose text sits at the top of its (44px touch) box
 *   instead of in the middle (+-3px).
 */
async function layoutDefects(page) {
  return page.evaluate(() => {
    const out = [];
    if (window.innerWidth < 640) {
      for (const d of document.querySelectorAll(
        // Structural as well as the marker, so a page that skips PageHeader is checked too.
        "[data-page-header-description], main h1 + p, main div:has(> h1) + p",
      )) {
        const w = d.getBoundingClientRect().width;
        // A short line shrink-wrapped in a centred message is fine; squeezed and wrapping is not.
        const range = document.createRange();
        range.selectNodeContents(d);
        const lines = new Set(
          [...range.getClientRects()].map((r) => Math.round(r.top)),
        ).size;
        if (w > 0 && w < window.innerWidth * 0.6 && lines > 1) {
          out.push(
            `page-header description ${Math.round(w)}px < 60% of ${window.innerWidth}px, ${lines} lines`,
          );
        }
      }
    }
    for (const item of document.querySelectorAll(
      "[data-segmented] > label, label:has(> input[type=radio].sr-only)",
    )) {
      const box = item.getBoundingClientRect();
      if (box.height === 0) continue;
      const range = document.createRange();
      range.selectNodeContents(item);
      const lines = [...range.getClientRects()].filter(
        (r) => r.width > 1 && r.height > 1,
      );
      if (!lines.length) continue;
      const top = Math.min(...lines.map((r) => r.top));
      const bottom = Math.max(...lines.map((r) => r.bottom));
      const off = (top + bottom) / 2 - (box.top + box.bottom) / 2;
      if (Math.abs(off) > 3) {
        out.push(
          `segmented "${item.textContent.trim()}" text ${off.toFixed(1)}px off centre in ${Math.round(box.height)}px`,
        );
      }
    }
    return out;
  });
}

/** Interactive controls under 24x24 at the current viewport (WCAG 2.5.8). */
async function smallTargets(page) {
  return page.evaluate((sel) => {
    const visible = (el) => {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return false;
      const s = getComputedStyle(el);
      if (
        s.visibility === "hidden" ||
        s.display === "none" ||
        Number(s.opacity) === 0
      )
        return false;
      // Visually-hidden helpers (sr-only) are not pointer targets.
      if (r.width <= 1 && r.height <= 1) return false;
      if (s.clipPath && s.clipPath.startsWith("inset(50%")) return false;
      if (s.clip && s.clip !== "auto") return false;
      return true;
    };
    const els = [...document.querySelectorAll(sel)].filter(visible);
    // A label wrapping a hidden native input is the real target.
    const rects = els.map((el) => {
      const r = el.getBoundingClientRect();
      return { el, x: r.left, y: r.top, w: r.width, h: r.height };
    });
    const inlineInText = (el) => {
      if (el.tagName !== "A") return false;
      const parent = el.parentElement;
      if (!parent) return false;
      const display = getComputedStyle(el).display;
      return (
        display === "inline" &&
        /\S/.test(parent.textContent.replace(el.textContent, ""))
      );
    };
    const describe = (el) => {
      const name =
        el.getAttribute("aria-label") ||
        el.getAttribute("title") ||
        (el.textContent || "").trim().slice(0, 40) ||
        el.getAttribute("name") ||
        "";
      const id = el.id ? `#${el.id}` : "";
      return `${el.tagName.toLowerCase()}${id}[${el.getAttribute("role") || ""}] "${name}"`;
    };
    const out = [];
    for (const r of rects) {
      if (r.w >= 24 && r.h >= 24) continue;
      if (inlineInText(r.el)) continue;
      // Native checkbox/radio inside a label: the label is the target.
      if (r.el.tagName === "INPUT" && r.el.closest("label")) {
        const lr = r.el.closest("label").getBoundingClientRect();
        if (lr.width >= 24 && lr.height >= 24) continue;
      }
      // Spacing exception: a 24px circle centred on the target touches no other target.
      const cx = r.x + r.w / 2;
      const cy = r.y + r.h / 2;
      const clash = rects.some((o) => {
        if (o === r || o.el.contains(r.el) || r.el.contains(o.el)) return false;
        const nx = Math.max(o.x, Math.min(cx, o.x + o.w));
        const ny = Math.max(o.y, Math.min(cy, o.y + o.h));
        return Math.hypot(nx - cx, ny - cy) < 12;
      });
      if (!clash) continue;
      out.push({
        target: describe(r.el),
        w: Math.round(r.w),
        h: Math.round(r.h),
      });
    }
    return out;
  }, CONTROL_SELECTOR);
}

/**
 * The shell scrolls inside <main>, so a "full page" screenshot would only show
 * one viewport. Grow the viewport to the tallest scroller's content for the
 * shot (checks run at the nominal size before this), then restore it.
 */
async function fullScreenshot(page, file) {
  const size = page.viewportSize();
  const extra = await page.evaluate(() => {
    let most = 0;
    for (const el of document.querySelectorAll("main, main *")) {
      const st = getComputedStyle(el);
      if (!/(auto|scroll)/.test(st.overflowY)) continue;
      most = Math.max(most, el.scrollHeight - el.clientHeight);
    }
    return most;
  });
  if (extra > 0) {
    await page.setViewportSize({
      width: size.width,
      height: Math.min(size.height + extra, 12000),
    });
    await page.waitForTimeout(250);
  }
  await page.screenshot({ path: file, fullPage: true });
  if (extra > 0) await page.setViewportSize(size);
}

function routeUrl(base, route) {
  return base + route.path;
}

async function auditMatrix(browser) {
  for (const vp of VIEWPORTS) {
    for (const theme of THEMES) {
      const context = await newContext(browser, { ...vp, theme });
      for (const route of ROUTES) {
        const page = await context.newPage();
        const diag = attachDiagnostics(page);
        const entry = {
          route: route.id,
          path: route.path,
          viewport: vp.name,
          theme,
          rows: route.rows,
        };
        try {
          const response = await page.goto(routeUrl(BASE, route));
          entry.status = response ? response.status() : 0;
          await settle(page);
          Object.assign(entry, await pageMetrics(page));
          entry.offViewport = await offViewportControls(page);
          entry.layout = await layoutDefects(page);
          entry.shellWheel = await shellWheelDefects(page);
          const shot = path.join(OUT, `${route.id}-${vp.name}-${theme}.png`);
          entry.screenshot = shot;
          const violations = await runAxe(page);
          entry.axe = violations.map((v) => `${v.impact}:${v.id}(${v.count})`);
          for (const v of violations) {
            results.axe.push({
              route: route.id,
              viewport: vp.name,
              theme,
              ...v,
            });
          }
          if (vp.name === "360") {
            const small = await smallTargets(page);
            if (small.length)
              results.touchTargets.push({ route: route.id, theme, small });
            entry.smallTargets = small.length;
          }
          await fullScreenshot(page, shot);
        } catch (error) {
          entry.error = String(error.message || error);
        }
        entry.diagnostics = diag;
        const problems = [];
        if (entry.error) problems.push(`error: ${entry.error}`);
        if (entry.status !== 200) problems.push(`status ${entry.status}`);
        if (entry.theme && entry.theme !== theme)
          problems.push(`theme ${entry.theme}`);
        if (entry.horizontalScroll) {
          problems.push(
            `horizontal scroll ${entry.scrollWidth}>${entry.innerWidth}`,
          );
        }
        if (entry.verticalScroll) {
          problems.push(
            `document scrolls ${entry.scrollHeight}>${entry.innerHeight}`,
          );
        }
        if (entry.shellWheel && entry.shellWheel.length) {
          problems.push(
            `wheel past a pane's end moved the shell: ${entry.shellWheel.join(", ")}`,
          );
        }
        if (entry.notFound) problems.push("rendered Not found");
        if (entry.offViewport && entry.offViewport.length) {
          problems.push(
            `controls outside the viewport/clip box: ${entry.offViewport.join(" || ")}`,
          );
        }
        if (entry.layout && entry.layout.length)
          problems.push(`layout: ${entry.layout.join(" || ")}`);
        if (entry.collapsed && entry.collapsed.length)
          problems.push(
            `content clipped to 0px: ${entry.collapsed.join(" || ")}`,
          );
        if (diag.consoleErrors.length)
          problems.push(`console: ${diag.consoleErrors.join(" || ")}`);
        if (diag.pageErrors.length)
          problems.push(`pageerror: ${diag.pageErrors.join(" || ")}`);
        if (diag.badResponses.length)
          problems.push(`http: ${diag.badResponses.join(" || ")}`);
        if (diag.requestFailures.length)
          problems.push(`net: ${diag.requestFailures.join(" || ")}`);
        const serious = (entry.axe || []).filter((a) =>
          /^(serious|critical):/.test(a),
        );
        if (serious.length) problems.push(`axe: ${serious.join(", ")}`);
        if (entry.smallTargets)
          problems.push(`touch targets <24px: ${entry.smallTargets}`);
        entry.pass = problems.length === 0;
        entry.problems = problems;
        if (!entry.pass)
          fail("matrix", {
            route: route.id,
            viewport: vp.name,
            theme,
            problems,
          });
        results.matrix.push(entry);
        await page.close();
      }
      await context.close();
    }
  }
}

// 1b. Target size at 360 px with a fine pointer (a narrow desktop window):
//     the 44 px touch sizing does not apply, the 24 px floor (WCAG 2.5.8) does.
async function auditFineTargets(browser) {
  for (const theme of ["dark"]) {
    const context = await browser.newContext({
      viewport: { width: 360, height: 780 },
      hasTouch: false,
    });
    await context.addInitScript(
      (t) => localStorage.setItem("agentos-theme", t),
      theme,
    );
    for (const route of ROUTES) {
      const page = await context.newPage();
      try {
        await page.goto(routeUrl(BASE, route));
        await settle(page);
        const small = await smallTargets(page);
        results.fineTargets.push({ route: route.id, small });
        if (small.length) fail("fineTargets", { route: route.id, small });
      } catch (error) {
        fail("fineTargets", {
          route: route.id,
          error: String(error.message || error),
        });
      }
      await page.close();
    }
    await context.close();
  }
}

// ---------------------------------------------------------------------------
// 2. Keyboard-only pass.
// ---------------------------------------------------------------------------
/** Who has focus: identity only. */
const FOCUS_PROBE = () => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) {
    return {
      tag: "body",
      key: "body",
      name: "",
      role: "",
      inDialog: false,
      region: "body",
    };
  }
  const r = el.getBoundingClientRect();
  const name =
    el.getAttribute("aria-label") ||
    (el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 40) ||
    el.getAttribute("placeholder") ||
    "";
  return {
    tag: el.tagName.toLowerCase(),
    role: el.getAttribute("role") || "",
    name,
    key: `${el.tagName.toLowerCase()}|${el.getAttribute("role") || ""}|${name}|${Math.round(r.left)},${Math.round(r.top)}`,
    inDialog: !!el.closest("[role=dialog],[role=alertdialog]"),
    region:
      el.closest("nav")?.getAttribute("aria-label") ||
      el.closest("[role=region]")?.getAttribute("aria-label") ||
      (el.closest("[role=dialog]")
        ? "dialog"
        : el.closest("main")
          ? "main"
          : el.closest("header")
            ? "header"
            : "other"),
    size: { w: Math.round(r.width), h: Math.round(r.height) },
  };
};

/**
 * The focus indicator of the focused element: snapshot it and up to three
 * ancestors (focus-within rings), blur, snapshot again, refocus. Whatever
 * changed is the indicator; its contrast is measured against what it replaces
 * (border, fill, text) or what it sits on (outline, shadow). WCAG 2.4.7 needs
 * one; 1.4.11 / 2.4.13 put the bar at 3:1.
 */
const INDICATOR = () => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement)
    return null;
  const r = el.getBoundingClientRect();
  if (r.width === 0 || r.height === 0)
    return { best: 0, kinds: [], zeroSize: true };
  const PROPS = [
    "outlineStyle",
    "outlineWidth",
    "outlineColor",
    "boxShadow",
    "borderTopColor",
    "borderBottomColor",
    "borderLeftColor",
    "borderRightColor",
    "borderTopWidth",
    "borderBottomWidth",
    "backgroundColor",
    "color",
    "textDecorationLine",
  ];
  const chain = [];
  for (
    let n = el, i = 0;
    n && n !== document.body && i < 4;
    n = n.parentElement, i++
  )
    chain.push(n);
  // Measure settled states: `transition-colors` fades outline-color in from currentColor.
  const settleTransitions = () => {
    for (const a of document.getAnimations())
      if (a instanceof CSSTransition) a.finish();
  };
  const snap = () => {
    settleTransitions();
    return chain.map((n) => {
      const cs = getComputedStyle(n);
      const o = {};
      for (const k of PROPS) o[k] = cs[k];
      return o;
    });
  };
  const focused = snap();
  el.blur();
  const blurred = snap();
  el.focus({ preventScroll: true });
  const restored = JSON.stringify(snap()) === JSON.stringify(focused);

  const parse = (c) => {
    if (!c) return null;
    let m = c.match(
      /rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)(?:\s*[,/]\s*([\d.]+%?))?\s*\)/,
    );
    if (m) {
      const a =
        m[4] === undefined
          ? 1
          : m[4].endsWith("%")
            ? parseFloat(m[4]) / 100
            : +m[4];
      return [+m[1], +m[2], +m[3], a];
    }
    m = c.match(
      /color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)(?:\s*\/\s*([\d.]+))?\)/,
    );
    if (m)
      return [
        m[1] * 255,
        m[2] * 255,
        m[3] * 255,
        m[4] === undefined ? 1 : +m[4],
      ];
    return null;
  };
  const lum = ([r, g, b]) => {
    const f = (v) =>
      (v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const ratio = (a, b) => {
    const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
    return (x + 0.05) / (y + 0.05);
  };
  const blend = (fg, bg) =>
    fg[3] >= 1
      ? fg
      : [0, 1, 2].map((i) => fg[i] * fg[3] + bg[i] * (1 - fg[3])).concat(1);
  const bgBehind = (n) => {
    const layers = [];
    for (let p = n; p; p = p.parentElement) {
      const c = parse(getComputedStyle(p).backgroundColor);
      if (c && c[3] > 0) {
        layers.push(c);
        if (c[3] >= 1) break;
      }
    }
    let base = [255, 255, 255, 1];
    if (!layers.length || layers[layers.length - 1][3] < 1) {
      base =
        document.documentElement.getAttribute("data-theme") === "dark"
          ? [0, 0, 0, 1]
          : base;
    }
    return layers.reverse().reduce((acc, c) => blend(c, acc), base);
  };
  const outlineOn = (st) =>
    st.outlineStyle !== "none" && parseFloat(st.outlineWidth) > 0;
  const kinds = [];
  chain.forEach((n, i) => {
    const f = focused[i];
    const b = blurred[i];
    const behind = bgBehind(n.parentElement || n);
    const own = bgBehind(n);
    const push = (kind, contrast) =>
      kinds.push({
        level: i,
        kind,
        contrast: Math.round(contrast * 100) / 100,
      });
    if (
      outlineOn(f) &&
      (!outlineOn(b) ||
        f.outlineColor !== b.outlineColor ||
        f.outlineWidth !== b.outlineWidth)
    ) {
      const c = parse(f.outlineColor);
      if (c) push("outline", ratio(blend(c, behind), behind));
    }
    if (f.boxShadow !== b.boxShadow && f.boxShadow !== "none") {
      const colors = [...f.boxShadow.matchAll(/rgba?\([^)]+\)|color\([^)]+\)/g)]
        .map((m) => parse(m[0]))
        .filter((c) => c && c[3] > 0);
      push(
        "shadow",
        Math.max(0, ...colors.map((c) => ratio(blend(c, behind), behind))),
      );
    }
    for (const side of ["Top", "Bottom", "Left", "Right"]) {
      const k = `border${side}Color`;
      if (f[k] !== b[k]) {
        const a = parse(f[k]);
        const c = parse(b[k]);
        if (a && c) push("border", ratio(blend(a, own), blend(c, own)));
        break;
      }
    }
    if (
      f.borderTopWidth !== b.borderTopWidth ||
      f.borderBottomWidth !== b.borderBottomWidth
    ) {
      const c = parse(f.borderBottomColor);
      if (c) push("border-width", ratio(blend(c, own), own));
    }
    if (f.backgroundColor !== b.backgroundColor) {
      const bh = bgBehind(n.parentElement || n);
      const a = parse(f.backgroundColor);
      const c = parse(b.backgroundColor);
      if (a && c) push("background", ratio(blend(a, bh), blend(c, bh)));
    }
    if (f.color !== b.color) {
      const a = parse(f.color);
      const c = parse(b.color);
      if (a && c) push("text-color", ratio(blend(a, own), blend(c, own)));
    }
    if (f.textDecorationLine !== b.textDecorationLine) push("underline", 21);
  });
  return {
    best: Math.max(0, ...kinds.map((k) => k.contrast)),
    kinds,
    restored,
  };
};

const MIN_INDICATOR_CONTRAST = 3;

async function probe(page) {
  const who = await page.evaluate(FOCUS_PROBE);
  const ind = await page.evaluate(INDICATOR);
  who.indicator = ind;
  who.visible = ind === null || ind.best >= MIN_INDICATOR_CONTRAST;
  return who;
}

async function tabWalk(page, max) {
  const stops = [];
  for (let i = 0; i < max; i++) {
    await page.keyboard.press("Tab");
    stops.push(await probe(page));
  }
  return stops;
}

/**
 * Escape closes the top layer. A tooltip opened by keyboard focus is a layer
 * of its own (WCAG 1.4.13), so a second Escape may be needed; only that case
 * is allowed. Then wait for the dialog's asynchronous focus return.
 */
async function escapeOut(page) {
  const layers = [];
  for (let i = 0; i < 3 && (await page.getByRole("dialog").count()) > 0; i++) {
    const tooltip = await page.locator("[role=tooltip]").count();
    layers.push(tooltip ? "tooltip" : "dialog");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(150);
    if (!tooltip) break;
  }
  await page
    .getByRole("dialog")
    .waitFor({ state: "detached", timeout: 4000 })
    .catch(() => {});
  await page
    .waitForFunction(
      () => document.activeElement && document.activeElement !== document.body,
      null,
      { timeout: 2000 },
    )
    .catch(() => {});
  return { layers, closed: (await page.getByRole("dialog").count()) === 0 };
}

async function auditKeyboard(browser) {
  const scenarios = [];
  for (const vp of [DESKTOP, PHONE]) {
    for (const theme of THEMES) {
      const context = await newContext(browser, { ...vp, theme });
      const page = await context.newPage();
      const diag = attachDiagnostics(page);
      const sc = { viewport: vp.name, theme, checks: {} };
      try {
        await page.goto(BASE + SESSION);
        await settle(page);
        await page
          .locator("body")
          .click({ position: { x: 1, y: 1 } })
          .catch(() => {});
        await page.evaluate(
          () => document.activeElement && document.activeElement.blur(),
        );

        // Walk the shell: menu, session list, composer.
        const stops = await tabWalk(page, 70);
        const invisible = stops.filter((s) => s.tag !== "body" && !s.visible);
        const seen = (re) =>
          stops.some((s) => re.test(`${s.region} ${s.name} ${s.role}`));
        sc.checks.focusAlwaysVisible = {
          pass: invisible.length === 0,
          invisible: dedupe(invisible),
        };
        sc.checks.reachesComposer = {
          pass: stops.some((s) =>
            s.name === ""
              ? false
              : /message/i.test(s.name) || s.tag === "textarea",
          ),
        };
        if (vp.name === "1280") {
          sc.checks.reachesSessionList = { pass: seen(/Session list/) };
        }
        sc.checks.reachesMenu = { pass: seen(/Main navigation/) };
        // No trap outside a modal: the walk must cycle back to its first stop.
        const firstKey = stops[0]?.key;
        const revisits = stops
          .slice(1)
          .some((s) => s.key === firstKey || s.tag === "body");
        const distinct = new Set(stops.map((s) => s.key)).size;
        sc.checks.noTrapOutsideModal = {
          pass: revisits || distinct >= 60,
          distinct,
          note: revisits
            ? "tab order wrapped"
            : "long tab order, no repeat within 70 stops",
        };
        sc.stops = stops.map(
          (s) =>
            `${s.region}> ${s.tag}${s.role ? `[${s.role}]` : ""} "${s.name}" ${s.visible ? `ok ${s.indicator ? s.indicator.best : ""}` : "WEAK-OR-NO-INDICATOR"}`,
        );

        // Palette: Ctrl/Cmd+K from the composer, trap inside, Escape returns focus.
        const composer = page.locator("[data-composer-input]");
        await composer.focus();
        const before = await probe(page);
        await page.keyboard.press("Control+k");
        const palette = page.getByRole("dialog");
        await palette.waitFor({ timeout: 4000 });
        const inPalette = await tabWalk(page, 12);
        await page.keyboard.press("ArrowDown");
        await page.waitForTimeout(250); // let the marker's fade-in settle
        const optionMarker = await page.evaluate(() => {
          const o = document.querySelector("[cmdk-item][data-selected=true]");
          if (!o) return { found: false };
          const st = getComputedStyle(o);
          // Resolve any CSS colour (oklab, color-mix) to sRGB bytes.
          const ctx = document
            .createElement("canvas")
            .getContext("2d", { willReadFrequently: true });
          const rgba = (c) => {
            ctx.clearRect(0, 0, 1, 1);
            ctx.fillStyle = "#000";
            ctx.fillStyle = c;
            ctx.fillRect(0, 0, 1, 1);
            return [...ctx.getImageData(0, 0, 1, 1).data];
          };
          const clear = (c) => !c || /transparent/.test(c) || rgba(c)[3] === 0;
          // The highlighted row needs a visible fill (its own background, or
          // the list's gliding pill placed over it) plus the leading 3:1
          // accent bar (shell.css `.palette-item::before`), or an outline.
          let fill = clear(st.backgroundColor) ? null : st.backgroundColor;
          let fillFrom = fill ? "row" : "none";
          const track = o.closest(".glide-track");
          if (!fill && track?.dataset.glide) {
            const tr = track.getBoundingClientRect();
            const r = o.getBoundingClientRect();
            const scale = tr.height / track.offsetHeight || 1;
            const gy =
              parseFloat(track.style.getPropertyValue("--glide-y")) * scale;
            const gh =
              parseFloat(track.style.getPropertyValue("--glide-h")) * scale;
            const pill = getComputedStyle(track, "::before");
            if (
              Math.abs(tr.top + gy - r.top) <= 2 &&
              Math.abs(gh - r.height) <= 2 &&
              parseFloat(pill.opacity) >= 0.99 &&
              !clear(pill.backgroundColor)
            ) {
              fill = pill.backgroundColor;
              fillFrom = "glide";
            }
          }
          const surface = getComputedStyle(
            o.closest("[role=dialog]"),
          ).backgroundColor;
          const [a, b] = [fill ? rgba(fill) : null, rgba(surface)];
          const fillDelta = a
            ? Math.max(...[0, 1, 2].map((i) => Math.abs(a[i] - b[i])))
            : 0;
          const fillOn = fillDelta >= 8;
          const bar = getComputedStyle(o, "::before");
          const barOn =
            bar.content !== "none" &&
            parseFloat(bar.opacity) >= 0.99 &&
            parseFloat(bar.width) >= 2 &&
            parseFloat(bar.height) >= 12 &&
            !clear(bar.backgroundColor);
          const outlineOn =
            st.outlineStyle !== "none" && parseFloat(st.outlineWidth) > 0;
          return {
            found: true,
            outline: `${st.outlineStyle} ${st.outlineWidth} ${st.outlineColor}`,
            fill: `${fillFrom} ${fill} vs ${surface} (max channel delta ${fillDelta})`,
            bar: `${bar.width}x${bar.height} ${bar.backgroundColor} opacity ${bar.opacity}`,
            on: outlineOn || (fillOn && barOn),
          };
        });
        const paletteEsc = await escapeOut(page);
        const after = await probe(page);
        sc.checks.palette = {
          pass:
            inPalette.every((s) => s.inDialog) &&
            (await page.getByRole("dialog").count()) === 0 &&
            after.key === before.key &&
            inPalette.every((s) => s.visible) &&
            optionMarker.on === true,
          focusStaysInside: inPalette.every((s) => s.inDialog),
          ringVisible: inPalette.every((s) => s.visible),
          inputIndicator: inPalette[0]?.indicator,
          escape: paletteEsc,
          optionMarker,
          returnedTo: after.name || after.tag,
          expected: before.name || before.tag,
        };

        // A menu from the composer (Capabilities): Enter opens, Escape closes, focus returns.
        const caps = page.getByRole("button", { name: "Capabilities" });
        await caps.focus();
        await page.keyboard.press("Enter");
        const menu = page.getByRole("menu");
        await menu.waitFor({ timeout: 4000 });
        const menuFocus = await probe(page);
        await page.keyboard.press("ArrowDown");
        const menuNext = await probe(page);
        await page.keyboard.press("Escape");
        await menu
          .waitFor({ state: "detached", timeout: 4000 })
          .catch(() => {});
        await page.waitForTimeout(100);
        const afterMenu = await probe(page);
        sc.checks.menu = {
          pass:
            (await page.getByRole("menu").count()) === 0 &&
            /Capabilities/.test(afterMenu.name) &&
            menuFocus.visible &&
            menuNext.visible,
          returnedTo: afterMenu.name,
          itemRingVisible: menuFocus.visible && menuNext.visible,
          itemIndicators: [menuFocus.indicator, menuNext.indicator],
        };

        // The phone's More, a page above the bar; elsewhere a modal dialog
        // opened from a button.
        if (vp.name === "360") {
          const menu = page.getByRole("navigation", {
            name: "Main navigation",
          });
          const trigger = menu.getByRole("button", { name: "More" });
          await trigger.focus();
          await page.keyboard.press("Enter");
          const more = page.getByRole("region", { name: "More" });
          await more.waitFor({ timeout: 4000 });
          const inside = await tabWalk(page, 25);
          const covered = await page.locator("#main-content").evaluate(
            (main) => main.inert && !main.contains(document.activeElement),
          );
          await page.keyboard.press("Escape");
          await more.waitFor({ state: "detached", timeout: 4000 });
          await page.waitForTimeout(150);
          const back = await probe(page);
          sc.checks.morePage = {
            pass:
              covered &&
              inside.some((s) => /Task Manager/.test(s.name)) &&
              inside.every((s) => s.tag === "body" || s.visible) &&
              /More/.test(back.name),
            coversThePage: covered,
            invisible: dedupe(
              inside.filter((s) => s.tag !== "body" && !s.visible),
            ),
            returnedTo: back.name,
          };
        } else {
          await page.goto(`${BASE}/sessions`);
          await settle(page);
          const trigger = page
            .getByRole("main")
            .getByRole("button", { name: /new session/i })
            .first();
          await trigger.focus();
          const triggerProbe = await probe(page);
          await page.keyboard.press("Enter");
          await page.getByRole("dialog").waitFor({ timeout: 4000 });
          const inside = await tabWalk(page, 25);
          const esc = await escapeOut(page);
          const back = await probe(page);
          sc.checks.dialog = {
            pass:
              inside.every((s) => s.inDialog) &&
              (await page.getByRole("dialog").count()) === 0 &&
              back.key === triggerProbe.key &&
              inside.every((s) => s.visible),
            focusStaysInside: inside.every((s) => s.inDialog),
            invisible: dedupe(inside.filter((s) => !s.visible)),
            returnedTo: back.name,
            expected: triggerProbe.name,
            escape: esc,
          };
        }

        // Focus ring visibility across a settings page and Sessions page.
        for (const p of [
          "/settings/environment",
          "/sessions",
          "/automations",
        ]) {
          await page.goto(BASE + p);
          await settle(page);
          await page.evaluate(
            () => document.activeElement && document.activeElement.blur(),
          );
          const walk = await tabWalk(page, 40);
          const bad = walk.filter((s) => s.tag !== "body" && !s.visible);
          sc.checks[`focusVisible ${p}`] = {
            pass: bad.length === 0,
            invisible: dedupe(bad),
          };
        }
      } catch (error) {
        sc.error = String(error.message || error);
      }
      sc.diagnostics = diag;
      sc.pass = !sc.error && Object.values(sc.checks).every((c) => c.pass);
      if (!sc.pass) {
        fail("keyboard", {
          viewport: vp.name,
          theme,
          error: sc.error,
          failed: Object.entries(sc.checks)
            .filter(([, c]) => !c.pass)
            .map(([k, c]) => ({ k, ...c })),
        });
      }
      scenarios.push(sc);
      await context.close();
    }
  }
  results.keyboard = scenarios;
}

function dedupe(stops) {
  const seen = new Map();
  for (const s of stops) {
    const ind = s.indicator;
    const how = ind
      ? ind.kinds.length
        ? ind.kinds.map((k) => `${k.kind}@${k.level}:${k.contrast}`).join(",")
        : "no change"
      : "";
    const k = `${s.region}> ${s.tag}${s.role ? `[${s.role}]` : ""} "${s.name}" indicator=${how}`;
    seen.set(k, (seen.get(k) || 0) + 1);
  }
  return [...seen.keys()];
}

// ---------------------------------------------------------------------------
// 3. Reduced motion and forced colors.
// ---------------------------------------------------------------------------
const LONG_MOTION = () => {
  const long = [];
  const allowed = [];
  for (const a of document.getAnimations()) {
    const t =
      a.effect && a.effect.getComputedTiming
        ? a.effect.getComputedTiming()
        : {};
    const duration = typeof t.duration === "number" ? t.duration : 0;
    if (duration > 100 || t.iterations === Infinity) {
      const target = a.effect && a.effect.target;
      // base.css keeps the running indicator's slow opacity pulse (status, not decoration).
      if (target && target.closest && target.closest(".motion-status")) {
        allowed.push(
          `${target.tagName.toLowerCase()}.motion-status ${duration}ms`,
        );
        continue;
      }
      long.push({
        kind: a.constructor.name,
        name: a.animationName || a.transitionProperty || a.id || "",
        duration,
        iterations: t.iterations,
        target: target
          ? `${target.tagName.toLowerCase()}.${String(target.className).slice(0, 60)}`
          : "",
      });
    }
  }
  // Declared (not yet running) transitions longer than 100ms.
  let declared = 0;
  const samples = [];
  for (const el of document.querySelectorAll("body *")) {
    const s = getComputedStyle(el);
    const td = Math.max(
      ...s.transitionDuration
        .split(",")
        .map((v) => parseFloat(v) * (v.includes("ms") ? 1 : 1000)),
    );
    const ad =
      s.animationName !== "none"
        ? Math.max(
            ...s.animationDuration
              .split(",")
              .map((v) => parseFloat(v) * (v.includes("ms") ? 1 : 1000)),
          )
        : 0;
    if ((td > 100 || ad > 100) && !el.closest(".motion-status")) {
      declared++;
      if (samples.length < 5)
        samples.push(
          `${el.tagName.toLowerCase()}.${String(el.className).slice(0, 50)} t=${s.transitionDuration} a=${s.animationName}/${s.animationDuration}`,
        );
    }
  }
  return { long, declared, samples, allowed };
};

const MOTION_ROUTES = [
  "/home",
  SESSION,
  "/sessions",
  "/settings",
  "/automations",
  "/usage",
  "/inbox",
];

/**
 * What only a layout shows: windows too low or too narrow for everything the
 * shell floats and docks. Each check returns what is wrong, or nothing.
 */
const inWindow = (el) => {
  el.scrollIntoView({ block: "nearest" });
  const r = el.getBoundingClientRect();
  const [x, y] = [r.x + r.width / 2, r.y + r.height / 2];
  const hit = document.elementFromPoint(x, y);
  const ok = hit && (hit === el || el.contains(hit) || hit.contains(el));
  return ok ? null : `${el.textContent.trim().slice(0, 30)} @${Math.round(y)}`;
};
const hidden = (page, selector) =>
  page
    .locator(selector)
    .evaluateAll(
      (els, src) => els.map(new Function(`return ${src}`)()).filter(Boolean),
      inWindow.toString(),
    );

const CRAMPED = [
  {
    id: "menus-in-more",
    size: { width: 740, height: 360 },
    path: "/home",
    async check(page) {
      await page.getByRole("button", { name: "More" }).click();
      const more = page.getByRole("region", { name: "More" });
      const wrong = [];
      for (const name of [/^Status and account/, /^Agent:/]) {
        await more.getByRole("button", { name }).click();
        await page.getByRole("menu").waitFor({ timeout: 4000 });
        await page.waitForTimeout(400);
        wrong.push(
          ...(await hidden(
            page,
            '[role=menu] [role^=menuitem], [data-testid="truth-summary"]',
          )),
        );
        await page.keyboard.press("Escape");
        await page.getByRole("menu").waitFor({ state: "detached" });
      }
      return wrong;
    },
  },
  {
    id: "tray-over-a-chat",
    size: { width: 390, height: 400 },
    path: SESSION,
    async check(page) {
      const open = page.getByRole("button", { name: "Show pending approvals" });
      const wrong = await hidden(
        page,
        '.approval-tray button[aria-expanded="false"]',
      );
      await open.click();
      await page.waitForTimeout(500);
      const buttons = ".approval-tray .req-list button";
      if ((await page.locator(buttons).count()) < 3) wrong.push("no decisions");
      return wrong.concat(await hidden(page, buttons));
    },
  },
  {
    // A request, a long message and little room: the request gives way, then the
    // field; Send stays, and what one sees first of the request is its head.
    id: "request-in-a-low-window",
    size: { width: 390, height: 400 },
    path: ASKING_SESSION,
    async check(page) {
      const dock = page.locator(".req-dock");
      await dock.locator(".req-acts button").first().waitFor();
      await page.locator("[data-composer-input]").fill("a long message ".repeat(30));
      await page.waitForTimeout(400);
      const wrong = await hidden(page, ".chat-toolbar button");
      return wrong.concat(
        await dock.evaluate((el) => {
          const d = el.getBoundingClientRect();
          const head = el.querySelector(".req-title").getBoundingClientRect();
          const answers = [...el.querySelectorAll(".req-acts button")];
          const seen = answers
            .map((b) => ({ name: b.textContent, r: b.getBoundingClientRect() }))
            .sort((a, b) =>
              Math.abs(a.r.top - b.r.top) > 8
                ? a.r.top - b.r.top
                : a.r.left - b.r.left,
            );
          return [
            (head.top < d.top || head.bottom > d.bottom) && "the head is cut",
            !el.dataset.scrollFade && "nothing says that there is more",
            seen.map((b) => b.name).join() !==
              answers.map((b) => b.textContent).join() &&
              "Tab does not follow what one sees",
          ].filter(Boolean);
        }),
      );
    },
  },
  {
    id: "pane-gives-way",
    size: { width: 768, height: 900 },
    path: "/home",
    check: (page) =>
      page.evaluate(() => {
        const main = document.querySelector("main").clientWidth;
        const pane = document.querySelector(".list-pane").offsetWidth;
        const said = document.querySelector(".pane-resizer").ariaValueNow;
        return [
          main < 440 && `the page has ${main} px`,
          pane !== Number(said) && `the pane is ${pane} px and says ${said}`,
        ].filter(Boolean);
      }),
  },
  {
    id: "row-menu-button",
    size: { width: 1280, height: 800 },
    path: "/home",
    async check(page) {
      const row = page.locator(".list-pane .session-row").first();
      await row.hover();
      await page.waitForTimeout(300);
      return row.evaluate((el) => {
        const button = el.querySelector(":scope > button[aria-haspopup]");
        const b = button.getBoundingClientRect();
        const title = el.querySelector(".session-title");
        return [
          getComputedStyle(button).opacity !== "1" && "the button is not shown",
          title.getBoundingClientRect().right > b.left && "it covers the title",
        ].filter(Boolean);
      });
    },
  },
  {
    // A window made lower with the mouse is no on-screen keyboard.
    id: "lower-window-keeps-the-bar",
    size: { width: 600, height: 900 },
    mouse: true,
    path: SESSION,
    async check(page) {
      await page.locator("[data-composer-input]").click();
      await page.setViewportSize({ width: 600, height: 700 });
      await page.waitForTimeout(600);
      const bar = page.getByRole("navigation", { name: "Main navigation" });
      return (await bar.isVisible()) ? [] : ["the bar is gone"];
    },
  },
];

async function auditCramped(browser) {
  for (const c of CRAMPED) {
    const context = await browser.newContext({
      viewport: c.size,
      hasTouch: c.size.width < 768 && !c.mouse,
      isMobile: c.size.width < 768 && !c.mouse,
      reducedMotion: "reduce",
    });
    const page = await context.newPage();
    const entry = { id: c.id };
    try {
      await page.goto(BASE + c.path);
      await settle(page);
      entry.problems = await c.check(page);
    } catch (error) {
      entry.problems = [String(error.message || error)];
    }
    entry.pass = entry.problems.length === 0;
    if (!entry.pass) fail("cramped", entry);
    results.cramped.push(entry);
    await context.close();
  }
}

async function auditReducedMotion(browser) {
  for (const vp of [DESKTOP, PHONE]) {
    const context = await newContext(browser, {
      ...vp,
      theme: "dark",
      reducedMotion: "reduce",
    });
    const page = await context.newPage();
    const diag = attachDiagnostics(page);
    for (const p of MOTION_ROUTES) {
      const entry = { viewport: vp.name, path: p };
      try {
        await page.goto(BASE + p);
        await settle(page);
        entry.idle = await page.evaluate(LONG_MOTION);
        // Overlays animate in: open the palette (and More on phones).
        await page.keyboard.press("Control+k");
        await page.getByRole("dialog").waitFor({ timeout: 4000 });
        entry.palette = await page.evaluate(LONG_MOTION);
        await page.keyboard.press("Escape");
        await page.waitForTimeout(150);
        if (vp.name === "360") {
          await page
            .getByRole("navigation", { name: "Main navigation" })
            .getByRole("button", { name: "More" })
            .click();
          await page
            .getByRole("region", { name: "More" })
            .waitFor({ timeout: 4000 });
          entry.more = await page.evaluate(LONG_MOTION);
          await page.keyboard.press("Escape");
          await page.waitForTimeout(150);
        }
      } catch (error) {
        entry.error = String(error.message || error);
      }
      const phases = ["idle", "palette", "more"].filter((k) => entry[k]);
      const offenders = phases.flatMap((k) =>
        entry[k].long.map((l) => ({ phase: k, ...l })),
      );
      const declared = phases.reduce((n, k) => n + entry[k].declared, 0);
      entry.pass = !entry.error && offenders.length === 0 && declared === 0;
      entry.offenders = offenders;
      if (!entry.pass) {
        fail("reducedMotion", {
          viewport: vp.name,
          path: p,
          error: entry.error,
          offenders,
          declaredSamples: phases.flatMap((k) => entry[k].samples),
        });
      }
      results.reducedMotion.push(entry);
    }
    if (diag.pageErrors.length || diag.consoleErrors.length) {
      fail("reducedMotion", { viewport: vp.name, diagnostics: diag });
    }
    await context.close();
  }
}

const FORCED_CHECK = () => {
  const sel =
    "button, a[href], input:not([type=hidden]), select, textarea, [role=button], [role=switch], [role=tab], [role=checkbox], [role=combobox]";
  const bad = [];
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const s = getComputedStyle(el);
    if (
      s.visibility === "hidden" ||
      s.display === "none" ||
      Number(s.opacity) === 0
    )
      continue;
    if (r.width <= 1 && r.height <= 1) continue;
    const border = ["Top", "Right", "Bottom", "Left"].some(
      (side) =>
        s[`border${side}Style`] !== "none" &&
        parseFloat(s[`border${side}Width`]) > 0,
    );
    const text =
      (el.innerText || el.value || el.getAttribute("placeholder") || "").trim()
        .length > 0;
    const icon = !!el.querySelector("svg, img");
    const isField =
      /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName) ||
      el.getAttribute("role") === "combobox";
    const isToggle =
      /^(switch|checkbox)$/.test(el.getAttribute("role") || "") ||
      ["checkbox", "radio"].includes(el.type);
    const visibleText = text && s.color !== s.backgroundColor;
    let ok;
    if (isField || isToggle) {
      // Fields and toggles need an edge; native checkboxes paint their own.
      ok =
        border ||
        ["checkbox", "radio", "range", "color", "file"].includes(el.type);
      if (isToggle && !border) {
        ok =
          ok ||
          [...el.querySelectorAll("*")].some((c) => {
            const cs = getComputedStyle(c);
            return ["Top", "Right", "Bottom", "Left"].some(
              (side) =>
                cs[`border${side}Style`] !== "none" &&
                parseFloat(cs[`border${side}Width`]) > 0,
            );
          });
      }
    } else {
      ok = border || visibleText || icon;
    }
    if (!ok) {
      const name =
        el.getAttribute("aria-label") ||
        (el.textContent || "").trim().slice(0, 40);
      bad.push(
        `${el.tagName.toLowerCase()}[${el.getAttribute("role") || el.type || ""}] "${name}"`,
      );
    }
  }
  // Switches: the thumb must paint (non-zero box, colour unlike its track)
  // and on/off must differ by track colour or thumb position.
  const paint = (node) => {
    for (let n = node; n; n = n.parentElement) {
      const bg = getComputedStyle(n).backgroundColor;
      if (bg && bg !== "transparent" && !/^rgba\(.*,\s*0\)$/.test(bg))
        return bg;
    }
    return "rgb(255, 255, 255)";
  };
  const switches = [];
  for (const el of document.querySelectorAll("[role=switch]")) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const thumb = el.firstElementChild;
    const tr = thumb
      ? thumb.getBoundingClientRect()
      : { width: 0, height: 0, left: r.left };
    switches.push({
      name: (
        el.getAttribute("aria-label") ||
        (el.id &&
          document.querySelector(`label[for="${el.id}"]`)?.textContent) ||
        el.closest("label")?.textContent ||
        el.id ||
        ""
      )
        .trim()
        .slice(0, 40),
      checked: el.getAttribute("aria-checked") === "true",
      thumbSize: [Math.round(tr.width), Math.round(tr.height)],
      thumbBg: thumb ? paint(thumb) : null,
      trackBg: paint(el),
      offset: Math.round(tr.left - r.left),
    });
  }
  return {
    forced: matchMedia("(forced-colors: active)").matches,
    bad: [...new Set(bad)],
    switches,
  };
};

function switchDefects(switches) {
  return switches
    .filter(
      (s) =>
        !(s.thumbSize[0] > 0 && s.thumbSize[1] > 0) || s.thumbBg === s.trackBg,
    )
    .map(
      (s) =>
        `switch "${s.name}" (${s.checked ? "on" : "off"}): thumb ${s.thumbSize.join("x")} ${s.thumbBg} on track ${s.trackBg}`,
    );
}

// Every on switch must look unlike every off switch seen in the same run.
function switchStateDefects(switches) {
  const sig = (s) => `${s.trackBg}|${s.offset}`;
  const on = new Set(switches.filter((s) => s.checked).map(sig));
  const off = new Set(switches.filter((s) => !s.checked).map(sig));
  const out = [];
  if (!on.size || !off.size)
    out.push(
      `need both on and off switches to compare (on=${on.size}, off=${off.size})`,
    );
  for (const s of on)
    if (off.has(s))
      out.push(`on and off switches look identical: track|offset ${s}`);
  return out;
}

const FORCED_ROUTES = [
  ["home", "/home"],
  ["chat-session", SESSION],
  ["sessions", "/sessions"],
  ["automations", "/automations"],
  ["usage", "/usage"],
  ["inbox", "/inbox"],
  ["settings-appearance", "/settings/appearance"],
  ["settings-environment", "/settings/environment"],
  ["settings-advanced", "/settings/advanced"],
  ["settings-approvals", "/settings/approvals"],
];

async function auditForcedColors(browser) {
  for (const vp of [DESKTOP, PHONE]) {
    const context = await newContext(browser, {
      ...vp,
      theme: "dark",
      forcedColors: "active",
    });
    const page = await context.newPage();
    const seen = [];
    for (const [id, p] of FORCED_ROUTES) {
      const entry = { route: id, viewport: vp.name };
      try {
        await page.goto(BASE + p);
        await settle(page);
        const shot = path.join(OUT, `forced-colors-${id}-${vp.name}.png`);
        Object.assign(entry, await page.evaluate(FORCED_CHECK));
        entry.layout = await layoutDefects(page);
        await fullScreenshot(page, shot);
        entry.screenshot = shot;
      } catch (error) {
        entry.error = String(error.message || error);
      }
      entry.switchBad = switchDefects(entry.switches || []);
      seen.push(...(entry.switches || []));
      entry.pass =
        !entry.error &&
        entry.forced === true &&
        entry.bad.length === 0 &&
        !entry.switchBad.length &&
        !(entry.layout || []).length;
      if (!entry.pass)
        fail("forcedColors", {
          route: id,
          viewport: vp.name,
          error: entry.error,
          forced: entry.forced,
          bad: entry.bad,
          switchBad: entry.switchBad,
          layout: entry.layout,
        });
      results.forcedColors.push(entry);
    }
    const states = {
      route: "switch-states",
      viewport: vp.name,
      switchBad: switchStateDefects(seen),
    };
    states.pass = states.switchBad.length === 0;
    if (!states.pass) fail("forcedColors", states);
    results.forcedColors.push(states);
    await context.close();
  }
}

// ---------------------------------------------------------------------------
// 4. Deep links + reload, legacy redirects, custom base path.
// ---------------------------------------------------------------------------
function expectedPath(base, route) {
  const url = new URL(routeUrl(base, route));
  // The OAuth callback finishes by moving to Settings › MCP.
  return url.pathname + url.search;
}

async function auditDeepLinks(browser) {
  for (const [base, label] of [
    [BASE, "default"],
    ...(ALT_BASE ? [[ALT_BASE, "custom"]] : []),
  ]) {
    const context = await newContext(browser, {
      width: 1280,
      height: 800,
      theme: "dark",
    });
    const page = await context.newPage();
    const diag = attachDiagnostics(page);
    for (const route of ROUTES) {
      if (
        label === "custom" &&
        ![
          "home",
          "chat-session",
          "settings-health",
          "settings-advanced",
          "usage",
          "mcp-oauth-callback",
        ].includes(route.id)
      )
        continue;
      const entry = { base: label, route: route.id };
      try {
        const res = await page.goto(routeUrl(base, route));
        await settle(page);
        const first = await pageMetrics(page);
        const res2 = await page.reload();
        await settle(page);
        const second = await pageMetrics(page);
        entry.status = [res?.status(), res2?.status()];
        entry.paths = [first.path, second.path];
        entry.notFound = first.notFound || second.notFound;
        const basePath = new URL(base).pathname;
        const expected = expectedPath(base, route);
        entry.expected = expected;
        const lands = (p) =>
          route.lands
            ? p.startsWith(basePath) &&
              route.lands.test(p.slice(basePath.length))
            : p === expected;
        const stable =
          route.id === "mcp-oauth-callback"
            ? second.path.startsWith(basePath)
            : lands(first.path) && lands(second.path);
        // Every same-origin link in the shell stays under the base path.
        entry.foreignLinks = await page.evaluate(
          (bp) =>
            [...document.querySelectorAll("a[href]")]
              .map((a) => new URL(a.href, location.href))
              .filter(
                (u) =>
                  u.origin === location.origin &&
                  !u.pathname.startsWith(bp) &&
                  !u.pathname.startsWith("/api/"),
              )
              .map((u) => u.pathname),
          basePath,
        );
        entry.pass =
          entry.status.every((s) => s === 200) &&
          stable &&
          !entry.notFound &&
          entry.foreignLinks.length === 0;
      } catch (error) {
        entry.error = String(error.message || error);
        entry.pass = false;
      }
      if (!entry.pass) fail("deepLinks", entry);
      (label === "custom" ? results.basePath : results.deepLinks).push(entry);
    }
    for (const [from, to] of LEGACY) {
      const entry = { base: label, from, expected: to };
      try {
        await page.goto(base + from);
        await settle(page);
        const m = await pageMetrics(page);
        entry.landed = m.path;
        const bp = new URL(base).pathname;
        entry.pass =
          to instanceof RegExp
            ? m.path.startsWith(bp) && to.test(m.path.slice(bp.length))
            : m.path === bp + to;
        entry.expected = String(to);
        if (entry.pass) {
          // Redirects replace history: Back must not return to the legacy URL.
          const backTarget = await page.evaluate(() => history.length);
          entry.historyLength = backTarget;
        }
      } catch (error) {
        entry.error = String(error.message || error);
        entry.pass = false;
      }
      if (!entry.pass) fail("legacy", entry);
      results.legacy.push(entry);
    }
    const errs = [
      ...diag.pageErrors,
      ...diag.consoleErrors,
      ...diag.badResponses,
      ...diag.requestFailures,
    ];
    if (errs.length) fail("deepLinks", { base: label, diagnostics: diag });
    await context.close();
  }
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
  });
  try {
    if (runs("matrix")) await auditMatrix(browser);
    if (runs("targets")) await auditFineTargets(browser);
    if (runs("keyboard")) await auditKeyboard(browser);
    if (runs("cramped")) await auditCramped(browser);
    if (runs("motion")) await auditReducedMotion(browser);
    if (runs("forced")) await auditForcedColors(browser);
    if (runs("deep")) await auditDeepLinks(browser);
  } finally {
    await browser.close();
  }
  results.finishedAt = new Date().toISOString();
  fs.writeFileSync(
    process.env.AUDIT_RESULTS || path.join(OUT, "results.json"),
    JSON.stringify(results, null, 2),
  );
  const summary = {
    out: OUT,
    matrix: {
      total: results.matrix.length,
      failed: results.matrix.filter((m) => !m.pass).length,
    },
    axeSeriousOrCritical: results.axe.filter((v) =>
      ["serious", "critical"].includes(v.impact),
    ).length,
    axeModerate: results.axe.filter((v) => v.impact === "moderate").length,
    keyboardFailed: results.keyboard.filter((k) => !k.pass).length,
    crampedFailed: results.cramped.filter((k) => !k.pass).length,
    reducedMotionFailed: results.reducedMotion.filter((k) => !k.pass).length,
    forcedColorsFailed: results.forcedColors.filter((k) => !k.pass).length,
    deepLinksFailed: [...results.deepLinks, ...results.basePath].filter(
      (k) => !k.pass,
    ).length,
    legacyFailed: results.legacy.filter((k) => !k.pass).length,
    touchTargetRoutes: results.touchTargets.length,
    fineTargetRoutes: results.fineTargets.filter((x) => x.small.length).length,
    failures: results.failures.length,
  };
  console.log(JSON.stringify(summary));
})().catch((error) => {
  console.error(error && error.stack ? error.stack : String(error));
  process.exit(1);
});
