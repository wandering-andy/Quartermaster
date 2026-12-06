"""Status screen for the Waveshare 2.13-inch e-Paper HAT (V4, 250x122) on the headless collector.

The panel is slow and black and white, so this is a counts-and-status page, not the interactive UI. It shows the same
numbers as the terminal dashboard and refreshes only when they change, at most once per interval.
"""

import time

from PIL import Image, ImageDraw, ImageFont

SIZE = (250, 122)  # landscape; the driver turns it onto the 122x250 glass
FONTS = ("DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf", "LiberationMono-Regular.ttf")


def _font(size):
    for name in FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _clock(seconds):
    hours, rest = divmod(max(0, int(seconds or 0)), 3600)
    return "%d:%02d" % (hours, rest // 60)  # no seconds, so a quiet minute does not trigger a refresh


def _rows(status, hat_state):
    running = status.get("state") == "running"
    adapters = status.get("adapters") or []
    wifi = ("X" if any(a.get("error") for a in adapters) else
            "+" if running and any(a.get("sweeps", 0) > 0 for a in adapters) else "-")
    bluetooth = "X" if status.get("ble_error") else "+" if running and status.get("ble_ready") else "-"
    aircraft = (status.get("adsb") or {}).get("state")
    air = ("+" if running and aircraft in ("running", "system") else
           "X" if aircraft in ("no_tools", "busy", "failed", "denied", "driver") else "-")
    mesh = (status.get("lora") or {}).get("state") or hat_state
    mesh_mark = ("+" if running and mesh == "listening" else
                 "X" if mesh in ("failed", "no_band", "missing", "denied", "busy") else "-")
    gps = status.get("gps") or {}
    gps_mark = "+" if gps.get("valid") and not status.get("gps_weak") else "-"
    details = []
    if gps.get("age_seconds") is not None:
        details.append("age %.1fs" % gps["age_seconds"])
    if gps.get("hdop") is not None:
        details.append("HDOP %.1f" % gps["hdop"])
    return [(wifi, "Wi-Fi", str(status.get("wifi", 0))),
            (bluetooth, "Bluetooth", str(status.get("ble", 0))),
            (air, "Aircraft", str(status["aircraft"]) if status.get("aircraft") is not None else "-"),
            (mesh_mark, "Mesh nodes", str(status["mesh"]) if status.get("mesh") is not None else "-"),
            (gps_mark, "GPS", " ".join(details) or "-")]


def render(status, hat_state=""):
    """Draw one status frame as a 1-bit image."""
    img = Image.new("1", SIZE, 1)
    draw = ImageDraw.Draw(img)
    label_font, small = _font(14), _font(10)
    for index, (mark, label, value) in enumerate(_rows(status, hat_state)):
        y = index * 20
        if mark == "+":
            draw.line((10, y + 9, 14, y + 13, 21, y + 5), fill=0, width=2)
        elif mark == "X":
            draw.line((11, y + 5, 20, y + 14), fill=0, width=2)
            draw.line((20, y + 5, 11, y + 14), fill=0, width=2)
        else:
            draw.line((11, y + 10, 20, y + 10), fill=0, width=2)
        draw.text((32, y + 1), label, font=label_font, fill=0)
        font = _font(10 if label == "GPS" else 14)
        if draw.textlength(value, font=font) > 116:
            font = _font(8)
            while value and draw.textlength(value, font=font) > 116:
                value = value[:-1]
        draw.text((187, y + 1), value, font=font, fill=0, anchor="ma")
    problem = status.get("failed") or status.get("error") or status.get("ble_error")
    footer = "! " + str(problem) if problem else "Runtime " + _clock(status.get("runtime", status.get("elapsed")))
    while footer and draw.textlength(footer, font=small) > SIZE[0] - 8:
        footer = footer[:-1]
    draw.text((4, 109), footer, font=small, fill=0)
    return img


def render_startup():
    """Draw a startup frame, distinct from a running collector's status."""
    img = Image.new("1", SIZE, 1)
    draw = ImageDraw.Draw(img)
    draw.text((SIZE[0] // 2, 34), "Quartermaster", font=_font(20), fill=0, anchor="mm")
    draw.text((SIZE[0] // 2, 75), "Starting...", font=_font(14), fill=0, anchor="mm")
    return img


class EpaperDisplay:
    """Throttled partial refresh with a periodic full refresh to clear ghosting."""

    def __init__(self, driver=None, interval=10.0, full_every=60, full_after=3600.0, clock=time.monotonic):
        self.interval, self.full_every, self.full_after, self.clock = interval, full_every, full_after, clock
        self.io = None
        try:
            if driver is None:
                from quartermaster.ui import epaper_spi

                self.io = epaper_spi.DisplayIO()
                driver = epaper_spi.load_driver(self.io)
            self.epd = driver
            if self.epd.init() not in (None, 0):
                raise OSError("display initialization failed")
            self.epd.Clear(0xFF)
        except Exception as exc:
            if self.io is not None:
                self.io.close()
            raise OSError("Cannot open the 2.13inch e-Paper HAT: %s" % exc) from exc
        self.last = self.last_bytes = None
        self.partials = 0
        self.last_full = self.clock()

    def show(self, img):
        data = img.tobytes()
        now = self.clock()
        if data == self.last_bytes or (self.last is not None and now - self.last < self.interval):
            return False
        buffer = self.epd.getbuffer(img)
        if self.last is None or self.partials >= self.full_every or now - self.last_full >= self.full_after:
            self.epd.init()
            self.epd.displayPartBaseImage(buffer)
            self.partials, self.last_full = 0, now
        else:
            self.epd.displayPartial(buffer)
            self.partials += 1
        self.last, self.last_bytes = now, data
        return True

    def close(self):
        try:
            self.epd.sleep()
        except Exception:
            pass
        finally:
            if self.io is not None:
                self.io.close()


class EpaperStatus:
    """Sink for headless.run: draws each status snapshot on the panel."""

    def __init__(self, display, rotation=0):
        self.display = display
        self.rotation = rotation

    def _show(self, frame):
        if self.rotation == 180:
            frame = frame.transpose(Image.Transpose.ROTATE_180)
        return self.display.show(frame)

    def startup(self):
        return self._show(render_startup())

    def update(self, status, hat_state=""):
        return self._show(render(status, hat_state))

    def close(self):
        self.display.close()
