#!/usr/bin/env bash
# Record a Do It demo: the screen with your mic, and the webcam to its own file.
#
#   scripts/demo/record.sh start [--output eDP-1] [--mic SOURCE] [--cam /dev/video0] [--no-cam] [--dir RUN_DIR]
#   scripts/demo/record.sh stop [RUN_DIR]
#   scripts/demo/record.sh status [RUN_DIR]
#
# start launches two processes and returns:
#   screen.mkv  wf-recorder on the NVIDIA encoder (h264_nvenc, constant QP 22, 60 fps) with the
#               mic muxed in, so your voice and the screen share one clock
#   cam.mkv     ffmpeg from the webcam, 1280x720 MJPEG at 30 fps, stream-copied (no encode at all)
#               with the camera's own CLOCK_MONOTONIC frame times kept, for alignment
# Each PID goes to RUN_DIR/<name>.pid and the launch times (CLOCK_MONOTONIC and wall) to
# RUN_DIR/manifest.json. stop sends SIGINT to exactly those PIDs (after checking each one is
# still the process this script started) and waits for the files to finish. Nothing else is
# ever signalled.
#
# RUN_DIR defaults to ~/Videos/do-it-demo/<UTC time>; ~/Videos/do-it-demo/latest points at
# the newest run, and stop/status use it when no RUN_DIR is given.
# Then: scripts/demo/compose.py RUN_DIR --stats ~/.do-it/bench/clickgrid-....jsonl
#
# For tests, DEMO_WF_RECORDER replaces the wf-recorder binary and DEMO_CAM_INPUT replaces the
# ffmpeg webcam input arguments.
set -euo pipefail

ROOT="${DEMO_ROOT:-$HOME/Videos/do-it-demo}"
WF="${DEMO_WF_RECORDER:-wf-recorder}"

die() { echo "record.sh: $*" >&2; exit 1; }
mono() { python3 -c 'import time; print(f"{time.clock_gettime(time.CLOCK_MONOTONIC):.6f}")'; }
wall() { python3 -c 'import time; print(f"{time.time():.6f}")'; }

# The PID still runs and its command line names this run folder (guards against PID reuse).
ours() {
  local pid="$1" dir="$2"
  [[ -r "/proc/$pid/cmdline" ]] && tr '\0' ' ' < "/proc/$pid/cmdline" | grep -qF -- "$dir/"
}

run_dir_arg() {
  local dir="${1:-$ROOT/latest}"
  [[ -d "$dir" ]] || die "no run folder at $dir"
  (cd "$dir" && pwd -P)
}

start() {
  local output="" mic="" cam="/dev/video0" use_cam=1 dir=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --output) output="$2"; shift 2 ;;
      --mic) mic="$2"; shift 2 ;;
      --cam) cam="$2"; shift 2 ;;
      --no-cam) use_cam=0; shift ;;
      --dir) dir="$2"; shift 2 ;;
      *) die "unknown option $1" ;;
    esac
  done
  if [[ -z "$output" ]]; then
    output="$(hyprctl -j monitors | python3 -c 'import json,sys; print(next(m["name"] for m in json.load(sys.stdin) if m["focused"]))')"
  fi
  if [[ -z "$dir" ]]; then
    dir="$ROOT/$(date -u +%Y%m%dT%H%M%SZ)"
  fi
  mkdir -p "$dir" "$ROOT"
  dir="$(cd "$dir" && pwd -P)"
  for name in screen cam; do
    if [[ -f "$dir/$name.pid" ]] && ours "$(<"$dir/$name.pid")" "$dir"; then
      die "$name is already recording into $dir"
    fi
  done

  # Job control: background jobs get their own process group and keep SIGINT (a non-interactive
  # shell would start them with SIGINT ignored), and a Ctrl-C in this terminal cannot reach them.
  set -m

  local audio=(--audio)
  [[ -n "$mic" ]] && audio=("--audio=$mic")
  local screen_mono screen_wall
  screen_mono="$(mono)"; screen_wall="$(wall)"
  nohup "$WF" -o "$output" -c h264_nvenc -p rc=constqp -p qp=22 -r 60 "${audio[@]}" -y \
    -f "$dir/screen.mkv" > "$dir/screen.log" 2>&1 < /dev/null &
  echo $! > "$dir/screen.pid"

  local cam_mono="null" cam_wall="null"
  if [[ "$use_cam" == 1 ]]; then
    local cam_in
    if [[ -n "${DEMO_CAM_INPUT:-}" ]]; then
      read -r -a cam_in <<< "$DEMO_CAM_INPUT"
    else
      cam_in=(-f v4l2 -input_format mjpeg -video_size 1280x720 -framerate 30 -i "$cam")
    fi
    cam_mono="$(mono)"; cam_wall="$(wall)"
    nohup ffmpeg -nostdin -hide_banner -loglevel warning -y "${cam_in[@]}" \
      -map 0:v -c:v copy -copyts "$dir/cam.mkv" > "$dir/cam.log" 2>&1 < /dev/null &
    echo $! > "$dir/cam.pid"
  fi
  set +m

  python3 - "$dir" "$output" "$screen_mono" "$screen_wall" "$cam_mono" "$cam_wall" "$use_cam" <<'PY'
import json, sys
d, output, s_mono, s_wall, c_mono, c_wall, use_cam = sys.argv[1:]
m = {"output": output,
     "screen": {"file": "screen.mkv", "launch_mono": float(s_mono), "launch_wall": float(s_wall)}}
if use_cam == "1":
    m["cam"] = {"file": "cam.mkv", "launch_mono": float(c_mono), "launch_wall": float(c_wall)}
with open(f"{d}/manifest.json", "w") as f:
    json.dump(m, f, indent=2)
PY
  ln -sfn "$dir" "$ROOT/latest" 2>/dev/null || true

  # Fail fast if either process died at once (bad output name, camera busy, no encoder).
  python3 -c 'import time; time.sleep(1.5)'
  local bad=0
  for name in screen cam; do
    [[ -f "$dir/$name.pid" ]] || continue
    if ! ours "$(<"$dir/$name.pid")" "$dir"; then
      echo "record.sh: $name stopped right away; its log:" >&2
      tail -n 15 "$dir/$name.log" >&2 || true
      bad=1
    fi
  done
  if [[ "$bad" == 1 ]]; then
    stop "$dir" || true
    exit 1
  fi
  echo "recording $output into $dir"
  echo "stop with: $0 stop"
}

stop() {
  local dir; dir="$(run_dir_arg "${1:-}")"
  local pids=() names=()
  for name in screen cam; do
    [[ -f "$dir/$name.pid" ]] || continue
    local pid; pid="$(<"$dir/$name.pid")"
    if ours "$pid" "$dir"; then
      kill -INT "$pid"
      pids+=("$pid"); names+=("$name")
    fi
  done
  local stop_mono; stop_mono="$(mono)"
  # Wait for each to write its trailer; a stuck one gets SIGTERM after 20 s, then is reported.
  local i
  for i in "${!pids[@]}"; do
    local t=0
    while ours "${pids[$i]}" "$dir" && [[ $t -lt 200 ]]; do sleep 0.1; t=$((t + 1)); done
    if ours "${pids[$i]}" "$dir"; then
      echo "record.sh: ${names[$i]} (PID ${pids[$i]}) ignored SIGINT for 20 s; sending SIGTERM" >&2
      kill -TERM "${pids[$i]}" || true
    fi
  done
  python3 - "$dir" "$stop_mono" <<'PY'
import json, sys
d, stop_mono = sys.argv[1], float(sys.argv[2])
p = f"{d}/manifest.json"
with open(p) as f:
    m = json.load(f)
m["stop_mono"] = stop_mono
with open(p, "w") as f:
    json.dump(m, f, indent=2)
PY
  rm -f "$dir/screen.pid" "$dir/cam.pid"
  for f in screen.mkv cam.mkv; do
    [[ -f "$dir/$f" ]] || continue
    printf '%s  %s s\n' "$f" "$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$dir/$f" || echo '?')"
  done
  echo "stopped; compose with: scripts/demo/compose.py $dir"
}

status() {
  local dir; dir="$(run_dir_arg "${1:-}")"
  for name in screen cam; do
    if [[ -f "$dir/$name.pid" ]] && ours "$(<"$dir/$name.pid")" "$dir"; then
      echo "$name: recording (PID $(<"$dir/$name.pid"))"
    else
      echo "$name: not running"
    fi
  done
}

cmd="${1:-}"
[[ $# -gt 0 ]] && shift
case "$cmd" in
  start) start "$@" ;;
  stop) stop "$@" ;;
  status) status "$@" ;;
  *) sed -n '2,24p' "$0"; exit 2 ;;
esac
