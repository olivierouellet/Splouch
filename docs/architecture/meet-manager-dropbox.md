# Meet Manager drop box

> **Built** on the Pi (`server/routes/dropbox.py`, `install/scripts/dropbox.sh`). Not yet
> tried on a Pi with a real Meet Manager PC; see [Owed](#owed).

## Context

Official results reach the Pi when the operator exports the meet from Splash Meet Manager
(MM) as a `.lxf` and uploads it on `/mm` ([meet-manager-results.md](meet-manager-results.md)).
The drop box takes the browser out of that loop: a Windows share on the server Pi that
MM's PC saves the file into, and a watcher that reads it as if it had been uploaded.

It is also the receiving end that MM's **Live Results** needs, if it writes its Lenex file
per event ([meet-manager-ftp.md](meet-manager-ftp.md), decision gate): *No automatic
upload* with the share as its local folder. That makes the FTP receiver unnecessary
unless a site cannot use a Windows share.

## The share

- **Samba**, installed by `install.sh` (`apt-get install samba`). It writes
  `/etc/samba/smb.conf` with a single share, `dropbox`, at `~/SplouchData/dropbox`.
- **One login**, `meetmanager`: a system user with no shell and no home, with a Samba
  password only. The share writes as the service user (`force user`), so the server
  can delete what lands. No guest access (Windows 11 refuses guest shares anyway),
  SMB 2.1 or later, NetBIOS off. The PC reaches it as `\\splouch.local\dropbox`
  through mDNS, or by the Pi's address.
- **Off by default.** Settings → Meet Setup → *Meet Manager drop box* turns it on with a
  password, changes the password, and turns it off. It does this through
  `dropbox.sh enable|disable|status`, root-owned in `/usr/local/lib/splouch` and named in
  the sudo rule with those three arguments only. The password goes on stdin, never in
  the command line.
- **The Samba account is the switch.** `enable` creates it (and starts `smbd`); `disable`
  deletes it (and stops `smbd`). A reinstall therefore keeps the share on exactly when the
  account exists, and a fresh install, where the package starts `smbd` on its own, leaves
  it off.
- **No firewall change.** `ufw` admits everything on `eth0`, `eth1` and `wlan0` and
  nothing else, so port 445 is reachable from the venue LAN and not from the WireGuard
  link or beyond.
- `PROVISION_VERSION` is 6: an in-app update shows the reinstall banner, and until the
  reinstall the Settings card says the drop box is not installed.

## The watcher

A daemon thread started at boot, after the last meet is reloaded, looks at the folder every
5 s (`POLL_SECONDS`).

- **Settled files only.** Samba gives no "file complete" event. A file is taken once its
  size and modification time are the same across two looks.
- **Zip check.** A settled `.lxf` that does not open as a whole zip is kept, and is looked at
  again only when it changes, so a copy that stalled is not thrown away half-written. It is
  deleted once a newer meet file is read, or once it has held still for 10 minutes
  (`STALLED_SECONDS`).
- **Newest wins.** Each file is the whole meet, so only the newest settled meet file is
  read; older ones are deleted unread.
- **Same checks as an upload.** It is read through `update_meet_from`
  (`server/routes/settings.py`), the body of `/meet_update_file`: a meet must be loaded,
  the file must be the same type and the same `meet_uid`, and `_reload_same_meet` keeps
  the running heat, timers and console times. Another meet is refused and logged. One
  lock covers both paths, so an upload and a dropped file cannot interleave.
- **No meet chosen, a new meet.** With no meet loaded in Settings, the file is not refused:
  it is added to the meet files and loaded as the meet, as Settings → *Add Meet File* does
  (`add_meet_from`, under the same lock). From then on, files update that meet. `/mm`
  without a meet polls `/mm_status` and reloads once one is loaded.
- **A test session** makes the file wait in the folder until it ends.
- **Nothing stays.** Every meet file is deleted once read, whatever came of it. Anything
  else (PDFs, the Live Results index, subfolders' files) is deleted once settled, and links
  are removed without being followed. Over a meet day that keeps the SD card from filling.

## Showing it

- `/mm` shows *Last from the drop box* (time and file name), the refusal if there was one,
  and polls `/mm_status` every 5 s. A new file shows the same summary an upload does.
- The Settings card shows whether the share is on, the address and login to use, and the
  last file.

No change to `docs/api.md` or `docs/app.md`: `/mm_status` and the `/dropbox_*` routes are
operator-only, like `/mm`.

## Tests

`tests/test_meet_manager_dropbox.py`:

- a settled file updates the results and is deleted; a growing one waits;
- another meet is refused and the loaded one kept; with no meet, the file is added and
  loaded as the meet;
- a broken zip is kept, not re-read until it changes, then read;
- PDFs and files in subfolders go; links are removed and their targets left alone;
- only the newest meet file is read; a test session makes it wait;
- the panel's and the script's password rules agree; the routes are admin-only;
- the installer's `smb.conf` has one login and no guest.

## Owed

On a Pi with a Windows PC running MM:

- Reinstall over an existing install, then turn the share on and off from Settings; check
  `smbd` follows, and that a second reinstall keeps the state.
- Map `\\splouch.local\dropbox` from Windows 11, with *Remember my credentials*; export a
  `.lxf` into it straight from MM's export dialog; check `/mm`.
- Live Results with *No automatic upload* into the share: which files appear, and whether
  MM minds the watcher deleting them (the capture in
  [meet-manager-ftp.md](meet-manager-ftp.md)).
- A copy over a slow WiFi link: check that the settle rule does not take a file
  half-written.
