#!/usr/bin/env bash
set -euo pipefail

interface="${1:-vcan0}"
if [[ ! "$interface" =~ ^[a-zA-Z0-9_-]{1,15}$ ]]; then
    printf 'Invalid interface name: %s\n' "$interface" >&2
    exit 1
fi

if [[ "$EUID" -ne 0 ]]; then
    exec sudo bash "$0" "$interface"
fi

# Built-in or manually loaded drivers can work even when modprobe cannot find a module.
if ! modprobe vcan; then
    printf 'modprobe failed; checking whether the vcan driver is already available.\n' >&2
fi

if ip link show dev "$interface" >/dev/null 2>&1; then
    if ! ip -details link show dev "$interface" | grep -qw vcan; then
        printf '%s exists but is not a vcan interface; refusing to change it.\n' "$interface" >&2
        exit 1
    fi
else
    ip link add dev "$interface" type vcan
fi
ip link set up dev "$interface"
ip -details link show dev "$interface"
