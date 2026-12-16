# Benchmarks

Measured on one Linux laptop running Hyprland 0.57, with the Claude brain. Single runs on one machine, not a lab study: they say what is possible, not what every desk gets.

## Click the lit square

`scripts/click_grid.py` opens a fixed test window with an 8 × 5 grid. One square lights at a time; a hit lights another. The run starts at the first hit and lasts 60 s. You say "click the blue square as fast as possible until the timer ends"; Claude looks once and arms a standing order (`reflex click like ...`), and from then on Do It watches the screen itself and clicks each new lit square with no model call per click.

| Run | Clicks per minute | Misses | Median reaction | p90 reaction |
|---|---|---|---|---|
| Best measured run | **875** | 0 | 68.5 ms | |
| While screen-recording ([the demo video](media/do-it-click-grid.mp4)) | **712** | 0 | 75 ms | 97 ms |

Reaction is the time from the square lighting to the window registering the click. In the recorded run, the first click came 4.5 s after the last spoken word.

To run it yourself, read the runbook at the top of `scripts/click_grid.py`, then split each reaction into its stages with `scripts/clickgrid_report.py FIXTURE.jsonl TIMING.jsonl`. `--demo` adds a countdown and a fade-in for recordings; leave it off for a measured run. `scripts/dots_grid.py` is a harder variant (dots of mixed sizes and muted colours at irregular places, the Dots tab of the same window), and `scripts/reflex_bench.py` simulates both with no window.

## Voice to action

| Stage | Median | p90 |
|---|---|---|
| End of your speech → request reaches the brain | 588 ms | 900 ms |
| Request → first act | 2.55 s | |

Simple commands ("scroll down", "switch to workspace 3", "close window") skip the model entirely: they run as soon as the words are made out.

Offline simulations, with no mic, network or real model, live in `scripts/`: `voice_latency.py` (end of speech to the request reaching the model's process, with stated fake service delays), `heard_latency.py` (a spoken word to a key press in a `when heard` order), `speak_latency.py` (answer to first sound, and stop to silence) and `arming_check.py` (request to running, split into stages, with real `claude` calls on a made-up screen).
