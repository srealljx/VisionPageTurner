![VisionPageTurner](assets/banner.png)

# Turning a score without lifting a hand

[中文](README.md) · [Experiment notes in Chinese](docs/experiments.md) · [Four-page brief in Chinese](docs/project.pdf)

**Solo Development · AI Agent–Driven**

I am the sole developer responsible for the project's software and algorithms. I use AI agents to generate and refine code while overseeing requirements analysis, technical decisions, task decomposition, system integration, experimental validation and deployment.

A musician can glance across a score many times before intending to turn a page. The controller waits for sustained reading, accepts a deliberate look at a target, and requires a return to reading before the next turn.

**Try it offline.** Download and extract the repository. Open `index.html` locally and switch between the five scenarios. The page replays generated data. No camera, network or hardware is needed. In the second experiment, move the scale slider to 110% and rotate the 3D view. The estimated and actual camera centers separate even as the projected points coincide.

![Desktop application using synthetic input and the C simulator](assets/screens/turn.gif)

[Desktop gallery](docs/gallery.md) · [Research notes](docs/research.md) · [Firmware and training](docs/system.md) (Chinese)

## Research and engineering lab

Open [lab.html](lab.html) locally to inspect two-point calibration, compare five methods across camera positions and replay six C simulator traces. The joint method hit 480 of 480 synthetic targets with no false turns under fixed mounts. It abstained on 24.3% of frames and fired on 60 of 240 separate camera-motion trials. Human performance remains unmeasured.

The [reproduction guide](docs/guide.md) covers the Qt workbench, replay search, headless runner, Cortex-M3 emulation, mobile annotation and release tests. The [phone](web/site/srtp-remote.html) and [training](web/site/srtp-training.html) views use local fixtures.

## Three offline experiments

1. **Intent and control.** A nearest-centroid classifier consumes synthetic feature vectors at 10 Hz. A [temporal gate](vision/core.py) requires 0.4 s of reading, 0.5 s on target and a 2.5 s cooldown. A Python client sends commands to the [C controller](firmware/core/page_turner.c) running in a local process. Startup fixation, a glance and interrupted tracking each produce zero turns. A sustained look produces one. Two separate looks produce two. Completion refers to the simulated control sequence. Physical page motion is unmeasured.
2. **Monocular pose estimation.** The [benchmark](geometry/benchmark.py) projects 16 synthetic points under six conditions with 200 trials per condition. A 10% object scale mismatch gives a median absolute distance error of 9.091% with a median reprojection RMS below 0.001 px. This experiment studies scale ambiguity independently of the controller. It does not measure human gaze accuracy.

3. **Matched replay.** On the same 32-second synthetic trace, a 250 ms dwell admits a false turn. At 500 ms all three intended turns fire without a false turn. At 750 ms two are missed. This example illustrates a trade-off and cannot determine a threshold for real musicians.

![Scale ambiguity in the synthetic pose experiment](assets/geometry.png)

## Working with AI agents

I define acceptance criteria, compare technical approaches and assign agents separate branches and working directories. For example, a brief glance should never trigger a turn, and holding a gaze should trigger only one. I check these behaviors with matched replays and compare failures across camera positions. I also oversee integration, firmware simulation, deployment checks, releases and rollback.

## Reproduce

Use Python 3.12 in a virtual environment. Install GCC on PATH for the simulator and full test suite. Geometry alone only needs the Python dependencies.

```sh
python -m pip install -r requirements.txt
python demo.py geometry
python demo.py benchmark
python demo.py turner
python demo.py replay
python check.py
python demo.py export
```

The export updates `assets/results.js`. Reload the local page to inspect it. The tests cover classification, timing, pose recovery, camera calibration, protocol failures, duplicate prevention and simulated storage interruptions. No private recordings, credentials, third-party model binaries or production services are included.
