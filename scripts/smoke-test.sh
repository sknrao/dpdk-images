#!/bin/sh
# Smoke test that runs inside a built image, without hugepages or real NICs:
#
#   docker run --rm -v "$PWD/scripts:/scripts:ro" IMAGE sh /scripts/smoke-test.sh
#
# The CPU must support the image's cpu_instruction_set. Exits non-zero on any failure.
set -eu

INFO=/etc/dpdk-build-info.json
LIB_DIR=/usr/local/lib
FORWARD_SECONDS=5
TIMEOUT_SECONDS=60

LOG=$(mktemp)
trap 'rm -f "$LOG"' EXIT

step() {
    printf '\n== %s\n' "$*"
}

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    exit 1
}

# The image has no JSON parser. These rely on the layout render.py writes: top-level
# keys are indented by two spaces and list items are on their own lines.
info_string() {
    sed -n "s/^  \"$1\": \"\(.*\)\",\{0,1\}\$/\1/p" "$INFO"
}

info_list() {
    awk -v start="  \"$1\": [" '
        $0 == start { in_list = 1; next }
        in_list && /^  \]/ { exit }
        in_list { gsub(/^ *"|",?$/, ""); print }
    ' "$INFO"
}

# Run testpmd with the given arguments, with output in $LOG. Fail unless it exits 0.
run_testpmd() {
    status=0
    timeout "$TIMEOUT_SECONDS" dpdk-testpmd "$@" > "$LOG" 2>&1 || status=$?
    [ "$status" -eq 0 ] && return
    cat "$LOG"
    if [ "$status" -eq 132 ] || grep -q 'This system does not support' "$LOG"; then
        fail "this machine's CPU cannot run an image built for $isa"
    elif [ "$status" -eq 124 ]; then
        fail "dpdk-testpmd did not exit within $TIMEOUT_SECONDS seconds"
    fi
    fail "dpdk-testpmd exited with status $status"
}

step "Build info"
[ -s "$INFO" ] || fail "$INFO is missing or empty"
cat "$INFO"
version=$(info_string dpdk_version)
isa=$(info_string cpu_instruction_set)
[ -n "$version" ] || fail "no dpdk_version in $INFO"
[ -n "$isa" ] || fail "no cpu_instruction_set in $INFO"

step "testpmd version"
command -v dpdk-testpmd > /dev/null || fail "dpdk-testpmd is not installed"
# Not every release accepts --version. -v always works, but only prints the version
# while starting up, so ask testpmd for its help text to make it exit.
run_testpmd -v --no-huge --no-pci -m 512 -- --help
grep 'RTE Version' "$LOG" || fail "dpdk-testpmd -v did not print a version"
case "$version" in
    *.*.*) full_version=$version ;;
    *) full_version=$version.0 ;; # DPDK reports 26.11 as 26.11.0
esac
grep -qF "'DPDK $full_version'" "$LOG" || fail "dpdk-testpmd is not DPDK $version"

step "Packet forwarding between two null ports"
[ -e "$LIB_DIR/librte_net_null.so" ] ||
    fail "the net/null driver is not in this build; add it to enable_drivers"
# testpmd forwards until its standard input closes, then prints its statistics.
sleep "$FORWARD_SECONDS" | run_testpmd --no-huge --no-pci -m 512 \
    --vdev net_null0 --vdev net_null1 -- --no-mlockall --total-num-mbufs=16384
cat "$LOG"
grep -q 'packet forwarding.* - ports=2 ' "$LOG" ||
    fail "dpdk-testpmd did not start forwarding on two ports"
for direction in RX TX; do
    packets=$(awk -v field="$direction-packets:" '
        /Accumulated forward statistics/ { totals = 1 }
        totals { for (i = 1; i < NF; i++) if ($i == field) { print $(i + 1); exit } }
    ' "$LOG")
    [ "${packets:-0}" -gt 0 ] || fail "dpdk-testpmd forwarded no packets ($direction is ${packets:-missing})"
    echo "$direction packets: $packets"
done

step "Enabled drivers"
info_list enable_drivers > "$LOG"
[ -s "$LOG" ] || echo "enable_drivers is not set"
while read -r driver; do
    # class/name or class/vendor/name is built as librte_<class>_<name>.so. The name may
    # contain wildcards, in which case one match is enough.
    name=${driver##*/}
    [ "$driver" = net/bonding ] && name=bond
    found=
    for lib in "$LIB_DIR"/librte_${driver%%/*}_$name.so; do
        [ -e "$lib" ] && found="$found ${lib##*/}"
    done
    [ -n "$found" ] || fail "driver $driver is in enable_drivers but not in the build"
    echo "$driver:$found"
done < "$LOG"

step "Extra tools"
info_list extra_tools > "$LOG"
[ -s "$LOG" ] || echo "extra_tools is not set"
while read -r tool; do
    flag=--version
    case "$tool" in
        perf | gdb | strace | tcpdump) binary=$tool ;;
        iproute2) binary=ip flag=-V ;;
        pciutils) binary=lspci ;;
        *) fail "no check is defined for extra tool $tool; add one to smoke-test.sh" ;;
    esac
    command -v "$binary" > /dev/null || fail "$tool: $binary is not installed"
    output=$("$binary" "$flag" 2>&1 < /dev/null) || fail "$tool: '$binary $flag' failed: $output"
    echo "$tool: $(echo "$output" | head -n 1)"
done < "$LOG"

printf '\nPASS\n'
