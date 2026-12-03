"""Bluetooth scanning through BlueZ over D-Bus. It never connects to or pairs with a device."""

import time

from . import faults, hardware
from .wifi import ScanUnavailable

RETRY_SECONDS = 30.0


def ble_refusal(name, text=""):
    """A short, fixable reason BlueZ refused to power on or start discovery."""
    name, text = str(name or ""), str(text or "").lower()
    if name.endswith(".Blocked") or "rfkill" in text or "blocked" in text:
        return "Bluetooth is switched off: run  sudo rfkill unblock bluetooth"
    if name.endswith((".AccessDenied", ".NotPermitted", ".NotAuthorized")):
        return "No Bluetooth permission: reboot once after installing"
    if name.endswith(".NotReady"):
        return "Bluetooth adapter is not ready: run  sudo rfkill unblock bluetooth"
    return "Bluetooth refused the scan (%s)" % (name.rsplit(".", 1)[-1] or "unknown")


class BleScanner:
    """BlueZ discovery over D-Bus; one long-lived connection keeps discovery on."""

    name = "BLE"

    def __init__(self):
        self.bus = self.adapter = None
        self.started = False
        self.adapter_path = None
        self.warning = ""
        self._retry_at = 0.0

    @staticmethod
    def _candidates(objects):
        external = {item["name"] for item in hardware.bluetooth_adapters() if item["external"]}
        paths = [str(path) for path, ifaces in objects.items() if "org.bluez.Adapter1" in ifaces]
        return sorted(paths, key=lambda path: (path.rsplit("/", 1)[-1] not in external, path))

    def _start_adapter(self, bus, path):
        adapter = None
        try:
            adapter = self.dbus.Interface(bus.get_object("org.bluez", path), "org.bluez.Adapter1")
            props = self.dbus.Interface(bus.get_object("org.bluez", path), "org.freedesktop.DBus.Properties")
            if not props.Get("org.bluez.Adapter1", "Powered"):
                props.Set("org.bluez.Adapter1", "Powered", self.dbus.Boolean(True))
            adapter.SetDiscoveryFilter({"Transport": self.dbus.String("le"),
                                        "DuplicateData": self.dbus.Boolean(True)})
        except self.dbus.exceptions.DBusException as exc:
            raise ScanUnavailable(ble_refusal(exc.get_dbus_name(), str(exc))) from exc
        try:
            adapter.StartDiscovery()
        except self.dbus.exceptions.DBusException as exc:
            if "InProgress" not in str(exc.get_dbus_name()):
                raise ScanUnavailable(ble_refusal(exc.get_dbus_name(), str(exc))) from exc
        return adapter

    def _select(self, bus, manager, paths):
        errors = []
        for path in paths:
            if self.started and path == self.adapter_path:
                self.warning = "; ".join(errors)
                self._retry_at = time.monotonic() + RETRY_SECONDS if errors else 0.0
                return
            try:
                adapter = self._start_adapter(bus, path)
            except ScanUnavailable as exc:
                errors.append("%s: %s" % (path.rsplit("/", 1)[-1], exc))
                continue
            self.close()
            self.bus, self.manager, self.adapter_path, self.adapter = bus, manager, path, adapter
            self.started = True
            self.warning = "; ".join(errors)
            self._retry_at = time.monotonic() + RETRY_SECONDS if errors else 0.0
            return
        if not paths:
            raise ScanUnavailable("No Bluetooth adapter found")
        raise ScanUnavailable("; ".join(errors))

    def open(self):
        """Connect to BlueZ and start LE discovery. Safe to call again after a refusal."""
        try:
            import dbus
        except ImportError as exc:
            raise ScanUnavailable("BLE needs python3-dbus") from exc
        self.dbus = dbus
        try:
            bus = dbus.SystemBus()
            manager = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
            objects = manager.GetManagedObjects(byte_arrays=True)
        except dbus.exceptions.DBusException as exc:
            if "AccessDenied" in str(exc.get_dbus_name()):
                raise ScanUnavailable(ble_refusal(exc.get_dbus_name())) from exc
            raise ScanUnavailable("Bluetooth service (bluetoothd) is not running") from exc
        self._select(bus, manager, self._candidates(objects))
        return self

    def scan(self):
        if not self.started:
            self.open()
        try:
            objects = self.manager.GetManagedObjects(byte_arrays=True)
        except self.dbus.exceptions.DBusException as exc:
            self.close()
            raise ScanUnavailable("Bluetooth service stopped") from exc
        paths = self._candidates(objects)
        properties = objects.get(self.adapter_path, {}).get("org.bluez.Adapter1", {})
        if not paths:
            pass  # No adapters visible at all: keep using the one we have.
        elif (self.adapter_path not in paths or ("Powered" in properties and not properties["Powered"])
                or ("Discovering" in properties and not properties["Discovering"])):
            bus, manager = self.bus, self.manager
            self.close()
            self._select(bus, manager, paths)
        elif paths and paths[0] != self.adapter_path and time.monotonic() >= self._retry_at:
            self._select(self.bus, self.manager, paths)
        elif paths and paths[0] == self.adapter_path:
            self.warning = ""
            self._retry_at = 0.0
        seen = []
        for path, interfaces in objects.items():
            device = interfaces.get("org.bluez.Device1")
            if not device or not str(path).startswith(str(self.adapter_path) + "/") or "RSSI" not in device:
                continue
            try:
                seen.append(self._record(device))
            except Exception:
                faults.note("Reading a Bluetooth device")
        return seen

    @staticmethod
    def _record(device):
        manufacturer = {int(k): bytes(v) for k, v in device.get("ManufacturerData", {}).items()}
        service_data = {str(k): bytes(v) for k, v in device.get("ServiceData", {}).items()}
        uuids = [str(u) for u in device.get("UUIDs", [])]
        name = str(device.get("Name", "")) if "Name" in device else ""
        return {"address": str(device.get("Address", "")).upper(),
                "address_type": 0 if str(device.get("AddressType", "random")) == "public" else 1,
                "rssi": int(device["RSSI"]), "name": name, "uuids": uuids,
                "manufacturer": manufacturer, "service_data": service_data,
                "tx_power": int(device["TxPower"]) if "TxPower" in device else None,
                "appearance": int(device["Appearance"]) if "Appearance" in device else None,
                "classic": "Class" in device and str(device.get("AddressType", "")) == "public"
                and not device.get("ManufacturerData") and not device.get("ServiceData")}

    def close(self):
        if self.started and self.adapter is not None:
            try:
                self.adapter.StopDiscovery()
            except Exception:
                pass
        self.started = False
        self.bus = self.adapter = None
        self.adapter_path = None


def probe():
    """Check D-Bus, BlueZ, and adapter visibility without powering or scanning an adapter."""
    try:
        import dbus
    except ImportError:
        return "python3-dbus is unavailable"
    try:
        bus = dbus.SystemBus()
        manager = dbus.Interface(bus.get_object("org.bluez", "/"), "org.freedesktop.DBus.ObjectManager")
        objects = manager.GetManagedObjects()
    except dbus.exceptions.DBusException as exc:
        return "BlueZ unavailable (%s)" % (exc.get_dbus_name().rsplit(".", 1)[-1] or "D-Bus error")
    adapter = next((path for path, interfaces in objects.items() if "org.bluez.Adapter1" in interfaces), None)
    return "adapter %s" % adapter if adapter else "no Bluetooth adapter found"
