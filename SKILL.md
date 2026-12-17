---
name: bigboard-tvs
description: Control the two Samsung 65" TVs on the home network that serve as displays for the "bigboard" Mac mini - power on/off, switch to the HDMI (Mac mini) input, volume, mute, remote keys, app launching. Use when the user mentions the TVs, the big board, the Mac mini's screens, or asks to turn them on/off, change input, or adjust volume.
---

# Bigboard TVs

Two identical Samsung UN65U7900F (2025, Tizen) TVs, driven over the LAN with the bundled script. They are the displays for a Mac mini connected by HDMI.

| Alias | TV's own name |
|---|---|
| `crystal` | 65" Crystal UHD |
| `top` | Top65” |

Addresses and other details of this particular network are kept out of the repo: the TVs' IPs and Wi-Fi MACs are in `~/.config/tvctl/tvs.json` (which the script reads), and the Mac mini's hostname and the MacBook's observed network identities are in `~/.config/tvctl/local-notes.md`. Read those files when you need the values; do not copy them into this folder.

The Mac mini advertises SSH and Screen Sharing, but SSH from this machine is not set up (no host key or login configured), so do not assume you can run commands on it. Ask the user before attempting to connect.

## Script

```
~/.claude/skills/bigboard-tvs/scripts/tv.py <crystal|top|all> <command> [args]
```

It is a self-contained `uv` script; run it directly. It exits non-zero and prints `<tv>: error: ...` if any TV fails.

| Command | Effect |
|---|---|
| `status` | Power state, volume, mute, paired yes/no. Read-only. |
| `on` / `off` | Power. Checks state first, so safe to repeat. |
| `board` | Power on, then Exit, TV, HDMI (5s apart) to show the Mac mini. Safe to repeat: every run ends on the same input. `"input_keys"` in a TV's `tvs.json` entry overrides the key sequence. |
| `key hdmi` | Switch to the HDMI input (the Mac mini). |
| `key NAME [NAME...]` | Any remote key: `home`, `source`, `exit`, `return`, `up`, `down`, `left`, `right`, `enter`, `menu`, `volup`, `voldown`, `mute`, `power`. |
| `vol` / `vol N` / `vol up|down [steps]` | Read, set (0-100) or step the volume. |
| `mute [on|off]` | Toggle or set mute. |
| `app [name|id]` | Launch an app; no argument lists known names. |
| `text "..."` | Type into the focused on-screen text field. |
| `pair` | Request remote access; someone must choose Allow on the TV within 45s. |

## Retries

Added 2026-12-11. The Allow wait has worked on Crystal; the connection and key retries have not yet triggered. A websocket connection is attempted 3 times, 3s apart. If the TV accepts the connection but stays silent for 8s, the script assumes an Allow prompt is on screen, says so, and waits another 45s on the same connection, so any key command (including `board`) recovers from lapsed pairing as long as someone presses Allow. A batch of keys is retried up to 3 times if the socket drops, resuming at the key that failed so toggles such as `power` and `hdmi` are never sent twice.

## Action log

Every run appends its steps to `~/.config/tvctl/tv.log`: `BEGIN <command>`, address resolution, each power-state poll during `on` with elapsed time (`t=+6.1s power=standby`), wake-on-LAN packets, websocket connects, each key sent, and `END ok|error in N.Ns: <result>`. `tv.py log [N]` prints the last N lines (default 40); The main steps (power polls, wake-on-LAN, keys, waits) are also printed to the console as progress lines like `[  6.1s] crystal: on: t=+6.1s power=standby`; `-q` hides them and `-v` prints every logged step to stderr instead. Read the log to see which steps and delays a sequence actually needed before hard-coding it into a fixed script. The file is trimmed to its newer half when it passes 1 MB.

## Common tasks

- **Show the Mac mini on both TVs:** `tv.py all board` (or `make on`). Do not press HDMI on its own to "fix" a TV; use `board`, which is repeatable.
- **Something is drawn over the Mac's picture** (an ad, a channel list, a menu): send `key exit`, then `key hdmi` if it lands on TV Plus. If the Mac's menu bar is full width and the odd thing is inside that picture, it is on the Mac mini, not the TV.
- **Close an app:** `curl -X DELETE http://<ip>:8001/api/v2/applications/<appId>`; a GET on the same URL shows `running` and `visible`.
- **Shut the board down:** `tv.py all off`.
- **Makefile:** `make on` (runs `board`), `make off`, `make status`, `make pair`, `make log`, and `make share`, which opens Screen Sharing to the Mac mini (hostname read from `~/.config/tvctl/mini-host`). `TV=crystal` or `TV=top` limits a target to one TV.
- **Check before acting:** run `tv.py all status` first; most commands need `power=on` and `paired=yes`.

## Things to know

- **The TVs do not report their current input.** After `key hdmi` the script only confirms the key was sent. Ask the user to confirm what the screen shows rather than claiming the switch worked.
- **`key hdmi` cycles, so never rely on it alone.** Each press moves to the next input, and a TV already on the Mac mini moves off it; repeated Exit + HDMI runs made the two TVs alternate on 2026-12-17. The repeatable sequence is Exit, TV, HDMI: `key tv` selects the TV source directly, and one HDMI press from there lands on the Mac mini. The user confirmed on Crystal that running TV, HDMI twice in a row ended on the Mac mini both times. The direct key `hdmi1` did not bring up the Mac mini on Crystal (it was left on the home screen).
- **If a TV stays on the home screen** after `key hdmi`, send `key exit` and then `key hdmi` again (this fixed Top65”). If that still fails, the TV probably sees no active HDMI device: check that the Mac mini is awake and its cable is connected. `key source` opens the on-screen source list for manual navigation with arrow keys and `enter`.
- **Pairing is tied to this Mac's network identity.** Tokens live in `~/.config/tvctl/tokens.json`, but on 2026-12-09 both TVs stopped honouring them after the MacBook's IP and private Wi-Fi MAC changed overnight: connections open, the TV shows an Allow prompt, and the script reports "no answer from the TV". `status` still says `paired=yes` because it only checks that a token file entry exists. Confirmed by the action log on 2026-12-11: pairing made on 12-10 under the Mac's hardware MAC was refused the next morning, when the Mac appeared with a different IP and a private, rotating MAC (values in `local-notes.md`). The fix is to re-run `pair` (someone presses Allow) after making the identity stable: Wi-Fi private address set to Fixed on the Mac, or Access Notification turned Off on each TV (Settings > Connection > External Device Manager > Device Connect Manager; path unverified).
- **One physical remote controls both TVs**, so the user finds it awkward. Prefer doing everything through the script, one TV at a time. When both TVs show the same prompt, a single remote press answers both.
- **Never press the power key on a TV that is still starting.** Wake-on-LAN alone turns both TVs on, but Crystal reports `standby` for a while afterwards. On 2026-12-17 the old `on` pressed power as soon as it saw `standby`, which switched Crystal back off, twice; it came on once a wake packet was left alone. `on` now repeats wake-on-LAN (safe) and presses power only if the TV is still in standby 30s after the first packet, then waits 30s. Changed 2026-12-17 and not yet run from cold. Do not launch apps to wake a TV: it does not work and leaves the app running.
- **Script location:** this skill folder is a git repo at `~/sandbox/bigboard-tvs`, linked into `~/.claude/skills/`. The repo is public on GitHub, so keep addresses, hostnames, tokens and log excerpts out of it.
- **The TVs get their addresses from DHCP, and the script follows them.** Each run checks that the TV at the last known IP has the expected MAC; if not, it finds the MAC in the ARP table, prints `address changed ...`, and remembers the new IP in `~/.config/tvctl/hosts.json`. The IPs in `tvs.json` may therefore be stale. This only works while the TV is on the same subnet and answering on the network; a TV that is fully off and has moved cannot be found until it is powered on by hand.
- **`power=unreachable` can be a Wi-Fi blip.** The TVs sometimes miss a request (pings of 300 ms seen). Re-run `status` once before concluding a TV is off.
- **Untested so far:** `on` from fully off (uses wake-on-LAN over Wi-Fi), `vol N`, `mute`, `text`, and `app`. Both TVs have reported volume 0, which may mean audio goes elsewhere; treat volume readings with suspicion until confirmed.
- Changing input, power or volume affects what people in the room see. Do what was asked and no more.
