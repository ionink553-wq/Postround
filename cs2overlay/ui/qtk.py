"""qtk.py - the app's windows drawn with Qt (PySide6), behind the small part of the tkinter
interface the app uses.

Why: Tkinter draws straight to the screen, makes a real Windows window for every label and
frame, and cannot animate or redraw without tearing. Qt paints each window into a buffer first
(no tearing), keeps its widgets light, and is much faster at it. Rewriting every page by hand
would have meant thousands of changed lines, so instead this file gives Qt the handful of
tkinter calls the app was written with:

  widgets   Tk, Toplevel, Frame, Label, Canvas, Entry, Menu, ttk.Scrollbar, ttk.Treeview
  layout    pack, grid, place (Tk's own rules, so pages look the same as before)
  canvas    create_text / line / polygon (smooth) / rectangle / oval / arc / image / window,
            tags, itemconfigure, coords, bbox, delete, raise / lower, scrolling
  other     bind / bind_all, after / after_idle, PhotoImage, BooleanVar / StringVar,
            font measuring, file dialogs, message boxes, clipboard, file drops

The rest of the app imports this module as "tk" (from cs2overlay.ui import qtk as tk) and is
otherwise written as before. Only what the app uses is here: when a page needs a tkinter
feature that is missing, add it in this file.
"""

import math
import os
import sys
import threading
import time
import traceback

from PySide6 import QtCore, QtGui, QtWidgets

Qt = QtCore.Qt


class TclError(Exception):
    pass


# ------------------------------------------------------------------ application and timers
_APP = None
_MAIN_THREAD = threading.main_thread()
_ROOTS = []          # every Tk() made (the first is the default master)
_TOPLEVELS = []      # every window, for the layout pass
_DEFAULT_FONT = ("Segoe UI", 9)


def _app():
    global _APP
    if _APP is None:
        _APP = QtWidgets.QApplication.instance()
        if _APP is None:
            QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(
                Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
            _APP = QtWidgets.QApplication(sys.argv[:1])
            _APP.setQuitOnLastWindowClosed(False)
    return _APP


class _Invoker(QtCore.QObject):
    """Runs a function on the window thread (a background thread may call after())."""
    call = QtCore.Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(lambda fn: fn(), Qt.QueuedConnection)


_INVOKER = None
_AFTERS = {}
_after_seq = [0]


def _report(exc_info=None):
    root = _ROOTS[0] if _ROOTS else None
    handler = getattr(root, "report_callback_exception", None) if root else None
    info = exc_info or sys.exc_info()
    if handler:
        try:
            handler(*info)
            return
        except Exception:
            pass
    traceback.print_exception(*info)


def _run(fn, *args):
    try:
        return fn(*args)
    except SystemExit:
        raise
    except Exception:
        _report()


def _after(ms, fn, *args):
    _after_seq[0] += 1
    aid = f"after#{_after_seq[0]}"

    def start():
        timer = QtCore.QTimer()
        timer.setSingleShot(True)
        timer.setTimerType(Qt.PreciseTimer if ms < 50 else Qt.CoarseTimer)

        def fire():
            _AFTERS.pop(aid, None)
            _run(fn, *args)
            _layout_soon()
        timer.timeout.connect(fire)
        _AFTERS[aid] = timer
        timer.start(max(0, int(ms)))

    if threading.current_thread() is _MAIN_THREAD:
        start()
    else:
        global _INVOKER
        if _INVOKER is None:
            raise TclError("after() from a thread before the window exists")
        _INVOKER.call.emit(start)
    return aid


def _after_cancel(aid):
    timer = _AFTERS.pop(aid, None)
    if timer is not None:
        timer.stop()


# ------------------------------------------------------------------ fonts and colours
_QFONTS = {}


def qfont(spec):
    """("Segoe UI", 10) / ("Segoe UI Semibold", 10) / (family, size, "bold") -> QFont."""
    if spec is None or isinstance(spec, str):
        spec = _DEFAULT_FONT if spec in (None, "", "TkDefaultFont") else (spec, 9)
    spec = tuple(spec)
    f = _QFONTS.get(spec)
    if f is not None:
        return f
    family, size = spec[0], spec[1] if len(spec) > 1 else 9
    styles = " ".join(str(s) for s in spec[2:]).lower()
    weight = QtGui.QFont.Weight.Normal
    for suffix, w in ((" semibold", QtGui.QFont.Weight.DemiBold),
                      (" bold", QtGui.QFont.Weight.Bold), (" light", QtGui.QFont.Weight.Light)):
        if family.lower().endswith(suffix):
            family, weight = family[:-len(suffix)], w
    if "bold" in styles:
        weight = QtGui.QFont.Weight.Bold
    f = QtGui.QFont(family)
    if size < 0:
        f.setPixelSize(-int(size))
    else:
        f.setPointSizeF(float(size))
    f.setWeight(weight)
    if "italic" in styles:
        f.setItalic(True)
    f.setHintingPreference(QtGui.QFont.HintingPreference.PreferNoHinting)
    _QFONTS[spec] = f
    return f


_METRICS = {}


def _fm(spec):
    m = _METRICS.get(spec if not isinstance(spec, list) else tuple(spec))
    if m is None:
        m = _METRICS[spec if not isinstance(spec, list) else tuple(spec)] = \
            QtGui.QFontMetricsF(qfont(spec))
    return m


def _text_w(text, spec):
    return _fm(spec).horizontalAdvance(text)


def _line_h(spec):
    m = _fm(spec)
    return math.ceil(m.ascent()) + math.ceil(m.descent())


_COLORS = {}


def qcolor(c):
    if c is None or c == "":
        return None
    q = _COLORS.get(c)
    if q is None:
        q = _COLORS[c] = QtGui.QColor(c)
    return q


_CURSORS = {"hand2": Qt.PointingHandCursor, "fleur": Qt.SizeAllCursor,
            "xterm": Qt.IBeamCursor, "watch": Qt.WaitCursor, "arrow": Qt.ArrowCursor}


def _anc(a):
    """An anchor as its compass letters: "center" -> "" (it contains n and e!)."""
    a = str(a or "center").lower()
    return "" if a == "center" else a


def _pad(v):
    if isinstance(v, (tuple, list)):
        return (int(v[0]), int(v[1] if len(v) > 1 else v[0]))
    v = int(v or 0)
    return (v, v)


def _wrap(text, spec, width):
    """Tk-style word wrap: lines no wider than width pixels (0 = only at newlines)."""
    out = []
    for para in str(text).split("\n"):
        if width <= 0 or _text_w(para, spec) <= width:
            out.append(para)
            continue
        line = ""
        for word in para.split(" "):
            cand = word if not line else line + " " + word
            if _text_w(cand, spec) <= width or not line:
                line = cand
                while _text_w(line, spec) > width and len(line) > 1:  # one long word
                    cut = len(line)
                    while cut > 1 and _text_w(line[:cut], spec) > width:
                        cut -= 1
                    out.append(line[:cut])
                    line = line[cut:]
            else:
                out.append(line)
                line = word
        out.append(line)
    return out


# ------------------------------------------------------------------ events
class Event:
    def __init__(self, widget, **kw):
        self.widget = widget
        self.x = self.y = self.x_root = self.y_root = 0
        self.width = self.height = 0
        self.delta = 0
        self.keysym = self.char = ""
        self.keycode = 0
        self.state = 0
        self.num = 0
        self.data = None
        self.__dict__.update(kw)


_KEYSYMS = {
    Qt.Key_Return: "Return", Qt.Key_Enter: "KP_Enter", Qt.Key_Escape: "Escape",
    Qt.Key_Backspace: "BackSpace", Qt.Key_Delete: "Delete", Qt.Key_Tab: "Tab",
    Qt.Key_Space: "space", Qt.Key_Shift: "Shift_L", Qt.Key_Control: "Control_L",
    Qt.Key_Alt: "Alt_L", Qt.Key_Meta: "Win_L", Qt.Key_Up: "Up", Qt.Key_Down: "Down",
    Qt.Key_Left: "Left", Qt.Key_Right: "Right", Qt.Key_Home: "Home", Qt.Key_End: "End",
    Qt.Key_PageUp: "Prior", Qt.Key_PageDown: "Next", Qt.Key_Insert: "Insert",
    Qt.Key_Pause: "Pause", Qt.Key_Print: "Print", Qt.Key_ScrollLock: "Scroll_Lock",
    Qt.Key_CapsLock: "Caps_Lock", Qt.Key_NumLock: "Num_Lock", Qt.Key_Menu: "App",
    Qt.Key_Minus: "minus", Qt.Key_Plus: "plus", Qt.Key_Equal: "equal",
    Qt.Key_Comma: "comma", Qt.Key_Period: "period", Qt.Key_Slash: "slash",
    Qt.Key_Backslash: "backslash", Qt.Key_Semicolon: "semicolon",
    Qt.Key_Apostrophe: "apostrophe", Qt.Key_BracketLeft: "bracketleft",
    Qt.Key_BracketRight: "bracketright", Qt.Key_QuoteLeft: "grave",
}


def _keysym(ev):
    k = ev.key()
    if Qt.Key_F1 <= k <= Qt.Key_F35:
        return f"F{k - Qt.Key_F1 + 1}"
    if k in _KEYSYMS:
        return _KEYSYMS[k]
    if Qt.Key_A <= k <= Qt.Key_Z:
        return chr(k).lower()
    if Qt.Key_0 <= k <= Qt.Key_9:
        return ("KP_" if ev.modifiers() & Qt.KeypadModifier else "") + chr(k)
    t = ev.text()
    return t if t else "??"


def _state(mods, buttons=None):
    s = 0
    if mods & Qt.ShiftModifier:
        s |= 0x1
    if mods & Qt.ControlModifier:
        s |= 0x4
    if mods & Qt.AltModifier:
        s |= 0x20000 if sys.platform.startswith("win") else 0x8
    if buttons is not None and buttons & Qt.LeftButton:
        s |= 0x100
    return s


_BIND_ALL = {}


def _norm_seq(seq):
    s = seq.strip()
    aliases = {"<1>": "<Button-1>", "<ButtonPress-1>": "<Button-1>", "<3>": "<Button-3>",
               "<2>": "<Button-2>", "<Key>": "<KeyPress>", "<Control-V>": "<Control-v>",
               "<B1-Motion>": "<B1-Motion>"}
    return aliases.get(s, s)


# ------------------------------------------------------------------ the layout pass
_LAYOUT_PENDING = [False]
_IN_LAYOUT = [False]


def _layout_soon():
    if _LAYOUT_PENDING[0] or _APP is None:
        return
    _LAYOUT_PENDING[0] = True
    QtCore.QTimer.singleShot(0, _layout_now)


def _layout_now(rounds=8):
    """Tk's idle geometry pass: work out the sizes widgets ask for, place them, then tell the
    ones whose size changed (<Configure>). Repeats while those handlers change things, a few
    times at most (then it carries on at the next idle moment, like Tk)."""
    _LAYOUT_PENDING[0] = False
    if _IN_LAYOUT[0]:
        _layout_soon()
        return
    _IN_LAYOUT[0] = True
    try:
        for _ in range(rounds):
            changed = []
            for top in list(_TOPLEVELS):
                if not top._destroyed:
                    top._do_layout(changed)
            if not changed:
                break
            for w, ev in changed:
                if not w._destroyed:
                    w._fire("<Configure>", ev)
            for top in list(_TOPLEVELS):
                if not top._destroyed:
                    top._flush_scroll()
            if not _DIRTY:
                break
        else:
            _layout_soon()
    finally:
        _IN_LAYOUT[0] = False


_DIRTY = set()   # toplevels that need a layout pass
_FULL_PASS = [False]  # True during a layout pass: every widget is placed again


# ------------------------------------------------------------------ base widget
class _QW(QtWidgets.QWidget):
    """The Qt side of a widget: paints through its owner and passes events to it."""

    def __init__(self, owner, parent):
        super().__init__(parent)
        self.owner = owner
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.setMouseTracking(False)

    def paintEvent(self, e):
        self.owner._paint_cached(self, e)

    def mousePressEvent(self, e):
        self.owner._mouse(e, "press")

    def mouseReleaseEvent(self, e):
        self.owner._mouse(e, "release")

    def mouseMoveEvent(self, e):
        self.owner._mouse(e, "motion")

    def mouseDoubleClickEvent(self, e):
        self.owner._mouse(e, "press")

    def enterEvent(self, e):
        self.owner._fire("<Enter>", self.owner._ev())

    def leaveEvent(self, e):
        self.owner._fire("<Leave>", self.owner._ev())

    def wheelEvent(self, e):
        self.owner._wheel(e)

    def keyPressEvent(self, e):
        if not self.owner._key(e):
            super().keyPressEvent(e)

    def event(self, e):
        # Tab normally moves the focus; a widget that listens for keys gets it instead
        if e.type() == QtCore.QEvent.KeyPress and e.key() in (Qt.Key_Tab, Qt.Key_Backtab) \
                and "<KeyPress>" in self.owner._binds:
            self.keyPressEvent(e)
            return True
        return super().event(e)

    def focusOutEvent(self, e):
        self.owner._fire("<FocusOut>", self.owner._ev())
        super().focusOutEvent(e)

    def dragEnterEvent(self, e):
        self.owner._drag_event(e, "enter")

    def dragMoveEvent(self, e):
        e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self.owner._drag_event(e, "leave")

    def dropEvent(self, e):
        self.owner._drag_event(e, "drop")


_name_seq = [0]


class Misc:
    """What every widget and window can do."""

    _OPTS = {"bg": "#d9d9d9", "cursor": "", "bd": 0, "highlightthickness": 0,
             "highlightbackground": "#d9d9d9", "highlightcolor": "#000000", "relief": "flat",
             "width": 0, "height": 0, "takefocus": 0}
    _ALIASES = {"background": "bg", "foreground": "fg", "borderwidth": "bd"}

    def _setup(self, master, opts, qw_class=_QW, window=False):
        _app()
        global _INVOKER
        if _INVOKER is None:
            _INVOKER = _Invoker()
        if master is None and not window:
            master = _default_root()
        self.master = master
        self._destroyed = False
        self._children = []
        self._binds = {}
        self._slaves = []       # pack order
        self._grid_slaves = []
        self._place_slaves = []
        self._grid_cols, self._grid_rows = {}, {}
        self._manager = None
        self._pack = self._grid = self._place = None
        self._req = None
        self._geom = None       # (x, y, w, h) inside the master
        self._mapped = False
        self._propagate = True
        self._canvas_item = None
        self._drop = None
        self._o = dict(self._OPTS)
        for k, v in opts.items():
            self._o[self._ALIASES.get(k, k)] = v
        _name_seq[0] += 1
        self._name = (str(master) if master is not None and str(master) != "." else "") + \
            f".!{type(self).__name__.lower()}{_name_seq[0]}"
        parent_qw = master._container() if master is not None else None
        self._qw = qw_class(self, parent_qw)
        if master is not None:
            master._children.append(self)
            self._qw.hide()
        self._apply_common()

    def __str__(self):
        return self._name

    def _container(self):
        return self._qw

    def _toplevel(self):
        w = self
        while w.master is not None and not isinstance(w, (Tk, Toplevel)):
            w = w.master
        return w

    # ---- options
    def configure(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        if not kw:
            return dict(self._o)
        req_change = False
        for k, v in kw.items():
            k = self._ALIASES.get(k, k)
            if self._o.get(k) != v:
                self._o[k] = v
                if k in self._REQ_KEYS:
                    req_change = True
        self._apply_common()
        self._options_changed(kw)
        if req_change:
            self._req_dirty()
        self._repaint()

    config = configure
    _REQ_KEYS = {"width", "height", "bd", "highlightthickness", "padx", "pady", "text", "font",
                 "image", "wraplength"}

    def _options_changed(self, kw):
        pass

    def cget(self, key):
        key = self._ALIASES.get(key, key)
        if key not in self._o:
            raise TclError(f'unknown option "-{key}"')
        return self._o[key]

    def __getitem__(self, key):
        return self.cget(key)

    def __setitem__(self, key, value):
        self.configure(**{key: value})

    def keys(self):
        return list(self._o)

    def _apply_common(self):
        cur = self._o.get("cursor") or ""
        if cur in _CURSORS:
            self._qw.setCursor(_CURSORS[cur])
        else:
            self._qw.unsetCursor()
        tf = self._o.get("takefocus")
        if tf:
            self._qw.setFocusPolicy(Qt.ClickFocus)

    def _inset(self):
        return int(self._o.get("bd") or 0) + int(self._o.get("highlightthickness") or 0)

    # ---- painting. Each widget keeps a picture of itself and only draws again when it
    # changed, so scrolling and moving windows just copy pictures (fast, no flicker).
    _pm_cache = None
    _CACHE_PAINT = True

    def _repaint(self):
        self._pm_cache = None
        self._seen_size = None
        self._qw.update()

    def _paint_cached(self, qw, e):
        if not self._CACHE_PAINT:
            self._paint(qw, e)
            return
        dpr = qw.devicePixelRatioF()
        size = qw.size()
        pm = self._pm_cache
        key = (size.width(), size.height(), dpr)
        if (pm is None or pm[1] != key) and getattr(self, "_seen_size", None) != key:
            # a new size (the window is being resized): just draw; keep a picture once the
            # size stays the same
            self._seen_size = key
            self._pm_cache = None
            self._paint(qw, e)
            return
        if pm is None or pm[1] != key:
            img = QtGui.QPixmap(max(1, int(size.width() * dpr)), max(1, int(size.height() * dpr)))
            img.setDevicePixelRatio(dpr)
            img.fill(Qt.transparent)
            full = QtGui.QPaintEvent(QtCore.QRect(0, 0, size.width(), size.height()))
            self._paint(img, full, qw)
            pm = self._pm_cache = (img, (size.width(), size.height(), dpr))
        p = QtGui.QPainter(qw)
        p.setCompositionMode(QtGui.QPainter.CompositionMode_Source)
        r = e.rect()
        p.drawPixmap(r, pm[0], QtCore.QRectF(r.x() * dpr, r.y() * dpr, r.width() * dpr,
                                            r.height() * dpr).toRect())
        p.end()

    def _paint(self, qw, e, widget=None):
        p = QtGui.QPainter(qw)
        self._paint_bg(p)
        p.end()

    def _paint_bg(self, p):
        bg = qcolor(self._o.get("bg"))
        r = self._qw.rect()
        if bg is not None:
            p.fillRect(r, bg)
        ht = int(self._o.get("highlightthickness") or 0)
        if ht:
            col = qcolor(self._o.get("highlightbackground"))
            if self._qw.hasFocus() and self._o.get("highlightcolor"):
                col = qcolor(self._o.get("highlightcolor"))
            if col is not None:
                for i in range(ht):
                    p.setPen(col)
                    p.drawRect(r.adjusted(i, i, -1 - i, -1 - i))

    # ---- sizes the widget asks for
    def _own_req(self):
        """Requested size of the widget itself, without slaves (Frame: width/height)."""
        i = self._inset()
        return (max(1, int(self._o.get("width") or 0) or 2 * i or 1),
                max(1, int(self._o.get("height") or 0) or 2 * i or 1))

    def _reqsize(self):
        if self._req is not None:
            return self._req
        own = self._own_req()
        req = own
        if self._propagate:
            if self._slaves:
                req = self._pack_req()
            elif self._grid_slaves:
                req = self._grid_req()
        self._req = (max(1, int(req[0])), max(1, int(req[1])))
        return self._req

    def _req_dirty(self):
        w = self
        while w is not None and not w._destroyed:
            w._req = None
            if isinstance(w, (Tk, Toplevel)):
                _DIRTY.add(w)
                break
            if w._manager is None and w._canvas_item is None:
                # not shown anywhere: its master does not care until it is managed
                top = w._toplevel()
                if top is not None:
                    _DIRTY.add(top)
                break
            w = w.master
        _layout_soon()

    def winfo_reqwidth(self):
        return self._reqsize()[0]

    def winfo_reqheight(self):
        return self._reqsize()[1]

    # ---- pack
    def pack(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        self._unmanage(keep_slot=True)
        m = self.master
        info = self._pack or {}
        if self._manager != "pack":
            info = {"side": "top", "fill": "none", "expand": False, "padx": (0, 0),
                    "pady": (0, 0), "ipadx": 0, "ipady": 0, "anchor": "center"}
        for k, v in kw.items():
            if k in ("padx", "pady"):
                info[k] = _pad(v)
            elif k == "expand":
                info[k] = bool(v) and v not in ("0", "no", "false")
            elif k in ("before", "after", "in_"):
                pass
            else:
                info[k] = v
        self._pack = info
        if self in m._slaves:
            m._slaves.remove(self)
        if "before" in kw and kw["before"] in m._slaves:
            m._slaves.insert(m._slaves.index(kw["before"]), self)
        elif "after" in kw and kw["after"] in m._slaves:
            m._slaves.insert(m._slaves.index(kw["after"]) + 1, self)
        else:
            m._slaves.append(self)
        self._manager = "pack"
        m._req_dirty()

    pack_configure = pack

    def pack_forget(self):
        if self._manager == "pack":
            self._unmanage()

    def pack_info(self):
        return dict(self._pack or {})

    def pack_propagate(self, flag=None):
        if flag is None:
            return self._propagate
        self._propagate = bool(flag)
        self._req_dirty()

    def pack_slaves(self):
        return list(self._slaves)

    def _unmanage(self, keep_slot=False):
        m = self.master
        if m is None:
            return
        if self._manager == "pack" and not keep_slot and self in m._slaves:
            m._slaves.remove(self)
        if self._manager == "grid" and self in m._grid_slaves:
            m._grid_slaves.remove(self)
        if self._manager == "place" and self in m._place_slaves:
            m._place_slaves.remove(self)
        if self._manager and not (keep_slot and self._manager == "pack"):
            self._manager = None
            self._set_mapped(False)
            m._req_dirty()

    def _pack_req(self):
        width = height = max_w = max_h = 0
        for s in self._slaves:
            rw, rh = s._reqsize()
            i = s._pack
            px, py = sum(i["padx"]) + 2 * int(i["ipadx"]), sum(i["pady"]) + 2 * int(i["ipady"])
            if i["side"] in ("top", "bottom"):
                max_w = max(max_w, rw + px + width)
                height += rh + py
            else:
                max_h = max(max_h, rh + py + height)
                width += rw + px
        i2 = 2 * self._inset()
        return max(max_w, width) + i2, max(max_h, height) + i2

    def _arrange_pack(self, W, H, out):
        ins = self._inset()
        cx, cy, cw, ch = ins, ins, W - 2 * ins, H - 2 * ins
        slaves = self._slaves
        for n, s in enumerate(slaves):
            i = s._pack
            rw, rh = s._reqsize()
            px, py = sum(i["padx"]), sum(i["pady"])
            ipx, ipy = 2 * int(i["ipadx"]), 2 * int(i["ipady"])
            if i["side"] in ("top", "bottom"):
                fw = cw
                fh = rh + py + ipy
                if i["expand"]:
                    fh += self._expansion(slaves[n:], ch, vertical=True)
                ch -= fh
                if ch < 0:
                    fh += ch
                    ch = 0
                fx = cx
                if i["side"] == "top":
                    fy = cy
                    cy += fh
                else:
                    fy = cy + ch
            else:
                fh = ch
                fw = rw + px + ipx
                if i["expand"]:
                    fw += self._expansion(slaves[n:], cw, vertical=False)
                cw -= fw
                if cw < 0:
                    fw += cw
                    cw = 0
                fy = cy
                if i["side"] == "left":
                    fx = cx
                    cx += fw
                else:
                    fx = cx + cw
            fill = i["fill"]
            w = rw + ipx
            if fill in ("x", "both") or w > fw - px:
                w = fw - px
            h = rh + ipy
            if fill in ("y", "both") or h > fh - py:
                h = fh - py
            a = _anc(i["anchor"])
            left, top = i["padx"][0], i["pady"][0]
            free_x, free_y = fw - w - px, fh - h - py
            x = fx + left + (0 if "w" in a else free_x if "e" in a else free_x // 2)
            y = fy + top + (0 if "n" in a else free_y if "s" in a else free_y // 2)
            s._set_geometry(x, y, w, h, out)

    def _expansion(self, rest, cavity, vertical):
        min_expand, num = cavity, 0
        for s in rest:
            rw, rh = s._reqsize()
            i = s._pack
            if vertical:
                child = rh + sum(i["pady"]) + 2 * int(i["ipady"])
                if i["side"] in ("left", "right"):
                    if num:
                        min_expand = min(min_expand, (cavity - child) // num)
                else:
                    cavity -= child
                    if i["expand"]:
                        num += 1
            else:
                child = rw + sum(i["padx"]) + 2 * int(i["ipadx"])
                if i["side"] in ("top", "bottom"):
                    if num:
                        min_expand = min(min_expand, (cavity - child) // num)
                else:
                    cavity -= child
                    if i["expand"]:
                        num += 1
        if num:
            min_expand = min(min_expand, cavity // num)
        return max(0, min_expand)

    # ---- grid
    def grid(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        if self._manager != "grid":
            self._unmanage()
            self._grid = {"row": 0, "column": 0, "sticky": "", "padx": (0, 0), "pady": (0, 0),
                          "columnspan": 1, "rowspan": 1}
        for k, v in kw.items():
            if k in ("padx", "pady"):
                self._grid[k] = _pad(v)
            elif k in ("row", "column", "columnspan", "rowspan"):
                self._grid[k] = int(v)
            else:
                self._grid[k] = v
        if self not in self.master._grid_slaves:
            self.master._grid_slaves.append(self)
        self._manager = "grid"
        self.master._req_dirty()

    grid_configure = grid

    def grid_forget(self):
        if self._manager == "grid":
            self._unmanage()

    def grid_columnconfigure(self, index, **kw):
        self._grid_cols.setdefault(int(index), {}).update(kw)
        self._req_dirty()

    columnconfigure = grid_columnconfigure

    def grid_rowconfigure(self, index, **kw):
        self._grid_rows.setdefault(int(index), {}).update(kw)
        self._req_dirty()

    rowconfigure = grid_rowconfigure

    def _grid_mins(self):
        ncol = max([s._grid["column"] + s._grid["columnspan"] for s in self._grid_slaves]
                   + [k + 1 for k in self._grid_cols] + [0])
        nrow = max([s._grid["row"] + s._grid["rowspan"] for s in self._grid_slaves]
                   + [k + 1 for k in self._grid_rows] + [0])
        cols = [int(self._grid_cols.get(c, {}).get("minsize", 0)) for c in range(ncol)]
        rows = [int(self._grid_rows.get(r, {}).get("minsize", 0)) for r in range(nrow)]
        for s in self._grid_slaves:
            g = s._grid
            rw, rh = s._reqsize()
            if g["columnspan"] == 1:
                cols[g["column"]] = max(cols[g["column"]], rw + sum(g["padx"]))
            if g["rowspan"] == 1:
                rows[g["row"]] = max(rows[g["row"]], rh + sum(g["pady"]))
        for s in self._grid_slaves:  # spanning slaves: grow the last column / row they cover
            g = s._grid
            rw, rh = s._reqsize()
            if g["columnspan"] > 1:
                span = range(g["column"], g["column"] + g["columnspan"])
                need = rw + sum(g["padx"]) - sum(cols[c] for c in span)
                if need > 0:
                    cols[span[-1]] += need
            if g["rowspan"] > 1:
                span = range(g["row"], g["row"] + g["rowspan"])
                need = rh + sum(g["pady"]) - sum(rows[r] for r in span)
                if need > 0:
                    rows[span[-1]] += need
        self._uniform(cols, self._grid_cols)
        self._uniform(rows, self._grid_rows)
        return cols, rows

    @staticmethod
    def _uniform(sizes, conf):
        groups = {}
        for i in range(len(sizes)):
            u = conf.get(i, {}).get("uniform")
            if u:
                groups.setdefault(u, []).append(i)
        for idx in groups.values():
            unit = max(sizes[i] / max(1, int(conf.get(i, {}).get("weight", 1)) or 1)
                       for i in idx)
            for i in idx:
                sizes[i] = math.ceil(unit * max(1, int(conf.get(i, {}).get("weight", 1)) or 1))

    def _grid_req(self):
        cols, rows = self._grid_mins()
        i2 = 2 * self._inset()
        return sum(cols) + i2, sum(rows) + i2

    @staticmethod
    def _distribute(sizes, conf, total):
        extra = total - sum(sizes)
        weights = [int(conf.get(i, {}).get("weight", 0) or 0) for i in range(len(sizes))]
        tw = sum(weights)
        if not tw or not extra:
            return sizes
        out = list(sizes)
        given = 0
        for i, w in enumerate(weights):
            if w:
                add = int(extra * w / tw)
                out[i] = max(0, out[i] + add)
                given += add
        for i in range(len(out) - 1, -1, -1):  # rounding leftovers to the last weighted
            if weights[i]:
                out[i] = max(0, out[i] + extra - given)
                break
        return out

    def _arrange_grid(self, W, H, out):
        ins = self._inset()
        cols, rows = self._grid_mins()
        cols = self._distribute(cols, self._grid_cols, W - 2 * ins)
        rows = self._distribute(rows, self._grid_rows, H - 2 * ins)
        xs = [ins]
        for c in cols:
            xs.append(xs[-1] + c)
        ys = [ins]
        for r in rows:
            ys.append(ys[-1] + r)
        for s in self._grid_slaves:
            g = s._grid
            c0, r0 = g["column"], g["row"]
            c1, r1 = c0 + g["columnspan"], r0 + g["rowspan"]
            cx, cy = xs[c0] + g["padx"][0], ys[r0] + g["pady"][0]
            cw, ch = xs[c1] - xs[c0] - sum(g["padx"]), ys[r1] - ys[r0] - sum(g["pady"])
            rw, rh = s._reqsize()
            st = str(g.get("sticky") or "").lower()
            w = cw if ("e" in st and "w" in st) else min(rw, cw)
            h = ch if ("n" in st and "s" in st) else min(rh, ch)
            x = cx if "w" in st else cx + cw - w if "e" in st else cx + (cw - w) // 2
            y = cy if "n" in st else cy + ch - h if "s" in st else cy + (ch - h) // 2
            s._set_geometry(x, y, w, h, out)

    # ---- place
    def place(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        if self._manager != "place":
            self._unmanage()
            self._place = {"x": 0, "y": 0, "relx": 0.0, "rely": 0.0, "relwidth": None,
                           "relheight": None, "width": None, "height": None, "anchor": "nw"}
            self.master._place_slaves.append(self)
        self._place.update(kw)
        self._manager = "place"
        top = self._toplevel()
        _DIRTY.add(top)
        _layout_soon()

    place_configure = place

    def place_forget(self):
        if self._manager == "place":
            self._unmanage()

    def place_info(self):
        return {k: str(v) for k, v in (self._place or {}).items() if v is not None}

    def _arrange_place(self, W, H, out):
        for s in self._place_slaves:
            p = s._place
            rw, rh = s._reqsize()
            w = p["width"] if p["width"] is not None else 0
            h = p["height"] if p["height"] is not None else 0
            if p["relwidth"] is not None:
                w += float(p["relwidth"]) * W
            elif p["width"] is None:
                w = rw
            if p["relheight"] is not None:
                h += float(p["relheight"]) * H
            elif p["height"] is None:
                h = rh
            x = float(p["relx"]) * W + float(p["x"])
            y = float(p["rely"]) * H + float(p["y"])
            a = _anc(p["anchor"])
            if "e" in a:
                x -= w
            elif "w" not in a:
                x -= w / 2
            if "s" in a:
                y -= h
            elif "n" not in a:
                y -= h / 2
            s._set_geometry(round(x), round(y), round(w), round(h), out)

    # ---- placing on screen
    def _set_geometry(self, x, y, w, h, out):
        if w <= 0 or h <= 0:
            self._set_mapped(False)
            return
        old = self._geom
        self._geom = (int(x), int(y), int(w), int(h))
        if old != self._geom:
            self._qw.setGeometry(*self._geom)
        resized = old is None or old[2:] != self._geom[2:]
        if not self._mapped:
            self._set_mapped(True)
            out.append((self, self._ev(width=w, height=h)))
            resized = True
        elif resized:
            out.append((self, self._ev(width=w, height=h)))
        if resized or _FULL_PASS[0]:  # only moved (scrolling): what is inside stays put
            self._arrange_children(int(w), int(h), out)

    def _set_mapped(self, on):
        if on == self._mapped:
            return
        self._mapped = on
        if on:
            self._qw.show()
        else:
            self._qw.hide()

    def _arrange_children(self, W, H, out):
        if self._slaves:
            self._arrange_pack(W, H, out)
        if self._grid_slaves:
            self._arrange_grid(W, H, out)
        if self._place_slaves:
            self._arrange_place(W, H, out)
        self._arrange_items(W, H, out)

    def _arrange_items(self, W, H, out):
        pass

    # ---- info
    def winfo_width(self):
        return self._geom[2] if self._geom else 1

    def winfo_height(self):
        return self._geom[3] if self._geom else 1

    def winfo_x(self):
        return self._geom[0] if self._geom else 0

    def winfo_y(self):
        return self._geom[1] if self._geom else 0

    def winfo_rootx(self):
        return self._qw.mapToGlobal(QtCore.QPoint(0, 0)).x()

    def winfo_rooty(self):
        return self._qw.mapToGlobal(QtCore.QPoint(0, 0)).y()

    def winfo_ismapped(self):
        return bool(self._mapped and not self._destroyed)

    def winfo_viewable(self):
        """Mapped, and so are all the widgets around it (Qt may not have shown it yet)."""
        w = self
        while w is not None:
            if w._destroyed:
                return False
            if isinstance(w, _Window):
                return not w._withdrawn
            if not w._mapped:
                return False
            w = w.master
        return True

    def winfo_exists(self):
        return not self._destroyed

    def winfo_children(self):
        return [c for c in self._children if not c._destroyed]

    def winfo_toplevel(self):
        return self._toplevel()

    def winfo_id(self):
        return int(self._qw.window().winId())

    def winfo_screenwidth(self):
        return self._screen().width()

    def winfo_screenheight(self):
        return self._screen().height()

    def _screen(self):
        s = self._qw.screen() or QtGui.QGuiApplication.primaryScreen()
        return s.geometry()

    def winfo_containing(self, x, y):
        w = QtWidgets.QApplication.widgetAt(int(x), int(y))
        while w is not None and not hasattr(w, "owner"):
            w = w.parentWidget()
        return w.owner if w is not None else None

    def nametowidget(self, name):
        for w in self._walk():
            if str(w) == str(name):
                return w
        raise KeyError(name)

    def _walk(self):
        yield self
        for c in self._children:
            yield from c._walk()

    # ---- stacking, focus, lifetime
    def lift(self, above=None):
        self._qw.raise_()

    tkraise = lift

    def lower(self, below=None):
        self._qw.lower()

    def focus_set(self):
        self._qw.setFocus()

    focus = focus_set

    def focus_force(self):
        self._qw.activateWindow()
        self._qw.setFocus()

    def destroy(self):
        if self._destroyed:
            return
        for c in list(self._children):
            c.destroy()
        self._unmanage()
        if self._canvas_item is not None:
            cv, item = self._canvas_item
            cv._items = [i for i in cv._items if i is not item]
        self._destroyed = True
        if self.master is not None and self in self.master._children:
            self.master._children.remove(self)
        self._binds.clear()
        try:
            self._qw.hide()
            self._qw.deleteLater()
        except RuntimeError:
            pass

    # ---- events
    def bind(self, seq=None, func=None, add=None):
        if seq is None:
            return list(self._binds)
        seq = _norm_seq(seq)
        if func is None:
            return self._binds.get(seq)
        if add and seq in self._binds:
            self._binds[seq].append(func)
        else:
            self._binds[seq] = [func]
        if seq in ("<Motion>",):
            self._qw.setMouseTracking(True)
        return f"bind{id(func)}"

    def unbind(self, seq, funcid=None):
        self._binds.pop(_norm_seq(seq), None)

    def bind_all(self, seq, func=None, add=None):
        seq = _norm_seq(seq)
        if add and seq in _BIND_ALL:
            _BIND_ALL[seq].append(func)
        else:
            _BIND_ALL[seq] = [func]

    def unbind_all(self, seq):
        _BIND_ALL.pop(_norm_seq(seq), None)

    def _ev(self, **kw):
        return Event(self, **kw)

    def _fire(self, seq, ev, all_too=False):
        handled = False
        for fn in list(self._binds.get(seq, ())):
            handled = True
            if _run(fn, ev) == "break":
                return True
        if all_too:
            for fn in list(_BIND_ALL.get(seq, ())):
                handled = True
                _run(fn, ev)
        if handled:
            _layout_soon()
        return handled

    def _mouse(self, e, kind):
        pos = e.position()
        gp = e.globalPosition()
        b = e.button()
        num = {Qt.LeftButton: 1, Qt.MiddleButton: 2, Qt.RightButton: 3}.get(b, 0)
        ev = self._ev(x=int(pos.x()), y=int(pos.y()), x_root=int(gp.x()), y_root=int(gp.y()),
                      num=num, state=_state(e.modifiers(), e.buttons()))
        if kind == "press":
            self._fire(f"<Button-{num}>", ev)
            if self._o.get("takefocus"):
                self._qw.setFocus()
        elif kind == "release":
            self._fire(f"<ButtonRelease-{num}>", ev)
        else:
            if e.buttons() & Qt.LeftButton:
                self._fire("<B1-Motion>", ev)
            self._fire("<Motion>", ev)
        e.accept()

    def _wheel(self, e):
        gp = e.globalPosition()
        pos = e.position()
        d = e.angleDelta().y()
        if not d:
            e.ignore()
            return
        ev = self._ev(x=int(pos.x()), y=int(pos.y()), x_root=int(gp.x()), y_root=int(gp.y()),
                      delta=d if sys.platform.startswith("win") else d / 120,
                      state=_state(e.modifiers()))
        if sys.platform.startswith("win") or sys.platform == "darwin":
            self._fire("<MouseWheel>", ev, all_too=True)
        else:
            self._fire("<MouseWheel>", ev)
            ev.num = 4 if d > 0 else 5
            for _ in range(max(1, abs(d) // 120)):
                self._fire(f"<Button-{ev.num}>", ev, all_too=True)
        e.accept()

    def _key(self, e):
        keysym = _keysym(e)
        ev = self._ev(keysym=keysym, char=e.text(), keycode=e.nativeVirtualKey() or e.key(),
                      state=_state(e.modifiers()))
        handled = self._fire("<KeyPress>", ev)
        if keysym in ("Return", "KP_Enter"):
            handled = self._fire("<Return>", ev) or handled
        if keysym == "Delete":
            handled = self._fire("<Delete>", ev) or handled
        if e.modifiers() & Qt.ControlModifier and keysym == "v":
            handled = self._fire("<Control-v>", ev, all_too=True) or handled
        return handled

    # ---- file drops (instead of tkinterdnd2)
    def drop_target_register(self, *types):
        self._drop = {}
        self._qw.setAcceptDrops(True)

    def dnd_bind(self, seq, func):
        if self._drop is None:
            self.drop_target_register()
        self._drop[seq] = func

    def _drag_event(self, e, kind):
        if not self._drop:
            e.ignore()
            return
        md = e.mimeData() if kind != "leave" else None
        if kind == "enter":
            if md is not None and (md.hasUrls() or md.hasText()):
                e.acceptProposedAction()
                fn = self._drop.get("<<DropEnter>>")
                if fn:
                    _run(fn, self._ev())
            else:
                e.ignore()
        elif kind == "leave":
            fn = self._drop.get("<<DropLeave>>")
            if fn:
                _run(fn, self._ev())
        else:
            files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
            if files:  # the way tkinterdnd2 sends them: a Tcl list, {} around paths with spaces
                data = " ".join("{%s}" % f if " " in f else f for f in files)
            elif md.hasUrls():
                data = md.urls()[0].toString()
            else:
                data = md.text()
            e.acceptProposedAction()
            fn = self._drop.get("<<Drop>>")
            if fn:
                _run(fn, self._ev(data=data))
        _layout_soon()

    # ---- timers, the event loop
    def after(self, ms, func=None, *args):
        if func is None:
            QtCore.QThread.msleep(int(ms))
            return None
        return _after(ms, func, *args)

    def after_idle(self, func, *args):
        return _after(0, func, *args)

    def after_cancel(self, aid):
        if aid:
            _after_cancel(aid)

    def update(self):
        _layout_now()
        _app().processEvents()
        _layout_now()

    def update_idletasks(self):
        _layout_now()

    def mainloop(self, n=0):
        _layout_now()
        _app().exec()

    def quit(self):
        _app().quit()

    # ---- clipboard
    def clipboard_clear(self):
        QtGui.QGuiApplication.clipboard().clear()

    def clipboard_append(self, text):
        cb = QtGui.QGuiApplication.clipboard()
        cb.setText((cb.text() or "") + str(text))

    def clipboard_get(self):
        text = QtGui.QGuiApplication.clipboard().text()
        if not text:
            raise TclError("CLIPBOARD selection doesn't exist")
        return text

    # ---- tk.splitlist for file drops (drops already arrive as a list)
    @property
    def tk(self):
        return _TkCompat


class _TkCompat:
    @staticmethod
    def splitlist(data):
        if isinstance(data, (list, tuple)):
            return tuple(data)
        out, word, depth = [], "", 0
        for ch in str(data):
            if ch == "{" and depth == 0:
                depth = 1
            elif ch == "}" and depth == 1:
                depth = 0
                out.append(word)
                word = ""
            elif ch == " " and depth == 0:
                if word:
                    out.append(word)
                word = ""
            else:
                word += ch
        if word:
            out.append(word)
        return tuple(out)

    @staticmethod
    def call(*args):
        return ""


# ------------------------------------------------------------------ windows
class _WindowQW(_QW):
    def closeEvent(self, e):
        handler = self.owner._protocols.get("WM_DELETE_WINDOW")
        if handler is not None and not self.owner._closing:
            e.ignore()
            _run(handler)
        else:
            e.accept()

    def resizeEvent(self, e):
        o = self.owner
        o._win_size = (e.size().width(), e.size().height())
        _DIRTY.add(o)
        _layout_now(rounds=3)

    def moveEvent(self, e):
        self.owner._pos = (self.x(), self.y())


class _Window(Misc):
    """Shared by Tk (the main window) and Toplevel (the overlays)."""

    def _setup_window(self, master, opts):
        self._protocols, self._closing = {}, False
        self._win_size = None
        self._user_size = None
        self._pos = None
        self._override = False
        self._topmost = False
        self._key_color = None
        self._withdrawn = False
        self._minsize = (1, 1)
        self.report_callback_exception = None
        self._setup(master, {"bg": opts.pop("bg", opts.pop("background", "#d9d9d9")), **opts},
                    qw_class=_WindowQW, window=True)
        self.master = master
        self._qw.setAttribute(Qt.WA_DeleteOnClose, False)
        _TOPLEVELS.append(self)
        self._shown_once = False
        _DIRTY.add(self)
        _layout_soon()
        QtCore.QTimer.singleShot(0, self._first_show)

    def _first_show(self):
        if not self._destroyed and not self._withdrawn and not self._shown_once:
            _layout_now()
            self._show()

    def _show(self):
        self._shown_once = True
        self._qw.show()
        _win_force_visible(self._qw, activate=not self._override)
        self._mapped = True

    def _do_layout(self, out):
        if self not in _DIRTY and self._req is not None and self._geom is not None:
            return
        _DIRTY.discard(self)
        req = self._reqsize()
        if self._win_size is None:
            size = self._user_size or req
            size = (max(size[0], self._minsize[0]), max(size[1], self._minsize[1]))
            self._qw.resize(*size)
            self._win_size = size
        W, H = self._win_size
        old = self._geom
        self._geom = (self._pos or (0, 0)) + (W, H)
        if old is None or old[2:] != (W, H):
            out.append((self, self._ev(width=W, height=H)))
        _FULL_PASS[0] = True
        try:
            self._arrange_children(W, H, out)
        finally:
            _FULL_PASS[0] = False

    def _flush_scroll(self):
        for w in self._walk():
            f = getattr(w, "_scroll_notify", None)
            if f is not None:
                f()

    def _req_dirty(self):
        self._req = None
        _DIRTY.add(self)
        _layout_soon()

    # ---- window manager
    def title(self, text=None):
        if text is None:
            return self._qw.windowTitle()
        self._qw.setWindowTitle(str(text))

    wm_title = title

    def geometry(self, spec=None):
        if spec is None:
            g = self._qw.geometry()
            return f"{g.width()}x{g.height()}+{self._qw.x()}+{self._qw.y()}"
        spec = str(spec)
        size, pos = spec, ""
        for sep in ("+", "-"):
            if sep in spec[1:]:
                k = min(i for i in (spec.find("+", 1), spec.find("-", 1)) if i > 0)
                size, pos = spec[:k], spec[k:]
                break
        if spec[0] in "+-":
            size, pos = "", spec
        if size:
            w, h = (int(v) for v in size.split("x"))
            self._user_size = (w, h)
            self._win_size = (w, h)
            self._qw.resize(w, h)
            _DIRTY.add(self)
            _layout_soon()
        if pos:
            nums, cur, sign = [], "", 1
            for ch in pos:
                if ch in "+-":
                    if cur:
                        nums.append(sign * int(cur))
                    sign, cur = (1 if ch == "+" else -1), ""
                else:
                    cur += ch
            if cur:
                nums.append(sign * int(cur))
            if len(nums) == 2:
                x, y = nums
                scr = self._screen()
                if x < 0:
                    x = scr.width() + x - self._qw.width()
                if y < 0:
                    y = scr.height() + y - self._qw.height()
                self._pos = (x, y)
                self._qw.move(x, y)

    wm_geometry = geometry

    def winfo_x(self):
        return self._qw.x()

    def winfo_y(self):
        return self._qw.y()

    def winfo_rootx(self):
        return self._qw.mapToGlobal(QtCore.QPoint(0, 0)).x()

    def winfo_rooty(self):
        return self._qw.mapToGlobal(QtCore.QPoint(0, 0)).y()

    def winfo_width(self):
        return self._qw.width() if self._shown_once else 1

    def winfo_height(self):
        return self._qw.height() if self._shown_once else 1

    def minsize(self, w=None, h=None):
        if w is None:
            return self._minsize
        self._minsize = (int(w), int(h))
        self._qw.setMinimumSize(int(w), int(h))

    def maxsize(self, w=None, h=None):
        if w is not None:
            self._qw.setMaximumSize(int(w), int(h))

    def resizable(self, w=True, h=True):
        pass

    def protocol(self, name, func=None):
        self._protocols[name] = func

    def iconbitmap(self, path=None, default=None):
        path = path or default
        if path and os.path.exists(path):
            icon = QtGui.QIcon(path)
            self._qw.setWindowIcon(icon)
            if isinstance(self, Tk):
                _app().setWindowIcon(icon)

    def iconphoto(self, default, *images):
        if images and isinstance(images[0], PhotoImage):
            self._qw.setWindowIcon(QtGui.QIcon(images[0]._pixmap()))

    def _flags(self):
        f = Qt.Window
        if self._override:
            f = Qt.Tool | Qt.FramelessWindowHint
        if self._topmost:
            f |= Qt.WindowStaysOnTopHint
        if getattr(self, "_click_through", False):
            f |= Qt.WindowTransparentForInput
        return f

    def set_click_through(self, on):
        """Mouse clicks pass through the window (to the game below) when on."""
        on = bool(on)
        if on != getattr(self, "_click_through", False):
            self._click_through = on
            self._refresh_flags()

    def _refresh_flags(self):
        visible = self._qw.isVisible()
        pos = self._qw.pos()
        self._qw.setWindowFlags(self._flags())
        if self._override:
            self._qw.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self._qw.move(pos)
        if visible:
            self._qw.show()

    def overrideredirect(self, flag=None):
        if flag is None:
            return self._override
        self._override = bool(flag)
        self._refresh_flags()

    wm_overrideredirect = overrideredirect

    def attributes(self, *args):
        if len(args) == 1:
            key = args[0]
            return {"-topmost": self._topmost, "-alpha": self._qw.windowOpacity(),
                    "-transparentcolor": self._key_color or ""}.get(key)
        for key, value in zip(args[0::2], args[1::2]):
            if key == "-topmost":
                value = bool(value) and value not in ("0", "false")
                if value != self._topmost:
                    self._topmost = value
                    self._refresh_flags()
            elif key == "-alpha":
                self._qw.setWindowOpacity(float(value))
            elif key == "-transparentcolor":
                self._key_color = value
                self._qw.setAttribute(Qt.WA_TranslucentBackground, bool(value))
                self._repaint()
            elif key == "-toolwindow":
                pass

    wm_attributes = attributes

    def withdraw(self):
        self._withdrawn = True
        self._qw.hide()

    def deiconify(self):
        self._withdrawn = False
        if self._qw.isMinimized():
            self._qw.showNormal()
        _layout_now()
        self._show()

    def iconify(self):
        self._qw.showMinimized()

    def state(self, value=None):
        if value is None:
            if self._withdrawn:
                return "withdrawn"
            return "iconic" if self._qw.isMinimized() else "normal"
        if value == "normal":
            self.deiconify()
        elif value == "iconic":
            self.iconify()
        elif value == "withdrawn":
            self.withdraw()
        elif value == "zoomed":
            self._qw.showMaximized()

    def lift(self, above=None):
        if self._withdrawn:
            return
        self._qw.raise_()

    tkraise = lift

    def winfo_ismapped(self):
        return bool(not self._destroyed and self._qw.isVisible())

    def winfo_viewable(self):
        return self.winfo_ismapped()

    def winfo_id(self):
        return int(self._qw.winId())

    def destroy(self):
        if self._destroyed:
            return
        self._closing = True
        for c in list(self._children):
            c.destroy()
        self._destroyed = True
        if self in _TOPLEVELS:
            _TOPLEVELS.remove(self)
        try:
            self._qw.close()
            self._qw.deleteLater()
        except RuntimeError:
            pass
        if self in _ROOTS:
            _ROOTS.remove(self)
            if not _ROOTS:
                for t in list(_TOPLEVELS):
                    t.destroy()
                _app().quit()

    def _paint(self, qw, e, widget=None):
        p = QtGui.QPainter(qw)
        bg = self._o.get("bg")
        if self._key_color and bg == self._key_color:
            p.setCompositionMode(QtGui.QPainter.CompositionMode_Source)
            p.fillRect(self._qw.rect(), Qt.transparent)
        else:
            p.fillRect(self._qw.rect(), qcolor(bg) or QtGui.QColor("#d9d9d9"))
        p.end()


class Tk(_Window):
    def __init__(self, screenName=None, baseName=None, className="Tk", useTk=True, **kw):
        _app()
        _ROOTS.append(self)
        self._setup_window(None, kw)
        self._name = "."

    def __str__(self):
        return "."


def _default_root():
    if not _ROOTS:
        Tk()
    return _ROOTS[0]


class Toplevel(_Window):
    def __init__(self, master=None, **kw):
        # no Qt parent: the overlays stay on screen when the main window is minimised
        self._setup_window(None, kw)
        self.master = master


# ------------------------------------------------------------------ Frame and Label
class Frame(Misc):
    def __init__(self, master=None, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        self._setup(master, kw)


class LabelFrame(Frame):
    pass


class Label(Misc):
    _OPTS = dict(Misc._OPTS, fg="#000000", font=None, text="", anchor="center",
                 justify="center", wraplength=0, padx=1, pady=1, bd=1, image=None,
                 compound="none", textvariable=None, width=0, height=0)
    _REQ_KEYS = Misc._REQ_KEYS | {"compound", "textvariable"}

    def __init__(self, master=None, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        self._setup(master, kw)
        self._watch_var()

    def _watch_var(self):
        var = self._o.get("textvariable")
        if var is not None:
            var._watch(lambda v: self.configure(text=v))
            self._o["text"] = var.get()

    def _options_changed(self, kw):
        if "textvariable" in kw:
            self._watch_var()

    def _lines(self, width=None):
        text = str(self._o.get("text") or "")
        if not text:
            return []
        wl = self._o.get("wraplength") or 0
        try:
            wl = int(float(wl))
        except (TypeError, ValueError):
            wl = 0
        return _wrap(text, self._font(), wl)

    def _font(self):
        f = self._o.get("font") or _DEFAULT_FONT
        return tuple(f) if not isinstance(f, str) else f

    def _own_req(self):
        font = self._font()
        lines = self._lines()
        tw = max([math.ceil(_text_w(ln, font)) for ln in lines] + [0])
        th = _line_h(font) * len(lines)
        img = self._o.get("image")
        if img is not None:
            iw, ih = img.width(), img.height()
            comp = self._o.get("compound") or "none"
            if not lines or comp == "none":
                tw, th = iw, ih
            elif comp in ("left", "right"):
                tw, th = tw + iw, max(th, ih)
            else:
                tw, th = max(tw, iw), th + ih
        elif not lines:
            th = _line_h(font)
        cw = int(self._o.get("width") or 0)
        if cw and img is None:
            tw = cw * _text_w("0", font)
        ch = int(self._o.get("height") or 0)
        if ch and img is None:
            th = ch * _line_h(font)
        pad_x = 2 * (self._inset() + int(self._o.get("padx") or 0))
        pad_y = 2 * (self._inset() + int(self._o.get("pady") or 0))
        return int(math.ceil(tw)) + pad_x, int(th) + pad_y

    def _paint(self, qw, e, widget=None):
        p = QtGui.QPainter(qw)
        self._paint_bg(p)
        W, H = self._qw.width(), self._qw.height()
        font = self._font()
        lines = self._lines()
        img = self._o.get("image")
        ins = self._inset()
        px, py = ins + int(self._o.get("padx") or 0), ins + int(self._o.get("pady") or 0)
        fm = _fm(font)
        lh = _line_h(font)
        widths = [_text_w(ln, font) for ln in lines]
        bw = max(widths + [0])
        bh = lh * len(lines)
        if img is not None and (not lines or (self._o.get("compound") or "none") == "none"):
            bw, bh = img.width(), img.height()
            lines = []
        anchor = _anc(self._o.get("anchor"))
        x0 = px if "w" in anchor else W - px - bw if "e" in anchor else (W - bw) / 2
        y0 = py if "n" in anchor else H - py - bh if "s" in anchor else (H - bh) / 2
        if img is not None and not lines:
            p.drawPixmap(QtCore.QPointF(x0, y0), img._pixmap())
        if lines:
            p.setRenderHint(QtGui.QPainter.TextAntialiasing, True)
            p.setFont(qfont(font))
            p.setPen(qcolor(self._o.get("fg")) or QtGui.QColor("#000000"))
            just = self._o.get("justify") or "center"
            for n, (ln, lw) in enumerate(zip(lines, widths)):
                lx = x0 if just == "left" else x0 + bw - lw if just == "right" \
                    else x0 + (bw - lw) / 2
                p.drawText(QtCore.QPointF(lx, y0 + n * lh + math.ceil(fm.ascent())), ln)
        p.end()


class Message(Label):
    pass


# ------------------------------------------------------------------ variables
class Variable:
    _default = ""

    def __init__(self, master=None, value=None, name=None):
        self._value = self._default if value is None else value
        self._watchers = []

    def get(self):
        return self._value

    def set(self, value):
        self._value = value
        for fn in list(self._watchers):
            _run(fn, value)

    def _watch(self, fn):
        self._watchers.append(fn)

    def trace_add(self, mode, callback):
        self._watchers.append(lambda v: callback("", "", mode))


class StringVar(Variable):
    def get(self):
        return str(self._value)


class BooleanVar(Variable):
    _default = False

    def get(self):
        return bool(self._value)


class IntVar(Variable):
    _default = 0

    def get(self):
        return int(self._value)


class DoubleVar(Variable):
    _default = 0.0


# ------------------------------------------------------------------ Entry
class _LineEdit(QtWidgets.QLineEdit):
    def __init__(self, owner, parent):
        super().__init__(parent)
        self.owner = owner
        self.setFrame(False)

    def keyPressEvent(self, e):
        if not self.owner._key(e):
            super().keyPressEvent(e)

    def focusOutEvent(self, e):
        self.owner._fire("<FocusOut>", self.owner._ev())
        self.owner._repaint()
        super().focusOutEvent(e)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.owner._repaint()

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        self.owner._fire("<Button-1>", self.owner._ev())


class Entry(Misc):
    _OPTS = dict(Misc._OPTS, fg="#000000", font=None, bd=1, highlightthickness=1,
                 relief="sunken", width=20, insertbackground="#000000", textvariable=None,
                 state="normal", show="", justify="left", bg="#ffffff",
                 disabledforeground="#a3a3a3", readonlybackground=None,
                 selectbackground=None, selectforeground=None)

    def __init__(self, master=None, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        self._setup(master, kw)
        self.edit = _LineEdit(self, self._qw)
        # Tk never puts the cursor in a text box by itself; Qt would focus the first one.
        self.edit.setFocusPolicy(Qt.ClickFocus)
        self.edit.textChanged.connect(self._text_changed)
        self._style_edit()
        var = self._o.get("textvariable")
        if var is not None:
            self.edit.setText(var.get())
            var._watch(lambda v: self.edit.text() != v and self.edit.setText(v))

    def _text_changed(self, text):
        var = self._o.get("textvariable")
        if var is not None and var.get() != text:
            var._value = text

    def _options_changed(self, kw):
        self._style_edit()

    def _style_edit(self):
        o = self._o
        fg, bg = o.get("fg") or "#000000", o.get("bg") or "#ffffff"
        sel = o.get("selectbackground") or "#4c8dff"
        self.edit.setStyleSheet(
            f"QLineEdit {{ background: {bg}; color: {fg}; border: none; padding: 0px;"
            f" selection-background-color: {sel}; }}")
        self.edit.setFont(qfont(o.get("font") or _DEFAULT_FONT))
        self.edit.setReadOnly(o.get("state") in ("readonly", "disabled"))
        self.edit.setEchoMode(QtWidgets.QLineEdit.Password if o.get("show")
                              else QtWidgets.QLineEdit.Normal)
        pal = self.edit.palette()
        cur = qcolor(o.get("insertbackground"))
        if cur is not None:
            pal.setColor(QtGui.QPalette.Text, qcolor(fg))
        self.edit.setPalette(pal)
        self._repaint()

    def _own_req(self):
        font = self._o.get("font") or _DEFAULT_FONT
        i = self._inset()
        w = int(self._o.get("width") or 20) * _text_w("0", font) + 2 * i + 2
        return int(w), _line_h(font) + 2 * i + 2

    def _arrange_items(self, W, H, out):
        i = self._inset()
        self.edit.setGeometry(i + 1, i, max(1, W - 2 * i - 2), max(1, H - 2 * i))

    def _paint_bg(self, p):
        r = self._qw.rect()
        bg = qcolor(self._o.get("bg"))
        if bg is not None:
            p.fillRect(r, bg)
        ht = int(self._o.get("highlightthickness") or 0)
        if ht:
            col = qcolor(self._o.get("highlightcolor") if self.edit.hasFocus()
                         else self._o.get("highlightbackground"))
            if col is not None:
                for k in range(ht):
                    p.setPen(col)
                    p.drawRect(r.adjusted(k, k, -1 - k, -1 - k))

    def get(self):
        return self.edit.text()

    def delete(self, first, last=None):
        text = self.edit.text()
        a = 0 if first in (0, "0") else self._index(first)
        b = len(text) if last in ("end", None) and last is not None else \
            (a + 1 if last is None else self._index(last))
        self.edit.setText(text[:a] + text[b:])

    def insert(self, index, text):
        cur = self.edit.text()
        i = self._index(index)
        self.edit.setText(cur[:i] + str(text) + cur[i:])

    def _index(self, index):
        if index == "end":
            return len(self.edit.text())
        if index == "insert":
            return self.edit.cursorPosition()
        return int(index)

    def icursor(self, index):
        self.edit.setCursorPosition(self._index(index))

    def select_range(self, a, b):
        a, b = self._index(a), self._index(b)
        self.edit.setSelection(a, b - a)

    selection_range = select_range

    def focus_set(self):
        self.edit.setFocus()

    focus = focus_set

    def _apply_common(self):
        super()._apply_common()


class Text(Entry):
    pass


# ------------------------------------------------------------------ Menu
_OPEN_MENUS = set()


def _win_force_visible(qw, activate=True):
    """Windows applies the 'show' setting of whoever started the app (a .vbs with window
    style 0 says 'hidden') to the program's first ShowWindow call, which hid the main window
    when started from start_app_hidden.vbs. A second ShowWindow call is always obeyed."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = int(qw.winId())
        if not user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, 5 if activate else 8)  # SW_SHOW / SW_SHOWNA (no focus)
    except Exception:
        pass


class Menu:
    def __init__(self, master=None, tearoff=0, **kw):
        self._o = kw
        self.menu = QtWidgets.QMenu()
        c = kw
        bg, fg = c.get("bg", "#ffffff"), c.get("fg", "#000000")
        abg, afg = c.get("activebackground", "#4c8dff"), c.get("activeforeground", fg)
        self.menu.setStyleSheet(
            f"QMenu {{ background: {bg}; color: {fg}; border: 1px solid {abg}; padding: 4px; }}"
            f"QMenu::item {{ padding: 6px 22px 6px 14px; border-radius: 4px; }}"
            f"QMenu::item:selected {{ background: {abg}; color: {afg}; }}"
            f"QMenu::item:disabled {{ color: {c.get('disabledforeground', '#888888')}; }}"
            f"QMenu::separator {{ height: 1px; background: {abg}; margin: 4px 6px; }}")
        if kw.get("font"):
            self.menu.setFont(qfont(kw["font"]))

    def add_command(self, label="", command=None, state="normal", **kw):
        act = self.menu.addAction(label)
        if command is not None:
            act.triggered.connect(lambda checked=False, f=command: (_run(f), _layout_soon()))
        act.setEnabled(state != "disabled")
        return act

    def add_separator(self):
        self.menu.addSeparator()

    def add_cascade(self, label="", menu=None, **kw):
        if menu is not None:
            sub = menu.menu
            sub.setTitle(label)
            self.menu.addMenu(sub)

    def add_checkbutton(self, label="", command=None, variable=None, **kw):
        act = self.menu.addAction(label)
        act.setCheckable(True)
        if variable is not None:
            act.setChecked(bool(variable.get()))

        def toggled(on):
            if variable is not None:
                variable.set(on)
            if command:
                _run(command)
        act.toggled.connect(toggled)

    def tk_popup(self, x, y, entry=""):
        # Keep the menu alive while it is open: callers often drop their
        # only reference right after posting it (fine in Tk, fatal in Qt).
        _OPEN_MENUS.add(self)
        if not getattr(self, "_hide_hooked", False):
            self._hide_hooked = True
            self.menu.aboutToHide.connect(
                lambda: _after(0, lambda: _OPEN_MENUS.discard(self)))
        self.menu.popup(QtCore.QPoint(int(x), int(y)))

    post = tk_popup

    def grab_release(self):
        pass

    def delete(self, a, b=None):
        self.menu.clear()

    def destroy(self):
        self.menu.deleteLater()


# ------------------------------------------------------------------ images
class PhotoImage:
    """A picture for labels and canvases: a PNG / GIF file, or made from a Pillow image
    (ImageTk.PhotoImage below)."""

    def __init__(self, name=None, cnf=None, master=None, file=None, data=None, width=0,
                 height=0, **kw):
        _app()
        self._img = QtGui.QImage()
        self._pm = None
        if file:
            if not self._img.load(str(file)):
                raise TclError(f'couldn\'t open "{file}"')
        elif width and height:
            self._img = QtGui.QImage(int(width), int(height), QtGui.QImage.Format_ARGB32)
            self._img.fill(Qt.transparent)

    @classmethod
    def _from_qimage(cls, qimg):
        p = cls.__new__(cls)
        p._img = qimg
        p._pm = None
        return p

    def width(self):
        return self._img.width()

    def height(self):
        return self._img.height()

    def _pixmap(self):
        if self._pm is None:
            self._pm = QtGui.QPixmap.fromImage(self._img)
        return self._pm

    def zoom(self, x, y=None):
        y = y or x
        return PhotoImage._from_qimage(self._img.scaled(
            self._img.width() * int(x), self._img.height() * int(y), Qt.IgnoreAspectRatio,
            Qt.SmoothTransformation))

    def subsample(self, x, y=None):
        y = y or x
        return PhotoImage._from_qimage(self._img.scaled(
            max(1, self._img.width() // int(x)), max(1, self._img.height() // int(y)),
            Qt.IgnoreAspectRatio, Qt.SmoothTransformation))

    def paste(self, pil_image, box=None):
        self._img = _pil_to_qimage(pil_image)
        self._pm = None
        for cv in list(_IMAGE_USERS.get(id(self), ())):
            if not cv._destroyed:
                cv._repaint()

    def blank(self):
        self._img.fill(Qt.transparent)
        self._pm = None

    def __str__(self):
        return f"pyimage{id(self)}"


_IMAGE_USERS = {}


def _pil_to_qimage(im):
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA")
    if im.mode == "RGB":
        data = im.tobytes("raw", "RGB")
        q = QtGui.QImage(data, im.width, im.height, 3 * im.width, QtGui.QImage.Format_RGB888)
    else:
        data = im.tobytes("raw", "RGBA")
        q = QtGui.QImage(data, im.width, im.height, 4 * im.width,
                         QtGui.QImage.Format_RGBA8888)
    return q.copy()


class _ImageTk:
    """Stands in for PIL.ImageTk: ImageTk.PhotoImage(pil_image)."""

    @staticmethod
    def PhotoImage(image=None, size=None, master=None, **kw):
        _app()
        return PhotoImage._from_qimage(_pil_to_qimage(image))


ImageTk = _ImageTk


# ------------------------------------------------------------------ Canvas
class _Item:
    __slots__ = ("id", "kind", "coords", "o", "tags", "path", "widget")

    def __init__(self, iid, kind, coords, opts):
        self.id, self.kind, self.coords, self.o = iid, kind, coords, opts
        self.tags = set()
        self.path = None
        self.widget = None


_ITEM_DEFAULTS = {
    "line": {"fill": "#000000", "width": 1.0},
    "polygon": {"fill": "#000000", "outline": "", "width": 1.0},
    "rectangle": {"fill": "", "outline": "#000000", "width": 1.0},
    "oval": {"fill": "", "outline": "#000000", "width": 1.0},
    "arc": {"fill": "", "outline": "#000000", "width": 1.0, "start": 0.0, "extent": 90.0,
            "style": "pieslice"},
    "text": {"fill": "#000000", "anchor": "center", "justify": "left", "font": None,
             "text": "", "width": 0},
    "image": {"anchor": "center", "image": None},
    "window": {"anchor": "center", "window": None, "width": None, "height": None},
}


def _flat(args):
    out = []
    for a in args:
        if isinstance(a, (list, tuple)):
            out.extend(_flat(a))
        else:
            out.append(float(a))
    return out


def _smooth_path(pts, closed):
    """Tk's smoothing: quadratic curves through the midpoints, with the points as controls."""
    path = QtGui.QPainterPath()
    n = len(pts)
    if n < 3:
        path.moveTo(*pts[0])
        for p in pts[1:]:
            path.lineTo(*p)
        return path
    mid = lambda a, b: ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)  # noqa: E731
    if closed:
        if pts[0] == pts[-1]:
            pts = pts[:-1]
            n -= 1
        start = mid(pts[-1], pts[0])
        path.moveTo(*start)
        for i in range(n):
            nxt = mid(pts[i], pts[(i + 1) % n])
            path.quadTo(QtCore.QPointF(*pts[i]), QtCore.QPointF(*nxt))
        path.closeSubpath()
    else:
        path.moveTo(*pts[0])
        for i in range(1, n - 2):
            path.quadTo(QtCore.QPointF(*pts[i]), QtCore.QPointF(*mid(pts[i], pts[i + 1])))
        path.quadTo(QtCore.QPointF(*pts[n - 2]), QtCore.QPointF(*pts[n - 1]))
    return path


_CAPS = {"round": Qt.RoundCap, "projecting": Qt.SquareCap, "butt": Qt.FlatCap}
_JOINS = {"round": Qt.RoundJoin, "bevel": Qt.BevelJoin, "miter": Qt.MiterJoin}


class Canvas(Misc):
    _OPTS = dict(Misc._OPTS, width=394, height=276, highlightthickness=1, scrollregion="",
                 yscrollcommand=None, xscrollcommand=None, yscrollincrement=0, confine=True,
                 bg="#d9d9d9", closeenough=1.0)

    def __init__(self, master=None, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        self._setup(master, kw)
        self._items = []
        self._seq = 0
        self._yoff = 0.0
        self._xoff = 0.0
        self._last_scroll = None
        self._scroll_due = True

    def _own_req(self):
        i = self._inset()
        return (int(float(self._o.get("width") or 0)) + 2 * i,
                int(float(self._o.get("height") or 0)) + 2 * i)

    def cget(self, key):
        v = super().cget(key)
        return v

    def _options_changed(self, kw):
        if "scrollregion" in kw:
            self._clamp()
            self._scroll_due = True
            _layout_soon()

    # ---- items
    def _new(self, kind, coords, kw):
        self._seq += 1
        o = dict(_ITEM_DEFAULTS[kind])
        tags = kw.pop("tags", None) or kw.pop("tag", None)
        o.update(kw)
        it = _Item(self._seq, kind, _flat(coords), o)
        if tags:
            it.tags = {tags} if isinstance(tags, str) else set(tags)
        self._items.append(it)
        if kind == "image" and o.get("image") is not None:
            _IMAGE_USERS.setdefault(id(o["image"]), []).append(self)
        if kind == "window" and o.get("window") is not None:
            w = o["window"]
            w._canvas_item = (self, it)
            it.widget = w
            _DIRTY.add(self._toplevel())
            _layout_soon()
        self._dirty_paint()
        return it.id

    def create_line(self, *args, **kw):
        return self._new("line", args, kw)

    def create_polygon(self, *args, **kw):
        return self._new("polygon", args, kw)

    def create_rectangle(self, *args, **kw):
        return self._new("rectangle", args, kw)

    def create_oval(self, *args, **kw):
        return self._new("oval", args, kw)

    def create_arc(self, *args, **kw):
        return self._new("arc", args, kw)

    def create_text(self, *args, **kw):
        return self._new("text", args, kw)

    def create_image(self, *args, **kw):
        return self._new("image", args, kw)

    def create_window(self, *args, **kw):
        return self._new("window", args, kw)

    def _find(self, tag_or_id):
        if tag_or_id is None:
            return []
        if isinstance(tag_or_id, int) or (isinstance(tag_or_id, str) and tag_or_id.isdigit()):
            n = int(tag_or_id)
            return [i for i in self._items if i.id == n]
        if tag_or_id == "all":
            return list(self._items)
        return [i for i in self._items if tag_or_id in i.tags]

    def find_all(self):
        return tuple(i.id for i in self._items)

    def find_withtag(self, tag):
        return tuple(i.id for i in self._find(tag))

    def addtag_withtag(self, newtag, tag_or_id):
        for i in self._find(tag_or_id):
            i.tags.add(newtag)

    def gettags(self, tag_or_id):
        items = self._find(tag_or_id)
        return tuple(items[0].tags) if items else ()

    def delete(self, *tags):
        dead = set()
        for t in tags:
            for i in self._find(t):
                dead.add(i.id)
                if i.widget is not None and not i.widget._destroyed:
                    i.widget._canvas_item = None
                    i.widget._set_mapped(False)
        if dead:
            self._items = [i for i in self._items if i.id not in dead]
            self._dirty_paint()

    def itemconfigure(self, tag_or_id, **kw):
        items = self._find(tag_or_id)
        if not kw:
            return dict(items[0].o) if items else {}
        for i in items:
            if "tags" in kw:
                t = kw["tags"]
                i.tags = {t} if isinstance(t, str) else set(t or ())
            i.o.update({k: v for k, v in kw.items() if k != "tags"})
            i.path = None
            if i.kind == "window":
                _DIRTY.add(self._toplevel())
                _layout_soon()
            if i.kind == "image" and kw.get("image") is not None:
                _IMAGE_USERS.setdefault(id(kw["image"]), []).append(self)
        self._dirty_paint()

    itemconfig = itemconfigure

    def itemcget(self, tag_or_id, option):
        items = self._find(tag_or_id)
        return items[0].o.get(option) if items else ""

    def coords(self, tag_or_id, *args):
        items = self._find(tag_or_id)
        if not items:
            return []
        if not args:
            return list(items[0].coords)
        pts = _flat(args)
        for i in items:
            i.coords = pts
            i.path = None
            if i.kind == "window":
                _DIRTY.add(self._toplevel())
                _layout_soon()
        self._dirty_paint()

    def move(self, tag_or_id, dx, dy):
        for i in self._find(tag_or_id):
            i.coords = [c + (dx if k % 2 == 0 else dy) for k, c in enumerate(i.coords)]
            i.path = None
        self._dirty_paint()

    def _restack(self, items, front):
        ids = {i.id for i in items}
        rest = [i for i in self._items if i.id not in ids]
        self._items = (rest + items) if front else (items + rest)
        self._dirty_paint()

    def tag_raise(self, tag_or_id, above=None):
        self._restack(self._find(tag_or_id), True)

    def tag_lower(self, tag_or_id, below=None):
        self._restack(self._find(tag_or_id), False)

    def lower(self, *args):
        if args:
            self.tag_lower(*args)
        else:
            Misc.lower(self)

    def lift(self, *args):
        if args:
            self.tag_raise(*args)
        else:
            Misc.lift(self)

    tkraise = lift

    def type(self, tag_or_id):
        items = self._find(tag_or_id)
        return items[0].kind if items else None

    def bbox(self, *tags):
        box = None
        for t in tags or ("all",):
            for i in self._find(t):
                if i.o.get("state") == "hidden":
                    continue
                b = self._item_bbox(i)
                if b is None:
                    continue
                box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]),
                                             max(box[2], b[2]), max(box[3], b[3]))
        return tuple(int(round(v)) for v in box) if box else None

    def _text_layout(self, i):
        font = i.o.get("font") or _DEFAULT_FONT
        font = tuple(font) if not isinstance(font, str) else font
        width = int(float(i.o.get("width") or 0))
        lines = _wrap(str(i.o.get("text", "")), font, width)
        lh = _line_h(font)
        widths = [_text_w(ln, font) for ln in lines]
        bw, bh = max(widths + [0]), lh * len(lines)
        x, y = i.coords[0], i.coords[1]
        a = _anc(i.o.get("anchor"))
        x0 = x if "w" in a else x - bw if "e" in a else x - bw / 2
        y0 = y if "n" in a else y - bh if "s" in a else y - bh / 2
        return font, lines, widths, x0, y0, bw, bh, lh

    def _item_bbox(self, i):
        k = i.kind
        c = i.coords
        if k == "text":
            _f, _l, _w, x0, y0, bw, bh, _lh = self._text_layout(i)
            return (x0, y0, x0 + bw, y0 + bh)
        if k == "image":
            img = i.o.get("image")
            if img is None:
                return None
            w, h = img.width(), img.height()
            x0, y0 = self._anchored(c[0], c[1], w, h, i.o.get("anchor"))
            return (x0, y0, x0 + w, y0 + h)
        if k == "window":
            w = i.widget
            if w is None:
                return None
            ww, hh = self._window_size(i)
            x0, y0 = self._anchored(c[0], c[1], ww, hh, i.o.get("anchor"))
            return (x0, y0, x0 + ww, y0 + hh)
        if not c:
            return None
        xs, ys = c[0::2], c[1::2]
        pad = float(i.o.get("width") or 1) / 2
        return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)

    @staticmethod
    def _anchored(x, y, w, h, a):
        a = _anc(a)
        x0 = x if "w" in a else x - w if "e" in a else x - w / 2
        y0 = y if "n" in a else y - h if "s" in a else y - h / 2
        return x0, y0

    def _window_size(self, i):
        w = i.widget
        rw, rh = w._reqsize()
        ww = i.o.get("width")
        hh = i.o.get("height")
        return (int(float(ww)) if ww not in (None, "", 0) else rw,
                int(float(hh)) if hh not in (None, "", 0) else rh)

    def _arrange_items(self, W, H, out):
        for i in self._items:
            if i.kind != "window" or i.widget is None or i.widget._destroyed:
                continue
            ww, hh = self._window_size(i)
            x0, y0 = self._anchored(i.coords[0], i.coords[1], ww, hh, i.o.get("anchor"))
            if i.o.get("state") == "hidden":
                i.widget._set_mapped(False)
                continue
            i.widget._set_geometry(round(x0 - self._xoff), round(y0 - self._yoff), ww, hh, out)

    # ---- scrolling (vertical; the app scrolls nothing sideways)
    def _region(self):
        sr = self._o.get("scrollregion")
        if not sr:
            return None
        if isinstance(sr, str):
            sr = [float(v) for v in sr.split()]
        return [float(v) for v in sr]

    def _clamp(self):
        sr = self._region()
        if sr is None:
            return
        view = self.winfo_height()
        top, bottom = sr[1], sr[3]
        if bottom - top <= view:
            self._yoff = top
        else:
            self._yoff = min(max(self._yoff, top), bottom - view)

    def _set_yoff(self, y):
        old = self._yoff
        self._yoff = y
        self._clamp()
        if self._yoff != old:
            self._scroll_due = True
            out = []
            self._arrange_items(self.winfo_width(), self.winfo_height(), out)
            self._dirty_paint()
            for w, ev in out:
                w._fire("<Configure>", ev)
            self._scroll_notify()

    def yview(self, *args):
        if not args:
            return self._fractions()
        sr = self._region()
        if sr is None:
            return None
        if args[0] == "moveto":
            self._set_yoff(sr[1] + float(args[1]) * (sr[3] - sr[1]))
        elif args[0] == "scroll":
            self.yview_scroll(int(float(args[1])), args[2])

    def yview_moveto(self, fraction):
        self.yview("moveto", fraction)

    def yview_scroll(self, number, what):
        sr = self._region()
        if sr is None:
            return
        view = self.winfo_height()
        if what.startswith("page"):
            step = 0.9 * view
        else:
            inc = float(self._o.get("yscrollincrement") or 0)
            step = inc if inc > 0 else view / 10
        self._set_yoff(self._yoff + number * step)

    def xview(self, *args):
        return (0.0, 1.0) if not args else None

    def xview_moveto(self, f):
        pass

    def _fractions(self):
        sr = self._region()
        view = self.winfo_height()
        if sr is None or sr[3] - sr[1] <= 0:
            return (0.0, 1.0)
        total = sr[3] - sr[1]
        first = max(0.0, (self._yoff - sr[1]) / total)
        last = min(1.0, (self._yoff - sr[1] + view) / total)
        return (first, last)

    def _scroll_notify(self):
        cmd = self._o.get("yscrollcommand")
        if not cmd:
            return
        self._clamp()
        fr = self._fractions()
        if fr != self._last_scroll or self._scroll_due:
            self._last_scroll = fr
            self._scroll_due = False
            _run(cmd, str(fr[0]), str(fr[1]))

    def canvasy(self, y, gridspacing=None):
        return float(y) + self._yoff

    def canvasx(self, x, gridspacing=None):
        return float(x) + self._xoff

    def _set_geometry(self, x, y, w, h, out):
        old = self._geom
        super()._set_geometry(x, y, w, h, out)
        if old is None or old[3] != h:
            self._scroll_due = True

    # ---- painting
    def _dirty_paint(self):
        self._repaint()

    def _paint(self, qw, e, widget=None):
        p = QtGui.QPainter(qw)
        top = self._toplevel()
        key = getattr(top, "_key_color", None)
        bg = self._o.get("bg")
        if key and bg == key:
            p.setCompositionMode(QtGui.QPainter.CompositionMode_Source)
            p.fillRect(self._qw.rect(), Qt.transparent)
            p.setCompositionMode(QtGui.QPainter.CompositionMode_SourceOver)
        else:
            col = qcolor(bg)
            if col is not None:
                p.fillRect(self._qw.rect(), col)
        p.translate(-self._xoff, -self._yoff)
        clip = QtCore.QRectF(e.rect()).translated(self._xoff, self._yoff)
        for i in self._items:
            if i.o.get("state") == "hidden" or i.kind == "window":
                continue
            try:
                self._draw_item(p, i, key, clip)
            except Exception:
                traceback.print_exc()
        p.end()

    def _pen(self, color, width, i, dash_ok=True):
        pen = QtGui.QPen(color)
        w = float(i.o.get("width") or 1.0)
        pen.setWidthF(max(0.5, w))
        pen.setCapStyle(_CAPS.get(i.o.get("capstyle") or "butt", Qt.FlatCap))
        pen.setJoinStyle(_JOINS.get(i.o.get("joinstyle") or "round", Qt.RoundJoin))
        dash = i.o.get("dash")
        if dash_ok and dash:
            if isinstance(dash, str):
                dash = (4, 4)
            pen.setDashPattern([max(0.1, float(d) / max(1.0, w)) for d in dash])
        return pen

    def _color(self, value, key):
        if not value:
            return None
        if key and value == key:
            return QtGui.QColor(0, 0, 0, 0)
        return qcolor(value)

    def _draw_item(self, p, i, key, clip):
        k, c, o = i.kind, i.coords, i.o
        if k == "text":
            text = str(o.get("text", ""))
            if not text:
                return
            font, lines, widths, x0, y0, bw, bh, lh = self._text_layout(i)
            if not clip.intersects(QtCore.QRectF(x0 - 2, y0 - 2, bw + 4, bh + 4)):
                return
            col = self._color(o.get("fill"), key)
            if col is None:
                return
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            p.setFont(qfont(font))
            p.setPen(col)
            asc = math.ceil(_fm(font).ascent())
            just = o.get("justify") or "left"
            for n, (ln, lw) in enumerate(zip(lines, widths)):
                lx = x0 if just == "left" else x0 + bw - lw if just == "right" \
                    else x0 + (bw - lw) / 2
                p.drawText(QtCore.QPointF(lx, y0 + n * lh + asc), ln)
            return
        if k == "image":
            img = o.get("image")
            if img is None:
                return
            x0, y0 = self._anchored(c[0], c[1], img.width(), img.height(), o.get("anchor"))
            p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
            p.drawPixmap(QtCore.QPointF(round(x0), round(y0)), img._pixmap())
            return
        if len(c) < 2:
            return
        fill = self._color(o.get("fill"), key)
        if k == "line":
            if fill is None or len(c) < 4:
                return
            pts = list(zip(c[0::2], c[1::2]))
            w = float(o.get("width") or 1)
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            p.setBrush(Qt.NoBrush)
            p.setPen(self._pen(fill, w, i))
            off = 0.5 if w <= 1.5 else 0.0
            if o.get("smooth") and len(pts) > 2:
                if i.path is None:
                    i.path = _smooth_path(pts, closed=False)
                p.drawPath(i.path.translated(off, off))
            else:
                p.drawPolyline([QtCore.QPointF(x + off, y + off) for x, y in pts])
            return
        outline = self._color(o.get("outline"), key)
        width = float(o.get("width") or 1)
        if k == "rectangle":
            x0, y0, x1, y1 = c[0], c[1], c[2], c[3]
            x0, x1 = min(x0, x1), max(x0, x1)
            y0, y1 = min(y0, y1), max(y0, y1)
            rect = QtCore.QRectF(round(x0), round(y0), round(x1) - round(x0),
                                 round(y1) - round(y0))
            if not clip.intersects(rect.adjusted(-width, -width, width, width)):
                return
            p.setRenderHint(QtGui.QPainter.Antialiasing, False)
            if fill is not None:
                p.fillRect(rect, fill)
            if outline is not None and width > 0:
                p.setBrush(Qt.NoBrush)
                p.setPen(self._pen(outline, width, i))
                p.drawRect(rect.adjusted(0, 0, -1, -1) if width <= 1 else rect)
            return
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        if k == "polygon":
            if len(c) < 6:
                return
            if i.path is None:
                pts = list(zip(c[0::2], c[1::2]))
                if o.get("smooth"):
                    i.path = _smooth_path(pts, closed=True)
                else:
                    i.path = QtGui.QPainterPath()
                    i.path.addPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in pts]))
                    i.path.closeSubpath()
            if not clip.intersects(i.path.boundingRect().adjusted(-width, -width, width, width)):
                return
            p.setBrush(fill if fill is not None else Qt.NoBrush)
            if outline is not None and width > 0:
                p.setPen(self._pen(outline, width, i))
                if width <= 1.5:
                    p.drawPath(i.path.translated(0.5, 0.5) if fill is None else i.path)
                    return
            else:
                p.setPen(Qt.NoPen)
            p.drawPath(i.path)
            return
        x0, y0, x1, y1 = c[0], c[1], c[2], c[3]
        rect = QtCore.QRectF(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))
        if k == "oval":
            p.setBrush(fill if fill is not None else Qt.NoBrush)
            p.setPen(self._pen(outline, width, i) if outline is not None and width > 0
                     else Qt.NoPen)
            if outline is not None and width > 0:
                rect = rect.adjusted(width / 2, width / 2, -width / 2, -width / 2)
            p.drawEllipse(rect)
            return
        if k == "arc":
            start = int(float(o.get("start") or 0) * 16)
            extent = int(float(o.get("extent") or 0) * 16)
            style = o.get("style") or "pieslice"
            p.setPen(self._pen(outline, width, i) if outline is not None else Qt.NoPen)
            if style == "arc":
                p.setBrush(Qt.NoBrush)
                p.drawArc(rect, start, extent)
            elif style == "chord":
                p.setBrush(fill if fill is not None else Qt.NoBrush)
                p.drawChord(rect, start, extent)
            else:
                p.setBrush(fill if fill is not None else Qt.NoBrush)
                p.drawPie(rect, start, extent)


# ------------------------------------------------------------------ ttk
class _Style:
    _conf = {}
    _maps = {}

    def __init__(self, master=None):
        pass

    def theme_use(self, name=None):
        return "clam"

    def configure(self, style, **kw):
        _Style._conf.setdefault(style, {}).update(kw)

    def map(self, style, **kw):
        _Style._maps.setdefault(style, {}).update(kw)

    def layout(self, style, spec=None):
        return []

    def lookup(self, style, option, default=None):
        return _Style._conf.get(style, {}).get(option, default)


class _ScrollBar(QtWidgets.QScrollBar):
    def __init__(self, owner, parent):
        super().__init__(Qt.Vertical, parent)
        self.owner = owner


class Scrollbar(Misc):
    _OPTS = dict(Misc._OPTS, orient="vertical", command=None, width=8)
    SCALE = 100000

    def __init__(self, master=None, orient="vertical", command=None, style=None, **kw):
        self._setup(master, {"orient": orient, "command": command, **kw})
        st = _Style._conf.get("Vertical.TScrollbar", {})
        maps = _Style._maps.get("Vertical.TScrollbar", {})
        thumb = st.get("background", "#888888")
        trough = st.get("troughcolor", "#222222")
        active = dict(maps.get("background", []) or []).get("active", thumb)
        self._width = int(st.get("width", 8))
        self.bar = _ScrollBar(self, self._qw)
        self.bar.setRange(0, 0)
        self.bar.setStyleSheet(
            f"QScrollBar:vertical {{ background: {trough}; width: {self._width}px; margin: 0;"
            f" border: none; }}"
            f"QScrollBar::handle:vertical {{ background: {thumb}; min-height: 24px;"
            f" border-radius: {self._width // 2}px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {active}; }}"
            f"QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}"
            f"QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}")
        self.bar.valueChanged.connect(self._moved)
        self._setting = False
        self._o["bg"] = trough

    def _own_req(self):
        return self._width, 20

    def _arrange_items(self, W, H, out):
        self.bar.setGeometry(0, 0, W, H)

    def set(self, first, last):
        first, last = float(first), float(last)
        page = max(1, int((last - first) * self.SCALE))
        self._setting = True
        self.bar.setRange(0, max(0, self.SCALE - page))
        self.bar.setPageStep(page)
        self.bar.setSingleStep(max(1, page // 10))
        self.bar.setValue(int(first * self.SCALE))
        self._setting = False

    def get(self):
        v, page = self.bar.value(), self.bar.pageStep()
        return (v / self.SCALE, (v + page) / self.SCALE)

    def _moved(self, value):
        if self._setting:
            return
        cmd = self._o.get("command")
        if cmd:
            _run(cmd, "moveto", str(value / self.SCALE))


class _TreeWidget(QtWidgets.QTreeWidget):
    def __init__(self, owner, parent):
        super().__init__(parent)
        self.owner = owner

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        self.owner._mouse(e, "press")

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        self.owner._mouse(e, "release")

    def keyPressEvent(self, e):
        if not self.owner._key(e):
            super().keyPressEvent(e)


class Treeview(Misc):
    _OPTS = dict(Misc._OPTS, columns=(), show="tree headings", selectmode="extended", height=10)

    def __init__(self, master=None, **kw):
        self._setup(master, kw)
        self.tree = _TreeWidget(self, self._qw)
        self._cols = list(kw.get("columns") or ())
        t = self.tree
        t.setColumnCount(len(self._cols))
        t.setRootIsDecorated(False)
        t.setUniformRowHeights(True)
        t.setAllColumnsShowFocus(True)
        t.setFrameShape(QtWidgets.QFrame.NoFrame)
        t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        t.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection
                           if kw.get("selectmode") == "none"
                           else QtWidgets.QAbstractItemView.SingleSelection
                           if kw.get("selectmode") == "browse"
                           else QtWidgets.QAbstractItemView.ExtendedSelection)
        if "headings" not in str(kw.get("show", "tree headings")):
            t.setHeaderHidden(True)
        self._items = {}
        self._order = []
        self._tags = {}
        self._anchors = {}
        self._seq = 0
        self._style()
        t.header().setStretchLastSection(False)
        t.header().setSectionsClickable(False)

    def _style(self):
        st = _Style._conf.get("Treeview", {})
        hd = _Style._conf.get("Treeview.Heading", {})
        sel = dict(_Style._maps.get("Treeview", {}).get("background", []) or []).get(
            "selected", "#4c8dff")
        rh = int(st.get("rowheight", 24))
        bg = st.get("fieldbackground", st.get("background", "#ffffff"))
        fg = st.get("foreground", "#000000")
        hpad = hd.get("padding", (8, 8))
        hpad = hpad if isinstance(hpad, (tuple, list)) else (hpad, hpad)
        self.tree.setStyleSheet(
            f"QTreeWidget {{ background: {bg}; color: {fg}; border: none; outline: 0; }}"
            f"QTreeWidget::item {{ height: {rh}px; border: none; padding-left: 4px; }}"
            f"QTreeWidget::item:selected {{ background: {sel}; color: {fg}; }}"
            f"QHeaderView {{ background: {hd.get('background', bg)}; border: none; }}"
            f"QHeaderView::section {{ background: {hd.get('background', bg)};"
            f" color: {hd.get('foreground', fg)}; border: none;"
            f" padding: {hpad[1]}px {hpad[0]}px; }}"
            f"QScrollBar:vertical {{ background: {bg}; width: 8px; border: none; }}"
            f"QScrollBar::handle:vertical {{ background: #55606b; min-height: 24px;"
            f" border-radius: 4px; }}"
            f"QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}"
            f"QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}")
        if st.get("font"):
            self.tree.setFont(qfont(st["font"]))
        if hd.get("font"):
            self.tree.header().setFont(qfont(hd["font"]))
        self._o["bg"] = bg

    def _own_req(self):
        rh = int(_Style._conf.get("Treeview", {}).get("rowheight", 24))
        return 200, rh * (int(self._o.get("height") or 10) + 1)

    def _arrange_items(self, W, H, out):
        self.tree.setGeometry(0, 0, W, H)
        self._fit_columns(W)

    def _fit_columns(self, W):
        hdr = self.tree.header()
        fixed = sum(self.tree.columnWidth(n) for n, c in enumerate(self._cols)
                    if not self._anchors.get(("stretch", c)))
        stretch = [n for n, c in enumerate(self._cols) if self._anchors.get(("stretch", c))]
        sb = self.tree.verticalScrollBar()
        room = W - fixed - (sb.width() if sb.isVisible() else 0)
        for n in stretch:
            base = self._anchors.get(("width", self._cols[n]), 80)
            hdr.resizeSection(n, max(base, room // max(1, len(stretch))))

    def _col(self, c):
        if isinstance(c, int):
            return c
        if str(c).startswith("#"):
            return int(str(c)[1:]) - 1
        return self._cols.index(c)

    def heading(self, column, text=None, anchor=None, command=None, **kw):
        n = self._col(column)
        item = self.tree.headerItem()
        if text is not None:
            item.setText(n, str(text))
        if anchor:
            item.setTextAlignment(n, self._align(anchor))

    @staticmethod
    def _align(anchor):
        a = _anc(anchor or "w")
        h = Qt.AlignLeft if "w" in a else Qt.AlignRight if "e" in a else Qt.AlignHCenter
        return h | Qt.AlignVCenter

    def column(self, column, width=None, anchor=None, stretch=None, minwidth=None, **kw):
        n = self._col(column)
        c = self._cols[n]
        if width is not None:
            self.tree.setColumnWidth(n, int(width))
            self._anchors[("width", c)] = int(width)
        if anchor:
            self._anchors[c] = anchor
        if stretch is not None:
            self._anchors[("stretch", c)] = bool(stretch)

    def tag_configure(self, tag, foreground=None, background=None, font=None, **kw):
        self._tags[tag] = {"fg": foreground, "bg": background, "font": font}
        for iid, it in self._items.items():
            if tag in getattr(it, "_tags", ()):
                self._paint_row(it)

    def _paint_row(self, it):
        for tag in getattr(it, "_tags", ()):
            t = self._tags.get(tag)
            if not t:
                continue
            for n in range(len(self._cols)):
                if t["fg"]:
                    it.setForeground(n, QtGui.QBrush(qcolor(t["fg"])))
                if t["bg"]:
                    it.setBackground(n, QtGui.QBrush(qcolor(t["bg"])))
                if t["font"]:
                    it.setFont(n, qfont(t["font"]))

    def insert(self, parent, index, iid=None, values=(), tags=(), text="", **kw):
        if iid is None:
            self._seq += 1
            iid = f"I{self._seq:03d}"
        iid = str(iid)
        it = QtWidgets.QTreeWidgetItem([str(v) for v in values])
        it._iid = iid
        it._tags = (tags,) if isinstance(tags, str) else tuple(tags or ())
        it._values = tuple(values)
        for n, c in enumerate(self._cols):
            it.setTextAlignment(n, self._align(self._anchors.get(c, "w")))
        self._paint_row(it)
        if index == "end" or index is None:
            self.tree.addTopLevelItem(it)
            self._order.append(iid)
        else:
            self.tree.insertTopLevelItem(int(index), it)
            self._order.insert(int(index), iid)
        self._items[iid] = it
        return iid

    def delete(self, *iids):
        for iid in iids:
            it = self._items.pop(str(iid), None)
            if it is not None:
                idx = self.tree.indexOfTopLevelItem(it)
                if idx >= 0:
                    self.tree.takeTopLevelItem(idx)
                self._order.remove(str(iid))

    def get_children(self, item=""):
        return tuple(self._order)

    def item(self, iid, option=None, **kw):
        it = self._items[str(iid)]
        if kw.get("values") is not None:
            for n, v in enumerate(kw["values"]):
                it.setText(n, str(v))
            it._values = tuple(kw["values"])
        if kw.get("tags") is not None:
            t = kw["tags"]
            it._tags = (t,) if isinstance(t, str) else tuple(t)
            self._paint_row(it)
        info = {"values": list(it._values), "tags": list(it._tags), "text": ""}
        return info.get(option) if option else info

    def selection(self):
        return tuple(it._iid for it in self.tree.selectedItems())

    def selection_set(self, *iids):
        self.tree.clearSelection()
        for iid in iids:
            it = self._items.get(str(iid))
            if it is not None:
                it.setSelected(True)

    def focus(self, iid=None):
        if iid is None:
            cur = self.tree.currentItem()
            return cur._iid if cur is not None else ""
        it = self._items.get(str(iid))
        if it is not None:
            self.tree.setCurrentItem(it)

    def see(self, iid):
        it = self._items.get(str(iid))
        if it is not None:
            self.tree.scrollToItem(it)

    def identify_row(self, y):
        it = self.tree.itemAt(5, int(y) - self.tree.header().height())
        return it._iid if it is not None else ""

    def yview(self, *args):
        return (0.0, 1.0)

    def configure(self, cnf=None, **kw):
        kw.pop("yscrollcommand", None)
        return super().configure(cnf, **kw)

    config = configure


class _TtkModule:
    Style = _Style
    Scrollbar = Scrollbar
    Treeview = Treeview
    Frame = Frame
    Label = Label
    Entry = Entry


ttk = _TtkModule


# ------------------------------------------------------------------ dialogs
def _filters(filetypes):
    parts = []
    for label, pattern in filetypes or ():
        pats = pattern if isinstance(pattern, (list, tuple)) else str(pattern).split()
        parts.append(f"{label} ({' '.join(pats)})")
    return ";;".join(parts)


def _parent_qw(kw):
    p = kw.get("parent")
    if p is not None:
        return p._qw.window()
    return _ROOTS[0]._qw if _ROOTS else None


class _FileDialog:
    @staticmethod
    def askopenfilename(**kw):
        path, _f = QtWidgets.QFileDialog.getOpenFileName(
            _parent_qw(kw), kw.get("title", "Open"), kw.get("initialdir", ""),
            _filters(kw.get("filetypes")))
        return path or ""

    @staticmethod
    def askopenfilenames(**kw):
        paths, _f = QtWidgets.QFileDialog.getOpenFileNames(
            _parent_qw(kw), kw.get("title", "Open"), kw.get("initialdir", ""),
            _filters(kw.get("filetypes")))
        return tuple(paths)

    @staticmethod
    def asksaveasfilename(**kw):
        start = os.path.join(kw.get("initialdir", ""), kw.get("initialfile", ""))
        path, _f = QtWidgets.QFileDialog.getSaveFileName(
            _parent_qw(kw), kw.get("title", "Save"), start, _filters(kw.get("filetypes")))
        ext = kw.get("defaultextension")
        if path and ext and not os.path.splitext(path)[1]:
            path += ext
        return path or ""

    @staticmethod
    def askdirectory(**kw):
        path = QtWidgets.QFileDialog.getExistingDirectory(
            _parent_qw(kw), kw.get("title", "Choose a folder"), kw.get("initialdir", ""))
        return path or ""


filedialog = _FileDialog


class _MessageBox:
    @staticmethod
    def _box(kind, title, message, kw):
        _app()
        box = QtWidgets.QMessageBox(kind, str(title or ""), str(message or ""),
                                    parent=_parent_qw(kw))
        return box

    @staticmethod
    def showinfo(title=None, message=None, **kw):
        _MessageBox._box(QtWidgets.QMessageBox.Information, title, message, kw).exec()
        return "ok"

    @staticmethod
    def showwarning(title=None, message=None, **kw):
        _MessageBox._box(QtWidgets.QMessageBox.Warning, title, message, kw).exec()
        return "ok"

    @staticmethod
    def showerror(title=None, message=None, **kw):
        _MessageBox._box(QtWidgets.QMessageBox.Critical, title, message, kw).exec()
        return "ok"

    @staticmethod
    def askyesno(title=None, message=None, **kw):
        b = _MessageBox._box(QtWidgets.QMessageBox.Question, title, message, kw)
        b.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
        return b.exec() == QtWidgets.QMessageBox.Yes

    @staticmethod
    def askokcancel(title=None, message=None, **kw):
        b = _MessageBox._box(QtWidgets.QMessageBox.Question, title, message, kw)
        b.setStandardButtons(QtWidgets.QMessageBox.Ok | QtWidgets.QMessageBox.Cancel)
        return b.exec() == QtWidgets.QMessageBox.Ok


messagebox = _MessageBox


# ------------------------------------------------------------------ fonts module
class _Font:
    def __init__(self, root=None, font=None, family=None, size=None, weight="normal",
                 slant="roman", **kw):
        _app()
        if font is not None:
            self.spec = tuple(font) if not isinstance(font, str) else (font, 9)
        else:
            self.spec = (family or _DEFAULT_FONT[0], size or 9) + \
                (("bold",) if weight == "bold" else ())

    def measure(self, text, displayof=None):
        return int(math.ceil(_text_w(str(text), self.spec)))

    def metrics(self, *options, **kw):
        m = _fm(self.spec)
        d = {"ascent": math.ceil(m.ascent()), "descent": math.ceil(m.descent()),
             "linespace": _line_h(self.spec), "fixed": 0}
        return d[options[0]] if options else d

    def actual(self, option=None):
        d = {"family": self.spec[0], "size": self.spec[1]}
        return d.get(option) if option else d


class _FontModule:
    Font = _Font

    @staticmethod
    def families(root=None):
        return tuple(QtGui.QFontDatabase.families())


font = _FontModule


# names some code checks with isinstance
Widget = Misc


# ---------------------------------------------------------------- page transitions
class _Transition(QtWidgets.QWidget):
    """Plays a page change on top of a widget using two still pictures (before and after),
    so the real widgets are never moved during the animation: smooth, and no tearing."""

    def __init__(self, host, old, new, mode, ms):
        super().__init__(host)
        self.old, self.new, self.mode, self.t = old, new, mode, 0.0
        self.ms, self.elapsed, self.last, self.frames = float(ms), 0.0, None, 0
        self.started = time.perf_counter()
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setGeometry(host.rect())
        self.raise_()
        self.show()
        # Stepped by frames, not only by the clock: if the app is busy for a moment (a new
        # page loading its data), the animation waits instead of jumping to its end.
        self.timer = QtCore.QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.timer.start(8)
        self.repaint()

    def _tick(self):
        now = time.perf_counter()
        if self.last is not None:
            self.elapsed += min((now - self.last) * 1000, 34.0)  # at most ~2 frames per step
        self.last = now
        x = min(1.0, self.elapsed / self.ms)
        self.t = 1 - (1 - x) ** 3  # fast start, gentle stop
        self.frames += 1
        self.repaint()
        if x >= 1.0:
            self._done()

    def stop(self):
        self.timer.stop()

    def _done(self):
        self.timer.stop()
        if self in _TRANSITIONS:
            _TRANSITIONS.discard(self)
            _ANIM_COUNT[0] += 1
            if os.environ.get("CS2OVERLAY_ANIM_LOG") or self.frames < 5 or _ANIM_COUNT[0] <= 2:
                print(f"page animation: {self.frames} frames in "
                      f"{(time.perf_counter() - self.started) * 1000:.0f} ms", flush=True)
        self.hide()
        self.deleteLater()

    def mousePressEvent(self, e):  # clicks during the animation are ignored
        e.accept()

    def wheelEvent(self, e):
        e.accept()

    def _shadow(self, p, x, h):
        grad = QtGui.QLinearGradient(x - 18, 0, x, 0)
        grad.setColorAt(0.0, QtGui.QColor(0, 0, 0, 0))
        grad.setColorAt(1.0, QtGui.QColor(0, 0, 0, 70))
        p.fillRect(QtCore.QRectF(x - 18, 0, 18, h), grad)

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        w, h, t = self.width(), self.height(), self.t
        if self.mode == "push":      # the new page slides in from the right, over the old
            x = round(w * (1 - t))
            p.drawPixmap(round(-w * 0.25 * t), 0, self.old)
            p.fillRect(0, 0, w, h, QtGui.QColor(0, 0, 0, int(70 * t)))
            self._shadow(p, x, h)
            p.drawPixmap(x, 0, self.new)
        elif self.mode == "pop":     # the old page slides out to the right, showing the new
            x = round(w * t)
            p.drawPixmap(round(-w * 0.25 * (1 - t)), 0, self.new)
            p.fillRect(0, 0, w, h, QtGui.QColor(0, 0, 0, int(70 * (1 - t))))
            self._shadow(p, x, h)
            p.drawPixmap(x, 0, self.old)
        else:                        # "fade": the new page fades in, rising a little
            p.drawPixmap(0, 0, self.old)
            p.setOpacity(t)
            p.drawPixmap(0, round(14 * (1 - t)), self.new)
        p.end()


_TRANSITIONS = set()
_ANIM_COUNT = [0]


def transition(widget, change, mode="push", ms=260, prepare=None):
    """Runs change() (which swaps what `widget` shows) and animates it: mode "push" (a page
    slides in from the right), "pop" (it slides back out) or "fade". prepare() runs after
    the change, just before the "after" picture is taken. Falls back to a plain change if
    anything goes wrong."""
    host = widget._qw
    try:
        for old_t in list(_TRANSITIONS):  # a new change ends a running one at once
            old_t._done()
        _layout_now()
        old = host.grab()
    except Exception:
        print("page animation skipped:")
        traceback.print_exc()
        change()
        return
    change()
    try:
        _layout_now()
        if prepare is not None:  # e.g. draw a picture now instead of a moment later
            prepare()
            _layout_now()
        if not host.isVisible() or host.width() < 2 or host.height() < 2:
            print("page animation skipped: the page is not on screen")
            return
        new = host.grab()
        _TRANSITIONS.add(_Transition(host, old, new, mode, ms))
    except Exception:
        traceback.print_exc()
