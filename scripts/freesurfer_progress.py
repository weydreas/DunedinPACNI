"""Read-only FreeSurfer observer and local, anonymous stage-duration history.

No MRI data, raw log text, subject identifiers or absolute timestamps are
copied into history. Estimates describe recon-all only, never clinical QC.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import re
import statistics
import sys
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PHASES = (
    ("Preparation", ("MotionCor", "Talairach", "Talairach Failure Detection",
                     "Nu Intensity Correction", "Intensity Normalization",
                     "Skull Stripping", "EM Registration", "CA Normalize")),
    ("Volume segmentation", ("CA Reg", "SubCort Seg", "CC Seg", "Merge ASeg",
                             "Intensity Normalization2", "Mask BFS", "WM Segmentation", "Fill")),
    ("Cortical surfaces", ("Tessellate", "Smooth1", "Inflation1", "QSphere",
                          "Fix Topology", "Smooth2", "Inflation2", "Curv .H and .K")),
    ("Atlas and morphometry", ("Sphere", "Surf Reg", "Jacobian white", "AvgCurv",
                               "Cortical Parc", "white curv", "white area", "pial curv",
                               "pial area", "thickness", "area and vertex vol",
                               "Curvature Stats", "Cortical ribbon mask", "Cortical Parc 2",
                               "Cortical Parc 3", "WM/GM Contrast", "Relabel Hypointensities",
                               "APas-to-ASeg", "AParc-to-ASeg aparc",
                               "AParc-to-ASeg aparc.a2009s", "AParc-to-ASeg aparc.DKTatlas",
                               "WMParc", "Parcellation Stats", "Parcellation Stats 2",
                               "Parcellation Stats 3", "ASeg Stats", "BA_exvivo Labels")),
)
GROUPS = {name.casefold(): i for i, (_, names) in enumerate(PHASES) for name in names}
STAGES = {name.casefold() + suffix: name + suffix
          for _, names in PHASES for name in names for suffix in ("", " lh", " rh")}
MONTHS = dict(zip("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), range(1, 13)))
STAMP = re.compile(r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+([A-Z][a-z]{2})\s+"
                   r"(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\s+(?:UTC|GMT)\s+(\d{4})$")
MAX_LOG = 2 * 1024 * 1024
DISCLAIMER = ("Approximation from historical wall-clock timings, not measured completion; "
              "parallel hemispheres, CPU load, image and recovery mode may change ETA. "
              "100% requires successful recon-all and recon-all.done. QC/PACNI are separate.")


def timestamp(line):
    m = STAMP.search(line.strip())
    if not m:
        return None
    month, day, h, minute, sec, year = m.groups()
    try:
        return datetime(int(year), MONTHS[month], int(day), int(h), int(minute),
                        int(sec), tzinfo=timezone.utc)
    except (ValueError, KeyError):
        return None


def phase(stage):
    return GROUPS.get(re.sub(r" (lh|rh)$", "", stage.casefold()))


def read_text(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_LOG:
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def read_status(folder):
    """Parse the latest status segment; do not train on multi-start/resumed logs."""
    scripts = folder / "scripts"
    if folder.is_symlink() or scripts.is_symlink():
        return None
    text = read_text(scripts / "recon-all-status.log")
    start, end, failed, entries, starts, unknown = None, None, False, [], 0, False
    # Ignore a line which is still being written by recon-all.
    lines = text.splitlines()
    if text and not text.endswith(("\n", "\r")):
        lines = lines[:-1]
    for line in lines:
        stamp = timestamp(line)
        if stamp is None:
            continue
        if STAMP.fullmatch(line.strip()):
            start, end, failed, entries, unknown = stamp, None, False, [], False
            starts += 1
        elif line.startswith("#@# ") and start:
            label = line[4:STAMP.search(line.strip()).start()].strip()
            label = STAGES.get(label.casefold())
            if label is None:
                label = "Unrecognized stage"
                unknown = True
            entries.append((label, stamp))
        elif "finished without error at" in line and start:
            end = stamp
        elif "exited with errors" in line.casefold() and start:
            failed = True
    if start is None or not entries:
        return None
    times = [start] + [t for _, t in entries] + ([end] if end else [])
    if any(b < a for a, b in zip(times, times[1:])):
        return None
    done = scripts / "recon-all.done"
    success = bool(end and not failed and done.is_file() and not done.is_symlink())
    if success and done.stat().st_mtime + 5 < end.timestamp():
        success = False
    version = read_text(scripts / "build-stamp.txt").strip()
    if not re.fullmatch(r"freesurfer-[A-Za-z0-9._-]{1,160}", version):
        version = "unknown"
    repeated = len({n for n, _ in entries}) != len(entries)
    return {"start": start, "end": end, "entries": entries, "success": success,
            "failed": failed, "trainable": starts == 1 and not repeated and not unknown,
            "version": version}


def valid_sample(record):
    try:
        stages, total, version = record["stages"], record["total"], record["version"]
        if record["schema"] != 1 or not isinstance(version, str) or not (
                version == "unknown" or re.fullmatch(r"freesurfer-[A-Za-z0-9._-]{1,160}", version)):
            return False
        if type(total) is not int or not 1 <= total <= 7 * 86400:
            return False
        if not isinstance(stages, list) or not 4 <= len(stages) <= len(STAGES):
            return False
        names, times = [], []
        for name, seconds in stages:
            if name not in STAGES.values() or type(seconds) is not int or not 0 <= seconds <= total:
                return False
            names.append(name)
            times.append(seconds)
        return (len(set(names)) == len(names) and times == sorted(times)
                and names[0] == "MotionCor"
                and set(map(phase, names)) == set(range(len(PHASES)))
                and "ASeg Stats" in names)
    except (KeyError, TypeError, ValueError):
        return False


def sample(status):
    if not status or not status["success"] or not status["trainable"]:
        return None
    start = status["start"]
    result = {"schema": 1, "version": status["version"],
              "total": int((status["end"] - start).total_seconds()),
              "stages": [[name, int((t - start).total_seconds())]
                         for name, t in status["entries"]]}
    return result if valid_sample(result) else None


def subjects_in(root):
    if not root.is_dir():
        return []
    folders = []
    for path in sorted(root.iterdir()):
        if not path.name.startswith("pacni_"):
            continue
        try:
            if path.is_dir() and not path.is_symlink() and path.resolve().parent == root.resolve():
                folders.append(path)
        except OSError as error:
            emit("Skipping unreadable subject directory (" + error_details(error) + ").")
    return folders


def save_sample(history, record):
    """Content-addressed, atomic write; repeated scans cannot inflate sample count."""
    if not record or not valid_sample(record):
        return
    if history.is_symlink():
        raise OSError("Symlinked progress history")
    history.mkdir(parents=True, exist_ok=True)
    data = json.dumps(record, sort_keys=True, separators=(",", ":"))
    key = hashlib.sha256(data.encode("utf-8")).hexdigest()
    dest = history / (key + ".json")
    if dest.exists():
        return
    fd, name = tempfile.mkstemp(prefix=".timing-", suffix=".tmp", dir=history)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(data)
        os.replace(name, dest)
    finally:
        Path(name).unlink(missing_ok=True)


def collect(subjects, history):
    """Import successful logs automatically, then load existing anonymous samples."""
    records = []
    try:
        folders = subjects_in(subjects)
    except OSError as error:
        emit("History discovery unavailable (" + error_details(error) + "); will retry.")
        folders = []
    for folder in folders:
        try:
            record = sample(read_status(folder))
            if record and record not in records:
                records.append(record)
            save_sample(history, record)
        except (OSError, ValueError) as error:
            emit("History import skipped (" + error_details(error) + "); will retry.")
    # Use valid in-memory samples even when the cache directory is unwritable.
    if history.is_dir() and not history.is_symlink():
        for path in sorted(history.glob("*.json")):
            try:
                raw = read_text(path)
                record = json.loads(raw)
                canonical = json.dumps(record, sort_keys=True, separators=(",", ":"))
                if (path.stem == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                        and valid_sample(record)):
                    if record not in records:
                        records.append(record)
            except (OSError, ValueError, TypeError):
                continue
    return records


def estimate(status, records, now=None):
    """Use matched stage start/end offsets, not stage counts or a blind timer."""
    if not status:
        return None
    if status["success"]:
        return {"percent": 100.0, "groups": [100.0] * len(PHASES),
                "remaining": 0, "samples": 0, "overrun": False}
    if status["failed"]:
        return None
    now = now or datetime.now(timezone.utc)
    name, stamp = status["entries"][-1]
    elapsed = max(0, (now - stamp).total_seconds())
    current_phase = phase(name)
    if current_phase is None:
        return None
    # When a version is known, prefer exact matching references. Older logs
    # without a build stamp may be used, explicitly identified in the display.
    exact = [r for r in records if r["version"] == status["version"]]
    compatible = exact or [r for r in records
                           if r["version"] == "unknown" or status["version"] == "unknown"]
    projections = []
    for record in compatible:
        lookup = dict(record["stages"])
        if name not in lookup:
            continue
        start, total = lookup[name], record["total"]
        # Multiple parallel stage markers can have identical timestamps.
        next_time = min((t for _, t in record["stages"] if t > start), default=total)
        duration = max(0, next_time - start)
        # Never pass the next observed marker based on elapsed time alone.
        projected = start + min(elapsed, duration * .9)
        projected = min(projected, total * .99)
        bounds = [0] + [min(t for n, t in record["stages"] if phase(n) == i)
                        for i in range(1, len(PHASES))] + [total]
        if bounds != sorted(bounds):
            continue
        group_values = []
        for a, b in zip(bounds, bounds[1:]):
            group_values.append(100 * min(1, max(0, (projected - a) / max(1, b - a))))
        projections.append((100 * projected / total, group_values,
                            max(1, total - start - min(elapsed, duration)),
                            elapsed > duration and duration > 0))
    if not projections:
        return None
    med = statistics.median
    return {"percent": min(99.0, med(p[0] for p in projections)),
            "groups": [med(p[1][i] for p in projections) for i in range(len(PHASES))],
            "remaining": math.ceil(med(p[2] for p in projections)),
            "samples": len(projections), "overrun": sum(p[3] for p in projections) * 2 >= len(projections),
            "version_matched": bool(exact and status["version"] != "unknown")}


def duration(seconds):
    seconds = max(0, int(seconds))
    return "{:02}:{:02}:{:02}".format(seconds // 3600, seconds // 60 % 60, seconds % 60)


def bar(percent, width=24):
    filled = min(width, int(percent / 100 * width))
    return "[" + "#" * filled + "-" * (width - filled) + "] {:5.1f}%".format(percent)


def render(status, records, now=None):
    now = now or datetime.now(timezone.utc)
    lines = ["", "=== FreeSurfer progress (estimated) ==="]
    if not status:
        return "\n".join(lines + ["Waiting for a readable recon-all-status.log.", DISCLAIMER])
    stage, stamp = status["entries"][-1]
    lines.append("Last stage: " + stage + " | elapsed: " +
                 duration(((status["end"] or now) - status["start"]).total_seconds()))
    if status["failed"]:
        return "\n".join(lines + ["FreeSurfer log reports an error. See recon-all.log.", DISCLAIMER])
    result = estimate(status, records, now)
    if result is None:
        lines.append("Progress and ETA unavailable: no matching completed timing reference.")
        for i, (label, _) in enumerate(PHASES):
            lines.append("{:<24} {}".format(label, "current group" if phase(stage) == i else "--"))
    else:
        lines.append("FreeSurfer total         " + bar(result["percent"]))
        for (label, _), value in zip(PHASES, result["groups"]):
            lines.append("{:<24} {}".format(label, bar(value)))
        if status["success"]:
            lines.append("Reconstruction complete. Structural QC and PACNI are separate.")
        else:
            remaining = result["remaining"]
            eta = (now + timedelta(seconds=remaining)).astimezone()
            lines.append("Estimated remaining: " + duration(remaining) +
                         " | ETA: " + eta.strftime("%Y-%m-%d %H:%M %Z"))
            lines.append("Matching timing references: {} ({})".format(
                result["samples"], "same build stamp" if result["version_matched"] else "version not verified"))
            if result["overrun"]:
                lines.append("Stage exceeds historical duration; ETA may slip further.")
    if not status["success"]:
        lines.append("Last stage marker age: " + duration((now - stamp).total_seconds()) +
                     " (not a heartbeat).")
        if not status["trainable"]:
            lines.append("Repeated/unknown stages: recovery or unsupported log; estimates may be less reliable.")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def error_details(error):
    # Avoid filenames (which can include patient information); OS codes
    # distinguish sharing violations, missing files and permission errors.
    values = [type(error).__name__]
    for key in ("errno", "winerror"):
        value = getattr(error, key, None)
        if value is not None:
            values.append(key + "=" + str(value))
    message = getattr(error, "strerror", None)
    if message:
        values.append(str(message))
    return ", ".join(values)


def poll(folder, subjects, history, records, refresh_history=True, output=None):
    """One recoverable observation. Preserve references across transient I/O errors."""
    output = output or emit
    if refresh_history:
        try:
            for record in collect(subjects, history):
                if record not in records:
                    records.append(record)
        except Exception as error:
            output("Progress history temporarily unavailable (" + error_details(error)
                   + "); will retry. Processing continues.")
    try:
        status = read_status(folder)
        output(render(status, records))
        return status
    except Exception as error:
        output("Progress log temporarily unavailable (" + error_details(error)
               + "); will retry. Processing continues.")
        return None


def console_output():
    path = Path(__file__).resolve().with_name("console_output.py")
    spec = importlib.util.spec_from_file_location("console_output", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def emit(message):
    try:
        print(message, file=sys.stderr, flush=True)
    except (OSError, UnicodeError, ValueError):
        pass


@contextmanager
def track(folder, subjects, interval=30, history=None):
    """Observer failure never stops recon-all; preserve its original exit semantics."""
    stop = threading.Event()
    history = subjects.parent / "progress-history" if history is None else history

    def observer():
        records = []
        tick = 0
        frame = None
        try:
            frame = console_output().ConsoleFrame()
        except Exception:
            pass
        try:
            while not stop.is_set():
                status = poll(folder, subjects, history, records,
                              refresh_history=not records or tick % max(1, 300 // interval) == 0,
                              output=frame.show if frame else emit)
                if status and status["success"]:
                    return
                tick += 1
                stop.wait(interval)
        finally:
            if frame:
                frame.close()

    thread = threading.Thread(target=observer, name="freesurfer-progress", daemon=True)
    started = False
    try:
        thread.start()
        started = True
    except RuntimeError:
        emit("Progress monitor could not start; processing continues.")
    ok = False
    try:
        yield
        ok = True
    finally:
        stop.set()
        if started:
            thread.join(timeout=2)
        if ok:
            try:
                status = read_status(folder)
                save_sample(history, sample(status))
                emit(render(status, []))
            except Exception as error:
                emit("Progress history unavailable (" + type(error).__name__ + ").")


def select_subject(subjects, name=None):
    folders = subjects_in(subjects)
    if name:
        matches = [p for p in folders if p.name == name]
    else:
        # A marker identifies a candidate, not proof of a running container.
        matches = [p for p in folders if any((p / "scripts" / marker).is_file()
                   for marker in ("IsRunning.lh", "IsRunning.rh", "IsRunning.lh+rh"))]
    if len(matches) != 1:
        raise ValueError("No unique subject. Specify --subject with an existing reconstruction ID.")
    return matches[0]


def main():
    parser = argparse.ArgumentParser(description="Observe existing FreeSurfer logs without stopping reconstruction.")
    parser.add_argument("--subject", help="Existing reconstruction directory ID; omit to find one IsRunning candidate")
    parser.add_argument("--once", action="store_true", help="Print one snapshot")
    parser.add_argument("--interval", type=int, default=30)
    args = parser.parse_args()
    if args.interval < 2:
        parser.error("--interval must be at least 2 seconds")
    subjects = ROOT / "work" / "freesurfer"
    history = subjects.parent / "progress-history"
    try:
        folder = select_subject(subjects, args.subject)
        records = []
        stop = threading.Event()
        tick = 0
        frame = console_output().ConsoleFrame(sys.stdout)
        try:
            while True:
                status = poll(folder, subjects, history, records,
                              refresh_history=not records or tick % max(1, 300 // args.interval) == 0,
                              output=frame.show)
                tick += 1
                if status and status["success"]:
                    try:
                        save_sample(history, sample(status))
                    except OSError as error:
                        emit("Progress history not saved (" + error_details(error) + ").")
                    break
                if args.once or (status and status["failed"]):
                    break
                stop.wait(args.interval)
        finally:
            frame.close()
    except KeyboardInterrupt:
        print("Observer stopped. Reconstruction is unaffected.")
    except (OSError, ValueError) as error:
        parser.exit(1, "Monitor: " + str(error) + "\n")


if __name__ == "__main__":
    main()
