#!/usr/bin/env bash
# Bootstrap and run an isolated SX1262/GNSS hardware test on Raspberry Pi OS.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage:
  bash tools/pi-hardware-test.sh setup
  bash tools/pi-hardware-test.sh test COUNTRY

Run setup as your normal Pi user. It installs dependencies, enables SPI and
the hardware UART, disables the serial login console, and adds device groups.
Reboot, reconnect, then run test with your two-letter country code (e.g. US).
The test uses its own settings and logs, disables uploads, and runs in the
foreground. Stop it with Ctrl-C. It does not configure boot autostart.
EOF
}

if [[ $# -eq 1 && ( $1 == --help || $1 == -h ) ]]; then
    usage
    exit 0
fi
if [[ $# -lt 1 ]] || [[ $1 != setup && $1 != test ]]; then
    usage >&2
    exit 2
fi
if [[ $1 == setup && $# -ne 1 ]] || [[ $1 == test && ( $# -ne 2 || ! $2 =~ ^[A-Za-z]{2}$ ) ]]; then
    usage >&2
    exit 2
fi
if [[ $(id -u) -eq 0 ]]; then
    echo "Run this script as your normal Pi user, not root; setup uses sudo when needed." >&2
    exit 1
fi

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
test_dir="$HOME/.local/share/quartermaster-hardware-test"
venv="$test_dir/venv"

if [[ $1 == setup ]]; then
    if ! command -v raspi-config >/dev/null; then
        echo "raspi-config is required; use Raspberry Pi OS." >&2
        exit 1
    fi
    echo "Installing missing packages; already installed packages will not be upgraded."
    sudo apt-get update
    sudo apt-get install -y --no-upgrade python3-venv python3-pip python3-pil python3-serial \
        python3-dbus python3-spidev python3-libgpiod iw iproute2 network-manager bluez rtl-sdr
    mkdir -p "$test_dir"
    python3 -m venv --system-site-packages "$venv"
    "$venv/bin/python" -m pip install "$repo"
    user=$(id -un)
    for group in spi gpio dialout netdev bluetooth; do
        if getent group "$group" >/dev/null; then
            sudo usermod -aG "$group" "$user"
        else
            echo "Warning: group $group does not exist; check device permissions after reboot." >&2
        fi
    done
    echo "Enabling SPI and UART; disabling the UART login console."
    sudo raspi-config nonint do_spi 0
    sudo raspi-config nonint do_serial 2
    echo
    echo "Setup complete. Reboot and reconnect so SPI, UART and group changes take effect."
    echo "Then run: bash \"$repo/tools/pi-hardware-test.sh\" test YOUR_COUNTRY_CODE"
    exit 0
fi

if [[ ! -x "$venv/bin/quartermaster" ]]; then
    echo "Test environment not found. Run setup first." >&2
    exit 1
fi
country=${2^^}
export QUARTERMASTER_HOME="$test_dir/data"
export QUARTERMASTER_CONFIG="$test_dir/config.json"
export QUARTERMASTER_ACCOUNTS="$test_dir/accounts.json"

echo "Test settings and logs: $test_dir"
echo "Disconnect the e-Paper HAT for this test: its library uses the radio reset pin."
echo "The SX1262 chip-select mapping is unverified; an SPI device alone does not prove radio communication."
for device in /dev/spidev0.0 /dev/serial0; do
    if [[ ! -e $device ]]; then
        echo "Warning: $device is missing. Check SPI/UART setup and reboot." >&2
    elif [[ ! -r $device || ! -w $device ]]; then
        echo "Warning: no read/write access to $device. Check device groups and reconnect." >&2
    else
        echo "Accessible: $device"
    fi
done
echo "Make sure no other collector or service is using the HAT."
"$venv/bin/quartermaster" --set auto_upload false --set gps_source /dev/serial0 --set lora on --set country "$country"
"$venv/bin/quartermaster" --probe
echo "Starting the dashboard. GPS may need an outdoor view; press Ctrl-C to stop."
exec "$venv/bin/quartermaster" --dashboard
