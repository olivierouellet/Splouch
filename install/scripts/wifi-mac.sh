#!/usr/bin/env bash
# Splouch — set the Wi-Fi address (MAC) a saved Wi-Fi profile connects with, to
# borrow the address of a device that already accepted a captive portal, and
# reconnect with it.
#
# Usage (must run as root):
#   wifi-mac.sh UUID MAC    MAC: AA:BB:CC:DD:EE:FF, in capitals
#   wifi-mac.sh UUID ""     back to the Pi's own address
#
# Settings → Network runs it through sudo when NetworkManager refuses the service
# user: a profile made as root (Raspberry Pi Imager, raspi-config, the desktop)
# can only be changed by root, and some Pis let only root reconnect it. The
# script is the check: a Wi-Fi profile's UUID
# and a MAC address, and nothing else, reach nmcli.

set -euo pipefail

UUID="${1:-}"
MAC="${2:-}"

if [[ "$(id -u)" -ne 0 ]]; then
    echo "Must be run as root (sudo)." >&2
    exit 1
fi

if [[ $# -ne 2 ]]; then
    echo "Usage: wifi-mac.sh UUID MAC" >&2
    exit 2
fi

if ! [[ $UUID =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
    echo "Not a profile UUID: $UUID" >&2
    exit 2
fi

if [[ -n $MAC ]] && ! [[ $MAC =~ ^([0-9A-F]{2}:){5}[0-9A-F]{2}$ ]]; then
    echo "Not a MAC address: $MAC" >&2
    exit 2
fi

if [[ "$(nmcli -g connection.type connection show "$UUID")" != "802-11-wireless" ]]; then
    echo "Not a Wi-Fi profile: $UUID" >&2
    exit 2
fi

nmcli connection modify "$UUID" 802-11-wireless.cloned-mac-address "$MAC"
# The new address only takes effect on a fresh association.
nmcli connection up "$UUID"
echo "Wi-Fi address of $UUID set to ${MAC:-the default}."
