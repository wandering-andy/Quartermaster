"""Coordination for Quartermaster's Pi SPI0 devices in the collector process."""

import threading

SPI0_LOCK = threading.RLock()
