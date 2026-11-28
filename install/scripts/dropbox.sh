#!/usr/bin/env bash
# Splouch — the Meet Manager drop box: the Samba share `dropbox` that the PC
# running Splash Meet Manager writes the meet file into (server/routes/dropbox.py).
#
# Usage (must run as root):
#   dropbox.sh enable     password on stdin, one line: set it and start the share
#   dropbox.sh disable    stop the share and delete its account
#   dropbox.sh status     prints `on` or `off`
#
# Settings → Meet runs it through sudo. install.sh writes /etc/samba/smb.conf and
# creates the system user `meetmanager` (no shell, no home). The Samba account of
# that user, with its password, exists only while the share is on: install.sh
# keeps the share on across a reinstall exactly when the account is there.

set -euo pipefail
# Byte ranges in the password check below, whatever the locale's collation.
export LC_ALL=C

USER_NAME="meetmanager"
ACTION="${1:-}"

if [[ "$(id -u)" -ne 0 ]]; then
    echo "Must be run as root (sudo)." >&2
    exit 1
fi

if ! id "$USER_NAME" >/dev/null 2>&1 || ! command -v smbpasswd >/dev/null; then
    echo "The drop box is not installed on this Pi — run Reinstall." >&2
    exit 3
fi

has_account() {
    # Not `grep -q`: it stops reading at the first match, and under pipefail the
    # SIGPIPE that leaves pdbedit makes a found account read as missing.
    pdbedit -L 2>/dev/null | grep "^${USER_NAME}:" >/dev/null
}

case "$ACTION" in
    enable)
        IFS= read -r PASSWORD || true
        # The same rule as the panel's: printable ASCII, 8 to 64, no space at
        # either end.
        valid='^[!-~][ -~]{6,62}[!-~]$'
        if ! [[ $PASSWORD =~ $valid ]]; then
            echo "8 to 64 characters, no spaces at either end." >&2
            exit 2
        fi
        printf '%s\n%s\n' "$PASSWORD" "$PASSWORD" | smbpasswd -s -a "$USER_NAME" >/dev/null
        smbpasswd -e "$USER_NAME" >/dev/null
        systemctl enable --now smbd >/dev/null
        echo "on"
        ;;
    disable)
        systemctl disable --now smbd >/dev/null 2>&1 || true
        if has_account; then
            smbpasswd -x "$USER_NAME" >/dev/null
        fi
        echo "off"
        ;;
    status)
        if has_account && systemctl is-active --quiet smbd; then
            echo "on"
        else
            echo "off"
        fi
        ;;
    *)
        echo "Usage: dropbox.sh enable|disable|status" >&2
        exit 2
        ;;
esac
