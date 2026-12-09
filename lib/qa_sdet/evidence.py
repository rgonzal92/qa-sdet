"""Bug evidence images: `evidence` (a screenshot with the element boxed and labelled), and the fonts, text wrapping
and Annotated stamp the console card (console_card) draws with."""

from __future__ import annotations

import json
import math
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
# the tEXt chunk's keyword and text that make a PNG an Annotated image: the raw stamp writes them as PNG_MARKER
# (stamp_png_annotated, read by png_annotated), Pillow through annotated_chunk (annotate, the console card)
ANNOTATED_TEXT = ("qa-sdet", "annotated")
PNG_MARKER = "\0".join(ANNOTATED_TEXT).encode("latin-1")


def _scan_png(raw: bytes) -> tuple[bool, int] | None:
    """Validate a PNG's signature, chunk structure (first chunk 13-byte IHDR, at least one IDAT, valid chunk CRCs,
    closing 0-byte IEND with valid CRC) and return (has_annotation_marker, iend_offset), or None if invalid."""
    if len(raw) < 33 or not raw.startswith(PNG_SIG):
        return None
    pos, seen_ihdr, seen_idat, marked = 8, False, False, False
    for _ in range(100_000):
        if pos + 12 > len(raw):
            return None
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        if length > 64_000_000:
            return None
        data_end = pos + 8 + length
        crc_end = data_end + 4
        if crc_end > len(raw):
            return None
        expected_crc = struct.unpack(">I", raw[data_end:crc_end])[0]
        if (zlib.crc32(raw[pos + 4 : data_end]) & 0xFFFFFFFF) != expected_crc:
            return None
        if not seen_ihdr:
            if ctype != b"IHDR" or length != 13:
                return None
            seen_ihdr = True
        elif ctype == b"IHDR":
            return None
        elif ctype == b"IDAT":
            seen_idat = True
        elif ctype == b"tEXt" and raw[pos + 8 : data_end] == PNG_MARKER:
            marked = True
        elif ctype == b"IEND":
            if length != 0 or not seen_idat:
                return None
            return marked, pos
        pos = crc_end
    return None


def png_annotated(path: str | Path) -> bool | None:
    """Whether `path` is a valid PNG read through to its end (IHDR, IDAT, CRCs, IEND) carrying qa-sdet's annotation
    tEXt chunk (True), one without it (False), or not a valid PNG (None: stub bytes, wrong CRC, or cut short). Pure
    stdlib."""
    p = Path(path)
    try:
        st = p.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_size > 64_000_000:
            return None
        raw = p.read_bytes()
    except OSError:
        return None
    res = _scan_png(raw)
    return None if res is None else res[0]


def stamp_png_annotated(path: str | Path) -> bool:
    """Insert qa-sdet's annotation tEXt chunk before IEND in a valid PNG atomically (pure stdlib, refuses symlinks).
    No-op returning False for non-PNG or malformed/truncated files."""
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        return False
    try:
        raw = p.read_bytes()
    except OSError:
        return False
    res = _scan_png(raw)
    if res is None:
        return False
    marked, iend_pos = res
    if marked:
        return True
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
    """Targets and capture options for `qa-mem evidence`, as its options give them (_parse_targets checks them)."""

    selectors: tuple[str, ...] = ()  # repeatable CSS selectors: each its one shown match, in the page, its frames or
    # a shadow root (several shown: refused)
    locators: tuple[str, ...] = ()  # repeatable Playwright locators (parse_locator_chain's forms)
    refs: tuple[str, ...] = ()  # repeatable snapshot refs (e12, f1e15)
    no_box: bool = False  # label-only contextual screenshot (mutually exclusive with targets)
    keep_raw: bool = False  # the unmodified image kept in <run-folder>/.data/raw/<name>.png too (Pillow draws on it)


LABEL_CHARS = 200  # a label's cap: the strip above the page grows a line at a time with it


def validate_label(label: object) -> str:
    """Cleaned label text, or BadInput when blank, < 5 non-space chars, a generic placeholder (its letters and digits
    read in any script) or over LABEL_CHARS characters."""
    text = " ".join(str(label or "").split())
    norm = " ".join(re.sub(r"[\W_]+", " ", text.lower()).split())
    if len(re.sub(r"\s+", "", text)) < 5 or not norm or norm in GENERIC_LABELS:
        raise core.BadInput(
            f"evidence: --label must describe what the screenshot proves (at least 5 non-space characters, not a "
            f"generic placeholder like {text!r}; e.g. 'TC-1 PASS: 130 km/h saved' or 'Saved at 131; max is 130')"
        )
    if len(text) > LABEL_CHARS:
        raise core.BadInput(
            f"evidence: --label is {len(text)} characters: say what the screenshot proves in at most {LABEL_CHARS} "
            "characters (the details go in the case's note or the bug)"
        )
    return text


# _shoot's page.screenshot ends within this, shorter than the shortest call that runs it (run-cases' own image, 15 s):
# one still going when its call is killed would be written after it
SHOT_MS = 10_000
MARK_RING = 5  # the browser's band, edge to edge: 1 px white, 3 px red, 1 px white (as Pillow's at 1x)
# transparent: the overlay's own tint would dim the very text the image is taken for; the white edges are box-shadows
# under the outline, drawn outside the box only
HIGHLIGHT_STYLE = (
    f"outline: 3px solid red; outline-offset: 1px; box-shadow: 0 0 0 1px #fff, 0 0 0 {MARK_RING}px #fff; "
    "background: transparent"
)
# 'instant': on a page with CSS `scroll-behavior: smooth` the element is still on its way when its box is read (found
# in an audit: the red box drawn where the element had been, with exit 0); inline: 'center' reaches horizontal tables
SCROLL = "el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'})"

# Reconstruct a Playwright locator from locators.parse_locator_chain JSON data (shared by EVIDENCE_RC and
# steps.BATCH_JS), and find one on a framed app (D.frames: run-cases' brief's FRAME: line).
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
# cross-origin iframes. Its screenshot goes to the temp name `png` (Shot.staged), within SHOT_MS.
TARGET_HELPERS_JS = r"""const _visInfo = el => {
    // shown as Playwright reads it: an element with a size, opacity 0 too (a component library's native checkbox
    // under the box it draws)
    const vis = el.checkVisibility ? el.checkVisibility({checkVisibilityCSS: true}) : true;
    const r = el.getBoundingClientRect();
    if (!vis || r.width <= 0 || r.height <= 0) return {hidden: true};
    let x0 = r.left, y0 = r.top, x1 = r.right, y1 = r.bottom, cur = el;
    while (cur && cur !== document.documentElement && cur !== document.body) {
      const pos = getComputedStyle(cur).position;
      if (pos === 'fixed') break;
      const p = pos === 'absolute' ? cur.offsetParent : cur.parentElement || (cur.parentNode && cur.parentNode.host);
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
    // an iframe's document starts inside its border and its padding (ox, oy), and fills its content box (cw, ch): in
    // this document's pixels, which a zoom around it or a transform shows smaller than its own (sx, sy: #246)
    const cs = getComputedStyle(el), px = v => parseFloat(v) || 0, pl = px(cs.paddingLeft), pt = px(cs.paddingTop);
    const sx = el.offsetWidth > 0 ? r.width / el.offsetWidth : 1, sy = el.offsetHeight > 0 ? r.height / el.offsetHeight : 1;
    return {
      raw: [r.left, r.top, r.width, r.height], clip: [x0, y0, x1, y1], vp: [innerWidth, innerHeight],
      ox: r.left + (el.clientLeft + pl) * sx, oy: r.top + (el.clientTop + pt) * sy,
      cw: (el.clientWidth - pl - px(cs.paddingRight)) * sx, ch: (el.clientHeight - pt - px(cs.paddingBottom)) * sy,
    };
  };
  const _hitCheck = (el, clip) => {
    // whether a contains b, across shadow roots (a node's host is its root's parent)
    const within = (a, b) => { for (let n = b; n; n = n.parentNode || n.host) if (n === a) return true; return false; };
    const [x0, y0, x1, y1] = clip, w = x1 - x0, h = y1 - y0;
    if (w <= 0 || h <= 0) return {ok: false, occluded: 'offscreen'};
    const clamp = (x, y) => [Math.max(0, Math.min(innerWidth - 1, x)), Math.max(0, Math.min(innerHeight - 1, y))];
    const pts = [
      clamp(x0 + w * 0.5, y0 + h * 0.5), clamp(x0 + w * 0.2, y0 + h * 0.2), clamp(x0 + w * 0.8, y0 + h * 0.2),
      clamp(x0 + w * 0.2, y0 + h * 0.8), clamp(x0 + w * 0.8, y0 + h * 0.8),
    ];
    // the root it is in: in a shadow root, the document's own hit test sees only the root's host
    const root = el.getRootNode(), at = root.elementsFromPoint ? root : document;
    const own = hit => within(el, hit) || within(hit, el)
      || (hit.control && hit.control === el) || (el.control && el.control === hit);
    const desc = h => {
      const tag = (h.tagName || '').toLowerCase(), id = h.id ? '#' + h.id : '';
      const role = h.getAttribute && h.getAttribute('role');
      const txt = (h.innerText || h.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40);
      return [tag + id, role ? '[role=' + role + ']' : '', txt ? JSON.stringify(txt) : ''].filter(Boolean).join(' ');
    };
    let blocked = 0, topBlocker = null, centerBlocked = false;
    for (let i = 0; i < pts.length; i++) {
      const hits = at.elementsFromPoint(pts[i][0], pts[i][1]);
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
  // two frames painted, or 100 ms: a tab the browser does not paint gets no frame at all
  const _raf2 = async f => {
    const two = () => new Promise(r => { requestAnimationFrame(() => requestAnimationFrame(r)); setTimeout(r, 100); });
    await f.evaluate(two).catch(() => {});
    if (f !== page.mainFrame()) await page.mainFrame().evaluate(two).catch(() => {});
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
  // the element's visible box in the page: each frame's pixels placed (ox, oy) and scaled (its content box against its
  // own viewport: a zoom or a transform around the iframe, #246) into its parent's, and clipped there
  const _measure = async (handle, ownerFrame, chain) => {
    const local = await handle.evaluate(_visInfo).catch(() => null);
    if (!local || local.hidden) return {hidden: true};
    let [x0, y0, x1, y1] = local.clip, vp = local.vp, sw = 1, sh = 1;
    const layers = [];  // each frame's step into its parent: x' = ox + x * fx
    for (const item of chain) {
      const fi = await item.el.evaluate(_visInfo).catch(() => null);
      if (!fi || fi.hidden) return {hidden: true};
      const fx = vp[0] > 0 && fi.cw > 0 ? fi.cw / vp[0] : 1, fy = vp[1] > 0 && fi.ch > 0 ? fi.ch / vp[1] : 1;
      x0 = Math.max(fi.ox + x0 * fx, fi.clip[0]); y0 = Math.max(fi.oy + y0 * fy, fi.clip[1]);
      x1 = Math.min(fi.ox + x1 * fx, fi.clip[2]); y1 = Math.min(fi.oy + y1 * fy, fi.clip[3]);
      sw *= fx; sh *= fy; vp = fi.vp;
      layers.push({el: item.el, frame: item.parent, ox: fi.ox, oy: fi.oy, fx, fy});
    }
    const visW = Math.max(0, x1 - x0), visH = Math.max(0, y1 - y0);
    const maxW = Math.min(local.raw[2] * sw, vp[0]), maxH = Math.min(local.raw[3] * sh, vp[1]);
    const ratio = maxW > 0 && maxH > 0 ? (visW * visH) / (maxW * maxH) : 0;
    // the visible box in each document's own pixels, the page's down to the element's frame (clips[0])
    const clips = [];
    let c = [x0, y0, x1, y1];
    for (let i = layers.length - 1; i >= 0; i--) {
      clips[i + 1] = c;
      const ly = layers[i];
      c = [(c[0] - ly.ox) / ly.fx, (c[1] - ly.oy) / ly.fy, (c[2] - ly.ox) / ly.fx, (c[3] - ly.oy) / ly.fy];
    }
    const checks = [{el: handle, frame: ownerFrame, clip: c}];
    for (let i = layers.length - 1; i >= 0; i--) checks.push({el: layers[i].el, frame: layers[i].frame, clip: clips[i + 1]});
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
    let why = '';
    const handle = await L.elementHandle({timeout: 2000}).catch(e => { why = String((e && e.message) || e); return null; });
    const many = /strict mode violation[^]*?resolved to (\d+) elements/.exec(why);
    if (many) return {status: 'strict', target: raw, count: Number(many[1])};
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
  // a --selector's one shown match, in the page or any of its frames, shadow roots too (Playwright's css=); several
  // shown are refused with their count, as a locator's strict mode is
  const _findSelector = async (sel, raw) => {
    const frames = [page.mainFrame(), ...page.frames().filter(f => f !== page.mainFrame())];
    let anyMatch = false;
    const shown = [];
    for (const frame of frames) {
      const all = frame.locator('css=' + sel);
      let vis;
      try {
        vis = await all.evaluateAll(els => els.map(e => {
          const r = e.getBoundingClientRect();
          return (e.checkVisibility ? e.checkVisibility({checkVisibilityCSS: true}) : true) && r.width > 0 && r.height > 0;
        }));
      } catch (e) {
        const msg = String((e && e.message) || e);
        if (/SyntaxError|not a valid selector|while parsing/i.test(msg)) return {status: 'invalid', target: raw, detail: msg.slice(0, 200)};
        continue;
      }
      if (vis.length) anyMatch = true;
      if (frame !== page.mainFrame() && vis.some(Boolean)) {  // a hidden iframe's document shows nothing
        const fe = await frame.frameElement().catch(() => null);
        const info = fe ? await fe.evaluate(_visInfo).catch(() => null) : null;
        if (fe) await fe.dispose().catch(() => {});
        if (!info || info.hidden) continue;
      }
      vis.forEach((v, i) => { if (v) shown.push(all.nth(i)); });
    }
    if (shown.length > 1) return {status: 'strict', target: raw, count: shown.length, by: 'selector'};
    return shown.length ? {L: shown[0]} : {status: anyMatch ? 'hidden' : 'missing', target: raw, by: 'selector'};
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
  // back: true only when every outline is there to be seen. Its band (t px) runs just outside each box and, on a side
  // where it would leave the viewport, just inside the box's edge: the mark is drawn t px in from that side.
  const _mark = (boxes, style) => page.evaluate(([bs, css, t]) => {
    let shown = true;
    for (const [bx, by, bw, bh] of bs) {
      const l = bx < t ? t : 0, u = by < t ? t : 0, r = bx + bw + t > innerWidth ? t : 0, b = by + bh + t > innerHeight ? t : 0;
      const x = bx + l, y = by + u, w = Math.max(0, bw - l - r), h = Math.max(0, bh - u - b);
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
    return shown; }, [boxes, style, __MARK_RING__]).catch(() => false);
  const _unmark = () => page.evaluate(() => document.querySelectorAll('[data-qa-sdet-mark]').forEach(d => d.remove())).catch(() => {});
  // each found target's box read again ({boxes, vp}), or {fail} for the first no longer shown (`occ`: or covered);
  // with several, one a later target's scroll moved off screen says so (others)
  const _boxesNow = async (rs, occ) => {
    const boxes = []; let vp = null;
    for (const r of rs) {
      const m = await _measure(r.handle, r.ownerFrame, r.chain);
      if (m.hidden || !m.box) return {fail: {status: m.hidden ? 'hidden' : 'offscreen', target: r.raw, ...(rs.length > 1 ? {others: true} : {})}};
      const o = occ ? await _checkOcc(m) : {ok: true};
      if (!o.ok) return {fail: {status: 'occluded', target: r.raw, occluded: o.occluded || 'another element'}};
      boxes.push(m.box); vp = m.vp;
    }
    return {boxes, vp}; };
  // the first box of `now` more than 2 px from where `was` read it, as its target ('' when none moved)
  const _moved = (was, now, rs) => { const i = was.findIndex((b, k) => b.some((v, j) => Math.abs(v - now[k][j]) > 2));
    return i < 0 ? '' : rs[i].raw; };
  // the one evidence image: each target found and checked (shown, on screen, not covered), the screenshot in CSS pixels
  // to png (none: the lookup alone). A target whose status `plain` lists drops every box: the image is taken without
  // them ({unboxed: status}). `mark`: a style the browser draws each box in (marked). After the screenshot each box is
  // read again: one that moved more than 2 px (a transition the screenshot ran to its end), an element gone or another
  // URL takes the image again once, then refuses it ({status: 'moving'}). Its answer: {boxes, vw, vh, href, found? (the
  // lookup finished: every target found), shot?, error?, unboxed?, marked?, frames?: each target's frame prefix as
  // found ('' outside the frames) on a framed app}, or a target's {status, target, ...}.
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
      let boxes = [], [vw, vh] = await page.evaluate(() => [innerWidth, innerHeight]);
      if (!unboxed && resolved.length === 1) { boxes = [resolved[0].box]; [vw, vh] = resolved[0].vp; }
      else if (!unboxed && resolved.length) {  // several: a later one's scroll may have moved an earlier one
        const now = await _boxesNow(resolved, true);
        if (now.fail && stop(now.fail)) return now.fail;
        if (!now.fail) { boxes = now.boxes; [vw, vh] = now.vp; }
      }
      let href = page.url();
      const more = () => ({...(unboxed ? {unboxed} : {found: true}), ...(D.frames ? {frames: targets.map(t => t.frame || '')} : {})});
      if (!png) return {boxes, vw, vh, href, ...more()};
      await _hideOverlays();
      for (let again = false; ; again = true) {
        const marked = Boolean(mark && boxes.length) && await _mark(boxes, mark);
        try { await page.screenshot({path: png, type: 'png', scale: 'css', animations: 'disabled', timeout: __SHOT_MS__}); }
        catch (e) { return {boxes, vw, vh, href, ...more(), error: String((e && e.message) || e).slice(0, 300)}; }
        finally { if (mark && boxes.length) await _unmark(); }
        const after = boxes.length ? await _boxesNow(resolved, false) : {boxes};
        const moved = after.fail ? '' : _moved(boxes, after.boxes, resolved);
        const why = page.url() !== href ? {target: '', detail: 'the page went to ' + page.url()}
          : after.fail ? {target: after.fail.target, detail: 'it left the page'} : moved ? {target: moved, detail: 'it moved'} : null;
        if (!why) return {boxes, vw, vh, href, ...more(), ...(marked ? {marked} : {}), shot: true};
        if (again) return {status: 'moving', ...why};
        href = page.url();
        if (boxes.length) {  // taken again where each is now; one no longer shown is why, or drops the boxes
          const now = await _boxesNow(resolved, true);
          if (now.fail && !(plain || []).includes(now.fail.status)) return {status: 'moving', ...why};
          if (now.fail) { unboxed = now.fail.status; boxes = []; } else { boxes = now.boxes; [vw, vh] = now.vp; }
        }
      }
    } finally { for (const r of resolved) await r.dispose(); } };""".replace("__SHOT_MS__", str(SHOT_MS)).replace(
    "__MARK_RING__", str(MARK_RING)
)

# evidence's one call (_shoot): resolves every target (--selector's one shown match across top doc + child frames and
# shadow roots, --locator via Playwright, on a framed app in its frames first (D.frames), --ref via aria-ref), skips
# scrolling when >= 90% visible (preserving open dropdowns), scrolls ancestor iframes + target instantly (block & inline
# center), awaits 2 RAFs, computes clipped visible rects, verifies elementsFromPoint occlusion in the target's own root
# (with 1 sticky-header adjustment retry), hides screencast overlays, captures CSS-pixel PNG with animations disabled
# (the browser outlining each box without Pillow: D.mark), and reads each box again after it.
EVIDENCE_RC = r"""async page => { const D = __DATA__;
  __BUILD__
  __HELPERS__
  return _shoot(D.targets, D.png, D.plain, D.mark); }""".replace("__BUILD__", LOCATOR_BUILD_JS).replace(
    "__HELPERS__", TARGET_HELPERS_JS
)


def has_pillow():
    """Whether Pillow imports: asked once per image, by new_shot, before a screenshot only Pillow would draw on
    (without it, the browser draws the box and its screenshot is the image)."""
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        return False
    return True


def _png_size(path: Path) -> tuple[int, int]:
    """(width, height) of a whole PNG, its chunks walked to IEND with the standard library; BadInput for anything
    else (not a PNG, cut short)."""
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise core.BadInput(f"evidence: can't read {path.name} as an image ({e})") from e
    pos, size = 8, None
    while raw.startswith(PNG_SIG) and pos + 12 <= len(raw):
        length, ctype = struct.unpack(">I4s", raw[pos : pos + 8])
        if pos + 12 + length > len(raw) or (size is None and (ctype != b"IHDR" or length < 8)):
            break
        size = size or struct.unpack(">II", raw[pos + 8 : pos + 16])
        if ctype == b"IEND":
            return size
        pos += 12 + length
    raise core.BadInput(f"evidence: can't read {path.name} as an image (not a whole PNG)")


def verify_capture(path: Path, boxes, vw=None, vh=None) -> bool:
    """Verify a newly captured PNG: readable, matches viewport (vw x vh within ±2 px), every box inside the image, and,
    with Pillow, not a single solid color when it has a box (a blank render: the boxed element is not on it). Without
    Pillow the PNG's own chunks give its size (_png_size). Raises core.BadInput on failure; returns whether a box-less
    image is one colour (a page that went blank, kept: decision 8 of #67)."""
    try:
        from PIL import Image
    except ImportError:
        (W, H), extrema = _png_size(path), None
    else:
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
    blank = extrema is not None and all(lo == hi for lo, hi in extrema)  # type: ignore[misc]  # RGB: (lo, hi) a band
    if blank and boxes:
        raise core.BadInput(
            f"evidence: captured image {path.name} is a single solid color (blank page or unpainted render); nothing "
            "saved (a page that is blank itself: --no-box)"
        )
    return blank


def _should_keep_raw(png: Path, keep_raw: bool) -> bool:
    return bool(keep_raw) or run_folder.is_bug_image(png.name)


def _save_raw(src: Path, png: Path) -> Path:
    """Atomically copy unmodified capture `src` (png's staged file) to the run folder's raw images (run_folder.raw)
    under png's name, refusing symlinks; BadInput when it can't be written."""
    raw_dir = run_folder.raw(png.parent.parent)
    data_dir = raw_dir.parent
    raw_path = raw_dir / png.name
    if data_dir.is_symlink() or raw_dir.is_symlink() or raw_path.is_symlink():
        raise core.BadInput(f"evidence: refusing symlink at {raw_path}")
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_bytes = src.read_bytes()
        mode = stat.S_IMODE(src.stat().st_mode)
        fd, tmp = tempfile.mkstemp(dir=raw_dir, prefix=f".{png.name}.", suffix=".tmp")
    except OSError as e:
        raise core.BadInput(f"evidence: can't keep the unmodified copy in {raw_dir} ({e}): nothing saved") from e
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
        os.chmod(tmp, mode)
        os.replace(tmp, raw_path)
    except OSError as e:
        Path(tmp).unlink(missing_ok=True)
        raise core.BadInput(f"evidence: can't keep the unmodified copy in {raw_dir} ({e}): nothing saved") from e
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
        chain = locators.parse_locator_chain(loc)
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
    """Why the page script made no image (_shoot's {status} or {error}), in words; None when it made one (_answer's
    read of it)."""
    if res.get("error"):
        return f"screenshot failed: {core.short(str(res['error']), 200)}"
    st = res.get("status")
    if not st:
        return None
    who, selector = res.get("target") or "", res.get("by") == "selector"
    if st == "missing" and selector:
        return f"no element matches {who!r} on the page or in its frames: nothing saved"
    if st == "missing":
        return f"no element matches {who!r} (in a frame? use --locator with .contentFrame() or --ref from `find`)"
    if st == "hidden":
        return f"what matches {who!r} has no size on the page (hidden, or empty): nothing saved"
    if st == "offscreen" and res.get("others"):
        return (
            f"the element {who!r} is off screen once the other targets are scrolled to (another target's scroll moved "
            "it): take them in separate images"
        )
    if st == "offscreen":
        return f"the element {who!r} is not on screen after scrolling to it: nothing saved"
    if st == "occluded":
        return f"the element {who!r} is occluded by {res.get('occluded') or 'another element'}: nothing saved"
    if st == "strict" and selector:
        return f"selector {who!r} matches {res.get('count')} shown elements: narrow it to one (an id, or --locator)"
    if st == "strict":
        return f"locator {who!r} matched {res.get('count')} elements: narrow it (.first(), .nth(i), or by name)"
    if st == "invalid":
        return f"invalid target {who!r}: {res.get('detail') or 'syntax error'}"
    if st == "ambiguous":
        return f"{res.get('detail') or who}: nothing saved"
    if st == "moving":
        what = f"the element {who!r}" if who else "the page"
        return (
            f"{what} kept changing while the image was taken ({res.get('detail')}): nothing saved; take it once still"
        )
    return f"element lookup failed ({st})"


@core.record
class ShotAnswer:
    """_shoot's answer (EVIDENCE_RC's, a run-cases batch's, or the boxes a screenshot of the page alone was given), read
    once at finish's interface (_answer)."""

    no_image: str = ""  # why the page made no image, in words (status_error); "" when it says it made one
    shot: bool = False  # the page says it wrote its screenshot to the staged name
    boxes: tuple = ()  # each box in whole pixels, (x, y, w, h)
    malformed: str = ""  # why its boxes can't be read (a box in another shape): the image is refused, not kept boxless
    vw: int | None = None  # the viewport the page read, its width (verify_capture checks the image against it)
    vh: int | None = None  # and its height
    marked: bool = False  # the browser drew its boxes into the screenshot (no Pillow to draw them)
    href: str | None = None  # the page's URL as the lookup read it
    frames: tuple = ()  # each target's frame prefix as the lookup found it ('' outside the frames), on a framed app
    targets_found: bool = False  # the lookup finished and found every target (a screenshot that threw: not finished)


def _answer(res: dict[str, Any]) -> ShotAnswer:
    """_shoot's answer `res` read once: each field checked for its type, a box in another shape said in `malformed`."""
    boxes: list[tuple[int, int, int, int]] = []
    malformed = ""
    raw_boxes = res.get("boxes")
    if raw_boxes is not None and not isinstance(raw_boxes, list):
        malformed = f"the page gave a malformed box list {core.short(json.dumps(raw_boxes), 80)}: nothing saved"
    else:
        for b in raw_boxes or ():
            try:
                if (
                    not isinstance(b, list)
                    or len(b) != 4
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in b)
                ):
                    raise TypeError
                x, y, w, h = (round(float(v)) for v in b)
                if w < 0 or h < 0:
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                malformed = f"the page gave a malformed box {core.short(json.dumps(b), 80)}: nothing saved"
                break
            boxes.append((x, y, w, h))
    vw, vh, href, frames = res.get("vw"), res.get("vh"), res.get("href"), res.get("frames")
    return ShotAnswer(
        no_image=status_error(res) or "",
        shot=res.get("shot") is True,
        boxes=tuple(boxes),
        malformed=malformed,
        vw=vw if isinstance(vw, int) else None,
        vh=vh if isinstance(vh, int) else None,
        marked=bool(res.get("marked")),
        href=href if isinstance(href, str) else None,
        frames=tuple(str(f or "") for f in frames) if isinstance(frames, list) else (),
        targets_found=res.get("found") is True and not res.get("error"),
    )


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

    png: Path  # where it goes, inside <run-folder>/evidence/ (run_folder.evidence_png's path)
    label: str  # the words above it (redacted as they are drawn)
    pillow: bool  # Pillow draws its boxes and label after the screenshot (new_shot asks has_pillow once); False: the
    # browser outlines its boxes in the screenshot (capture's and run-cases' batch's mark), the page alone with no target
    keep_raw: bool = False  # the unmodified image kept in <run-folder>/.data/raw/ too (a BUG-* image always is)
    fallback_plain: bool = False  # a box the image refuses (verify_capture, annotate): the image again without it

    @property
    def staged(self) -> Path:
        """Where the screenshot is written until finish has checked it, its dot-temp name: the one place a caller
        reads it (finish removes it whatever becomes of the image)."""
        return run_folder.staged(self.png)

    def to_write(self) -> Path:
        """`staged` with nothing at it, as every call hands it to the page: what is there goes, a link itself, never
        what it names (found by the code audit: a link planted there had the screenshot written outside evidence/)."""
        self.staged.unlink(missing_ok=True)
        return self.staged


def new_shot(png: Path, label: str, keep_raw: bool = False, fallback_plain: bool = False) -> Shot:
    """An evidence image's Shot, whether Pillow draws on it decided here, once: the one has_pillow() of the capture
    path (capture and run-cases' batch read the Shot's pillow)."""
    return Shot(png=png, label=label, pillow=has_pillow(), keep_raw=keep_raw, fallback_plain=fallback_plain)


@core.record
class Taken:
    """What became of an evidence image: saved, or why not (nothing is left behind then)."""

    error: str = ""  # why no image was saved; "" when one was
    method: str = ""  # pillow (Pillow drew its boxes), highlight (the browser did), screenshot (plain)
    boxes: int = 0  # the boxes drawn
    label_drawn: bool = False  # Pillow drew the label above the page
    raw_path: Path | None = None  # the unmodified image kept, if any
    raw_skipped: bool = False  # one was asked for, but the browser drew the boxes into the only image (no Pillow)
    href: str | None = None  # the page's URL as the lookup read it (None: no lookup answered)
    targets_found: bool = False  # the lookup finished and found every target, even when the image was refused (a
    # locator that worked is still learned)
    found_in: tuple = ()  # each target's frame prefix as the lookup found it ('' outside the frames), on a framed app
    blank: bool = False  # the image is one colour and has no box: a page that went blank, kept (verify_capture)


def locator_target(text: str) -> dict[str, Any]:
    """_shoot's target of a locator or a snapshot ref as a run-cases step names it (a locator parse_locator_chain
    doesn't read has value None: capture reads its box through the browser tool's own locator)."""
    if locators.REF_RE.fullmatch(text.strip()):
        return {"kind": "ref", "value": text.strip(), "raw": text}
    return {"kind": "locator", "value": locators.parse_locator_chain(text), "raw": text}


def _said(what: str, r) -> str:
    """what, with the failed command's own words when it gave any."""
    detail = core.short((r.stderr or r.stdout or "").strip(), 200) if r is not None else ""
    return what + (f": {detail}" if detail else "")


def _written(png: Path) -> bool:
    return png.is_file() and not png.is_symlink() and png.stat().st_size > 0


def _gone(e: core.BadInput, raw_path: Path | None = None) -> Taken:
    """An image the checks or annotate refused (finish removes it): its raw copy removed, and why."""
    if raw_path is not None:
        raw_path.unlink(missing_ok=True)
    return Taken(error=str(e).removeprefix("evidence: "))


def finish(shot: Shot, res: dict[str, Any] | None, why: str = "") -> Taken:
    """A screenshot the page took (_shoot's answer `res`: EVIDENCE_RC's, run-cases' batch's, or the plain one
    screenshot's, read once by _answer) at its staged name, checked and annotated, then renamed to its evidence name:
    a lookup that failed says why; the image checked (verify_capture), its unmodified copy kept for a BUG-* image or
    keep_raw, then its boxes and label drawn with Pillow. Without Pillow, an image the browser marked its boxes on
    (`marked`) is stamped annotated (a stamp that fails leaves it plain), and keeps no unmodified copy: it has none.
    fallback_plain: a box the checks refuse is dropped and the image checked again without it. `res` None: the call
    gave no answer, and `why` is the error. Whatever becomes of it, the staged file is gone after, and a failed image
    leaves nothing under its evidence name (an earlier one there goes: the report would cite it as this one)."""
    try:
        if res is None:
            taken = Taken(error=why or "the call gave no answer")
        else:
            answer = _answer(res)
            taken = core.replace(
                _checked(shot, answer), href=answer.href, found_in=answer.frames, targets_found=answer.targets_found
            )
        if taken.error:
            # every spelling of its name: an image is found in any letter case (found by the code audit: TC-1.png
            # stayed after a failed tc-1.png, and the report cited it)
            for f in shot.png.parent.glob("*"):  # not "*.png": `TC-1.PNG` is its image too
                if f.name.lower() == shot.png.name.lower() and (f.is_symlink() or f.is_file()):
                    f.unlink(missing_ok=True)
        else:
            os.replace(shot.staged, shot.png)
    finally:
        shot.staged.unlink(missing_ok=True)
    return taken


def _checked(shot: Shot, answer: ShotAnswer) -> Taken:
    """The staged image checked, its raw copy kept and its boxes and label drawn, or why not."""
    if answer.no_image:
        return Taken(error=answer.no_image)
    png = shot.staged
    if not answer.shot or not _written(png):
        return Taken(error="screenshot failed: no image was written")
    if answer.malformed:
        return Taken(error=answer.malformed)
    raw_path, vw, vh, boxes = None, answer.vw, answer.vh, list(answer.boxes)
    try:
        try:
            blank = verify_capture(png, boxes, vw, vh)
        except core.BadInput:
            if not (shot.fallback_plain and boxes):
                raise
            boxes = []
            blank = verify_capture(png, boxes, vw, vh)
        marked = answer.marked and bool(boxes)  # the browser's box is in the image: there is no unmodified one
        if _should_keep_raw(shot.png, shot.keep_raw) and not marked:
            raw_path = _save_raw(png, shot.png)
        drawn = annotate(png, boxes, shot.label)
    except core.BadInput as e:
        return _gone(e, raw_path)
    except OSError as e:  # annotate's own write
        return _gone(core.BadInput(f"can't write the image ({e}): nothing saved"), raw_path)
    raw_skipped = marked and _should_keep_raw(shot.png, shot.keep_raw)
    if drawn:
        return Taken(method="pillow", boxes=len(boxes), label_drawn=True, raw_path=raw_path, blank=blank)
    try:
        stamped = marked and stamp_png_annotated(png)
    except OSError:  # a stamp that failed: the image is plain
        stamped = False
    if stamped:
        return Taken(method="highlight", boxes=len(boxes), raw_path=raw_path, raw_skipped=raw_skipped)
    return Taken(method="screenshot", raw_path=raw_path, raw_skipped=raw_skipped)


def screenshot(shot: Shot, timeout: float, env=None, res: dict[str, Any] | None = None) -> Taken:
    """The page as it is (playwright-cli screenshot, no lookup of evidence's own), checked and annotated as finish
    does; `res`: the boxes (and URL) a read through the tool's own locator gave it (_tool_boxed)."""
    shot.png.parent.mkdir(parents=True, exist_ok=True)
    r = session.pw_raw(["screenshot", f"--filename={shot.to_write()}"], timeout, env)
    if r.returncode:
        return finish(shot, None, _said("screenshot failed", r))
    return finish(shot, (res or {"boxes": []}) | {"shot": True})


# A locator only the browser tool reads (an option or a regex name parse_locator_chain doesn't): its element scrolled
# into view, then its box (0 wide when it is not shown), what covers its middle, if anything, and the URL of the
# document it is in, read through playwright-cli's own locator (an eval on it). A box read in a frame is in the frame's
# own pixels: the iframe's content box in the page (inside its border and padding) is added (FRAME_BOX_JS).
TOOL_BOX_JS = (
    f"el => {{ {SCROLL}; const r = el.getBoundingClientRect(), shown = (!el.checkVisibility || "
    "el.checkVisibility({checkVisibilityCSS: true})) && r.width > 0 && r.height > 0; "
    "const root = el.getRootNode(), at = root.elementFromPoint ? root : document; "
    "const hit = shown ? at.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) : null; "
    "const within = (a, b) => { for (let n = b; n; n = n.parentNode || n.host) if (n === a) return true; return false; }; "
    "const covered = hit && !within(el, hit) && !within(hit, el) && hit.control !== el && el.control !== hit "
    "? (hit.tagName || '').toLowerCase() + (hit.id ? '#' + hit.id : '') : ''; "
    "return JSON.stringify({box: (shown ? [r.x, r.y, r.width, r.height] : [0, 0, 0, 0]).concat([innerWidth, "
    "innerHeight]).map(Math.round).join(','), covered, href: location.href}); }"
)
# The iframe's content box in the page: its place and its size, in the page's pixels. A zoomed page around it or a
# transform shows the frame smaller than its own CSS pixels (#246): the scale is the shown box against the element's own
# size (offsetWidth), and the frame's pixels inside it are scaled by its size against the frame's viewport (_tool_box).
FRAME_BOX_JS = (
    "el => { const r = el.getBoundingClientRect(), cs = getComputedStyle(el), px = v => parseFloat(v) || 0; "
    "const sx = el.offsetWidth > 0 ? r.width / el.offsetWidth : 1, sy = el.offsetHeight > 0 ? r.height / el.offsetHeight : 1; "
    "const pl = px(cs.paddingLeft), pt = px(cs.paddingTop); return JSON.stringify({box: [r.x + (el.clientLeft + pl) * sx, "
    "r.y + (el.clientTop + pt) * sy, (el.clientWidth - pl - px(cs.paddingRight)) * sx, "
    "(el.clientHeight - pt - px(cs.paddingBottom)) * sy, innerWidth, innerHeight].map(Math.round).join(','), "
    "href: location.href}); }"
)
# whether the browser tool's own locator finds an element (tool_places): a match answers, several fail strict, none
# "does not match any elements"
PROBE_JS = "el => 'found'"
_FRAME_LOCATOR_RE = re.compile(rf"(?<![\w$])frameLocator\(\s*({locators.JS_STR})\s*\)\.", re.S)
_STRICT_RE = re.compile(r"strict mode violation.*?resolved to (\d+) elements", re.S)


def _lookup_failed(a: session.PageAnswer) -> str:
    """Why a page script gave no answer, in words: no browser open (the tool's own "browser ... is not open"), the
    page closed under it (a tab closed), or the tool's failure."""
    if a.failure == session.CLOSED and re.search(r"\bbrowser(?:\s+['\"][^'\"]+['\"])?\s+is not open", a.said, re.I):
        return "no browser open"
    if a.failure == session.CLOSED:
        return f"the page closed during the capture: {core.short(a.said, 200)}"
    return f"the element lookup failed: {core.short(a.why(), 200)}"


def _tool_read(target: str, js: str, timeout: float, env) -> dict[str, Any]:
    """A TOOL_BOX_JS or FRAME_BOX_JS read of `target`: {n: its six numbers, href, covered}; else a lookup's status
    ({status, target, count?}: _shoot's) or {failed: why}."""
    a = session.page_script(js, target=target, timeout=timeout, env=env)
    r = a.obj
    if r is None:
        if many := _STRICT_RE.search(a.said):
            return {"status": "strict", "target": target, "count": int(many.group(1))}
        if a.failure == session.CLOSED:
            return {"failed": _lookup_failed(a)}
        return {"status": "missing", "target": target}
    try:
        n = [round(float(v)) for v in str(r.get("box")).split(",")]
    except (ValueError, OverflowError):
        n = []
    if len(n) != 6:
        return {"failed": f"the page gave a malformed box for {target!r}: {core.short(json.dumps(r), 80)}"}
    href = r["href"] if isinstance(r.get("href"), str) else None
    return {"n": n, "href": href, "covered": str(r.get("covered") or "")}


def _tool_frame(loc: str) -> str | None:
    """The locator of the iframe `loc` names its element in, as the tool reads it: what comes before its
    `.contentFrame().`, or its `frameLocator('…')` read as `locator('…')`; '' for none; None for a frame in a frame."""
    if loc.count(locators.FRAME_MARK) + len(_FRAME_LOCATOR_RE.findall(loc)) > 1:
        return None
    if locators.FRAME_MARK in loc:
        return loc.rpartition(locators.FRAME_MARK)[0]
    m = _FRAME_LOCATOR_RE.search(loc)
    return re.sub(r"^(?:this\.)?page\.", "", f"{loc[: m.start()]}locator({m.group(1)})") if m else ""


def tool_places(loc: str, frames, timeout: float, env=None) -> tuple[list[str], session.PageAnswer | None]:
    """Where the browser tool's own locator finds `loc` on a framed app (`frames`: the brief's FRAME: frames, [prefix,
    chain] each), looked for in each frame, then the top document, as the page script's _near looks: (each target it
    is found at, a frame's prefix + loc or loc itself, in that order; None), or ([], the answer) when the browser
    closed. A locator that names its frame (or a ref), or no frames: ([loc], None), unlooked (#245, #247: a locator
    only the tool reads was looked for in the top page alone)."""
    loc = loc.strip()
    if not frames or locators.REF_RE.fullmatch(loc) or _tool_frame(loc) != "":
        return [loc], None
    found = []
    for target in [*(f[0] + loc for f in frames), loc]:
        a = session.page_script(PROBE_JS, target=target, timeout=timeout, env=env)
        if a.failure == session.CLOSED:
            return [], a
        if not a.failure or _STRICT_RE.search(a.said):  # several: found, and its read says strict
            found.append(target)
    return found, None


def twice(loc: str, found: list[str]) -> str:
    """Why a locator found in more than one place (tool_places) is used in none, as the page script's _twice says it."""
    loc = loc.strip()
    places = ["the page outside its frames" if t == loc else f"`{t[: len(t) - len(loc)]}`" for t in found]
    return f'"{loc}" matches in {" and ".join(places)}: name its frame or narrow it'


def _tool_box(t: dict[str, Any], timeout: float, env, frames=None) -> dict[str, Any]:
    """The box of target `t` ({kind, value, raw}) read through the tool's own locator, on a framed app where it is
    (tool_places): {box: [x, y, w, h] in the page's viewport, vw, vh, href}; else why not, as _shoot says it ({status,
    target, ...}), or {failed: why}."""
    loc, raw = t["raw"].strip(), t["raw"]
    if t["kind"] == "locator":
        found, closed = tool_places(loc, frames, timeout, env)
        if closed is not None:
            return {"failed": _lookup_failed(closed)}
        if len(found) > 1:
            return {"status": "ambiguous", "target": raw, "detail": twice(loc, found)}
        if not found:
            return {"status": "missing", "target": raw}
        loc = found[0]
    frame = _tool_frame(loc)
    if frame is None:
        why = "a frame inside a frame, which the tool's read can't place in the page: write it with .contentFrame()"
        return {"status": "invalid", "target": raw, "detail": why}
    if t["kind"] == "ref" and loc.startswith("f"):
        why = "a frame's snapshot ref beside a locator only the tool reads is boxed in the frame's own pixels: give its locator"  # fmt: skip
        return {"status": "invalid", "target": raw, "detail": why}
    got = _tool_read(loc, TOOL_BOX_JS, timeout, env)
    if "n" not in got:
        return got | ({"target": raw} if "status" in got else {})
    x, y, w, h, vw, vh = got["n"]
    href = got["href"]
    if w <= 0 or h <= 0:
        return {"status": "hidden", "target": raw, "href": href}
    if got["covered"]:
        return {"status": "occluded", "target": raw, "occluded": got["covered"], "href": href}
    if frame:  # a frame's own URL is not the page's: the read of the iframe element gives the page's
        f = _tool_read(frame, FRAME_BOX_JS, timeout, env)
        if "n" not in f:
            return f | ({"target": raw} if "status" in f else {})
        fx, fy = (f["n"][2] / vw if vw > 0 else 1), (f["n"][3] / vh if vh > 0 else 1)  # the frame as shown (#246)
        x, y, w, h = round(f["n"][0] + x * fx), round(f["n"][1] + y * fy), max(1, round(w * fx)), max(1, round(h * fy))
        vw, vh, href = f["n"][4], f["n"][5], f["href"]
    if not (x < vw and y < vh and x + w > 0 and y + h > 0):
        return {"status": "offscreen", "target": raw, "href": href}
    return {"box": [x, y, w, h], "vw": vw, "vh": vh, "href": href}


def _tool_boxed(shot: Shot, targets: list, timeout: float, env, plain: list | None, frames=None) -> Taken:
    """An image whose targets the page script can't build (locator_target's value None): each box read through the
    browser tool's own locator (_tool_box; on a framed app in `frames` first), then the screenshot (one call more than a
    lookup of evidence's own). A target with no box takes the image without boxes when `plain` lists its status, else
    none. Without Pillow it is plain: no lookup of evidence's own draws the box."""
    boxes, size, href = [], {}, None
    for t in targets:
        got = _tool_box(t, timeout, env, frames)
        href = got.get("href") or href
        if "failed" in got:
            return core.replace(finish(shot, None, got["failed"]), href=href)
        if "status" in got and got["status"] not in (plain or ()):
            return finish(shot, got | ({"href": href} if href else {}))
        if "status" in got:
            boxes, size = [], {}
            break
        boxes.append(got["box"])
        size = {"vw": got["vw"], "vh": got["vh"]}
    return screenshot(shot, timeout, env, {"boxes": boxes, **size, **({"href": href} if href else {})})


def capture(
    shot: Shot, targets: list, timeout: float, env=None, frames: list | None = None, plain: list | None = None,
    mark: bool = False,
) -> Taken:  # fmt: skip
    """One evidence image in its own call (references/playwright-cli-tips.md, "Evidence image"): `qa-mem evidence`'s,
    and a run-cases image no batch took. Its `targets` ({kind, value, raw}: _shoot's) found and checked, the
    screenshot taken and each box read again after it, in one run-code (EVIDENCE_RC, _shoot; `frames`: a framed app's,
    looked in first; `plain`: the statuses that take it unboxed), then finish; each call waits `timeout` at most.
    On a Shot Pillow won't draw on (its pillow), `mark` has the browser outline each box in that same call (else the
    image is plain). A lookup that gave no answer is an error, never an unchecked image. With no target and no Pillow
    it is the page alone (screenshot); a locator the page script can't build is read through the tool's own
    (_tool_boxed)."""
    if not targets and not shot.pillow:
        return screenshot(shot, timeout, env)
    if any(t["kind"] == "locator" and t["value"] is None for t in targets):
        return _tool_boxed(shot, targets, timeout, env, plain, frames)
    shot.png.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {"targets": targets, "png": str(shot.to_write())}
    if mark and not shot.pillow:
        data["mark"] = HIGHLIGHT_STYLE
    if frames:
        data["frames"] = frames
    if plain:
        data["plain"] = plain
    a = session.page_script(EVIDENCE_RC, data, timeout=timeout, env=env)
    if a.obj is None:  # a call cut after its screenshot was written leaves it unchecked: it goes
        return finish(shot, None, _lookup_failed(a))
    return finish(shot, a.obj)


def _live_frames(png: Path) -> list[tuple[str, list]] | None:
    """The live run's brief `FRAME:` prefixes as `[(prefix, chain), ...]` when `png` is inside that run's evidence/,
    else None, so standalone `qa-mem evidence --locator` looks in the brief's frames just as `qa-mem run-cases` does."""
    from . import brief_format, workspace

    live = run_folder.live_run()
    if not live or live.run.resolve() != png.parent.parent.resolve():
        return None
    text = workspace.read_text(run_folder.brief(live.run, live.slug))
    frames = [
        (p, c) for p in brief_format.frames(text) if (c := locators.parse_locator_chain(p[:-1])) and c[-1] == ["frame"]
    ]
    return frames or None


def evidence(path, label, req: CaptureRequest | None = None):
    """`qa-mem evidence`: the evidence image in one call (capture): resolve targets (--selector, --locator, --ref,
    repeatable, or --no-box; on a framed live run, unprefixed --locator targets are looked for in the brief's FRAME:
    prefixes before the top document), verify visibility/clip/occlusion, capture in CSS pixels, read each box again after
    it, verify capture quality, preserve unmodified originals in .data/raw/ for BUG-* or --keep-raw, and annotate with
    Pillow (without it the browser outlines each box in the same call, and there is no unmodified original to keep).
    Prints JSON summary; exit 1 on failure (saving nothing, and removing an earlier image under the name)."""
    req = req or CaptureRequest()
    label = validate_label(label)
    targets = _parse_targets(req)
    png = run_folder.evidence_png(path, must_exist=False)
    frames = _live_frames(png) if targets else None
    taken = capture(
        new_shot(png, label, keep_raw=req.keep_raw), targets, 60, session.pw_env(), frames=frames, mark=True
    )
    if taken.targets_found:
        found = taken.found_in if len(taken.found_in) == len(targets) else ("",) * len(targets)
        _learned(
            png,
            taken.href,
            [locators.with_frame(t["raw"], f) for t, f in zip(targets, found, strict=True) if t["kind"] == "locator"],
        )
    if taken.error:  # nothing saved, and no earlier image left under the name for the explorer to cite (finish)
        print(f"evidence: {taken.error}", file=sys.stderr)
        return 1
    out = {"path": str(png), "annotated": taken.method != "screenshot", "method": taken.method, "boxes": taken.boxes}
    out |= {"label_drawn": taken.label_drawn} | ({"blank": True} if taken.blank else {})
    if not taken.label_drawn:
        out["note"] = "Pillow not installed: label not drawn" + (
            "; no unmodified copy kept: the browser drew the box into the only image" if taken.raw_skipped else ""
        )
    if taken.raw_path:
        out["raw_path"] = str(taken.raw_path)
    print(json.dumps(out))
    return 0


# tried before Pillow's bundled font (Aileron), which draws no accented letter, dash or arrow: the first one found
SYSTEM_FONTS = {
    "linux": (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",  # Debian, Ubuntu
        "/usr/share/fonts/TTF/DejaVuSans.ttf",  # Arch
        "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf",  # Fedora
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/google-noto/NotoSans-Regular.ttf",
    ),
    "win32": ("segoeui.ttf", "arial.ttf"),  # in %WINDIR%\Fonts
    "darwin": ("/Library/Fonts/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"),
}


def _system_font() -> str | None:
    """The first of this system's SYSTEM_FONTS that is there (another Unix: Linux's), else None."""
    names = SYSTEM_FONTS.get(sys.platform, SYSTEM_FONTS["linux"])
    if sys.platform == "win32":
        names = tuple(os.path.join(os.environ.get("WINDIR") or r"C:\Windows", "Fonts", n) for n in names)
    return next((f for f in names if os.path.isfile(f)), None)


def label_font(ImageFont, size):
    """A system font at size (_system_font), else Pillow's bundled one, else (Pillow < 10.1) its fixed-size bitmap
    font: the screenshot label's and the console card's."""
    if path := _system_font():
        try:
            return ImageFont.truetype(path, size)
        except (OSError, ImportError):  # unreadable, or a Pillow built without FreeType
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1: fixed-size bitmap font
        return ImageFont.load_default()


def _shown(font, text):
    """text with each character the font has no glyph for (Pillow's bundled one has none for an accented letter, a
    euro sign, a dash, CJK) written as its code, \\u00e9: a box tells the reader nothing, the code does. A bitmap font
    (no FreeType) can't say, and draws ASCII alone: every other character is written as its code."""
    try:
        blank = bytes(font.getmask("\U0010ffff"))  # what the font draws for a character it lacks
        gone = {c for c in set(text) if not " " <= c <= "~" and bytes(font.getmask(c)) == blank}
    except (OSError, ValueError, TypeError):  # a bitmap font: drawing anything else raises UnicodeEncodeError
        gone = {c for c in set(text) if not " " <= c <= "~"}
    return "".join((f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}") if c in gone else c for c in text)


_CODE_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")  # a character's code as _shown writes it


def _cut(word: str, n: int) -> int:
    """n moved back to where a line may break: never inside a code _shown wrote, nor between a letter and a combining
    mark on it; forward past them when nothing comes before."""
    import unicodedata

    for m in _CODE_RE.finditer(word):
        if m.start() < n < m.end():
            n = m.start() or m.end()
    k = n
    while 0 < k < len(word) and unicodedata.combining(word[k]):
        k -= 1
    if k == 0:  # the first letter's marks fill the line: the line takes them all
        k = n
        while k < len(word) and unicodedata.combining(word[k]):
            k += 1
    return k


def wrap_text(draw, text, font, width):
    """Lines of text as font draws it (_shown: a character it has no glyph for written as its code) no wider than
    width px (words kept whole unless one alone is too wide; then never cut inside a character's code or before a
    combining mark: _cut): the screenshot label's and the console card's. A font that can't be asked for its glyphs
    (none: draw's own) gets the text as given."""
    lines: list[str] = []
    for para in text.splitlines() or [""]:
        if hasattr(font, "getmask"):
            para = _shown(font, para)
        cur = ""
        for word in para.split(" "):
            while draw.textlength(word, font=font) > width and len(word) > 1:  # break an over-long word
                n, hi = 1, len(word) - 1  # the longest start that fits (at least one character): searched by halves
                while n < hi:
                    mid = (n + hi + 1) // 2
                    n, hi = (mid, hi) if draw.textlength(word[:mid], font=font) <= width else (n, mid - 1)
                n = _cut(word, n)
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
        if cur:
            lines.append(cur)
    return lines


@core.record
class Canvas:
    """The screenshot being annotated, and how thick to draw on it."""

    draw: Any  # Pillow's ImageDraw on the image
    width: int  # the image's size, in pixels
    height: int
    scale: float  # 1 up to a 1280px image, at most 4: the line width and the font grow with it
    lw: int  # the outline's width, in pixels


EDGE = 1  # the white edge on each side of the red band: the band stays seen on a red or a dark page


def _inset(r: tuple[int, int, int, int], d: int) -> tuple[int, int, int, int]:
    return r[0] + d, r[1] + d, r[2] - d, r[3] - d


def _draw_outlines(img, boxes, cv: Canvas) -> None:
    """A band around every box (EDGE white, cv.lw red, EDGE white) just outside it and, on a side where it would
    leave the image, just inside the box's edge. Every band is drawn first, then the inside of every box is painted
    back as the page had it: no band covers another box, but one boxed inside it keeps its own."""
    from PIL import Image, ImageDraw

    t, rings = cv.lw + 2 * EDGE, []  # each box's (outer, inner) rectangle, [x0, x1) by [y0, y1): its band between
    for x, y, w, h in boxes:
        x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, cv.width), min(y + h, cv.height)
        outer = (x0 - t * (x0 >= t), y0 - t * (y0 >= t), x1 + t * (x1 + t <= cv.width), y1 + t * (y1 + t <= cv.height))
        rings.append((outer, _inset(outer, t)))
    page = img.copy()
    for outer, _ in rings:
        for r, colour, width in ((outer, WHITE, t), (_inset(outer, EDGE), RED, cv.lw)):
            if r[0] < r[2] and r[1] < r[3]:
                cv.draw.rectangle([r[0], r[1], r[2] - 1, r[3] - 1], outline=colour, width=width)
    for i, (_, inner) in enumerate(rings):
        if inner[0] >= inner[2] or inner[1] >= inner[3]:  # a box too small for a band inside it: all band
            continue
        mask = None
        for j, (o, _) in enumerate(rings):  # a box inside this one keeps its band
            if j != i and inner[0] <= o[0] and inner[1] <= o[1] and o[2] <= inner[2] and o[3] <= inner[3]:
                mask = mask or Image.new("L", (inner[2] - inner[0], inner[3] - inner[1]), 255)
                ImageDraw.Draw(mask).rectangle([o[0] - inner[0], o[1] - inner[1], o[2] - inner[0] - 1, o[3] - inner[1] - 1], fill=0)  # fmt: skip
        img.paste(page.crop(inner), inner[:2], mask)


def _draw_label(ImageDraw, ImageFont, text, img, cv: Canvas):
    """The image with a red strip above it holding the whole label in white, wrapped to the image's width, separated
    from the application viewport by a 1 px dark divider line: the page and its boxes move down by the strip's height,
    nothing on them is covered."""
    font, pad = label_font(ImageFont, round(18 * cv.scale)), max(4, round(4 * cv.scale))
    lines = wrap_text(cv.draw, text, font, max(1, cv.width - 2 * pad))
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


def annotated_chunk():
    """Pillow's PNG text chunk that stamps an image it saves an Annotated image (ANNOTATED_TEXT, the raw stamp's
    PNG_MARKER: png_annotated reads both): an annotated screenshot or a console card."""
    from PIL.PngImagePlugin import PngInfo

    meta = PngInfo()
    meta.add_text(*ANNOTATED_TEXT)
    return meta


def annotate(path, boxes, label):
    """A red band with a white edge around each box (_draw_outlines: outside it, so the element's own text stays
    readable, or just inside an edge of the image) and the whole label, wrapped, in a red strip with white text added
    above the screenshot (the image grows taller; the page and its boxes are not covered), stamped an Annotated image.
    Line width and font grow with the image (a HiDPI 2560px screenshot gets 2x). Boxes are in the screenshot's pixels;
    a box wholly outside the image is refused. Returns False when Pillow is missing (image untouched)."""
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
    _draw_outlines(img, boxes, cv)
    # redacted as the console card is: an image is never scrubbed afterwards (scrub_tree reads text)
    text = " ".join(scrub.redact_json_text(scrub.redact_evidence(str(label))).split())
    if text:
        img = _draw_label(ImageDraw, ImageFont, text, img, cv)
    # a fresh temp file (O_EXCL): a planted .tmp symlink must not redirect the write outside evidence/
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            img.save(f, format="PNG", pnginfo=annotated_chunk())
        os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True
