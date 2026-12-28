#!/bin/bash
set -euo pipefail

children=()
cleanup() {
    trap - EXIT TERM INT
    if ((${#children[@]})); then
        kill "${children[@]}" 2>/dev/null || true
        wait "${children[@]}" 2>/dev/null || true
    fi
}
trap cleanup EXIT
trap 'exit 0' TERM INT

export DISPLAY=:0
# X11 clients arrive over the experiment network. RFB stays inside this container.
Xtigervnc :0 -listen tcp -ac -localhost yes -SecurityTypes None \
    -rfbport 5900 -extension MIT-SHM "$@" &
x_pid=$!
children+=("$x_pid")
until xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; do
    if ! kill -0 "$x_pid" 2>/dev/null; then
        wait "$x_pid" || exit "$?"
        exit 1
    fi
    sleep 0.1
done

openbox --sm-disable &
children+=("$!")
websockify --web /opt/noVNC 6080 127.0.0.1:5900 &
children+=("$!")
echo 'X11 ready on :0 (TCP 6000); noVNC on 6080/vnc.html'

# Any service exit ends the container and exposes its logs/status to the caller.
status=0
wait -n "${children[@]}" || status=$?
echo "Display service exited (status $status)" >&2
((status != 0)) || status=1
exit "$status"
