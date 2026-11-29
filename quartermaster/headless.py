"""Headless wardrive runner for Linux hosts."""

import threading
from functools import partial
from pathlib import Path
import sys
import time

from . import config, faults, hardware, lora, uploads
from .engine import DEFAULT_ROOT, Wardrive
from .gnss import GPS


def _duration(seconds):
    seconds = max(0, int(seconds or 0))
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return "%02d:%02d:%02d" % (hours, minutes, seconds)


def dashboard(status, hat_state):
    gps = status.get("gps") or {}
    adapters = status.get("adapters") or []
    aircraft = status.get("adsb") or {}
    mesh = status.get("lora") or {}
    running = status.get("state") == "running"
    wifi_errors = [adapter for adapter in adapters if adapter.get("error")]
    wifi_state = "X" if wifi_errors else (
        "✓" if running and any(adapter.get("sweeps", 0) > 0 for adapter in adapters) else "-")
    ble_state = "X" if status.get("ble_error") else ("✓" if running and status.get("ble_ready") else "-")
    aircraft_state = aircraft.get("state")
    aircraft_mark = ("✓" if running and aircraft_state in ("running", "system") else
                     "X" if aircraft_state in ("no_tools", "busy", "failed", "denied", "driver") else "-")
    mesh_state = mesh.get("state") or hat_state
    mesh_mark = ("✓" if running and mesh_state == "listening" else
                 "X" if mesh_state in ("failed", "no_band", "missing", "denied", "busy") else "-")
    gps_mark = "✓" if gps.get("valid") and not status.get("gps_weak") else "-"
    gps_details = []
    if gps.get("age_seconds") is not None:
        gps_details.append("age %.1fs" % gps["age_seconds"])
    if gps.get("hdop") is not None:
        gps_details.append("HDOP %.1f" % gps["hdop"])

    def row(mark, name, value):
        return ("  {:^6} {:<12} {:^22}".format(mark, name, str(value))).rstrip()

    lines = [
        "Quartermaster | Raspberry Pi Zero 2 W | HEADLESS WARDRIVE",
        "Runtime %s | State %s" % (_duration(status.get("runtime", status.get("elapsed"))),
                                   str(status.get("state", "unknown")).upper()),
        "",
        row(wifi_state, "Wi-Fi", status.get("wifi", 0)),
        row(ble_state, "Bluetooth", status.get("ble", 0)),
        row(aircraft_mark, "Aircraft", status.get("aircraft") if status.get("aircraft") is not None else "-"),
        row(mesh_mark, "Mesh nodes", status.get("mesh") if status.get("mesh") is not None else "-"),
        row(gps_mark, "GPS", " | ".join(gps_details) or "-"),
        "",
        "Sightings %d | Skipped (GPS) %d" % (status.get("sightings", 0), status.get("skipped_no_fix", 0)),
    ]
    notices = []
    if not gps.get("valid") or status.get("gps_weak"):
        notices.append("GPS: %s | WiGLE rows wait for a usable GPS fix" %
                       ("Weak fix" if status.get("gps_weak") else
                        "Stale fix" if gps.get("status") == "stale" else "No fix"))
    for adapter in wifi_errors:
        notices.append("Wi-Fi %s: %s" % (adapter.get("interface", "radio"), adapter["error"]))
    if status.get("ble_error"):
        notices.append("Bluetooth: " + str(status["ble_error"]))
    if aircraft_mark == "X":
        notices.append("Aircraft: " + str(aircraft.get("detail") or aircraft_state))
    if mesh_mark == "X":
        notices.append("Mesh nodes: " + str(mesh.get("detail") or mesh.get("reason") or
                                           lora.WORDS.get(mesh_state, mesh_state)))
    if status.get("privacy_fence"):
        privacy = status["privacy_fence"]
        notices.append("Privacy fence: %s%s" % (privacy.upper(), " (not blocking without GPS)" if privacy == "unknown"
                                                else ""))
    if notices:
        lines.extend(("", *["  " + notice for notice in notices]))

    if status.get("failed"):
        lines.extend(("", "ERROR", "  " + str(status["failed"])))
    elif status.get("error"):
        lines.extend(("", "NOTICE", "  " + str(status["error"])))
    upload = status.get("upload")
    if upload is not None:
        lines.extend(("", "UPLOADS"))
        lines.append("  %d keys | %d pending | automatic %s" % (
            upload.get("keys", 0), upload.get("waiting", 0), "on" if upload.get("auto") else "off"))
        current = upload.get("current")
        if current:
            lines.append("  Sending %s to %s" % (current[0], current[1]))
    paths = [status.get(key) for key in ("log", "mesh_log", "aircraft_log") if status.get(key)]
    if paths:
        lines.extend(("", "OUTPUT", *["  " + str(path) for path in paths]))
    lines.extend(("", "Press Ctrl-C to stop and finalize logs."))
    return "\n".join(lines)


def run(stop_event, root=DEFAULT_ROOT, cfg=None, gps_factory=GPS, drive_factory=Wardrive,
    hat_factory=lora.WaveshareHat, uploader_factory=uploads.Uploader, output=print, stdout=None, terminal=None,
    refresh=1.0, plain_interval=15.0, on_started=None, status_sink=None):
    root = Path(root)
    cfg = config.load() if cfg is None else dict(cfg)
    faults.path = root / "errors.log"
    ports = partial(hardware.gps_candidates, cardputer=False, pi_uart=True)
    gps = gps_factory(cfg.get("gps_source", "auto"), candidates=ports, rails=None, power=False)
    hat = hat_factory()
    hat.start(cfg.get("lora", "auto") is not False)
    gps_stopped = threading.Event()
    gps_thread = threading.Thread(target=gps.run, args=(gps_stopped,), daemon=True, name="gps")
    drive = drive_factory(cfg, gps, root=root, nodes=None, cap=hat, display_profile="headless")
    uploader = None
    stdout = stdout or sys.stdout
    terminal = stdout.isatty() if terminal is None else terminal
    last_plain = 0.0
    started = time.monotonic()
    try:
        gps_thread.start()
        try:
            drive.start()
        except (OSError, RuntimeError) as exc:
            stop_event.set()
            reason = str(exc).strip() or type(exc).__name__
            output("Cannot start wardrive: %s" % reason)
            return 1
        uploader = uploader_factory(root, cfg, active=drive.active_log)
        uploader.start()
        if on_started is not None:
            on_started()
        while not stop_event.is_set():
            status = drive.status()
            status["runtime"] = time.monotonic() - started
            status["upload"] = uploader.status()
            if status_sink is not None:
                try:
                    status_sink.update(status, hat.state)
                except Exception as exc:
                    # A failing screen must never stop the wardrive.
                    output("Status display stopped: %s" % exc)
                    status_sink.close()
                    status_sink = None
            if terminal:
                stdout.write("\x1b[H\x1b[2J" + dashboard(status, hat.state) + "\n")
                stdout.flush()
            elif time.monotonic() - last_plain >= plain_interval:
                output(dashboard(status, hat.state))
                last_plain = time.monotonic()
            stop_event.wait(refresh)
    finally:
        stop_event.set()
        if status_sink is not None:
            status_sink.close()
        try:
            drive.stop()
        finally:
            try:
                if uploader is not None:
                    try:
                        if cfg.get("auto_upload", False):
                            uploader.run_pass()
                    finally:
                        uploader.stop()
            finally:
                gps_stopped.set()
                gps_thread.join(timeout=3)

    output("Wardrive stopped: %d Wi-Fi/Bluetooth rows logged." % drive.rows)
    paths = list(drive.log_paths)
    paths.extend(path for path in (drive.aircraft_path, drive.mesh_path) if path is not None)
    for path in paths:
        output("Saved %s" % path)
    if drive.failed:
        output(drive.failed)
    return 0