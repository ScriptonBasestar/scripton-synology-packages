# A reused PID must never cause an unrelated process to be signalled.
check_process() {
    [ -d "/proc/$pid" ] || return 3
    # Other accounts can own a recycled PID even when /proc/PID/exe is unreadable.
    owner=$(awk '/^Uid:/ {print $3; exit}' "/proc/$pid/status" 2>/dev/null) || owner=
    case "$owner" in
        '' | *[!0-9]*)
            [ -d "/proc/$pid" ] || return 3
            fail "cannot identify process owner for $pid"
            return 1 ;;
    esac
    [ "$owner" = "$service_uid" ] || return 3
    actual=$(readlink "/proc/$pid/exe") || {
        [ -d "/proc/$pid" ] || return 3
        # During exit Linux drops the executable before the parent reaps the PID.
        # A live process with an unreadable executable must still fail closed.
        sleep 1
        # A dead thread-group leader can still have live worker threads.
        if awk '
            /^State:/ { state = $2 }
            /^Threads:/ { threads = $2 }
            END { exit !((state == "Z" || state == "X") && threads == 1) }
        ' "/proc/$pid/status" 2>/dev/null; then
            return 3
        fi
        [ -d "/proc/$pid" ] || return 3
        fail "cannot identify process $pid"
        return 1
    }
    [ "$actual" = "$expected" ] || return 3
    # spkbuild: identity
}

status() {
    [ -e "$pid_file" ] || return 3
    pid=$(cat "$pid_file") || { fail "cannot read $pid_file"; return 1; }
    case "$pid" in
        '' | *[!0-9]* | 0) fail "invalid PID in $pid_file"; return 1 ;;
    esac
    check_process
}

clear_pid() {
    # Caller holds the runtime lock and has ruled out a live package process.
    rm -f "$pid_file" || { fail "cannot clear $pid_file"; return 1; }
}

stop() {
    status
    state=$?
    case "$state" in
        3) clear_pid; return $? ;;
        0) ;;
        *) return 1 ;;
    esac
    kill -TERM "$pid" || { fail "cannot stop @SERVICE_NAME@ process $pid"; return 1; }
    waited=0
    while [ "$waited" -lt 60 ]; do
        check_process
        case "$?" in
            3) clear_pid; return $? ;;
            0) ;;
            *) return 1 ;;
        esac
        sleep 1
        waited=$((waited + 1))
    done
    fail "@SERVICE_NAME@ has not stopped after 60 seconds; see $console"
}

start() {
    # spkbuild: prepare
    status
    case "$?" in
        0) return 0 ;;
        3) clear_pid || return 1 ;;
        *) return 1 ;;
    esac
    # spkbuild: launch
    pid=$!
    if ! printf '%s\n' "$pid" >"$pid_file"; then
        kill -TERM "$pid" 2>/dev/null
        fail "cannot record @SERVICE_NAME@ process in $pid_file"
        return 1
    fi
    waited=0
    while [ "$waited" -lt @STARTUP_SECONDS@ ]; do
        if ! kill -0 "$pid" 2>/dev/null; then
            clear_pid || return 1
            fail "@SERVICE_NAME@ exited during startup; see $console"
            return 1
        fi
        # spkbuild: readiness
        sleep 1
        waited=$((waited + 1))
    done
    stop || return 1
    # spkbuild: timeout
}

for runtime_file in "$pid_file" "$console"; do
    if [ -L "$runtime_file" ] || { [ -e "$runtime_file" ] && [ ! -f "$runtime_file" ]; }; then
        fail "expected a regular file at $runtime_file"
        exit 1
    fi
done
case "$1" in
    log) echo "$console"; exit 0 ;;
    start | stop | status) ;;
    *) fail "usage: $0 {start|stop|status|log}"; exit 1 ;;
esac
service_uid=$(id -u) || { fail "cannot identify package account"; exit 1; }
expected=$(readlink -f "$binary") || { fail "cannot resolve $binary"; exit 1; }
exec 9<"$root/var" || { fail "cannot open @SERVICE_NAME@ runtime directory"; exit 1; }
flock -x 9 || { fail "cannot lock @SERVICE_NAME@ runtime directory"; exit 1; }
"$1"
