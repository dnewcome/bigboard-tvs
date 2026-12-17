#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.9"
# dependencies = ["websocket-client>=1.6"]
# ///
"""Control the two Samsung (Tizen) TVs on the LAN.

Usage: tv.py <tv> <command> [args]     tv = an alias from tvs.json | all

  status                 power state and volume
  pair                   request remote access (accept the prompt on the TV)
  on | off               power (idempotent: checks state first)
  board                  power on, then Exit, TV, HDMI to show the Mac mini.
                         Safe to repeat: every run ends on the same input.
  vol [N | up | down]    show volume, set to N (0-100), or step
  mute [on | off]        toggle, or set explicitly
  key NAME [NAME...]     send remote keys, e.g. key home / key up up enter
  app [NAME | ID]        launch an app; no argument lists known names
  text "some text"       type into the focused on-screen text field

  tv.py log [N]          show the last N (default 40) lines of the action log

Every step (state polls, wake-on-LAN packets, keys, results, timings) is
appended to ~/.config/tvctl/tv.log. The main steps are also printed as progress
with elapsed time; -q hides them, -v prints every logged step to stderr instead.
"""
import base64
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import websocket

# The TVs are listed in a file outside the repo, e.g.
#   {"crystal": {"ip": "192.168.1.20", "mac": "AA:BB:CC:DD:EE:01"},
#    "top":     {"ip": "192.168.1.21", "mac": "AA:BB:CC:DD:EE:02"}}
# The keys are the aliases used on the command line; mac is the TV's Wi-Fi MAC.
TVS_FILE = Path.home() / ".config" / "tvctl" / "tvs.json"
TVS = {}
APPS = {
    "netflix": "3201907018807",
    "youtube": "111299001912",
    "prime": "3201910019365",
    "disney": "3201901017640",
    "hulu": "3201601007625",
    "appletv": "3201807016597",
    "spotify": "3201606009684",
    "plex": "3201512006963",
}
TOKEN_FILE = TVS_FILE.parent / "tokens.json"
HOSTS_FILE = TOKEN_FILE.parent / "hosts.json"
LOG_FILE = TOKEN_FILE.parent / "tv.log"
LOG_MAX_BYTES = 1_000_000
VERBOSE = False
QUIET = False
T0 = time.time()
CONNECT_TRIES = 3  # websocket connection attempts before giving up
ALLOW_WAIT = 45    # seconds to wait for someone to choose Allow on the TV
KEY_TRIES = 3      # attempts to deliver a batch of keys
ON_TIMEOUT = 120     # seconds to wait for a TV to report "on"
STANDBY_GRACE = 30   # seconds after the first wake packet before trying the power key
POWER_KEY_WAIT = 30  # seconds to wait after a power key press before any other step
BOARD_KEYS = ["EXIT", "TV", "HDMI"]  # see the board command
BOARD_KEY_GAP = 5    # seconds between those keys; the TV needs time to change source
BOARD_SETTLE = 8  # seconds between power-on and the first key; a guess, see the log
CLIENT_NAME = base64.b64encode(b"tvctl").decode()
RC_URL = "/upnp/control/RenderingControl1"
RC_SVC = "urn:schemas-upnp-org:service:RenderingControl:1"


class TVError(Exception):
    pass


# ---------- action log ----------
def log(name, msg, show=False):
    """Append one timestamped step to the log; never let logging break a command.

    show=True also prints the step to the console as progress (unless -q).
    """
    now = time.time()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 1000):03d}"
    line = f"{stamp} {name}: {msg}"
    if VERBOSE:
        print(line, file=sys.stderr, flush=True)
    elif show and not QUIET:
        print(f"[{now - T0:5.1f}s] {name}: {msg}", flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_MAX_BYTES:
            lines = LOG_FILE.read_text().splitlines(keepends=True)
            LOG_FILE.write_text("".join(lines[len(lines) // 2:]))  # drop the older half
        with LOG_FILE.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ---------- token storage ----------
def load_tokens():
    try:
        return json.loads(TOKEN_FILE.read_text())
    except FileNotFoundError:
        return {}


def save_token(name, token):
    tokens = load_tokens()
    tokens[name] = token
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(tokens, indent=2))
    os.chmod(TOKEN_FILE, 0o600)


# ---------- REST (port 8001, no auth) ----------
def info(tv, timeout=3):
    for _ in range(2):  # the TVs are on Wi-Fi and occasionally miss a request
        try:
            with urllib.request.urlopen(f"http://{tv['ip']}:8001/api/v2/", timeout=timeout) as r:
                return json.load(r)["device"]
        except (OSError, ValueError, KeyError):
            continue
    return None


# ---------- address tracking (the TVs get their IPs from DHCP) ----------
def norm_mac(mac):
    return ":".join(f"{int(p, 16):02x}" for p in mac.split(":"))


def arp_lookup(mac, subnet):
    """Find the IP currently holding this MAC, or None."""
    subprocess.run(["ping", "-c", "2", "-t", "2", subnet + ".255"],
                   capture_output=True)  # nudges devices into the ARP table
    out = subprocess.run(["arp", "-an"], capture_output=True, text=True).stdout
    for m in re.finditer(r"\((\d+\.\d+\.\d+\.\d+)\) at ([0-9a-fA-F:]+)", out):
        try:
            if norm_mac(m.group(2)) == norm_mac(mac):
                return m.group(1)
        except ValueError:
            continue
    return None


def resolve(name, tv):
    """Point tv['ip'] at wherever the TV is now; remember it if it moved."""
    try:
        hosts = json.loads(HOSTS_FILE.read_text())
    except (FileNotFoundError, ValueError):
        hosts = {}
    tv["ip"] = hosts.get(name, tv["ip"])
    d = info(tv)
    if d and norm_mac(d.get("wifiMac", "0:0:0:0:0:0")) == norm_mac(tv["mac"]):
        log(name, f"resolve: {tv['ip']} answers with the expected MAC")
        return
    log(name, f"resolve: {tv['ip']} " + ("answers with a different MAC" if d else "does not answer")
        + "; searching the ARP table", show=True)
    found = arp_lookup(tv["mac"], tv["ip"].rsplit(".", 1)[0])
    log(name, f"resolve: ARP lookup for {tv['mac']} -> {found or 'not found'}", show=True)
    if found and found != tv["ip"]:
        print(f"{name}: address changed {tv['ip']} -> {found}", file=sys.stderr)
        tv["ip"] = found
        hosts[name] = found
        HOSTS_FILE.parent.mkdir(parents=True, exist_ok=True)
        HOSTS_FILE.write_text(json.dumps(hosts, indent=2))


def power_state(tv):
    d = info(tv)
    return d.get("PowerState", "on") if d else "unreachable"


# ---------- UPnP volume (port 9197, no auth) ----------
def soap(tv, action, args=""):
    body = (
        '<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
        f'<u:{action} xmlns:u="{RC_SVC}"><InstanceID>0</InstanceID><Channel>Master</Channel>'
        f"{args}</u:{action}></s:Body></s:Envelope>"
    )
    req = urllib.request.Request(
        f"http://{tv['ip']}:9197{RC_URL}",
        data=body.encode(),
        headers={"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{RC_SVC}#{action}"'},
    )
    if action.startswith("Set"):
        log(tv.get("name", "?"), f"upnp {action} {re.sub('<[^>]+>', ' ', args).strip()}")
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.read().decode()
    except OSError as e:
        raise TVError(f"volume service unavailable ({e}); is the TV on?")


def get_volume(tv):
    m = re.search(r"<CurrentVolume>(\d+)<", soap(tv, "GetVolume"))
    return int(m.group(1)) if m else None


def get_mute(tv):
    m = re.search(r"<CurrentMute>(\w+)<", soap(tv, "GetMute"))
    return m.group(1) in ("1", "true") if m else None


# ---------- remote-control websocket (port 8002, token auth) ----------
def local_identity(tv):
    """This machine's IP and MAC as the TV sees them (pairing is tied to them)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((tv["ip"], 9))  # no packet is sent; this only picks the route
        ip = s.getsockname()[0]
        s.close()
        out = subprocess.run(["ifconfig"], capture_output=True, text=True).stdout
        for block in re.split(r"\n(?=\S)", out):
            if re.search(rf"inet {re.escape(ip)}\b", block):
                m = re.search(r"ether ([0-9a-f:]+)", block)
                return f"ip={ip} mac={m.group(1) if m else 'unknown'}"
        return f"ip={ip} mac=unknown"
    except OSError:
        return "unknown"


def connect(name, tv, pairing=False):
    token = load_tokens().get(name)
    if not token and not pairing:
        raise TVError(f"not paired yet. Run: tv.py {name} pair")
    url = f"wss://{tv['ip']}:8002/api/v2/channels/samsung.remote.control?name={CLIENT_NAME}"
    if token:
        url += f"&token={token}"
    log(name, f"websocket: connecting to {tv['ip']}:8002 "
              + ("with saved token" if token else "without a token (pairing)")
              + f"; this machine: {local_identity(tv)}")
    for attempt in range(1, CONNECT_TRIES + 1):
        try:
            # The TV uses a self-signed certificate, so verification is not possible.
            ws = websocket.create_connection(url, timeout=5, sslopt={"cert_reqs": ssl.CERT_NONE})
            break
        except (OSError, websocket.WebSocketException) as e:
            log(name, f"websocket: connect attempt {attempt}/{CONNECT_TRIES} failed ({e})", show=True)
            if attempt == CONNECT_TRIES:
                raise TVError(f"cannot connect after {CONNECT_TRIES} attempts ({e})")
            time.sleep(3)
    ws.settimeout(ALLOW_WAIT if pairing else 8)
    waited_for_allow = pairing
    try:
        while True:
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                if waited_for_allow:
                    raise
                # Silence here means the TV is asking on screen whether to allow us.
                waited_for_allow = True
                log(name, f"no answer yet: the TV is probably showing an Allow prompt. "
                          f"Choose Allow on the TV (waiting up to {ALLOW_WAIT}s)", show=True)
                ws.settimeout(ALLOW_WAIT)
                continue
            msg = json.loads(raw)
            event = msg.get("event")
            if event == "ms.channel.connect":
                new = msg.get("data", {}).get("token")
                if new and new != token:
                    save_token(name, str(new))
                    log(name, "websocket: TV issued a new token (saved)", show=waited_for_allow)
                log(name, "websocket: connected")
                return ws
            if event in ("ms.channel.unauthorized", "ms.channel.timeOut"):
                raise TVError(f"access not granted ({event}). Run: tv.py {name} pair")
    except (websocket.WebSocketTimeoutException, websocket.WebSocketConnectionClosedException):
        ws.close()
        raise TVError("no answer from the TV (prompt not accepted, or TV asleep)")
    except TVError:
        ws.close()
        raise


def send_keys(name, tv, keys):
    keys = [k.upper() if k.upper().startswith("KEY_") else "KEY_" + k.upper() for k in keys]
    sent = 0  # keys already delivered are not repeated on a retry (some are toggles)
    for attempt in range(1, KEY_TRIES + 1):
        ws = connect(name, tv)
        try:
            while sent < len(keys):
                ws.send(json.dumps({
                    "method": "ms.remote.control",
                    "params": {"Cmd": "Click", "DataOfCmd": keys[sent], "Option": "false",
                               "TypeOfRemote": "SendRemoteKey"},
                }))
                log(name, f"key sent: {keys[sent]}", show=True)
                sent += 1
                time.sleep(0.25)
            return
        except (OSError, websocket.WebSocketException) as e:
            log(name, f"key {keys[sent]} failed on attempt {attempt}/{KEY_TRIES} ({e})", show=True)
            if attempt == KEY_TRIES:
                raise TVError(f"could not send {keys[sent]} after {KEY_TRIES} attempts ({e})")
            time.sleep(2)
        finally:
            ws.close()


def send_text(name, tv, text):
    ws = connect(name, tv)
    try:
        ws.send(json.dumps({
            "method": "ms.remote.control",
            "params": {"Cmd": base64.b64encode(text.encode()).decode(), "DataOfCmd": "base64",
                       "TypeOfRemote": "SendInputString"},
        }))
        log(name, f"text sent ({len(text)} chars)")
        time.sleep(0.25)
    finally:
        ws.close()


def wake_on_lan(tv):
    packet = b"\xff" * 6 + bytes.fromhex(tv["mac"].replace(":", "")) * 16
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    for _ in range(3):
        s.sendto(packet, ("255.255.255.255", 9))
        s.sendto(packet, (tv["ip"].rsplit(".", 1)[0] + ".255", 9))
    s.close()


# ---------- commands ----------
def run(name, tv, cmd, args):
    if cmd == "status":
        state = power_state(tv)
        line = f"power={state}"
        if state == "on":
            try:
                line += f" volume={get_volume(tv)} muted={get_mute(tv)}"
            except TVError:
                pass
        line += " paired=" + ("yes" if name in load_tokens() else "no")
        return line

    if cmd == "pair":
        print(f"{name}: accept the prompt on the TV screen (45s)...", flush=True)
        connect(name, tv, pairing=True).close()
        if name not in load_tokens():
            raise TVError("connected, but the TV issued no token")
        return "paired"

    if cmd == "off":
        state = power_state(tv)
        log(name, f"off: power={state}", show=True)
        if state != "on":
            return "already off"
        send_keys(name, tv, ["POWER"])
        return "turning off"

    if cmd == "on":
        state = power_state(tv)
        log(name, f"on: t=+0.0s power={state}", show=True)
        if state == "on":
            return "already on"
        # Converge on "on" without toggling by accident. Wake-on-LAN is safe to
        # repeat, so it is the first resort whenever the TV is not on. The power
        # key is a toggle: a TV that is still starting reports "standby" for a
        # while, and pressing power then switches it back off (seen on Crystal,
        # 2026-12-17). So the key is pressed only after the TV has had
        # STANDBY_GRACE seconds since the first wake packet, and then not again
        # for POWER_KEY_WAIT seconds.
        start = time.time()
        deadline = start + ON_TIMEOUT
        first_wol = last_wol = pressed_until = 0
        last_error = "TV never answered on the network"
        first = True
        while time.time() < deadline:
            if not first:
                state = power_state(tv)
                log(name, f"on: t=+{time.time() - start:.1f}s power={state}", show=True)
            first = False
            if state == "on":
                return "on"
            now = time.time()
            if now < pressed_until:
                pass  # a power key press is still taking effect
            elif state == "standby" and first_wol and now - first_wol > STANDBY_GRACE:
                try:
                    send_keys(name, tv, ["POWER"])
                    pressed_until = time.time() + POWER_KEY_WAIT
                    last_error = "power key sent but the TV stayed in standby"
                except TVError as e:
                    last_error = f"awake on the network but refused the power key: {e}"
                    log(name, f"on: {last_error}", show=True)
                    time.sleep(3)
            elif now - last_wol > 6:
                wake_on_lan(tv)
                last_wol = now
                first_wol = first_wol or now
                log(name, f"on: wake-on-LAN sent to {tv['mac']} (6 packets)", show=True)
                if state == "standby":
                    last_error = "wake-on-LAN sent but the TV stayed in standby"
            time.sleep(2)
        raise TVError(f"did not turn on ({last_error})")

    if cmd == "board":
        if args and args != ["force"]:  # "force" is accepted for old habits; it changes nothing
            raise TVError("usage: board")
        was = run(name, tv, "on", [])
        if was != "already on":
            log(name, f"board: waiting {BOARD_SETTLE}s for the TV to finish starting", show=True)
            time.sleep(BOARD_SETTLE)
        # The HDMI key cycles and the TV cannot say which input it is on, so
        # pressing HDMI alone alternates between runs. Instead go to a known
        # place first: Exit closes any overlay, TV selects the TV source
        # directly, and one HDMI press from there lands on the first HDMI input
        # with a device. The same keys give the same result on every run.
        # "input_keys" in tvs.json overrides the sequence for a TV.
        keys = tv.get("input_keys") or BOARD_KEYS
        for i, key in enumerate(keys):
            if i:
                time.sleep(BOARD_KEY_GAP)
            send_keys(name, tv, [key])
        return "on; sent " + ", ".join(k.lower() for k in keys)

    if cmd == "vol":
        if not args:
            return f"volume={get_volume(tv)}"
        if args[0] in ("up", "down"):
            n = int(args[1]) if len(args) > 1 else 1
            send_keys(name, tv, ["VOLUP" if args[0] == "up" else "VOLDOWN"] * n)
            return f"volume {args[0]} x{n}"
        level = int(args[0])
        if not 0 <= level <= 100:
            raise TVError("volume must be 0-100")
        soap(tv, "SetVolume", f"<DesiredVolume>{level}</DesiredVolume>")
        return f"volume={get_volume(tv)}"

    if cmd == "mute":
        want = {"on": True, "off": False}.get(args[0]) if args else not get_mute(tv)
        if want is None:
            raise TVError("usage: mute [on|off]")
        soap(tv, "SetMute", f"<DesiredMute>{int(want)}</DesiredMute>")
        return "muted" if want else "unmuted"

    if cmd == "key":
        if not args:
            raise TVError("usage: key NAME [NAME...]")
        send_keys(name, tv, args)
        return "sent " + " ".join(args)

    if cmd == "text":
        if not args:
            raise TVError('usage: text "some text"')
        send_text(name, tv, " ".join(args))
        return "text sent"

    if cmd == "app":
        if not args:
            return "known apps: " + ", ".join(sorted(APPS))
        app_id = APPS.get(args[0].lower(), args[0])
        req = urllib.request.Request(
            f"http://{tv['ip']}:8001/api/v2/applications/{app_id}", data=b"", method="POST")
        log(name, f"app: POST /api/v2/applications/{app_id}")
        try:
            urllib.request.urlopen(req, timeout=8).read()
        except OSError as e:
            raise TVError(f"could not launch {args[0]} ({e})")
        return f"launched {args[0]}"

    raise TVError(f"unknown command '{cmd}'")


def main():
    global VERBOSE, QUIET
    if "-v" in sys.argv[1:] or "--verbose" in sys.argv[1:]:
        VERBOSE = True
    if "-q" in sys.argv[1:] or "--quiet" in sys.argv[1:]:
        QUIET = True
    sys.argv = [a for a in sys.argv if a not in ("-v", "--verbose", "-q", "--quiet")]
    if len(sys.argv) >= 2 and sys.argv[1].lower() == "log":
        try:
            n = int(sys.argv[2]) if len(sys.argv) > 2 else 40
            print("".join(LOG_FILE.read_text().splitlines(keepends=True)[-n:]), end="")
        except FileNotFoundError:
            print(f"no log yet ({LOG_FILE})", file=sys.stderr)
        except ValueError:
            print("usage: tv.py log [N]", file=sys.stderr)
            return 2
        return 0
    if len(sys.argv) < 3 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return 0 if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help") else 2
    target, cmd, args = sys.argv[1].lower(), sys.argv[2].lower(), sys.argv[3:]
    try:
        TVS.update(json.loads(TVS_FILE.read_text()))
    except (FileNotFoundError, ValueError) as e:
        print(f"cannot read the TV list {TVS_FILE} ({e}); see the comment above TVS_FILE "
              "in this script for the format", file=sys.stderr)
        return 2
    names = list(TVS) if target == "all" else [target]
    if any(n not in TVS for n in names):
        print(f"unknown tv '{target}' (choose: {', '.join(TVS)}, all)", file=sys.stderr)
        return 2
    failed = False
    for n in names:
        TVS[n]["name"] = n
        started = time.time()
        log(n, "BEGIN " + " ".join([cmd] + (["(text)"] if cmd == "text" else args)))
        try:
            resolve(n, TVS[n])
            result = run(n, TVS[n], cmd, args)
            log(n, f"END ok in {time.time() - started:.1f}s: {result}")
            print(f"{n}: {result}")
        except (TVError, ValueError) as e:
            failed = True
            log(n, f"END error in {time.time() - started:.1f}s: {e}")
            print(f"{n}: error: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
