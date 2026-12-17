# Shortcuts for scripts/tv.py. Run `make help` for the list.
# TV=crystal or TV=top limits a target to one TV (default: all).

TV ?= all
TVPY := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))scripts/tv.py

.DEFAULT_GOAL := on
# The Mac mini's hostname is kept out of the repo, one line in this file.
MINI_FILE := $(HOME)/.config/tvctl/mini-host

.PHONY: on off status pair log share help

on: ## Power the TVs on and show the Mac mini; safe to run again
	$(TVPY) $(TV) board

off: ## Power the TVs off
	$(TVPY) $(TV) off

status: ## Show power, volume and pairing
	$(TVPY) $(TV) status

pair: ## Re-pair; choose Allow on each TV within 45s
	$(TVPY) $(TV) pair

log: ## Show the last 40 lines of the action log
	$(TVPY) log

share: ## Open Screen Sharing to the Mac mini
	@test -s $(MINI_FILE) || { echo "put the Mac mini's hostname in $(MINI_FILE)"; exit 1; }
	open "vnc://$$(head -1 $(MINI_FILE))"

help: ## List these targets
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | sed -E 's/:.*## /\t/' | expand -t 10
