"""Apply the display named in quartermaster.txt on the boot partition to /etc/quartermaster/display."""

import os
import re
import sys

IMAGE_PROFILES = ("st7735-128", "st7789-240")
PROFILES = IMAGE_PROFILES + ("st7789-320x240",)
ALIASES = {"1.44": "st7735-128", "1.44in": "st7735-128", "128": "st7735-128",
           "1.3": "st7789-240", "1.3in": "st7789-240", "240": "st7789-240",
           "2": "st7789-320x240", "2in": "st7789-320x240", "320": "st7789-320x240"}
BOOT_FILE = "/boot/firmware/quartermaster.txt"
DISPLAY_FILE = "/etc/quartermaster/display"


def parse(text):
    """The profile the last setting line names, None when no line names one; ValueError for an unknown display.

    A setting line is display=<name>, or any other line that ends with a HAT name."""
    chosen = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip().lower()
        setting = re.fullmatch(r"display\s*[=:]\s*(.*)", line)
        value = (setting.group(1) if setting else line).strip().strip("\"'").strip()
        value = ALIASES.get(value, value)
        if not setting and value not in PROFILES:
            value = re.split(r"[\s=:\"']+", value)[-1]
        if value in PROFILES:
            chosen = value
        elif setting:
            raise ValueError("unknown display %r, expected one of %s" % (value, ", ".join(PROFILES)))
    return chosen


def apply(boot_file=BOOT_FILE, display_file=DISPLAY_FILE):
    try:
        with open(boot_file, "rb") as handle:
            text = handle.read(65536).decode("utf-8-sig", "replace")
    except FileNotFoundError:
        return "no %s, keeping the current display" % boot_file
    try:
        profile = parse(text)
    except ValueError as exc:
        return "%s: %s, keeping the current display" % (boot_file, exc)
    if profile is None:
        return "%s names no display, keeping the current one" % boot_file
    try:
        with open(display_file) as handle:
            current = handle.readline().strip()
    except FileNotFoundError:
        current = None
    if current == profile:
        return "display is %s" % profile
    temporary = display_file + ".new"
    with open(temporary, "w") as handle:
        handle.write(profile + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o644)
    os.replace(temporary, display_file)
    return "display changed from %s to %s" % (current or "none", profile)


def main():
    print(apply())
    # python3 -I leaves this directory off sys.path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import boot_settings

        for line in boot_settings.apply(BOOT_FILE):
            print(line)
    except Exception as exc:
        print("quartermaster.txt settings were not applied: %s" % exc.__class__.__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
