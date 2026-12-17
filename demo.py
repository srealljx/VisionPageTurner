"""Offline examples. All inputs are generated, and all motion uses the C simulator."""
import argparse
import json
import shutil
import webbrowser
from pathlib import Path

import cv2
import numpy as np

from geometry.benchmark import camera, project, synthetic
from geometry.pose import MP_TO_CV, angle_deg, solve
from vision.core import TriggerGate
from vision.replay import compare
from vision.perception import Calibration

ROOT = Path(__file__).resolve().parent
# Input segments at 10 Hz. A and B are synthetic six-dimensional feature clusters.
CASES = {
    "startup": ("B" * 20, 0),
    "glance": ("A" * 10 + "B" * 3 + "A" * 10, 0),
    "hold": ("A" * 10 + "B" * 50, 1),
    "lost": ("A" * 10 + "B" * 4 + "?" + "B" * 4, 0),
    "repeat": ("A" * 10 + "B" * 10 + "A" * 30 + "B" * 10, 2),
}


def turner():
    from firmware.host.sim_transport import SimTransport
    from firmware.host.turner_link import Client
    if not shutil.which("gcc"):
        raise SystemExit("GCC is required for the firmware simulator. See README.md.")
    rng = np.random.default_rng(123)
    model = Calibration()
    for i, label in enumerate(["READING", "TARGET"]):
        model.samples[label] = list(rng.normal(i, .02, (60, 6)))
    model.fit()
    results = {}
    for name, (sequence, expected) in CASES.items():
        sim = SimTransport()
        client = Client(sim, timeout=.3, motion_timeout=3)
        gate = TriggerGate()
        events, phases, labels = [], [], []
        def monitor(phase, *_):
            if not phases or phases[-1] != phase:
                phases.append(phase)
        try:
            client.open_session(42)
            client.arm()
            sim.monitor(monitor)
            for frame, symbol in enumerate(sequence):
                features = None if symbol == "?" else np.full(6, int(symbol == "B"))
                label = model.predict(features)[0]
                labels.append(label)
                if gate.update(label, frame / 10):
                    events.append(frame / 10)
                    client.turn()
            stats = client.stats()
            if stats["completed"] != expected or len(events) != expected:
                raise RuntimeError(f"Unexpected count for {name}: {events}, {stats}")
            results[name] = dict(labels=labels, events=events, phases=phases,
                                 completed=stats["completed"], duration=stats["last_ms"])
        finally:
            client.close()
    return results


def points():
    return np.random.default_rng(27).uniform([-6, -5, -3], [6, 5, 4], (16, 3))


def geometry():
    # Scale mismatch keeps a perfect projection possible, but changes the inferred distance.
    x, k = points(), camera(1280, 720)
    r = cv2.Rodrigues(np.array([.12, -.22, .04]))[0] @ MP_TO_CV
    center = -r.T @ np.array([1., -2., 65.])
    frames = []
    for percent in range(80, 121):
        pixels = project(x * (percent / 100), r, center, k)
        pose = solve(x, pixels, k)
        frames.append(dict(scale=percent, observed=pixels.round(3).tolist(),
                           projected=project(x, pose.rotation, pose.center, k).round(3).tolist(),
                           center=center.tolist(), fitted=pose.center.tolist(),
                           truth=float(np.linalg.norm(center)), distance=float(np.linalg.norm(pose.center)),
                           angle=angle_deg(pose.rotation, r), rms=pose.rms))
    return frames


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["geometry", "turner", "benchmark", "replay", "export", "view"],
                        nargs="?", default="view")
    mode = parser.parse_args().mode
    if mode == "view":
        webbrowser.open((ROOT / "index.html").as_uri())
    elif mode == "export":
        data = dict(replay=compare(), points=points().tolist(), cases=turner(), frames=geometry(), benchmark=synthetic(points()))
        dest = ROOT / "assets" / "results.js"
        dest.write_text("const results = " + json.dumps(data, allow_nan=False) + ";\n", encoding="utf8", newline="\n")
        print(dest)
    elif mode == "turner":
        for name, row in turner().items():
            print(f"{name:8} events (s) {str(row['events']):13} C completions {row['completed']}",
                  " > ".join(row["phases"]))
    elif mode == "replay":
        print("dwell   hits    false/min    misses    mean delay (s)")
        for row in compare()["runs"]:
            print(f"{row['dwell']:.2f}s   {row['hit_trials']}/{row['target_trials']}     "
                  f"{row['false_triggers_per_minute']:.2f}         {row['missed_trials']}         "
                  f"{row['mean_latency_seconds']:.3f}")
    elif mode == "geometry":
        print("scale    actual   fitted  distance error   RMS (px)")
        for f in geometry()[::5]:
            error = 100 * (f["distance"] / f["truth"] - 1)
            print(f"{f['scale']:4}% {f['truth']:9.3f} {f['distance']:8.3f} {error:13.2f}% {f['rms']:10.6f}")
    else:
        print("condition   accepted    angle (deg)   distance (%)   RMS (px)    [medians]")
        for name, row in synthetic(points()).items():
            a, _, d, rms = row["median_p95"][0]
            print(f"{name:12}{row['accepted']:3}/200 {a:13.3f} {d:13.3f} {rms:12.3f}")


if __name__ == "__main__":
    main()
