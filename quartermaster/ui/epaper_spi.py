"""SPI0 backend for the Waveshare 2.13-inch V4 driver, shared with the Pi LoRa HAT."""

from contextlib import ExitStack
import builtins
import importlib.util
import time
import types

from quartermaster.system.spibus import SPI0_LOCK


class DisplayIO:
    RST_PIN, DC_PIN, CS_PIN, BUSY_PIN = 17, 25, 8, 24

    def __init__(self):
        import gpiozero
        import spidev

        self._resources = ExitStack()
        try:
            self.reset = self._resources.enter_context(gpiozero.LED(self.RST_PIN))
            self.dc = self._resources.enter_context(gpiozero.LED(self.DC_PIN))
            self.busy = self._resources.enter_context(gpiozero.Button(self.BUSY_PIN, pull_up=False))
            self.spi = spidev.SpiDev()
            self._resources.callback(self.spi.close)
            self._open = False
        except Exception:
            self._resources.close()
            raise

    def digital_write(self, pin, value):
        if pin == self.RST_PIN:
            self.reset.on() if value else self.reset.off()
        elif pin == self.DC_PIN:
            self.dc.on() if value else self.dc.off()
        elif pin != self.CS_PIN:
            raise ValueError("Unexpected e-Paper GPIO %s" % pin)

    def digital_read(self, pin):
        if pin != self.BUSY_PIN:
            raise ValueError("Unexpected e-Paper input GPIO %s" % pin)
        return self.busy.value

    @staticmethod
    def delay_ms(delay):
        time.sleep(delay / 1000)

    def spi_writebyte(self, data):
        with SPI0_LOCK:
            self.spi.writebytes(data)

    def spi_writebyte2(self, data):
        with SPI0_LOCK:
            self.spi.writebytes2(data)

    def module_init(self):
        with SPI0_LOCK:
            if not self._open:
                self.spi.open(0, 0)
                self._open = True
            self.spi.mode = 0
            self.spi.no_cs = False
            self.spi.max_speed_hz = 4_000_000
        return 0

    def module_exit(self):
        self.close()

    def close(self):
        with SPI0_LOCK:
            self._resources.close()


def load_driver(io):
    """Load the vendor panel driver with a private GPIO/SPI backend, without importing its GPIO18 backend."""
    spec = importlib.util.find_spec("waveshare_epd.epd2in13_V4")
    if spec is None or spec.loader is None:
        raise ImportError("Waveshare epd2in13_V4 driver not found")
    module = importlib.util.module_from_spec(spec)
    original_import = builtins.__import__

    def driver_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 1 and name == "" and tuple(fromlist) == ("epdconfig",):
            return types.SimpleNamespace(epdconfig=io)
        return original_import(name, globals, locals, fromlist, level)

    # The vendor driver hard-codes a relative import instead of accepting an I/O object. Intercept only that
    # import in this module's builtins; other modules and concurrent imports retain Python's normal import lock.
    module.__dict__["__builtins__"] = dict(vars(builtins), __import__=driver_import)
    spec.loader.exec_module(module)
    return module.EPD()
