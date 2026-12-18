"""Demo links: lets the Demos page take a pasted (or dragged) link instead of a file.

What it understands
  * a direct download link to a demo: Valve replay links (http://replayNNN.valve.net/730/...
    .dem.bz2), FACEIT download links, or any other link that gives a .dem file, plain or packed
    as .bz2, .gz, .zip (and .zst if the optional 'zstandard' package is installed).
    The kind of packing is found from the file's first bytes, not from the name, so links
    without a file name work too.
  * a CS2 match share code (CSGO-xxxxx-xxxxx-xxxxx-xxxxx-xxxxx). resolve_share_code() asks
    Steam for its download link through the Steam app on this PC (steam/matchhistory.py).

Only the Python standard library is used. Nothing here touches the game.
"""

import bz2
import gzip
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

CS2_MAGIC = b"PBDEMS2\x00"
CHUNK = 256 * 1024
USER_AGENT = "Postround/1.0 (+demo download)"

SHARE_CODE_RE = re.compile(
    r"(?:steam://rungame/730/\d+/\+csgo_download_match(?:%20|\s+))?"
    r"(CSGO(?:-[A-Za-z0-9]{5}){5})", re.I)
URL_RE = re.compile(r"(https?://[^\s\"'<>]+)", re.I)


class LinkError(Exception):
    """A problem with a link, with a message that can be shown as it is."""


class ShareCodeNotSupported(LinkError):
    pass


class Cancelled(LinkError):
    def __init__(self):
        super().__init__("Download cancelled")


def classify(text):
    """('url', link) / ('sharecode', code) / (None, None) for pasted or dropped text."""
    text = (text or "").strip()
    if not text:
        return None, None
    m = SHARE_CODE_RE.search(text)
    if m:
        return "sharecode", "CSGO" + m.group(1)[4:]
    m = URL_RE.search(text)
    if m:
        return "url", m.group(1).rstrip(").,;]")
    if text.lower().startswith(("www.", "replay")) and " " not in text:
        return "url", "http://" + text
    return None, None


def resolve_share_code(code):
    """Turns a share code into a download link, by asking Steam (through the Steam app running
    on this PC, see steam/matchhistory.py). Can take a few seconds: call it off the window's
    thread. Raises LinkError with a readable message."""
    from cs2overlay.steam import matchhistory
    try:
        return matchhistory.demo_url_for_code(code)
    except matchhistory.HistoryError as exc:
        raise LinkError(str(exc)) from None


def _name_from(url, response):
    """A sensible .dem file name for the download."""
    name = ""
    cd = response.headers.get("Content-Disposition") or ""
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd, re.I)
    if m:
        name = urllib.parse.unquote(m.group(1))
    if not name:
        name = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(url).path))
    name = re.sub(r"[^\w.\-]+", "_", name).strip("._") or "demo"
    low = name.lower()
    for ext in (".bz2", ".gz", ".zip", ".zst"):
        if low.endswith(ext):
            name, low = name[:-len(ext)], low[:-len(ext)]
    if not low.endswith(".dem"):
        name += ".dem"
    return name[:120]


def _server_date(response):
    """The Last-Modified date the server gives for the file (unix time), or None."""
    from email.utils import parsedate_to_datetime
    try:
        stamp = parsedate_to_datetime(response.headers.get("Last-Modified")).timestamp()
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    return stamp if 1_300_000_000 < stamp < time.time() + 86400 else None


def _unique(folder, name):
    base, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}){ext}")
        n += 1
    return path


def download(url, folder, progress=None, cancel=None, timeout=30):
    """Downloads a demo link into `folder` and unpacks it. Returns the path of the .dem file.

    progress(phase, done_bytes, total_bytes or None) is called now and then, phase is
    'download' or 'unpack'. cancel() returning True stops it (raises Cancelled).
    Raises LinkError with a readable message when something goes wrong."""
    kind, value = classify(url)
    if kind == "sharecode":
        url = resolve_share_code(value)
    elif kind == "url":
        url = value
    else:
        raise LinkError("That doesn't look like a demo link")
    os.makedirs(folder, exist_ok=True)

    def check():
        if cancel and cancel():
            raise Cancelled()

    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        response = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            raise LinkError("The demo isn't there any more (Valve keeps match demos for "
                            "about a month)") from None
        if exc.code in (401, 403):
            raise LinkError("The site refused the download (the link may have expired; "
                            "copy a fresh one)") from None
        raise LinkError(f"The site answered with error {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise LinkError(f"Could not reach the site ({reason})") from None

    tmp = None
    try:
        with response:
            ctype = (response.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                raise LinkError("That link opens a web page, not a demo file. Right-click the "
                                "download button and choose 'Copy link address'.")
            try:
                total = int(response.headers.get("Content-Length") or 0) or None
            except ValueError:
                total = None
            name = _name_from(response.geturl() or url, response)
            stamp = _server_date(response)
            fd, tmp = tempfile.mkstemp(suffix=".part", dir=folder)
            done, last = 0, 0.0
            with os.fdopen(fd, "wb") as out:
                while True:
                    check()
                    try:
                        block = response.read(CHUNK)
                    except (OSError, ValueError) as exc:
                        raise LinkError(f"The download stopped ({exc})") from None
                    if not block:
                        break
                    out.write(block)
                    done += len(block)
                    now = time.time()
                    if progress and now - last > 0.1:
                        last = now
                        progress("download", done, total)
            if total and done < total:
                raise LinkError("The download stopped before the end; try again")
        if progress:
            progress("download", done, total or done)
        final = _unique(folder, name)
        _unpack(tmp, final, progress, check)
        if stamp:
            try:  # the file gets the server's date of the demo (about when the match ended)
                os.utime(final, (stamp, stamp))
            except OSError:
                pass
        return final
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _unpack(src, dest, progress, check):
    """Writes the .dem from the downloaded file `src` (packed or not) to `dest`."""
    with open(src, "rb") as f:
        head = f.read(8)
    size = os.path.getsize(src)
    part = dest + ".part"
    try:
        if head.startswith(CS2_MAGIC):
            os.replace(src, part)
        elif head.startswith(b"PBDEMS"):
            raise LinkError("That is an old CS:GO demo; only CS2 demos can be read")
        else:
            opener = _opener(src, head)
            with opener() as packed, open(part, "wb") as out:
                first, written = True, 0
                while True:
                    check()
                    try:
                        block = packed.read(CHUNK)
                    except (OSError, EOFError, ValueError) as exc:
                        raise LinkError(f"The downloaded file is damaged ({exc})") from None
                    if not block:
                        break
                    if first:
                        first = False
                        if not block.startswith(CS2_MAGIC):
                            raise LinkError("The download unpacked, but it isn't a CS2 demo")
                    out.write(block)
                    written += len(block)
                    if progress:
                        # how far into the packed file we are (good enough for a bar)
                        pos = _packed_pos(packed)
                        if pos is not None:
                            progress("unpack", pos, size)
                        elif packed.out_size:
                            progress("unpack", written, packed.out_size)
                if first:
                    raise LinkError("The downloaded file is empty")
        os.replace(part, dest)
    finally:
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass


def _packed_pos(stream):
    raw = getattr(stream, "_fp", None) or getattr(stream, "fileobj", None)
    try:
        return raw.tell() if raw is not None else None
    except (OSError, ValueError, AttributeError):
        return None


def _opener(src, head):
    """A function returning a readable stream of the unpacked bytes."""
    if head.startswith(b"BZh"):
        def open_bz2():
            raw = open(src, "rb")
            s = bz2.BZ2File(raw)
            s._fp = raw
            return _Closing(s, raw)
        return open_bz2
    if head.startswith(b"\x1f\x8b"):
        def open_gz():
            raw = open(src, "rb")
            s = gzip.GzipFile(fileobj=raw)
            s._fp = raw
            return _Closing(s, raw)
        return open_gz
    if head.startswith(b"PK\x03\x04"):
        def open_zip():
            z = zipfile.ZipFile(src)
            dems = [i for i in z.infolist() if i.filename.lower().endswith(".dem")]
            if not dems:
                z.close()
                raise LinkError("The zip file has no .dem inside")
            best = max(dems, key=lambda i: i.file_size)
            s = _Closing(z.open(best), z)
            s.out_size = best.file_size
            return s
        return open_zip
    if head.startswith(b"\x28\xb5\x2f\xfd"):
        try:
            import zstandard
        except ImportError:
            raise LinkError("This demo is packed as .zst. Run once:  py -3.12 -m pip install "
                            "zstandard   then try the link again") from None

        def open_zst():
            raw = open(src, "rb")
            s = zstandard.ZstdDecompressor().stream_reader(raw)
            return _Closing(s, raw, pos=raw)
        return open_zst
    raise LinkError("The link didn't give a demo file (unknown file type)")


class _Closing:
    """Context manager around an unpacking stream that also closes what it reads from."""

    def __init__(self, stream, *others, pos=None):
        self.stream, self.others = stream, others
        self.out_size = None  # unpacked size, when the format tells it (zip)
        self._fp = pos if pos is not None else getattr(stream, "_fp", None)

    def read(self, n):
        return self.stream.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for s in (self.stream,) + self.others:
            try:
                s.close()
            except Exception:
                pass
