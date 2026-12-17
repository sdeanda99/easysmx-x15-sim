#!/usr/bin/env bash
# Optional one-line udev rule so x15-sim can create a virtual Xbox 360 pad.
# Without it the daemon still runs: the Unix socket and UDP 45822 stay up and
# telemetry reports "uinput_active":false.
set -euo pipefail

RULE='KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", TAG+="uaccess", OPTIONS+="static_node=uinput"'
RULE_PATH="/etc/udev/rules.d/99-easysmx-x15-uinput.rules"

if [[ "${EUID}" -ne 0 ]]; then
    echo "x15-sim works without this rule (socket + UDP only)." >&2
    echo "To enable /dev/uinput, re-run: sudo $0" >&2
    echo "Rule: ${RULE}" >&2
    exit 1
fi

printf '%s\n' "${RULE}" > "${RULE_PATH}"
udevadm control --reload-rules
if ! udevadm trigger --name-match=uinput; then
    udevadm trigger || true
fi

if [[ -n "${SUDO_USER:-}" ]] && ! id -nG "${SUDO_USER}" | grep -qw input; then
    usermod -aG input "${SUDO_USER}" || true
    echo "Added ${SUDO_USER} to group input. Log in again before opening /dev/uinput."
fi

echo "Installed ${RULE_PATH}"
echo "${RULE}"
