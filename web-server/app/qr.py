"""The join link and its QR code, for the admin page's stage view.

The PIN rides in the link's fragment (#game&pin=123456): browsers never send a fragment to a
server, so it reaches no log, and the page takes it out of the address bar once read. The
code comes from Nayuki's QR Code generator (app/vendor/qrcodegen.py, MIT, docs/vendor.md).
"""

from .vendor.qrcodegen import QrCode


def join_link(base, pin):
    """The link a phone opens to join: base is "https://rush.baysarb.com" or a local address."""
    return f"{base.rstrip('/')}/#game&pin={pin}"


def qr_code(text):
    """{"size": n, "path": d}: the QR code of text as one SVG path of unit squares, one per dark
    module, on an n x n grid. Error correction M: it still reads with about 15 % of it unreadable."""
    code = QrCode.encode_text(text, QrCode.Ecc.MEDIUM)
    n = code.get_size()
    path = "".join(f"M{x},{y}h1v1h-1z" for y in range(n) for x in range(n) if code.get_module(x, y))
    return {"size": n, "path": path}
