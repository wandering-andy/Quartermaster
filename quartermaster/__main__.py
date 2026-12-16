"""Entry point for Quartermaster and its optional headless collector."""

import argparse
from contextlib import ExitStack
from functools import partial
import json
import os
import signal
import sys
import tempfile
import threading


def main(argv=None):
    parser = argparse.ArgumentParser(prog="quartermaster", description="Quartermaster wardriver")
    parser.add_argument("--display", choices=("cardputer", "st7735-128", "st7789-240", "st7789-320x240", "r36max"),
                        default=None, help="open the CardputerZero, Waveshare or R36MAX display")
    parser.add_argument("--headless", action="store_true", help="run the headless Linux collector in the background")
    parser.add_argument("--epaper", choices=("2in13-v4",), default=None,
                        help="show the headless collector's counts on a Waveshare 2.13inch e-Paper HAT (V4)")
    parser.add_argument("--oled", choices=("ssd1309",), default=None,
                        help="show the headless collector's counts on a 128x64 I2C OLED (address 0x3C)")
    parser.add_argument("--apply-settings", metavar="FILE", help=argparse.SUPPRESS)
    parser.add_argument("--no-splash", action="store_true", help="skip the startup screen")
    parser.add_argument("--probe", action="store_true", help="print the adapters and GPS ports found, then exit")
    parser.add_argument("--headless-wardrive", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--dashboard", action="store_true",
                        help="run in the foreground with live counts; Ctrl-C stops and saves logs")
    parser.add_argument("--stop", action="store_true", help="stop the background wardrive and finalize logs")
    parser.add_argument("--status", action="store_true", help="show whether a background wardrive is running")
    parser.add_argument("--_background-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--configure-uploads", action="store_true", help="securely enter or update upload keys")
    parser.add_argument("--upload", action="store_true", help="upload finished logs now using saved keys")
    parser.add_argument("--upload-status", action="store_true", help="show the finished-log upload queue without sending")
    parser.add_argument("--export", metavar="DIRECTORY", help="copy finished logs to an external directory")
    parser.add_argument("--show-config", action="store_true", help="show settings; secret values are redacted")
    parser.add_argument("--set", dest="settings", nargs=2, action="append", metavar=("KEY", "VALUE"),
                        help="set a validated setting, for example --set adsb off")
    parser.add_argument("--version", action="store_true", help="print the version, then exit")
    args = parser.parse_args(argv)
    os.umask(0o077)
    # iw and the other radio tools live in /usr/sbin. The launcher's PATH has it, but a login shell's PATH on
    # Raspberry Pi OS does not, and without it a `quartermaster` started from a terminal finds no Wi-Fi bands
    # and cannot scan.
    path = [d for d in os.environ.get("PATH", "/usr/bin:/bin").split(os.pathsep) if d]
    os.environ["PATH"] = os.pathsep.join(path + [d for d in ("/usr/sbin", "/sbin") if d not in path])

    from quartermaster import __version__
    from quartermaster.lora import sx1262
    from quartermaster.modes.engine import DEFAULT_ROOT
    from quartermaster.system import background, config, hardware, topboard
    if args.version:
        print(__version__)
        return 0
    headless = bool(args.headless or args.headless_wardrive or args.dashboard or args._background_worker
                    or args.epaper or args.oled)
    if headless and args.display:
        parser.error("headless options cannot be combined with --display")
    if args.epaper and args.oled:
        parser.error("choose one of --epaper and --oled")
    display = None if headless else (args.display or "cardputer")
    args.display = display
    cardputer = display == "cardputer"
    handheld = display == "r36max"
    cfg = config.load()
    board = topboard.TopBoard(cfg.get("top_board", "standard"), module=cfg.get("top_module", "none"), cardputer=cardputer)
    usb_gps_serial = os.environ.get("QUARTERMASTER_USB_GPS_SERIAL", "")

    def gps_ports():
        options = {"cardputer": cardputer and not board.active}
        if headless:
            options["pi_uart"] = True
        ports = hardware.gps_candidates(**options)
        if board.gps_enabled:
            port = board.gps_port()
            if port:
                ports.append({"path": port, "kind": "uart", "usb_id": "", "label": "PALPack GPIO GPS", "likely": True})
        if handheld and usb_gps_serial:
            from quartermaster.system import cp2104_gps
            ports.extend(cp2104_gps.candidate(usb_gps_serial))
        return ports
    if args.apply_settings:
        from quartermaster.online import bootconf

        applied, problems = bootconf.apply(args.apply_settings)
        for problem in problems:
            print("quartermaster.txt: %s" % problem, file=sys.stderr)
        print("quartermaster.txt applied: %s" % (", ".join(applied) or "nothing"))
        return 0
    if args.configure_uploads:
        return configure_uploads()
    if args.show_config:
        return show_config(config)
    if args.settings:
        return set_config(config, args.settings)
    if args.upload_status:
        return background.run_if_idle(DEFAULT_ROOT, lambda: upload_status(DEFAULT_ROOT),
                                      "Stop the wardrive before checking the upload queue.")
    if args.upload:
        return background.run_if_idle(DEFAULT_ROOT, lambda: upload_finished(DEFAULT_ROOT),
                                      "Stop the wardrive before uploading finished logs.")
    if args.export:
        return background.run_if_idle(DEFAULT_ROOT, lambda: export_finished(DEFAULT_ROOT, args.export),
                                      "Stop the wardrive before exporting finalized logs.")
    if args.stop:
        return background.stop(DEFAULT_ROOT)
    if args.status:
        return background.status(DEFAULT_ROOT)
    if args.probe:
        from quartermaster.aircraft import adsb
        from quartermaster.radio import ble

        print("display  %s" % (display or "headless"))
        for adapter in hardware.wifi_adapters():
            print("wifi  %(interface)s  %(label)s  bands=%(bands)s  usb=%(usb_id)s  driver=%(driver)s" % adapter)
        for adapter in hardware.stalled_usb_adapters():
            title, detail = hardware.stall_words(hardware.explain(adapter))
            print("wifi  (not starting)  %s  usb=%s  port=%s  %s" % (title, adapter["usb_id"], adapter["port"], detail))
        for port in gps_ports():
            print("gps   %(path)s  %(label)s" % port)
        if headless:
            dongles = hardware.rtl_sdr_dongles()
            decoder = adsb.find_decoder()
            print("adsb  %d RTL-SDR device(s); decoder %s" %
                  (len(dongles), decoder or "rtl_adsb/readsb not found"))
            print("ble   %s" % ble.probe())
        if board.gps_enabled:
            print("top   PALPack selected; USB scanner + GPIO GPS, manual power; LoRa cap probes paused")
        elif board.active:
            print("top   %s selected; Cap/Grove UART and LoRa cap probes paused" % board.label)
        elif cardputer:
            cap = sx1262.Cap()
            cap.start()
            cap.wait(10)
            print("lora  Cap LoRa-1262: %s" % ("found" if cap.found else sx1262.WORDS.get(cap.state, cap.state)))
        elif headless:
            hat = sx1262.WaveshareHat()
            hat.start()
            print("lora  Waveshare SX1262 HAT: %s" % ("SPI device present" if hat.found else "not found"))
        from quartermaster.lora import usbstick
        for stick in usbstick.find():
            print("lora  %s  usb=%s  port=%s  serial=%s" % (usbstick.label(stick), stick.product or "(no name)",
                                                           stick.port, stick.serial or "-"))
        return 0

    if args._background_worker:
        from quartermaster.modes import headless

        lock_fd = background.worker_root(DEFAULT_ROOT)
        if lock_fd is None:
            return 2
        stopped = threading.Event()
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

        def stop_worker(*_):
            stopped.set()

        for sig in signals:
            signal.signal(sig, stop_worker)
        try:
            return headless.run(stopped, on_started=background.worker_ready, **status_options(args))
        finally:
            background.finish_worker(DEFAULT_ROOT, lock_fd)

    if args.headless_wardrive or args.dashboard:
        from quartermaster.modes import headless

        lock_fd = background.acquire_foreground(DEFAULT_ROOT)
        if lock_fd is None:
            return 1
        stopped = threading.Event()
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        previous = {sig: signal.getsignal(sig) for sig in signals}

        def stop(*_):
            stopped.set()

        try:
            for sig in signals:
                signal.signal(sig, stop)
            return headless.run(stopped, **status_options(args))
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            background.release_foreground(DEFAULT_ROOT, lock_fd)

    if headless:
        extra = status_flag(args) + (("--no-splash",) if args.no_splash else ())
        return background.start(DEFAULT_ROOT, **({"extra": extra} if extra else {}))

    if not cardputer and cfg.get("gps_source") == "/dev/ttyS0":
        cfg["gps_source"] = "auto"  # A setting carried over from a Cardputer's Cap / Grove connector.
    linked_hat = not cardputer and not handheld and "QUARTERMASTER_HAT_FD" in os.environ
    with ExitStack() as cleanup:
        try:
            if cardputer:
                from quartermaster.ui.display import FramebufferDisplay
                from quartermaster.ui.keys import EvdevInput
                display = FramebufferDisplay()
                cleanup.callback(display.close)
                keyboard = EvdevInput()
            elif handheld:
                from quartermaster.ui.r36max import HandheldIO
                display = keyboard = HandheldIO()
            elif linked_hat:
                from quartermaster.ui.hat_link import HatLink
                display = keyboard = HatLink(args.display)
            else:
                # lgpio opens a notification FIFO relative to its working directory at import.
                # Keep the pipe private, then return to the caller's directory before opening logs.
                gpio_dir = cleanup.enter_context(tempfile.TemporaryDirectory(prefix="quartermaster-gpio-"))
                with ExitStack() as startup:
                    startup.callback(os.chdir, os.getcwd())
                    os.chdir(gpio_dir)
                    if "LG_WD" in os.environ:
                        startup.callback(os.environ.__setitem__, "LG_WD", os.environ.pop("LG_WD"))
                    from quartermaster.ui.hat import HatDisplay, HatInput
                    display = HatDisplay(args.display)
                    cleanup.callback(display.close)
                    keyboard = HatInput(buttons=False) if args.display == "st7789-320x240" else HatInput()
            cleanup.callback(keyboard.close)
        except (OSError, ImportError) as exc:
            print("Cannot open %s display or controls: %s" % (args.display, exc), file=sys.stderr)
            return 2
        intro = None
        if not cardputer and not handheld and cfg.get("hat_rotation", 0):
            from quartermaster.ui.orientation import apply
            apply(display, keyboard, cfg["hat_rotation"])
        # SDL display calls stay on the main thread, including any splash frames.
        if not handheld and not args.no_splash and cfg.get("splash", True):
            from quartermaster.ui.splash import Intro
            intro = Intro(display, None if cardputer else display.width)
            cleanup.callback(intro.stop)

        from quartermaster.lora import sx1262
        from quartermaster.online import updates_check
        from quartermaster.system import faults, selfupdate
        from quartermaster.logbook import wigle
        from quartermaster.ui.gfx import GREEN
        from quartermaster.modes.engine import DEFAULT_ROOT
        from quartermaster.logbook.gnss import GPS
        from quartermaster.system.power import Rails
        from quartermaster.ui.app import App, HardwareWatch
        faults.path = DEFAULT_ROOT / "errors.log"
        from quartermaster.alerts import tones
        try:
            (DEFAULT_ROOT / tones.SOUNDS).mkdir(parents=True, exist_ok=True)   # there to copy your own sounds into
        except OSError:
            pass
        from quartermaster.system.power import RAILS
        rails = Rails(()) if board.gps_enabled else Rails(RAILS[1:]) if board.active else Rails() if cardputer else Rails(())
        cleanup.callback(rails.restore_all)
        cleanup.callback(board.close)
        board.prepare()
        gps = GPS(cfg.get("gps_source", "auto"), candidates=gps_ports, rails=rails, power=cfg.get("gps_power", True))
        if board.active:
            gps.allow_uart = board.gps_enabled
            if board.gps_enabled:
                gps.uart_guard = board.gps_port
        stopped = threading.Event()
        worker = threading.Thread(target=gps.run, args=(stopped,), daemon=True, name="gps")
        worker.start()
        cleanup.callback(worker.join, 3)
        cleanup.callback(stopped.set)
        updates = updates_check.check if cardputer else updates_check.check_pi
        extra, watch = {}, {}
        if not cardputer and not handheld and cfg.get("pi_hat") == "hg":
            from quartermaster.system.hg_hat import HGHat
            hat = HGHat(args.display, selected=True)
            extra["diy_hat"], watch["battery_reader"] = hat, hat.battery
        if board.active:
            extra["top_board"] = board
        app = App(display, keyboard, gps, cfg, root=DEFAULT_ROOT, splash=not args.no_splash, intro=intro,
                  hw=HardwareWatch(gps_ports=gps_ports, **watch),
                  cap=sx1262.Cap(rails, cardputer=cardputer, reserved=board.active),
                  updates=None if handheld else updates, **extra)
        wigle.prune_empty(app.logs_dir)
        def stop(*_):
            app.running = False
            stopped.set()
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, stop)
        replaced = selfupdate.updated_from()
        if replaced and replaced != __version__:
            app.toast("Updated from %s to %s." % (replaced, __version__), GREEN, 6)
        app.run()
        if linked_hat and isinstance(getattr(app, "restart_for", None), str):
            # The app is updating in place. Keep only the HAT link across this exec.
            with display.link.dup() as link:
                cleanup.close()
                link.set_inheritable(True)
                os.environ["QUARTERMASTER_HAT_FD"] = str(link.fileno())
                try:
                    selfupdate.restart()
                finally:
                    os.environ.pop("QUARTERMASTER_HAT_FD", None)
            return 0
    if isinstance(getattr(app, "restart_for", None), str):
        selfupdate.restart()
    return 0


def configure_uploads():
    from getpass import getpass

    from quartermaster.online import accounts

    values = {}
    labels = {field: label for field, label, _ in accounts.FIELDS}
    print("Leave a key blank to keep its current value.")
    for field, _, _ in accounts.FIELDS:
        prompt = labels[field] + ": "
        value = input(prompt) if field == "wigle_name" else getpass(prompt)
        if value.strip():
            values[field] = value
    saved = accounts.update(values)
    ready = accounts.ready(saved)
    print("Upload keys saved securely. %d upload service(s) configured." % len(ready))
    return 0


def status_flag(args):
    """The flag pair that selects a status screen for the background worker, or ()."""
    if args.epaper:
        return ("--epaper", args.epaper)
    return ("--oled", args.oled) if args.oled else ()


def status_options(args):
    """Keyword arguments for headless.run; empty without a status screen."""
    try:
        if args.epaper:
            from quartermaster.lora import sx1262
            from quartermaster.system import config
            from quartermaster.ui.epaper import EpaperDisplay, EpaperStatus

            cfg = config.load(config.PATH)
            sink = EpaperStatus(EpaperDisplay(), rotation=cfg["epaper_rotation"])
            try:
                if not args.no_splash and cfg.get("splash", True):
                    sink.startup()
            except Exception:
                sink.close()
                raise
            radio = partial(sx1262.WaveshareRadio, chip_select=1)
            return {"status_sink": sink, "hat_factory": partial(sx1262.WaveshareHat, spi="/dev/spidev0.1", radio=radio)}
        if args.oled:
            from quartermaster.ui.oled import OledDisplay, OledStatus

            return {"status_sink": OledStatus(OledDisplay())}
    except (OSError, ImportError) as exc:
        # Collecting matters more than the screen, so carry on without it.
        print("Cannot open the status display: %s" % exc, file=sys.stderr)
    return {}


def show_config(config_module):
    cfg = config_module.load(config_module.PATH)
    if cfg.get("cluster_key"):
        cfg["cluster_key"] = "[configured]"
    print(json.dumps(cfg, indent=2, sort_keys=True))
    return 0


def set_config(config_module, assignments):
    cfg = config_module.load(config_module.PATH)
    settings = {key: (choices or []) for key, _, choices, _ in config_module.SETTINGS}
    updates = {}
    for key, raw in assignments:
        if key == "ignore":
            try:
                updates[key] = config_module.parse_ignore(raw)
            except ValueError:
                print("Invalid ignore list; use comma-separated names and MAC addresses", file=sys.stderr)
                return 2
            continue
        if key == "privacy_fence":
            try:
                updates[key] = config_module.parse_privacy_fence(raw)
            except ValueError:
                print("Invalid privacy_fence; use latitude,longitude,diameter_m or off", file=sys.stderr)
                return 2
            continue
        choices = settings.get(key)
        if not choices:
            print("Unknown or non-scalar setting: %s" % key, file=sys.stderr)
            return 2
        match = next(((value, label) for value, label in choices
                      if raw.casefold() in (str(value).casefold(), label.casefold())), None)
        if match is None:
            allowed = ", ".join("%s (%s)" % (value, label) for value, label in choices)
            print("Invalid value for %s. Choose: %s" % (key, allowed), file=sys.stderr)
            return 2
        updates[key] = match[0]
    cfg.update(updates)
    if "adsb" in updates:
        cfg["adsb_set"] = True
    if "country" in updates:
        cfg["country_set"] = True
    config_module.save(cfg, config_module.PATH)
    print("Updated %s: %s" % (config_module.PATH, ", ".join(sorted(updates))))
    return 0


def upload_status(root):
    from quartermaster.system import config
    from quartermaster.online import uploads

    status = uploads.Uploader(root, config.load()).status()
    print("Upload queue: %d finished file(s), %d pending upload(s); automatic %s." %
          (status["files"], status["waiting"], "on" if status["auto"] else "off"))
    for service, detail in status["services"].items():
        if detail["configured"] or detail["waiting"] or detail["sent"] or detail["refused"]:
            print("%s: %d pending, %d sent, %d refused%s" %
                  (detail["name"], detail["waiting"], detail["sent"], detail["refused"],
                   " (key configured)" if detail["configured"] else ""))
        else:
            print("%s: no key configured" % detail["name"])
    return 0


def upload_finished(root):
    from quartermaster.online import accounts, uploads
    from quartermaster.system import config

    cfg = config.load()
    saved = accounts.load()
    if not accounts.ready(saved):
        print("No upload keys are configured. Run `quartermaster --configure-uploads` first.")
        return 2
    uploader = uploads.Uploader(root, cfg)
    retry = uploader.run_pass()
    status = uploader.status()
    print("Checked %d finished log file(s); %d upload(s) remain pending." %
          (status["files"], status["waiting"]))
    for detail in status["services"].values():
        if detail["last"]:
            print("%s: %s" % (detail["name"], detail["last"]))
    return 1 if retry else 0


def export_finished(root, destination):
    from quartermaster.logbook import export_logs

    try:
        copied = export_logs.export(root, destination)
    except (OSError, ValueError) as exc:
        print("Could not export logs: %s" % (getattr(exc, "strerror", None) or exc))
        return 1
    print("Exported %d finished log file(s) to %s." % (len(copied), destination))
    if not copied:
        print("No finished log files were found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
