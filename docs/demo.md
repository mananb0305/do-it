# Recording a demo

Three scripts in `scripts/demo/` turn one real-time take into the README video. They need `wf-recorder`, `ffmpeg`, Python 3 with Pillow and NumPy, and the Inter font. `tesseract` is optional.

## Record

```sh
scripts/demo/record.sh start              # focused monitor, default mic, /dev/video0
# ... do the take ...
scripts/demo/record.sh stop
```

`start` launches two processes and returns. The screen goes to `screen.mkv` through wf-recorder on the NVIDIA encoder (h264_nvenc, constant QP 22, 60 fps), with the mic muxed in so your voice and the screen share one clock. The webcam goes to `cam.mkv` as stream-copied 720p MJPEG, so it costs no encode. Each run gets its own folder under `~/Videos/do-it-demo/`, and `latest` points at the newest. The folder holds the PIDs, logs and a `manifest.json` with each launch time on CLOCK_MONOTONIC and the wall clock.

`stop` sends SIGINT to those two PIDs and nothing else. It first checks that each one is still the process it started, then waits for both files to finish. Options: `--output NAME` (a monitor from `hyprctl monitors`), `--mic SOURCE` (from `pactl list sources short`), `--cam DEVICE`, `--no-cam` and `--dir RUN_DIR`. `record.sh status` shows what is running.

Clap once at the start. It makes it easy to check that the webcam lines up.

## Compose

```sh
scripts/demo/compose.py ~/Videos/do-it-demo/latest \
    --stats "$(ls -t ~/.do-it/bench/clickgrid-*.jsonl | head -1)" \
    --start 1.5 --end 78 \
    --blur 1480,12,420,48@20-31
```

Output goes to `RUN_DIR/out/`:

| File | What |
|---|---|
| `master.mp4` | 1920×1080, 60 fps, H.264 CRF 18. The keeper. |
| `do-it-demo.mp4` | The repo copy: two-pass, under 8 MB, 1080p at 30 fps. |
| `do-it-demo.webp` | A 12 s loop at 960 px, under 6 MB (`--preview-format gif` for a GIF, `--preview-start S` to choose the moment). |

The cut opens with a 2 s title card over a blurred freeze of the first frame. Then comes the take, with the webcam as a mirrored rounded bubble in the bottom right, clear of Do It's pill and the dock. It ends on a 4 s card with the click-grid stats from `--stats` (the run's summary line), and short crossfades join the three. The mic is lightly denoised and normalised to -16 LUFS in two passes.

- `--start` / `--end` trim the take, in seconds into `screen.mkv`.
- `--blur x,y,w,h@t0-t1` blurs a box, given in 1920×1080 pixels, between two times in `screen.mkv` seconds. Repeat it for more boxes.
- The webcam is placed from the camera's own frame times. If your lips look early or late, add `--cam-offset 0.1` (positive shows the webcam later). `--no-cam` leaves the bubble out.

## Privacy pass

```sh
scripts/demo/frames.py ~/Videos/do-it-demo/latest/out/master.mp4
```

This saves a frame every 2 s to `out/frames/`, named by time. With tesseract installed, it also prints any line with an `@`, a long run of digits, or a file path. OCR misses things, so look at every frame as well. Add `--blur` boxes for whatever should not ship, compose again, and check again. Delete the raw run folder once the cut is approved.
