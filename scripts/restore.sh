#!/usr/bin/env bash
# Restores the original state by removing hailo.raw sysext.
# Run this to completely remove the Hailo-8 driver extension.

set -euo pipefail

# --- Parse CLI arguments ---
FORCE=0
for arg in "$@"; do
    case "$arg" in
        --force) FORCE=1 ;;
        --help)
            echo "Usage: sudo ./restore.sh [OPTIONS]"
            echo ""
            echo "Options:"
            echo "  --force    Proceed even if hailo_pci is in use (requires reboot afterward)"
            echo "  --help     Show this help"
            exit 0
            ;;
        *)
            echo "ERROR: unknown option: $arg (see --help)" >&2
            exit 2
            ;;
    esac
done

# hailo_init_script_lookup
#
# Locate any registered TrueNAS init script related to this fork (matches
# "hailo-preinit", "hailo-postinit", or ".config/hailo" in the command/script
# field). Used here to find the entry to deregister. install.sh carries an
# identical copy (see the comment there for why it is inlined rather than
# sourced); tests/test_script_helpers.py keeps the two copies identical.
#
# Prints:
#   <id>|<when>|<enabled>  if found (when=PREINIT/POSTINIT/...; enabled=True/False)
#   (empty)                if no matching script is registered
#   error                  if midclt is unreachable / response unparseable
#
# Always exits 0; callers branch on the printed token.
hailo_init_script_lookup() {
    local result
    # Use %-formatting (not f-strings): the surrounding bash uses single
    # quotes for the python source so we can't put `'` inside the python
    # body, and an f-string with `"` keys would need `\"` escapes that
    # don't parse inside f-string `{}` blocks.
    result=$(midclt call initshutdownscript.query 2>/dev/null \
        | python3 -c '
import sys, json
try:
    scripts = json.load(sys.stdin)
    for s in scripts:
        cmd = s.get("command", "") or s.get("script", "")
        if "hailo-preinit" in cmd or "hailo-postinit" in cmd or ".config/hailo" in cmd:
            print("%s|%s|%s" % (s["id"], s.get("when", ""), s.get("enabled", False)), end="")
            sys.exit(0)
except Exception:
    print("error", end="")
' 2>/dev/null) || result=error
    printf '%s' "$result"
}

echo "=== Removing Hailo-8 sysext ==="

# Pre-check: refuse to proceed if hailo_pci is in use unless --force is given.
# A held module means the backing .ko and libraries will be pulled out from
# under running consumers, leaving a half-state that confuses on next operation.
NEEDS_REBOOT=0
if lsmod 2>/dev/null | awk '$1 == "hailo_pci" {f = 1} END {exit !f}'; then
    REFCNT=$(lsmod | awk '$1 == "hailo_pci" {print $3}')
    if [ "${REFCNT:-0}" -gt 0 ]; then
        echo "hailo_pci is currently in use (refcount: ${REFCNT})."
        # Show which processes hold the device open
        if command -v fuser >/dev/null 2>&1; then
            PIDS=$(fuser /dev/hailo* 2>/dev/null | tr -s ' ') || true
            if [ -n "$PIDS" ]; then
                echo "  PIDs using /dev/hailo*: ${PIDS}"
                # Try to name the processes
                for pid in $PIDS; do
                    PNAME=$(ps -p "$pid" -o comm= 2>/dev/null) || PNAME="(unknown)"
                    echo "    PID ${pid}: ${PNAME}"
                done
            fi
        fi
        if [ "$FORCE" = "0" ]; then
            echo ""
            echo "ERROR: Refusing to remove sysext while hailo_pci is in use." >&2
            echo "  Stop the consuming process first (e.g. docker stop frigate)," >&2
            echo "  then re-run this script." >&2
            echo "  Or pass --force to remove anyway (reboot required afterward)." >&2
            exit 1
        fi
        echo ""
        echo "WARNING: --force given. Proceeding despite active consumers."
        echo "  The module will remain loaded in memory until reboot."
        echo "  A REBOOT IS REQUIRED to cleanly unload hailo_pci."
        NEEDS_REBOOT=1
    fi

    if [ "$NEEDS_REBOOT" = "0" ]; then
        echo "Unloading hailo_pci module..."
        if ! rmmod hailo_pci; then
            echo "WARNING: rmmod hailo_pci failed unexpectedly."
            if [ "$FORCE" = "0" ]; then
                echo "ERROR: Cannot unload module. Pass --force to continue anyway." >&2
                exit 1
            fi
            echo "  Continuing due to --force. A REBOOT IS REQUIRED."
            NEEDS_REBOOT=1
        fi
    fi
fi

# Remove the hailo sysext symlink and unmerge to drop the /usr overlay. Plain
# `systemd-sysext refresh` would re-merge any other active sysexts (e.g. the
# NVIDIA sysext on TrueNAS SCALE) instead of dropping ours cleanly, so unmerge
# everything first and re-merge the survivors below. The hailo.raw image itself
# lives on the data pool and is removed with the persistent config further down.
echo "Removing hailo sysext..."
rm -f /run/extensions/hailo.raw
systemd-sysext unmerge 2>/dev/null || true

# Re-merge any remaining sysexts (e.g. NVIDIA) that were deactivated by
# the earlier `systemd-sysext unmerge`. Without this, co-installed sysexts
# stay unmerged until the next reboot.
if ls /run/extensions/*.raw >/dev/null 2>&1; then
    echo "Re-merging remaining sysexts..."
    systemd-sysext refresh 2>/dev/null || echo "WARNING: Failed to re-merge remaining sysexts"
    ldconfig 2>/dev/null || true
fi

echo ""
echo "=== Restore complete ==="

# --- Clean up persistence ---
echo ""
echo "=== Cleaning up persistence ==="

# Deregister init script (preinit or legacy postinit). Treat midclt errors
# as "not found" — there's nothing safe to do if we can't query, and a stale
# entry the user can clean up manually beats a half-finished restore.
INIT_LOOKUP=$(hailo_init_script_lookup)
if [ "$INIT_LOOKUP" = "error" ]; then
    echo "WARNING: Could not query TrueNAS middleware — skipping init script deregistration"
    INIT_ID=""
else
    INIT_ID="${INIT_LOOKUP%%|*}"
fi

if [ -n "$INIT_ID" ]; then
    midclt call initshutdownscript.delete "$INIT_ID" 2>/dev/null \
        && echo "Init script deregistered (id: ${INIT_ID})" \
        || echo "WARNING: Failed to deregister init script"
elif [ "$INIT_LOOKUP" != "error" ]; then
    echo "No init script found to deregister"
fi

# Remove persistent config
for d in /mnt/*/.config/hailo; do
    if [ -d "$d" ]; then
        echo "Removing persistent config: $d"
        rm -rf "$d"
    fi
done

echo "Persistence cleanup complete"

# An install from before in-place activation copied the image under /usr on
# the boot pool. It is left alone on purpose (removal means a writable /usr),
# so say so rather than let it look like a half-finished uninstall.
LEGACY_RAW=/usr/share/truenas/sysext-extensions/hailo.raw
if [ -f "$LEGACY_RAW" ]; then
    echo ""
    echo "Note: ${LEGACY_RAW} is a copy an older install left on the boot pool."
    echo "  Nothing reads it, and the next TrueNAS update removes it. To remove it"
    echo "  sooner, see \"Unused boot-pool copy\" in docs/troubleshooting.md."
fi

if [ "$NEEDS_REBOOT" = "1" ]; then
    echo ""
    echo "============================================================"
    echo "  WARNING: hailo_pci was still in use when removed."
    echo "  The module remains loaded in memory but its backing files"
    echo "  are gone. A REBOOT IS REQUIRED to fully clean up."
    echo "  Stop any Hailo consumers (e.g. Frigate) before rebooting."
    echo "============================================================"
fi
