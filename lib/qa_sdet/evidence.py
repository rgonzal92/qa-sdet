"""Bug evidence images: `evidence` (a screenshot with the element boxed and labelled) and `console-card`."""

from __future__ import annotations

import io
import json
import os
import re
import stat
import struct
import sys
import tempfile
import zlib
from pathlib import Path

from . import core, locators, run_folder, scrub, session

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any

RED, WHITE, DIVIDER = (224, 0, 0), (255, 255, 255), (48, 12, 12)
PNG_SIG = b"\x89PNG\r\n\x1a\n"
PNG_MARKER = b"qa-sdet\x00annotated"


def png_annotated(path: str | Path) -> bool | None:
    """Whether `path` is a valid PNG carrying qa-sdet's annotation tEXt chunk (True), a plain PNG without it (False),
    or not a readable PNG (None, e.g. stub bytes in unit tests). Pure stdlib."""
    try:
        with open(path, "rb") as f:
            if f.read(8) != PNG_SIG:
                return None
            for _ in range(10_000):
                hdr = f.read(8)
                if len(hdr) != 8:
                    return None
                length, ctype = struct.unpack(">I4s", hdr)
                if length > 64_000_000:
                    return None
                if ctype == b"tEXt":
                    data = f.read(length)
                    if len(data) != length or len(f.read(4)) != 4:
                        return None
                    if data == PNG_MARKER:
                        return True
                elif ctype == b"IEND":
                    return False
                else:
                    f.seek(length + 4, os.SEEK_CUR)
    except OSError:
        return None
    return None


def stamp_png_annotated(path: str | Path) -> bool:
    """Insert qa-sdet's annotation tEXt chunk before IEND in a valid PNG atomically (pure stdlib, refuses symlinks).
    No-op returning False for non-PNG files."""
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        return False
    try:
        raw = p.read_bytes()
    except OSError:
        return False
    if not raw.startswith(PNG_SIG):
        return False
    pos, iend_pos = 8, -1
    while pos + 12 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        end = pos + 12 + length
        if end > len(raw):
            return False
        if ctype == b"tEXt" and raw[pos + 8 : pos + 8 + length] == PNG_MARKER:
            return True
        if ctype == b"IEND":
            iend_pos = pos
            break
        pos = end
    if iend_pos < 0:
        return False
    chunk = (
        struct.pack(">I", len(PNG_MARKER))
        + b"tEXt"
        + PNG_MARKER
        + struct.pack(">I", zlib.crc32(b"tEXt" + PNG_MARKER) & 0xFFFFFFFF)
    )
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw[:iend_pos])
            f.write(chunk)
            f.write(raw[iend_pos:])
        os.chmod(tmp, stat.S_IMODE(p.stat().st_mode))
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


GENERIC_LABELS = frozenset(
    {
        "test",
        "test result",
        "screenshot",
        "screenshot evidence",
        "evidence",
        "passed",
        "failed",
        "pass",
        "fail",
        "ok",
        "bug",
        "error",
    }
)


@core.record
class CaptureRequest:
    """Targets and capture options for `qa-mem evidence`."""

    selectors: tuple[str, ...] = ()  # repeatable CSS selectors (searched in top doc, then frames)
    locators: tuple[str, ...] = ()  # repeatable Playwright locators (parsed via steps.parse_locator_chain)
    refs: tuple[str, ...] = ()  # repeatable snapshot refs (e12, f1e15)
    no_box: bool = False  # label-only contextual screenshot (mutually exclusive with targets)
    keep_raw: bool = False  # save unmodified original to <run-folder>/.data/raw/<name>.png


def validate_label(label: object) -> str:
    """Cleaned label text, or BadInput when blank, < 5 non-space chars, or a generic placeholder."""
    text = " ".join(str(label or "").split())
    norm = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    if len(re.sub(r"\s+", "", text)) < 5 or not norm or norm in GENERIC_LABELS:
        raise core.BadInput(
            f"evidence: --label must describe what the screenshot proves (at least 5 non-space characters, not a "
            f"generic placeholder like {text!r}; e.g. 'TC-1 PASS: 130 km/h saved' or 'Saved at 131; max is 130')"
        )
    return text


def evidence_png(path, must_exist=True):
    """The real path of a .png inside <run-folder>/evidence/ (a run in qa-out/tickets, qa-out/runs or qa-out), or BadInput. Its
    owner is the folder holding the run's qa-out as the path names it (the project); the png's real path must stay
    inside it (a link to another project's evidence, or a run folder linked elsewhere, is refused).
    must_exist=False: an image about to be taken."""
    shape = lambda q: q.suffix.lower() == ".png" and q.parent.name == "evidence" and core.is_run_dir(q.parent.parent)
    given = Path(os.path.abspath(os.path.expanduser(str(path))))  # lexical: links not followed yet
    p = Path(os.path.realpath(given))
    qa_out = next((a for a in given.parents if a.name == "qa-out"), None)  # lexical: the qa-out the path names
    project = Path(os.path.realpath(qa_out.parent)) if qa_out else None
    if not (shape(given) and shape(p) and project and p.is_relative_to(project)):
        raise core.BadInput(f"evidence: only .png files inside <run-folder>/evidence/ of this project ({path})")
    if must_exist and not p.is_file():
        raise core.BadInput(f"evidence: no such image {path}")
    return p


# _shoot's page.screenshot ends within this, shorter than the shortest call that runs it (run-cases' own image, 15 s):
# one still going when its call is killed would be written after it
SHOT_MS = 10_000
# transparent: the overlay's own tint would dim the very text the image is taken for
HIGHLIGHT_STYLE = "outline: 3px solid red; background: transparent"
# 'instant': on a page with CSS `scroll-behavior: smooth` the element is still on its way when its box is read (found
# in an audit: the red box drawn where the element had been, with exit 0); inline: 'center' reaches horizontal tables
SCROLL = "el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'})"

# Reconstruct a Playwright locator from parse_locator_chain JSON data (shared by EVIDENCE_RC and steps.BATCH_JS), and
# find one on a framed app (D.frames: run-cases' brief's FRAME: line).
_STR = r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\""""
_BY = "getByTestId|getByRole|getByLabel|getByText|getByTitle|getByPlaceholder|getByAltText|locator"
_CALL_RE = re.compile(rf"(?:[A-Za-z_$][\w$]*\.)*({_BY})\(\s*({_STR})\s*(?:,\s*\{{(.*)\}}\s*)?\)", re.S)
_TESTID_RE = re.compile(r"(?:[A-Za-z_$][\w$]*\.)*getByTestId\(\s*/((?:[^/\\\n]|\\.)+)/([dgimsuy]*)\s*\)")
_ATTR = {"getByTitle": "title", "getByPlaceholder": "placeholder", "getByAltText": "alt"}
_OPT_RE = re.compile(rf"\s*(name|exact)\s*:\s*({_STR}|true|false)\s*,?\s*", re.S)
_LINK_RE = re.compile(
    rf"(contentFrame|first|last)\(\)|nth\((\d{{1,3}})\)|filter\(\{{\s*hasText\s*:\s*({_STR})\s*,?\s*\}}\)", re.S
)


def _js_str(token: str) -> str:
    """The value of a quoted JS string token."""
    return re.sub(
        r"\\(u[0-9a-fA-F]{4}|.)",
        lambda m: (
            chr(int(m.group(1)[1:], 16)) if len(m.group(1)) == 5 else {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1))
        ),
        token[1:-1],
        flags=re.S,
    )


def _options(body: str | None) -> dict[str, str] | None:
    """{name|exact: token} of a locator's options object, or None when it holds anything else (a regex, `checked`, …)."""
    opts, pos, body = {}, 0, (body or "").strip()
    while pos < len(body):
        m = _OPT_RE.match(body, pos)
        if not m or m.group(1) in opts:
            return None
        opts[m.group(1)] = m.group(2)
        pos = m.end()
    return opts


def parse_locator(text: object) -> list | None:
    """The spec of a locator LOCATOR_BUILD_JS builds again with Playwright's own calls, or None for an unsupported form."""
    t = str(text or "").strip()
    by_pattern = _TESTID_RE.fullmatch(t)
    if by_pattern:
        return ["testidre", by_pattern.group(1), by_pattern.group(2)]
    m = _CALL_RE.fullmatch(t)
    if m:
        kind, arg, opts = m.group(1), _js_str(m.group(2)), _options(m.group(3))
        if (
            opts is None
            or opts.get("exact", "false") not in ("true", "false")
            or ("name" in opts and opts["name"] in ("true", "false"))
        ):
            return None
        exact = opts.get("exact") == "true"
        if kind in ("getByTestId", "locator"):
            return [("testid" if kind == "getByTestId" else "css"), arg] if not opts else None
        if kind == "getByText":
            return ["text", arg, exact] if "name" not in opts else None
        if kind in _ATTR:
            return ["attr", _ATTR[kind], arg, exact] if "name" not in opts else None
        if kind == "getByLabel":
            return ["label", arg, exact] if "name" not in opts else None
        name = _js_str(opts["name"]) if "name" in opts else None
        return ["role", arg, name, exact] if re.fullmatch(r"[a-z]+", arg) else None  # the role goes into a selector
    if not t or "getBy" in t or "`" in t or re.match(r"[\w$.]+\s*\(", t):  # another method, a chain, a template
        return None
    return ["css", t]


def _chain_parts(text: str) -> list[str] | None:
    """text cut at each `.name(` outside quotes, regex literals and brackets, or None when left open."""
    parts, start, depth, quote, regex, i = [], 0, 0, "", False, 0
    while i < len(text):
        c = text[i]
        if quote or regex:
            if c == "\\":
                i += 1
            elif (quote and c == quote) or (regex and c == "/"):
                quote, regex = "", False
        elif c in "'\"`":
            quote = c
        elif c == "/" and depth and text[:i].rstrip()[-1:] in ("(", ","):
            regex = True
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "." and not depth and re.match(r"[A-Za-z_$][\w$]*\(", text[i + 1 :]):
            parts.append(text[start:i])
            start = i + 1
        i += 1
    return None if quote or regex or depth else [*parts, text[start:]]


def parse_locator_chain(text: str) -> list | None:
    """A Playwright locator chain parsed as JSON data for LOCATOR_BUILD_JS: a list of links, each a parse_locator spec,
    ["frame"] (.contentFrame()), ["nth", n], ["first"], ["last"] or ["filter", text] (.filter({ hasText: '…' })).
    None for a snapshot ref or any unsupported method/option."""
    t = re.sub(r"^(?:this\.)?page\.", "", str(text or "").strip())
    parts = _chain_parts(t) if t and not locators.REF_RE.fullmatch(t) else None
    if not parts:
        return None
    out: list = []
    for i, part in enumerate(parts):
        m = _LINK_RE.fullmatch(part) if i else None
        if m:
            name, n, has = m.groups()
            out.append(
                [name.replace("contentFrame", "frame")] if name else ["nth", int(n)] if n else ["filter", _js_str(has)]
            )
            continue
        call = re.fullmatch(rf"(?:{_BY})\(.*", part, re.S)
        spec = parse_locator(part) if call or (i == 0 and (len(parts) == 1 or parts[1] == "contentFrame()")) else None
        if spec is None:
            return None
        out.append(spec)
    return out or None


LOCATOR_BUILD_JS = r"""const _by = (r, s) => s[0] === 'testid' ? r.getByTestId(s[1])
    : s[0] === 'testidre' ? r.getByTestId(new RegExp(s[1], s[2].replace(/[gy]/g, '')))
    : s[0] === 'role' ? r.getByRole(s[1], s[2] === null ? {} : {name: s[2], exact: s[3]})
    : s[0] === 'label' ? r.getByLabel(s[1], {exact: s[2]}) : s[0] === 'text' ? r.getByText(s[1], {exact: s[2]})
    : s[0] === 'attr' ? (s[1] === 'title' ? r.getByTitle(s[2], {exact: s[3]})
      : s[1] === 'placeholder' ? r.getByPlaceholder(s[2], {exact: s[3]}) : r.getByAltText(s[2], {exact: s[3]}))
    : s[0] === 'css' ? r.locator(s[1]) : s[0] === 'frame' ? r.contentFrame() : s[0] === 'nth' ? r.nth(s[1])
    : s[0] === 'first' ? r.first() : s[0] === 'last' ? r.last() : s[0] === 'filter' ? r.filter({hasText: s[1]})
    : (() => { throw new Error('no such locator link'); })();
  const _build = chain => chain.reduce(_by, page);
  const _found = async c => { try { return await _build(c).count() > 0; } catch (e) { return false; } };
  // a framed app (D.frames): a locator that names no frame, where it is now as [chain, the frame's prefix or '' for
  // the top document], null nowhere, {places} in more than one (a shell's Close and the frame's: either could be the
  // wrong one); [c, null] when there is nothing to choose
  const _near = async c => { if (!D.frames || !c || c.some(x => x[0] === 'frame')) return [c, null];
    const at = [];
    for (const [p, f] of D.frames) if (await _found([...f, ...c])) at.push([[...f, ...c], p]);
    if (await _found(c)) at.push([c, '']);
    return at.length > 1 ? {places: at.map(x => x[1] ? '`' + x[1] + '`' : 'the page outside its frames')} : at[0] || null; };
  const _twice = (t, got) => '"' + t + '" matches in ' + got.places.join(' and ') + ': name its frame or narrow it';"""

# Shared browser-side target resolution, nested scroll/iframe clipping, dropdown-preserving scroll, 2-RAF settle, and
# elementFromPoint occlusion verification (with 1 sticky-header/footer nudge retry), and _shoot, the evidence image
# itself: EVIDENCE_RC's whole call, and run-cases' images inside its batch (steps.BATCH_JS), one script text. Every
# callback passed to .evaluate() is self-contained so it works across main frames, same-origin iframes, and
# cross-origin iframes. Its screenshot goes to the temp name `png` (staged), within SHOT_MS.
TARGET_HELPERS_JS = r"""const _visInfo = el => {
    const vis = el.checkVisibility ? el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) : true;
    const r = el.getBoundingClientRect();
    if (!vis || r.width <= 0 || r.height <= 0) return {hidden: true};
    let x0 = r.left, y0 = r.top, x1 = r.right, y1 = r.bottom, cur = el;
    while (cur && cur !== document.documentElement && cur !== document.body) {
      const pos = getComputedStyle(cur).position;
      if (pos === 'fixed') break;
      const p = pos === 'absolute' ? cur.offsetParent : cur.parentElement;
      if (!p || p === document.documentElement || p === document.body) break;
      const cs = getComputedStyle(p);
      const cx = /^(auto|scroll|hidden|clip)$/.test(cs.overflowX), cy = /^(auto|scroll|hidden|clip)$/.test(cs.overflowY);
      if (cx || cy) {
        const pr = p.getBoundingClientRect();
        const px0 = pr.left + p.clientLeft, py0 = pr.top + p.clientTop;
        const px1 = p.clientWidth > 0 ? px0 + p.clientWidth : pr.right;
        const py1 = p.clientHeight > 0 ? py0 + p.clientHeight : pr.bottom;
        if (cx) { x0 = Math.max(x0, px0); x1 = Math.min(x1, px1); }
        if (cy) { y0 = Math.max(y0, py0); y1 = Math.min(y1, py1); }
      }
      cur = p;
    }
    x0 = Math.max(x0, 0); y0 = Math.max(y0, 0); x1 = Math.min(x1, innerWidth); y1 = Math.min(y1, innerHeight);
    return {
      raw: [r.left, r.top, r.width, r.height], clip: [x0, y0, x1, y1],
      vp: [innerWidth, innerHeight], ox: r.left + el.clientLeft, oy: r.top + el.clientTop,
    };
  };
  const _hitCheck = (el, clip) => {
    const [x0, y0, x1, y1] = clip, w = x1 - x0, h = y1 - y0;
    if (w <= 0 || h <= 0) return {ok: false, occluded: 'offscreen'};
    const clamp = (x, y) => [Math.max(0, Math.min(innerWidth - 1, x)), Math.max(0, Math.min(innerHeight - 1, y))];
    const pts = [
      clamp(x0 + w * 0.5, y0 + h * 0.5), clamp(x0 + w * 0.2, y0 + h * 0.2), clamp(x0 + w * 0.8, y0 + h * 0.2),
      clamp(x0 + w * 0.2, y0 + h * 0.8), clamp(x0 + w * 0.8, y0 + h * 0.8),
    ];
    const own = hit => hit === el || el.contains(hit) || hit.contains(el)
      || (hit.control && hit.control === el) || (el.control && el.control === hit);
    const desc = h => {
      const tag = (h.tagName || '').toLowerCase(), id = h.id ? '#' + h.id : '';
      const role = h.getAttribute && h.getAttribute('role');
      const txt = (h.innerText || h.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40);
      return [tag + id, role ? '[role=' + role + ']' : '', txt ? JSON.stringify(txt) : ''].filter(Boolean).join(' ');
    };
    let blocked = 0, topBlocker = null, centerBlocked = false;
    for (let i = 0; i < pts.length; i++) {
      const hits = document.elementsFromPoint(pts[i][0], pts[i][1]);
      const top = hits.find(h => getComputedStyle(h).pointerEvents !== 'none');
      if (top && !own(top)) { blocked++; if (i === 0) centerBlocked = true; if (!topBlocker) topBlocker = top; }
    }
    if ((!centerBlocked && blocked < 3) || !topBlocker) return {ok: true};
    const hr = topBlocker.getBoundingClientRect();
    return {ok: false, occluded: desc(topBlocker), rect: [hr.left, hr.top, hr.right, hr.bottom], vp: [innerWidth, innerHeight]};
  };
  const _nudge = (el, arg) => {
    const [, bt, , bb] = arg.rect, bh = bb - bt, vh = arg.vp[1];
    let p = el.parentElement;
    while (p && p !== document.documentElement && p !== document.body) {
      const cs = getComputedStyle(p);
      if (/^(auto|scroll)$/.test(cs.overflowY) && p.scrollHeight > p.clientHeight) {
        const pr = p.getBoundingClientRect();
        let dy = 0;
        if (bt <= pr.top + 8 && bh > 0 && bh < pr.height * 0.6) dy = -(bb - pr.top + 16);
        else if (bb >= pr.bottom - 8 && bh > 0 && bh < pr.height * 0.6) dy = (pr.bottom - bt) + 16;
        if (dy !== 0) {
          const before = p.scrollTop; p.scrollBy({top: dy, behavior: 'instant'});
          if (p.scrollTop !== before) return true;
        }
      }
      p = p.parentElement;
    }
    let dy = 0;
    if (bt <= 8 && bh > 0 && bh < vh * 0.6) dy = -(bb + 16);
    else if (bb >= vh - 8 && bh > 0 && bh < vh * 0.6) dy = (vh - bt) + 16;
    if (dy !== 0) {
      const before = window.scrollY; window.scrollBy({top: dy, behavior: 'instant'});
      if (window.scrollY !== before) return true;
    }
    el.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'});
    return true;
  };
  const _raf2 = async f => {
    await f.evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))).catch(() => {});
    if (f !== page.mainFrame()) {
      await page.mainFrame().evaluate(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))).catch(() => {});
    }
  };
  const _frameChain = async ownerFrame => {
    const chain = []; let f = ownerFrame;
    while (f && f !== page.mainFrame()) {
      const fe = await f.frameElement().catch(() => null), pf = f.parentFrame();
      if (!fe || !pf) break;
      chain.push({frame: f, el: fe, parent: pf}); f = pf;
    }
    return chain;
  };
  const _measure = async (handle, ownerFrame, chain) => {
    const local = await handle.evaluate(_visInfo).catch(() => null);
    if (!local || local.hidden) return {hidden: true};
    let [x0, y0, x1, y1] = local.clip, vp = local.vp, dx = 0, dy = 0;
    const layers = [];
    for (const item of chain) {
      const fi = await item.el.evaluate(_visInfo).catch(() => null);
      if (!fi || fi.hidden) return {hidden: true};
      x0 = Math.max(x0 + fi.ox, fi.clip[0]); y0 = Math.max(y0 + fi.oy, fi.clip[1]);
      x1 = Math.min(x1 + fi.ox, fi.clip[2]); y1 = Math.min(y1 + fi.oy, fi.clip[3]);
      dx += fi.ox; dy += fi.oy; vp = fi.vp;
      layers.push({el: item.el, frame: item.parent, ox: dx, oy: dy});
    }
    const visW = Math.max(0, x1 - x0), visH = Math.max(0, y1 - y0);
    const maxW = Math.min(local.raw[2], vp[0]), maxH = Math.min(local.raw[3], vp[1]);
    const ratio = maxW > 0 && maxH > 0 ? (visW * visH) / (maxW * maxH) : 0;
    const checks = [{el: handle, frame: ownerFrame, clip: [x0 - dx, y0 - dy, x1 - dx, y1 - dy]}];
    let outerDx = 0, outerDy = 0;
    for (let i = layers.length - 1; i >= 0; i--) {
      const ly = layers[i];
      checks.push({el: ly.el, frame: ly.frame, clip: [x0 - outerDx, y0 - outerDy, x1 - outerDx, y1 - outerDy]});
      outerDx += ly.ox - (i > 0 ? layers[i - 1].ox : 0);
      outerDy += ly.oy - (i > 0 ? layers[i - 1].oy : 0);
    }
    const box = visW > 0 && visH > 0
      ? [Math.round(x0), Math.round(y0), Math.max(1, Math.round(visW)), Math.max(1, Math.round(visH))] : null;
    return {hidden: false, box, visW, visH, ratio, vp, checks};
  };
  const _checkOcc = async m => {
    for (const c of m.checks) {
      const res = await c.el.evaluate(_hitCheck, c.clip).catch(() => ({ok: true}));
      if (res && !res.ok) return {...res, el: c.el, frame: c.frame};
    }
    return {ok: true};
  };
  const _prepareLocator = async (L, raw) => {
    const handle = await L.elementHandle({timeout: 2000}).catch(() => null);
    if (!handle) return {status: 'missing', target: raw};
    const ownerFrame = await handle.ownerFrame().catch(() => null);
    if (!ownerFrame) { await handle.dispose().catch(() => {}); return {status: 'missing', target: raw}; }
    const chain = await _frameChain(ownerFrame);
    const dispose = async () => {
      await handle.dispose().catch(() => {});
      for (const c of chain) await c.el.dispose().catch(() => {});
    };
    let m = await _measure(handle, ownerFrame, chain);
    if (m.hidden) { await dispose(); return {status: 'hidden', target: raw}; }
    if (m.ratio < 0.9) {
      for (const c of [...chain].reverse()) {
        await c.el.evaluate(el => el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'})).catch(() => {});
      }
      const scrolled = await handle.evaluate(el => {
        el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'}); return true;
      }).catch(() => false);
      if (!scrolled) await L.scrollIntoViewIfNeeded({timeout: 2000}).catch(() => {});
      await _raf2(ownerFrame);
      m = await _measure(handle, ownerFrame, chain);
      if (m.hidden) { await dispose(); return {status: 'hidden', target: raw}; }
    }
    if (!m.box) { await dispose(); return {status: 'offscreen', target: raw}; }
    let occ = await _checkOcc(m);
    if (!occ.ok) {
      await occ.el.evaluate(_nudge, {rect: occ.rect, vp: occ.vp}).catch(() => {});
      await _raf2(occ.frame);
      m = await _measure(handle, ownerFrame, chain);
      if (m.hidden) { await dispose(); return {status: 'hidden', target: raw}; }
      if (!m.box) { await dispose(); return {status: 'offscreen', target: raw}; }
      occ = await _checkOcc(m);
      if (!occ.ok) { await dispose(); return {status: 'occluded', target: raw, occluded: occ.occluded || 'another element'}; }
    }
    return {ok: true, handle, ownerFrame, chain, raw, box: m.box, vp: m.vp, dispose};
  };
  const _hideOverlays = async () => {
    if (page.screencast && typeof page.screencast.hideOverlays === 'function') {
      await page.screencast.hideOverlays().catch(() => {});
    }
  };
  const _findSelector = async (sel, raw) => {
    const frames = [page.mainFrame(), ...page.frames().filter(f => f !== page.mainFrame())];
    let anyMatch = false;
    for (const frame of frames) {
      let hit;
      try {
        hit = await frame.evaluate(css => {
          const all = [...document.querySelectorAll(css)];
          if (!all.length) return {count: 0, idx: -1};
          const idx = all.findIndex(e => {
            const vis = e.checkVisibility ? e.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) : true;
            const r = e.getBoundingClientRect();
            return vis && r.width > 0 && r.height > 0;
          });
          return {count: all.length, idx};
        }, sel);
      } catch (e) {
        const msg = String((e && e.message) || e);
        if (/SyntaxError|not a valid selector/i.test(msg)) return {status: 'invalid', target: raw, detail: msg.slice(0, 200)};
        continue;
      }
      if (hit && hit.count > 0) anyMatch = true;
      if (hit && hit.idx >= 0) return {L: frame.locator('css=' + sel).nth(hit.idx)};
    }
    return {status: anyMatch ? 'hidden' : 'missing', target: raw};
  };
  const _findTarget = async t => {
    if (t.kind === 'selector') return _findSelector(t.value, t.raw);
    if (t.kind === 'ref') {
      const L = page.locator('aria-ref=' + t.value);
      return (await L.count().catch(() => 0)) > 0 ? {L} : {status: 'missing', target: t.raw};
    }
    let L, n;
    try { const got = await _near(t.value);
      if (got && !Array.isArray(got)) return {status: 'ambiguous', target: t.raw, detail: _twice(t.raw, got)};
      if (!got) return {status: 'missing', target: t.raw};
      [t.value, t.frame] = got; L = _build(t.value); n = await L.count(); }
    catch (e) { return {status: 'invalid', target: t.raw, detail: String((e && e.message) || e).slice(0, 200)}; }
    if (n === 0) return {status: 'missing', target: t.raw};
    if (n > 1) return {status: 'strict', target: t.raw, count: n};
    return {L};
  };
  // the browser's own box on each (no Pillow to draw one): an outline over the page, in its CSS pixels, for the
  // screenshot only. A manual popover where the browser has them: the top layer, above a modal <dialog> (a plain
  // element paints under it). Its style is set through the CSSOM (a page's CSP may refuse a style attribute) and read
  // back: true only when every outline is there to be seen.
  const _mark = (boxes, style) => page.evaluate(([bs, css]) => {
    let shown = true;
    for (const [x, y, w, h] of bs) {
      const d = document.createElement('div');
      d.setAttribute('data-qa-sdet-mark', '');
      const top = typeof d.showPopover === 'function';
      if (top) d.popover = 'manual';
      d.style.cssText = `position:fixed;inset:auto;left:${x}px;top:${y}px;width:${w}px;height:${h}px;margin:0;`
        + `padding:0;border:0;overflow:visible;box-sizing:border-box;pointer-events:none;z-index:2147483647;${css}`;
      document.documentElement.appendChild(d);
      if (top) { try { d.showPopover(); } catch (e) {} }
      const cs = getComputedStyle(d);
      shown = shown && cs.display !== 'none' && cs.visibility !== 'hidden' && cs.outlineStyle !== 'none'
        && parseFloat(cs.outlineWidth) > 0;
    }
    return shown; }, [boxes, style]).catch(() => false);
  const _unmark = () => page.evaluate(() => document.querySelectorAll('[data-qa-sdet-mark]').forEach(d => d.remove())).catch(() => {});
  // the one evidence image: each target found and checked (shown, on screen, not covered), the screenshot in CSS pixels
  // to png (none: the lookup alone). A target whose status `plain` lists drops every box: the image is taken without
  // them ({unboxed: status}). `mark`: a style the browser draws each box in (marked). Its answer: {boxes, vw, vh, href,
  // found? (the lookup finished: every target found), shot?, error?, unboxed?, marked?, frames?: each target's frame
  // prefix as found ('' outside the frames) on a framed app}, or a target's {status, target, ...}.
  const _shoot = async (targets, png, plain, mark) => {
    const resolved = [];
    let unboxed = null;
    const stop = st => { if (!(plain || []).includes(st.status)) return st; unboxed = st.status; return null; };
    try {
      for (const t of targets) {
        const found = await _findTarget(t);
        if (found.status) { if (stop(found)) return found; break; }
        const prep = await _prepareLocator(found.L, t.raw);
        if (prep.status) { if (stop(prep)) return prep; break; }
        resolved.push(prep);
      }
      const boxes = [];
      let [vw, vh] = await page.evaluate(() => [innerWidth, innerHeight]);
      for (const r of unboxed ? [] : resolved) {
        if (resolved.length > 1) {
          const m = await _measure(r.handle, r.ownerFrame, r.chain);
          const st = m.hidden ? {status: 'hidden', target: r.raw} : !m.box ? {status: 'offscreen', target: r.raw} : null;
          const occ = st ? null : await _checkOcc(m);
          const fail = st || (occ.ok ? null : {status: 'occluded', target: r.raw, occluded: occ.occluded || 'another element'});
          if (fail) { if (stop(fail)) return fail; break; }
          boxes.push(m.box);
          [vw, vh] = m.vp;
        } else {
          boxes.push(r.box);
          [vw, vh] = r.vp;
        }
      }
      if (unboxed) boxes.length = 0;
      const href = page.url();
      const more = {...(unboxed ? {unboxed} : {found: true}), ...(D.frames ? {frames: targets.map(t => t.frame || '')} : {})};
      if (!png) return {boxes, vw, vh, href, ...more};
      await _hideOverlays();
      const marked = Boolean(mark && boxes.length) && await _mark(boxes, mark);
      try { await page.screenshot({path: png, type: 'png', scale: 'css', animations: 'disabled', timeout: __SHOT_MS__}); }
      catch (e) { return {boxes, vw, vh, href, ...more, error: String((e && e.message) || e).slice(0, 300)}; }
      finally { if (mark && boxes.length) await _unmark(); }
      return {boxes, vw, vh, href, ...more, ...(marked ? {marked} : {}), shot: true};
    } finally { for (const r of resolved) await r.dispose(); } };""".replace("__SHOT_MS__", str(SHOT_MS))

# evidence's one call (_shoot): resolves every target (--selector across top doc + child frames, --locator via
# Playwright, on a framed app in its frames first (D.frames), --ref via aria-ref), skips scrolling when >= 90% visible
# (preserving open dropdowns), scrolls ancestor iframes + target instantly (block & inline center), awaits 2 RAFs,
# computes clipped visible rects, verifies elementFromPoint occlusion (with 1 sticky-header adjustment retry), hides
# screencast overlays, and captures CSS-pixel PNG with animations disabled.
EVIDENCE_RC = r"""async page => { const D = __DATA__;
  __BUILD__
  __HELPERS__
  return _shoot(D.targets, D.png, D.plain, D.mark); }""".replace("__BUILD__", LOCATOR_BUILD_JS).replace(
    "__HELPERS__", TARGET_HELPERS_JS
)


def has_pillow():
    """Whether Pillow imports: checked before a screenshot only Pillow would draw on (without it, the browser draws the
    box and its screenshot is the image)."""
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        return False
    return True


def verify_capture(path: Path, boxes, vw=None, vh=None) -> None:
    """Verify a newly captured PNG with Pillow: readable, matches viewport (vw x vh within ±2 px), every box inside the
    image, and not a single solid color (blank render). Raises core.BadInput on failure; no-op when Pillow is missing."""
    try:
        from PIL import Image
    except ImportError:
        return
    try:
        with Image.open(path) as img:
            img.load()
            W, H = img.size
            extrema = img.convert("RGB").getextrema()
    except (OSError, ValueError, Image.DecompressionBombError) as e:
        raise core.BadInput(f"evidence: can't read {path.name} as an image ({e})") from e
    if isinstance(vw, int) and isinstance(vh, int) and vw > 0 and vh > 0 and (abs(W - vw) > 2 or abs(H - vh) > 2):
        raise core.BadInput(
            f"evidence: viewport size mismatch: captured image is {W}x{H} but viewport is {vw}x{vh}; nothing saved"
        )
    for x, y, w, h in boxes:
        if x >= W or y >= H or x + w <= 0 or y + h <= 0:
            raise core.BadInput(f"evidence: the box {x},{y},{w},{h} is outside the {W}x{H} image; nothing saved")
    if all(lo == hi for lo, hi in extrema):  # type: ignore[misc]  # RGB: a (lo, hi) per band; the stub allows one band
        raise core.BadInput(
            f"evidence: captured image {path.name} is a single solid color (blank page or unpainted render); nothing saved"
        )


def _should_keep_raw(png: Path, keep_raw: bool) -> bool:
    return bool(keep_raw) or png.name.upper().startswith("BUG-")


def _save_raw(src: Path, png: Path) -> Path:
    """Atomically copy unmodified capture `src` (png's staged file) to the run folder's raw images (run_folder.raw)
    under png's name, refusing symlinks."""
    raw_dir = run_folder.raw(png.parent.parent)
    data_dir = raw_dir.parent
    raw_path = raw_dir / png.name
    if data_dir.is_symlink() or raw_dir.is_symlink() or raw_path.is_symlink():
        raise core.BadInput(f"evidence: refusing symlink at {raw_path}")
    raw_dir.mkdir(parents=True, exist_ok=True)
    raw_bytes = src.read_bytes()
    mode = stat.S_IMODE(src.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=raw_dir, prefix=f".{png.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
        os.chmod(tmp, mode)
        os.replace(tmp, raw_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return raw_path


def _parse_targets(req: CaptureRequest) -> list[dict[str, Any]]:
    """Validate and serialize selector/locator/ref targets for EVIDENCE_RC; raises BadInput on invalid target."""
    targets: list[dict[str, Any]] = []
    for sel in req.selectors:
        if not str(sel).strip():
            raise core.BadInput("evidence: --selector needs a CSS selector")
        targets.append({"kind": "selector", "value": sel, "raw": sel})
    for loc in req.locators:
        chain = parse_locator_chain(loc)
        if chain is None:
            raise core.BadInput(
                f"evidence: can't parse --locator {loc!r} (use getByRole/getByLabel/getByText/getByTestId/locator "
                "with optional .contentFrame()/.nth()/.first()/.last()/.filter({ hasText }))"
            )
        targets.append({"kind": "locator", "value": chain, "raw": loc})
    for ref in req.refs:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", ref):  # an option would reach playwright-cli
            raise core.BadInput(
                f"evidence: --ref takes a snapshot ref such as e12 (from find or a snapshot), not {ref!r}"
            )
        targets.append({"kind": "ref", "value": ref, "raw": ref})
    if req.no_box == bool(targets):
        raise core.BadInput("evidence: give --no-box OR at least one of --selector, --locator, --ref")
    return targets


def status_error(res: dict[str, Any]) -> str | None:
    """Why the page script made no image (_shoot's {status} or {error}), in words; None when it made one."""
    if res.get("error"):
        return f"screenshot failed: {core.short(str(res['error']), 200)}"
    st = res.get("status")
    if not st:
        return None
    who = res.get("target") or ""
    if st == "missing":
        return f"no element matches {who!r} (in a frame? use --locator with .contentFrame() or --ref from `find`)"
    if st == "hidden":
        return f"what matches {who!r} has no size on the page (hidden, or empty): nothing saved"
    if st == "offscreen":
        return f"the element {who!r} is not on screen after scrolling to it: nothing saved"
    if st == "occluded":
        return f"the element {who!r} is occluded by {res.get('occluded') or 'another element'}: nothing saved"
    if st == "strict":
        return f"locator {who!r} matched {res.get('count')} elements: narrow it (.first(), .nth(i), or by name)"
    if st == "invalid":
        return f"invalid target {who!r}: {res.get('detail') or 'syntax error'}"
    if st == "ambiguous":
        return f"{res.get('detail') or who}: nothing saved"
    return f"element lookup failed ({st})"


def _boxes_of(res: dict[str, Any]) -> list[tuple[int, int, int, int]]:
    out: list[tuple[int, int, int, int]] = []
    for b in res.get("boxes") or ():
        if isinstance(b, list) and len(b) == 4:
            out.append((round(float(b[0])), round(float(b[1])), round(float(b[2])), round(float(b[3]))))
    return out


def _learned(png: Path, href: object, locs: list[str]) -> None:
    """The --locator targets the page found, for ingest to save under the page they were on (a section's host page is
    the brief's section): only in the live run's own folder (the explorer's evidence/), never another run's."""
    from . import workspace

    live = run_folder.live_run() if locs and isinstance(href, str) else None
    if not live or live.run.resolve() != png.parent.parent.resolve():
        return
    if not (route := workspace.run_page_route(href, run_folder.brief_fields(live.run, live.slug).route)):
        return
    for loc in locs:
        locators.append_auto_locator(
            live.run, live.slug, {"route": route, "locator": loc, "source": "evidence", "exact": True}
        )


@core.record
class Shot:
    """One evidence image: its file and its label."""

    png: Path  # where it goes, inside <run-folder>/evidence/ (evidence_png's path)
    label: str  # the words above it (redacted as they are drawn)
    keep_raw: bool = False  # the unmodified image kept in <run-folder>/.data/raw/ too (a BUG-* image always is)
    fallback_plain: bool = False  # a box the image refuses (verify_capture, annotate): the image again without it


@core.record
class Taken:
    """What became of an evidence image: saved, or why not (nothing is left behind then)."""

    error: str = ""  # why no image was saved; "" when one was
    method: str = ""  # pillow (Pillow drew its boxes), highlight (the browser did), screenshot (plain)
    boxes: int = 0  # the boxes drawn
    label_drawn: bool = False  # Pillow drew the label above the page
    raw_path: Path | None = None  # the unmodified image kept, if any
    href: str | None = None  # the page's URL as the lookup read it (None: no lookup answered)
    found: bool = False  # evidence's lookup finished and found every target, whatever became of the image
    found_in: tuple = ()  # each target's frame prefix as the lookup found it ('' outside the frames), on a framed app


def locator_target(text: str) -> dict[str, Any]:
    """_shoot's target of a locator or a snapshot ref as a run-cases step names it (a locator parse_locator_chain
    doesn't read has value None: capture reads its box through the browser tool's own locator)."""
    if locators.REF_RE.fullmatch(text.strip()):
        return {"kind": "ref", "value": text.strip(), "raw": text}
    return {"kind": "locator", "value": parse_locator_chain(text), "raw": text}


def _said(what: str, r) -> str:
    """what, with the failed command's own words when it gave any."""
    detail = core.short((r.stderr or r.stdout or "").strip(), 200) if r is not None else ""
    return what + (f": {detail}" if detail else "")


def staged(png: Path) -> Path:
    """Where an evidence image is written before finish has checked and annotated it: a dot-temp name beside it, which
    no reader of evidence/ lists (it does not end in .png). A screenshot written late, after its call was killed,
    lands here, never under the evidence name."""
    return png.with_name(f".{png.name}.tmp")


def _written(png: Path) -> bool:
    return png.is_file() and png.stat().st_size > 0


def _gone(png: Path, e: core.BadInput, raw_path: Path | None = None) -> Taken:
    """An image the checks or annotate refused: removed with its raw copy, and why."""
    png.unlink(missing_ok=True)
    if raw_path is not None:
        raw_path.unlink(missing_ok=True)
    return Taken(error=str(e).removeprefix("evidence: "))


def finish(shot: Shot, res: dict[str, Any]) -> Taken:
    """A screenshot the page took (_shoot's answer `res`: EVIDENCE_RC's, run-cases' batch's, or the plain one
    screenshot's) at its staged name, checked and annotated, then renamed to its evidence name: a lookup that failed
    says why; the image checked (verify_capture), its unmodified copy kept for a BUG-* image or keep_raw, then its
    boxes and label drawn with Pillow. Without Pillow, an image the browser marked its boxes on (`marked`) is stamped
    annotated. fallback_plain: a box the checks or annotate refuse is dropped and the image tried again without it.
    Whatever becomes of it, the staged file is gone after, and a failure leaves the evidence name as it was."""
    try:
        taken = _finished(shot, res)
        if not taken.error:
            os.replace(staged(shot.png), shot.png)
    finally:
        staged(shot.png).unlink(missing_ok=True)
    return taken


def _finished(shot: Shot, res: dict[str, Any]) -> Taken:
    """finish's checks and drawing, on the staged image."""
    png, raw_path = staged(shot.png), None
    href = res.get("href") if isinstance(res.get("href"), str) else None
    found_in = tuple(str(f or "") for f in res["frames"]) if isinstance(res.get("frames"), list) else ()
    found = res.get("found") is True and not res.get("error")
    if err := status_error(res):
        return Taken(error=err, href=href, found_in=found_in, found=found)
    if res.get("shot") is not True or not _written(png):
        return Taken(error="screenshot failed: no image was written", href=href, found_in=found_in, found=found)
    boxes, vw, vh = _boxes_of(res), res.get("vw"), res.get("vh")
    try:
        try:
            verify_capture(png, boxes, vw, vh)
        except core.BadInput:
            if not (shot.fallback_plain and boxes):
                raise
            boxes = []
            verify_capture(png, boxes, vw, vh)
        if _should_keep_raw(shot.png, shot.keep_raw):
            raw_path = _save_raw(png, shot.png)
        try:
            drawn = annotate(png, boxes, shot.label)
        except core.BadInput:
            if not (shot.fallback_plain and boxes):
                raise
            boxes = []
            drawn = annotate(png, boxes, shot.label)
    except core.BadInput as e:
        taken = _gone(png, e, raw_path)
    else:
        if drawn:
            taken = Taken(method="pillow", boxes=len(boxes), label_drawn=True, raw_path=raw_path)
        elif res.get("marked") and boxes:
            stamp_png_annotated(png)
            taken = Taken(method="highlight", boxes=len(boxes), raw_path=raw_path)
        else:
            taken = Taken(method="screenshot", raw_path=raw_path)
    taken.href, taken.found_in, taken.found = href, found_in, found
    return taken


def screenshot(shot: Shot, timeout: float, env=None, res: dict[str, Any] | None = None) -> Taken:
    """The page as it is (playwright-cli screenshot, no lookup of evidence's own), checked and annotated as finish
    does; `res`: the boxes (and URL) a read through the tool's own locator gave it (_tool_boxed)."""
    shot.png.parent.mkdir(parents=True, exist_ok=True)
    r = session.pw_raw(["screenshot", f"--filename={staged(shot.png)}"], timeout, env)
    if r.returncode:
        staged(shot.png).unlink(missing_ok=True)
        return Taken(error=_said("screenshot failed", r))
    return finish(shot, (res or {"boxes": []}) | {"shot": True})


# A locator only the browser tool reads (an option or a regex name parse_locator_chain doesn't): its element scrolled
# into view, then its box and the URL of the document it is in, read through playwright-cli's own locator (an eval on
# it). A box read in a frame is in the frame's own pixels: the iframe's content box in the page is added (FRAME_BOX_JS).
TOOL_BOX_JS = (
    f"el => {{ {SCROLL}; const r = el.getBoundingClientRect(); return JSON.stringify({{box: [r.x, r.y, "
    "Math.max(1, r.width), Math.max(1, r.height), innerWidth, innerHeight].map(Math.round).join(','), "
    "href: location.href}); }"
)
FRAME_BOX_JS = (
    "el => { const r = el.getBoundingClientRect(); return JSON.stringify({box: [r.x + el.clientLeft, "
    "r.y + el.clientTop, r.width, r.height, innerWidth, innerHeight].map(Math.round).join(','), href: location.href}); }"
)


def _box_read(target: str, js: str, timeout: float, env) -> tuple[list[int] | None, str | None]:
    """(the six numbers of a TOOL_BOX_JS or FRAME_BOX_JS read, or None; the URL of the document it ran in, or None)."""
    r = session.page_script(js, target=target, timeout=timeout, env=env).obj
    if r is None:
        return None, None
    href = r["href"] if isinstance(r.get("href"), str) else None
    try:
        n = [round(float(v)) for v in str(r.get("box")).split(",")]
    except (ValueError, OverflowError):
        return None, href
    return (n if len(n) == 6 else None), href


def _tool_box(loc: str, timeout: float, env) -> tuple[list[int] | None, str | None]:
    """([x, y, w, h] of the element `loc` names, in the page's viewport, or None (none on screen, or in a frame inside
    a frame); the page's URL, read with it, or None)."""
    prefix, mark, _ = loc.rpartition(locators.FRAME_MARK)
    n, href = _box_read(loc, TOOL_BOX_JS, timeout, env) if locators.FRAME_MARK not in prefix else (None, None)
    if mark:  # a frame's own URL is not the page's: the read of the iframe element gives the page's
        f, href = _box_read(prefix, FRAME_BOX_JS, timeout, env) if n is not None else (None, None)
        if n is None or f is None:
            return None, href
        n = [n[0] + f[0], n[1] + f[1], n[2], n[3], f[4], f[5]]
    if n is None:
        return None, href
    x, y, w, h, vw, vh = n
    return ([x, y, w, h] if x < vw and y < vh and x + w > 0 and y + h > 0 else None), href


def _tool_boxed(shot: Shot, targets: list, timeout: float, env, plain: list | None) -> Taken:
    """An image whose targets the page script can't build (locator_target's value None): each box read through the
    browser tool's own locator, then the screenshot (one call more than a lookup of evidence's own). A target with no
    box on screen takes the image without boxes when `plain` allows one, else none. Without Pillow it is plain: no
    lookup of evidence's own draws the box."""
    boxes, href = [], None
    for t in targets:
        b, href = _tool_box(t["raw"], timeout, env)
        if b is None:
            if not plain:
                return Taken(error=f"the element {t['raw']!r} is missing or offscreen: nothing saved", href=href)
            boxes = []
            break
        boxes.append(b)
    return screenshot(shot, timeout, env, {"boxes": boxes, **({"href": href} if href else {})})


def _highlighted(shot: Shot, pw, targets: list[str], scroll: bool) -> Taken:
    """The browser's own box on each target (playwright-cli highlight, a clear overlay), its screenshot, then the label
    above it when Pillow is there; without Pillow the image is marked annotated. `scroll`: the one ref is scrolled to
    first (an older browser tool without run-code for it)."""
    if scroll:
        r = pw("eval", f"el => {SCROLL}", targets[0])
        if r.returncode:
            return Taken(error=_said(f"no element {targets[0]!r} (take a fresh `find`)", r))
    shot.png.parent.mkdir(parents=True, exist_ok=True)
    try:
        for t in targets:
            r = pw("highlight", t, "--style", HIGHLIGHT_STYLE)
            if r.returncode:
                return Taken(error=_said("highlight failed", r))
        r = pw("screenshot", f"--filename={shot.png}")
        if r.returncode:
            return Taken(error=_said("screenshot failed", r))
    finally:
        pw("highlight", "--hide")
    if not _written(shot.png):
        return Taken(error="screenshot failed: no image was written")
    try:
        label_drawn = bool(annotate(shot.png, [], shot.label))  # Pillow there: the label above the browser's box
    except core.BadInput as e:
        return _gone(shot.png, e)
    if not label_drawn:
        stamp_png_annotated(shot.png)
    return Taken(method="highlight", boxes=len(targets), label_drawn=label_drawn)


def capture(
    shot: Shot, targets: list, timeout: float, env=None, frames: list | None = None, plain: list | None = None,
    mark: bool = False,
) -> Taken:  # fmt: skip
    """One evidence image in its own call (references/playwright-cli-tips.md, "Evidence image"): `qa-mem evidence`'s,
    and a run-cases image no batch took. Its `targets` ({kind, value, raw}: _shoot's) found and checked and the
    screenshot taken in one run-code (EVIDENCE_RC, _shoot; `frames`: a framed app's, looked in first; `plain`: the
    statuses that take it unboxed), then finish; each call waits `timeout` at most. Without Pillow the browser draws the
    boxes: in that same call with `mark` (run-cases), else with playwright-cli highlight after the lookup. With no
    target it is the page alone (screenshot); a locator the page script can't build is read through the tool's own
    (_tool_boxed)."""
    pillow = has_pillow()
    if not targets and not pillow:
        return screenshot(shot, timeout, env)
    if any(t["kind"] == "locator" and t["value"] is None for t in targets):
        return _tool_boxed(shot, targets, timeout, env, plain)
    marked = mark and not pillow
    data: dict[str, Any] = {"targets": targets, "png": str(staged(shot.png)) if pillow or marked else None}
    if marked:
        data["mark"] = HIGHLIGHT_STYLE
    if frames:
        data["frames"] = frames
    if plain:
        data["plain"] = plain
    a = session.page_script(EVIDENCE_RC, data, timeout=timeout, env=env)
    res, pw = a.obj, lambda *x: session.pw_raw(x, timeout, env)
    if res is None:  # a call cut after its screenshot was written leaves it unchecked: it goes
        staged(shot.png).unlink(missing_ok=True)
        if a.failure == session.CLOSED:
            return Taken(error="no browser open")
        if a.failure == session.TOOL_FAILED and len(targets) == 1 and targets[0]["kind"] == "ref":
            return _highlighted(shot, pw, [targets[0]["raw"]], scroll=True)  # an older browser tool without run-code
        return Taken(error=f"the element lookup failed: {core.short(a.why(), 200)}")
    if pillow or marked or status_error(res):
        return finish(shot, res)
    found_in = tuple(str(f or "") for f in res["frames"]) if isinstance(res.get("frames"), list) else ()
    if res.get("unboxed"):  # a status `plain` lists: the page alone
        taken = screenshot(shot, timeout, env)
    else:
        at = lambda i: found_in[i] if i < len(found_in) else ""  # the frame each was found in ('': none)
        taken = _highlighted(shot, pw, [locators.with_frame(t["raw"], at(i)) for i, t in enumerate(targets)], False)
    taken.href = res.get("href") if isinstance(res.get("href"), str) else None
    taken.found_in, taken.found = found_in, res.get("found") is True
    return taken


def evidence(path, label, req: CaptureRequest | None = None):
    """`qa-mem evidence`: the evidence image in one call (capture): resolve targets (--selector, --locator, --ref,
    repeatable, or --no-box), verify visibility/clip/occlusion, capture in CSS pixels, verify capture quality, preserve
    unmodified originals in .data/raw/ for BUG-* or --keep-raw, and annotate with Pillow (or highlight fallback without
    Pillow). Prints JSON summary; exit 1 on failure (saving nothing, and removing an earlier image under the name)."""
    req = req or CaptureRequest()
    label = validate_label(label)
    targets = _parse_targets(req)
    png = evidence_png(path, must_exist=False)
    if not has_pillow() and len(targets) > 1:
        png.unlink(missing_ok=True)
        print("evidence: multiple targets require Pillow (python3 -m pip install --user pillow), or capture one target",
              file=sys.stderr)  # fmt: skip
        return 1
    taken = capture(Shot(png=png, label=label, keep_raw=req.keep_raw), targets, 60, session.pw_env())
    if taken.found:
        _learned(png, taken.href, [t["raw"] for t in targets if t["kind"] == "locator"])
    if taken.error:  # nothing saved, and no earlier image left under the name for the explorer to cite
        png.unlink(missing_ok=True)
        print(f"evidence: {taken.error}", file=sys.stderr)
        return 1
    out = {"path": str(png), "annotated": taken.method != "screenshot", "method": taken.method, "boxes": taken.boxes}
    out |= {"label_drawn": taken.label_drawn}
    if taken.method == "screenshot":
        out["note"] = "Pillow not installed: label not drawn"
    if taken.raw_path:
        out["raw_path"] = str(taken.raw_path)
    print(json.dumps(out))
    return 0


def _font(ImageFont, size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1: fixed-size bitmap font
        return ImageFont.load_default()


def _shown(font, text):
    """text with each character the font has no glyph for (Pillow's bundled one has none for an accented letter, a
    euro sign, a dash, CJK) written as its code, \\u00e9: a box tells the reader nothing, the code does."""
    try:
        blank = bytes(font.getmask("\U0010ffff"))  # what the font draws for a character it lacks
        gone = {c for c in set(text) if not " " <= c <= "~" and bytes(font.getmask(c)) == blank}
    except (OSError, ValueError, TypeError):  # a bitmap font (Pillow < 10.1) can't say: the text as it is
        return text
    return "".join((f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}") if c in gone else c for c in text)


def _wrap(draw, text, font, width):
    """Lines of text no wider than width px (words kept whole unless one alone is too wide)."""
    lines, cur = [], ""
    for word in text.split(" "):
        while draw.textlength(word, font=font) > width and len(word) > 1:  # break an over-long word
            n, hi = 1, len(word) - 1  # the longest start that fits (at least one character): searched by halves
            while n < hi:
                mid = (n + hi + 1) // 2
                n, hi = (mid, hi) if draw.textlength(word[:mid], font=font) <= width else (n, mid - 1)
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:n])
            word = word[n:]
        cand = f"{cur} {word}" if cur else word
        if cur and draw.textlength(cand, font=font) > width:
            lines.append(cur)
            cur = word
        else:
            cur = cand
    return lines + ([cur] if cur else [])


@core.record
class Canvas:
    """The screenshot being annotated, and how thick to draw on it."""

    draw: Any  # Pillow's ImageDraw on the image
    width: int  # the image's size, in pixels
    height: int
    scale: float  # 1 up to a 1280px image, at most 4: the line width and the font grow with it
    lw: int  # the outline's width, in pixels


def _draw_outlines(boxes, cv: Canvas):
    """A red band on each side of every box, just outside it and clipped to the image; returns the areas now covered."""
    drawn = []
    for x, y, w, h in boxes:  # four bands just outside the element, each clipped to the image: at an image edge
        bx0, by0, bx1, by1 = x, y, x + w - 1, y + h - 1  # the band there is thinner, never moved onto the element
        ox0, oy0, ox1, oy1 = bx0 - cv.lw, by0 - cv.lw, bx1 + cv.lw, by1 + cv.lw
        for r in (
            (ox0, oy0, ox1, by0 - 1),
            (ox0, by1 + 1, ox1, oy1),
            (ox0, by0, bx0 - 1, by1),
            (bx1 + 1, by0, ox1, by1),
        ):
            cx0, cy0, cx1, cy1 = max(r[0], 0), max(r[1], 0), min(r[2], cv.width - 1), min(r[3], cv.height - 1)
            if cx0 <= cx1 and cy0 <= cy1:
                cv.draw.rectangle([cx0, cy0, cx1, cy1], fill=RED)
        drawn.append((max(ox0, 0), max(oy0, 0), min(ox1, cv.width - 1), min(oy1, cv.height - 1)))
    return drawn


def _draw_label(ImageDraw, ImageFont, text, img, cv: Canvas):
    """The image with a red strip above it holding the whole label in white, wrapped to the image's width, separated
    from the application viewport by a 1 px dark divider line: the page and its boxes move down by the strip's height,
    nothing on them is covered."""
    font, pad = _font(ImageFont, round(18 * cv.scale)), max(4, round(4 * cv.scale))
    lines = _wrap(cv.draw, _shown(font, text), font, max(1, cv.width - 2 * pad))
    asc, desc = font.getmetrics() if hasattr(font, "getmetrics") else (11, 0)
    lh = asc + desc + max(1, round(2 * cv.scale))
    sh = lh * len(lines) + 2 * pad + 1
    out = img.crop((0, -sh, cv.width, cv.height))  # the page moved down; the new rows on top are the strip
    draw = ImageDraw.Draw(out)
    draw.rectangle([0, 0, cv.width - 1, sh - 2], fill=RED)
    draw.rectangle([0, sh - 1, cv.width - 1, sh - 1], fill=DIVIDER)
    for i, t in enumerate(lines):
        draw.text((pad, pad + i * lh), t, fill=WHITE, font=font)
    return out


def annotate(path, boxes, label):
    """Red outline drawn just OUTSIDE each box (so the element's own text stays readable) and the whole label, wrapped,
    in a red strip with white text added above the screenshot (the image grows taller; the page and its boxes are not
    covered). Line width and font grow with the image (a HiDPI 2560px screenshot gets 2x). Boxes are in the
    screenshot's pixels; a box wholly outside the image is refused. Returns False when Pillow is missing (image
    untouched)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False
    try:
        img: Image.Image = Image.open(path)  # converted below: no longer the file it was read from
        img.load()
    except (
        OSError,
        ValueError,
        Image.DecompressionBombError,
    ) as e:  # not a PNG, truncated, huge text chunk, or bomb: left as is
        raise core.BadInput(f"evidence: can't read {path.name} as an image ({e}); image left as is") from e
    W, H = img.size
    for x, y, w, h in boxes:
        if x >= W or y >= H or x + w <= 0 or y + h <= 0:
            raise core.BadInput(
                f"evidence: the box {x},{y},{w},{h} is outside the {W}x{H} image; boxes are in the "
                "screenshot's pixels (the box eval's numbers as is); image left as is"
            )
    if img.mode.startswith("I"):  # 16/32-bit grey: convert("RGB") clips every value > 255 to white
        img = img.convert("I").point(lambda v: v / 256).convert("L")
    alpha = "A" in img.getbands() or "transparency" in img.info  # palette/grey PNGs keep transparency in info
    img = img.convert("RGBA" if alpha else "RGB")
    scale = min(max(W / 1280, 1.0), 4.0)
    cv = Canvas(draw=ImageDraw.Draw(img), width=W, height=H, scale=scale, lw=max(2, round(3 * scale)))
    _draw_outlines(boxes, cv)
    # redacted as the console card is: an image is never scrubbed afterwards (scrub_tree reads text)
    text = " ".join(scrub.redact_json_text(scrub.redact(str(label))).split())
    if text:
        img = _draw_label(ImageDraw, ImageFont, text, img, cv)
    # a fresh temp file (O_EXCL): a planted .tmp symlink must not redirect the write outside evidence/
    from PIL.PngImagePlugin import PngInfo

    meta = PngInfo()
    meta.add_text("qa-sdet", "annotated")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            img.save(f, format="PNG", pnginfo=meta)
        os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


# ---------- qa-mem console-card: a bug's console errors as an image ----------
CONSOLE_SHOWN = 12  # different messages on one card; the rest are counted in its last line
CONSOLE_CHARS = 2000  # a longer message is cut there, saying how much is left out (the card stays a readable size)
CONSOLE_SECONDS = 30
CARD_WIDTH, CARD_PAD = 1200, 24
NO_PILLOW_CARD = (
    "no console image: Pillow is not installed (python3 -m pip install --user pillow); the draft's Console line stays"
)


def console_groups(entries, match=""):
    """[(message, source, count)] of console errors [(message, source)]: the same message from the same source once,
    with how often it came, in the order first seen; only those whose message holds `match` (any case)."""
    groups: dict[tuple[str, str], int] = {}
    for msg, source in entries:
        if match.lower() in msg.lower():
            groups[(msg, source)] = groups.get((msg, source), 0) + 1
    return [(msg, source, n) for (msg, source), n in groups.items()]


def console_card_lines(text, match=""):
    """The card's lines [(kind, text)] from a console log as playwright-cli prints it, secrets redacted: a "head" with
    the count of errors, then for each different message (CONSOLE_SHOWN at most) a "msg" with its count and a "src"
    with where it came from, and a "more" counting the messages left out. [] when no error holds `match`."""
    from . import signals

    # as scrub_file redacts the saved console log: an image is never scrubbed afterwards
    groups = console_groups(signals.console_errors(scrub.redact_json_text(scrub.redact(text))), match)
    if not groups:
        return []
    total = sum(n for _, _, n in groups)
    head = f"{total} console error{'s' if total != 1 else ''}" + (
        f", {len(groups)} different" if len(groups) > 1 else ""
    )
    lines = [("head", head)]
    for msg, source, n in groups[:CONSOLE_SHOWN]:
        msg = " ".join(msg.split())
        if len(msg) > CONSOLE_CHARS:
            msg = f"{msg[:CONSOLE_CHARS]}… (+{len(msg) - CONSOLE_CHARS} characters, see the console log)"
        lines += [("msg", f"{n}x  {msg}"), ("src", f"source: {source or 'not given'}")]
    left = len(groups) - CONSOLE_SHOWN
    if left > 0:
        lines.append(
            ("more", f"+{left} more different message{'s' if left != 1 else ''}, not shown: see the console log")
        )
    return lines


def _draw_card(path, lines):
    """The card as a PNG at path (its folder made if need be): a red heading, then each message wrapped to the card's
    width, never cut, its source in grey under it. False when Pillow is missing (nothing written)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False
    fonts = {k: _font(ImageFont, size) for k, size in (("head", 24), ("msg", 20), ("src", 16), ("more", 16))}
    ink = {"head": WHITE, "msg": (32, 32, 32), "src": (96, 96, 96), "more": (96, 96, 96)}
    measure, room = ImageDraw.Draw(Image.new("RGB", (1, 1))), CARD_WIDTH - 2 * CARD_PAD
    rows, y, head_end = [], CARD_PAD // 2, 0
    for kind, text in lines:
        font = fonts[kind]
        asc, desc = font.getmetrics() if hasattr(font, "getmetrics") else (11, 0)
        y += CARD_PAD // 2 if kind == "msg" else 0  # a gap above each message
        for t in _wrap(measure, _shown(font, text), font, room):
            rows.append((kind, t, y))
            y += asc + desc + 4
        if kind == "head":
            y += CARD_PAD // 2
            head_end = y
    img = Image.new("RGB", (CARD_WIDTH, y + CARD_PAD), WHITE)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, CARD_WIDTH - 1, head_end - 1], fill=RED)
    for kind, t, ty in rows:
        draw.text((CARD_PAD, ty), t, fill=ink[kind], font=fonts[kind])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    path.parent.mkdir(parents=True, exist_ok=True)
    core.write(path, buf.getvalue())
    return True


def console_card(path, match=""):
    """The console-error evidence image (references/playwright-cli-tips.md, "Evidence image"): the open browser's
    console errors (`console error --all`), redacted, each different message once with its source and count, drawn as
    a card at path (<run-folder>/evidence/<name>.png). Prints {path, made} (made false with a note when Pillow is missing: no
    image, the draft keeps its Console line); exit 1 when the console can't be read or no error holds `match` (nothing
    is saved then)."""

    png = evidence_png(path, must_exist=False)
    ok, said = session.pw(["console", "error", "--all"], CONSOLE_SECONDS)
    if not ok:
        print(f"console-card: the browser's console could not be read: {core.short(said, 200)}", file=sys.stderr)
        return 1
    lines = console_card_lines(said, match)
    if not lines:
        what = f" whose message holds {match!r}" if match else ""
        print(f"console-card: no console error{what} in this browser session: nothing saved", file=sys.stderr)
        return 1
    if not _draw_card(png, lines):
        print(json.dumps({"path": str(png), "made": False, "note": NO_PILLOW_CARD}))
        return 0
    print(json.dumps({"path": str(png), "made": True}))
    return 0
