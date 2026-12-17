# bigboard-tvs

A Claude Code skill and command-line script for controlling two Samsung Tizen TVs over the local network. The TVs are the displays for a Mac mini connected by HDMI.

- `SKILL.md` - what Claude reads: TV details, commands, and the quirks found so far.
- `scripts/tv.py` - the control script. It runs on its own with [uv](https://docs.astral.sh/uv/); no install step.

## Use

```
scripts/tv.py all status
scripts/tv.py all on
scripts/tv.py top key exit && scripts/tv.py top key hdmi
scripts/tv.py crystal vol 15
scripts/tv.py all off
```

Run `scripts/tv.py --help` for every command.

A `Makefile` wraps the common ones: `make on`, `make off`, `make status`, and `make share` to open Screen Sharing to the Mac mini (put its hostname in `~/.config/tvctl/mini-host`). `make help` lists them all.

## Install as a skill

```
ln -s "$(pwd)" ~/.claude/skills/bigboard-tvs
```

## Setup on a new machine

1. List the TVs in `~/.config/tvctl/tvs.json`, keyed by the alias used on the command line:
   ```json
   {"crystal": {"ip": "192.168.1.20", "mac": "AA:BB:CC:DD:EE:01"},
    "top":     {"ip": "192.168.1.21", "mac": "AA:BB:CC:DD:EE:02"}}
   ```
   `mac` is the TV's Wi-Fi MAC; the IP is only a starting point, since the script follows the MAC.
2. Run `scripts/tv.py all pair` and choose Allow on each TV.

Access tokens are saved to `~/.config/tvctl/tokens.json` and the last known TV addresses to `~/.config/tvctl/hosts.json`. None of these files is stored in this repo. The TVs tie approval to the controlling machine's network identity, so pairing must be repeated if that machine's address changes.

## Action log

Every run appends its steps and timings to `~/.config/tvctl/tv.log`. `scripts/tv.py log [N]` shows the last N lines, the main steps print to the console as progress (`-q` hides them), and `-v` prints every logged step to stderr.
