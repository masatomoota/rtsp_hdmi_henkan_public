#!/usr/bin/env python3
import argparse
import logging
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time

import config_loader


DEFAULT_CONFIG = {
    "rtsp": {
        "url": "rtsp://username:password@192.168.0.10:554/stream1",
        "transport": "tcp",
        "latency_ms": "200",
        "codec": "h264",
        "decoder": "auto",
    },
    "output": {
        "enabled": "true",
        "sink": "autovideosink sync=false",
        "converter": "videoconvert",
    },
    "record": {
        "enabled": "false",
        "directory": "./recordings",
        "camera_name": "cam1",
        "container": "mp4",
        "encoder": "copy",
        "encoder_converter": "videoconvert",
        "codec": "",
        "max_size_mb": "100",
        "min_free_gb": "5",
        "cleanup_interval_sec": "60",
        "cleanup_min_age_sec": "60",
        "motion_only": "false",
        "motion_fps": "1",
        "motion_scale": "64x36",
        "motion_threshold": "12",
        "motion_min_frames": "2",
        "motion_scan_limit": "5",
        "motion_min_age_sec": "5",
    },
    "runtime": {
        "restart_delay_sec": "5",
        "restart_backoff_max_sec": "60",
        "stable_reset_sec": "60",
    },
}


STOP_EVENT = False
RELOAD_EVENT = False
CURRENT_PROC = None
WAIT_POLL_INTERVAL_SEC = 0.5


def parse_args():
    parser = argparse.ArgumentParser(
        description="RTSP to HDMI viewer with auto-restart."
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to config file (optional).",
    )
    parser.add_argument(
        "--instance",
        default=None,
        help="Instance name for logging (optional).",
    )
    return parser.parse_args()


def get_int(config, section, key, fallback):
    try:
        return config.getint(section, key, fallback=fallback)
    except ValueError:
        return fallback


def get_float(config, section, key, fallback):
    try:
        return config.getfloat(section, key, fallback=fallback)
    except ValueError:
        return fallback


def get_bool(config, section, key, fallback):
    try:
        return config.getboolean(section, key, fallback=fallback)
    except ValueError:
        return fallback


def sanitize_name(value, fallback):
    cleaned = "".join(
        ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in value.strip()
    )
    cleaned = cleaned.strip("_")
    return cleaned if cleaned else fallback


def parse_scale(value, fallback):
    parts = value.lower().split("x")
    if len(parts) != 2:
        return fallback
    try:
        width = int(parts[0])
        height = int(parts[1])
    except ValueError:
        return fallback
    if width <= 0 or height <= 0:
        return fallback
    return width, height


def resolve_recording_settings(config, instance_name, logger):
    enabled = get_bool(config, "record", "enabled", fallback=False)
    if not enabled:
        return None

    directory = config.get("record", "directory", fallback="").strip()
    if not directory:
        raise ValueError("record.directory is required when recording is enabled")
    directory = os.path.expanduser(directory)
    record_dir = Path(directory)
    record_dir.mkdir(parents=True, exist_ok=True)

    camera_name = config.get("record", "camera_name", fallback="").strip()
    if not camera_name:
        camera_name = instance_name or "camera"
    camera_name = sanitize_name(camera_name, "camera")

    container = config.get("record", "container", fallback="mp4").strip().lower()
    if container not in {"mp4", "mkv"}:
        raise ValueError("record.container must be mp4 or mkv")
    extension = container
    muxer = "mp4mux" if container == "mp4" else "matroskamux"

    encoder = config.get("record", "encoder", fallback="copy").strip()
    encoder_tokens = []
    if encoder and encoder.lower() not in {"copy", "passthrough"}:
        encoder_tokens = shlex.split(encoder)
        if not encoder_tokens:
            raise ValueError("record.encoder is invalid")

    encoder_converter = config.get("record", "encoder_converter", fallback="videoconvert").strip()
    encoder_converter_tokens = (
        shlex.split(encoder_converter) if encoder_converter else []
    )
    if encoder_converter_tokens and encoder_converter_tokens[0].lower() == "none":
        encoder_converter_tokens = []

    output_codec = config.get("record", "codec", fallback="").strip().lower()
    if output_codec and output_codec not in {"h264", "h265"}:
        raise ValueError("record.codec must be h264 or h265 when set")

    max_size_mb = get_int(config, "record", "max_size_mb", fallback=100)
    if max_size_mb <= 0:
        raise ValueError("record.max_size_mb must be > 0")
    max_size_bytes = max_size_mb * 1024 * 1024

    timestamp = time.strftime("%Y%m%d_%H%M%S")
    location = str(record_dir / f"{timestamp}_{camera_name}_%05d.{extension}")

    min_free_gb = get_float(config, "record", "min_free_gb", fallback=5.0)
    min_free_bytes = max(0, int(min_free_gb * 1024 * 1024 * 1024))
    cleanup_interval_sec = max(
        1, get_int(config, "record", "cleanup_interval_sec", fallback=60)
    )
    cleanup_min_age_sec = max(
        0, get_int(config, "record", "cleanup_min_age_sec", fallback=60)
    )

    motion_only = get_bool(config, "record", "motion_only", fallback=False)
    motion_fps = max(1, get_int(config, "record", "motion_fps", fallback=1))
    motion_scale = parse_scale(
        config.get("record", "motion_scale", fallback="64x36"),
        fallback=(64, 36),
    )
    motion_threshold = get_int(config, "record", "motion_threshold", fallback=12)
    motion_min_frames = max(
        1, get_int(config, "record", "motion_min_frames", fallback=2)
    )
    motion_scan_limit = max(
        1, get_int(config, "record", "motion_scan_limit", fallback=5)
    )
    motion_min_age_sec = max(
        0, get_int(config, "record", "motion_min_age_sec", fallback=5)
    )

    logger.info("Recording to: %s", location)
    if motion_only:
        logger.info("Motion-only retention enabled (requires ffmpeg).")

    return {
        "directory": str(record_dir),
        "location": location,
        "max_size_bytes": max_size_bytes,
        "muxer": muxer,
        "extension": extension,
        "encoder_tokens": encoder_tokens,
        "encoder_converter_tokens": encoder_converter_tokens,
        "output_codec": output_codec,
        "min_free_bytes": min_free_bytes,
        "cleanup_interval_sec": cleanup_interval_sec,
        "cleanup_min_age_sec": cleanup_min_age_sec,
        "motion_only": motion_only,
        "motion_fps": motion_fps,
        "motion_scale": motion_scale,
        "motion_threshold": motion_threshold,
        "motion_min_frames": motion_min_frames,
        "motion_scan_limit": motion_scan_limit,
        "motion_min_age_sec": motion_min_age_sec,
        "processed_files": set(),
    }


def cleanup_recordings(recording, logger):
    min_free_bytes = recording["min_free_bytes"]
    if min_free_bytes <= 0:
        return
    record_dir = Path(recording["directory"])
    try:
        usage = shutil.disk_usage(record_dir)
    except FileNotFoundError:
        return
    if usage.free >= min_free_bytes:
        return

    now = time.time()
    candidates = []
    for entry in record_dir.iterdir():
        if not entry.is_file():
            continue
        if entry.suffix.lstrip(".") != recording["extension"]:
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        if now - stat.st_mtime < recording["cleanup_min_age_sec"]:
            continue
        candidates.append((stat.st_mtime, entry))

    candidates.sort()
    for _mtime, entry in candidates:
        try:
            entry.unlink()
            logger.warning("Deleted old recording to free space: %s", entry)
        except OSError as exc:
            logger.warning("Failed to delete recording %s: %s", entry, exc)
        try:
            usage = shutil.disk_usage(record_dir)
        except FileNotFoundError:
            return
        if usage.free >= min_free_bytes:
            return


def detect_motion_in_file(path, recording, logger):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        logger.warning("ffmpeg not found; keeping recording: %s", path)
        return True

    width, height = recording["motion_scale"]
    fps = recording["motion_fps"]
    frame_size = width * height
    threshold = recording["motion_threshold"]
    min_frames = recording["motion_min_frames"]

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vf",
        f"fps={fps},scale={width}:{height},format=gray",
        "-f",
        "rawvideo",
        "-",
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        logger.warning("Failed to run ffmpeg for motion check: %s", exc)
        return True

    motion_frames = 0
    prev = None
    try:
        while True:
            chunk = proc.stdout.read(frame_size)
            if len(chunk) < frame_size:
                break
            if prev is not None:
                diff = 0
                for a, b in zip(chunk, prev):
                    diff += abs(a - b)
                avg_diff = diff / frame_size
                if avg_diff >= threshold:
                    motion_frames += 1
                    if motion_frames >= min_frames:
                        return True
            prev = chunk
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
        stderr = b""
        try:
            stderr = proc.stderr.read()
            proc.stderr.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if proc.returncode not in (0, None) and stderr:
            logger.debug("ffmpeg motion check stderr: %s", stderr.decode("utf-8", "ignore"))

    return False


def process_motion_recordings(recording, logger):
    if not recording["motion_only"]:
        return

    record_dir = Path(recording["directory"])
    try:
        entries = [entry for entry in record_dir.iterdir() if entry.is_file()]
    except FileNotFoundError:
        return

    now = time.time()
    candidates = []
    for entry in entries:
        if entry.suffix.lstrip(".") != recording["extension"]:
            continue
        if entry in recording["processed_files"]:
            continue
        try:
            stat = entry.stat()
        except OSError:
            continue
        if now - stat.st_mtime < recording["motion_min_age_sec"]:
            continue
        candidates.append((stat.st_mtime, entry))

    if not candidates:
        return

    candidates.sort()
    newest_entry = candidates[-1][1]
    processed = 0
    for _mtime, entry in candidates:
        if entry == newest_entry:
            continue
        if processed >= recording["motion_scan_limit"]:
            break
        has_motion = detect_motion_in_file(entry, recording, logger)
        recording["processed_files"].add(entry)
        processed += 1
        if has_motion:
            continue
        try:
            entry.unlink()
            logger.info("Deleted no-motion recording: %s", entry)
        except OSError as exc:
            logger.warning("Failed to delete recording %s: %s", entry, exc)


def build_pipeline(config, recording=None):
    url = config.get("rtsp", "url", fallback="").strip()
    if not url:
        raise ValueError("rtsp.url is empty")

    transport = config.get("rtsp", "transport", fallback="tcp").strip().lower()
    latency_ms = get_int(config, "rtsp", "latency_ms", fallback=200)
    codec = config.get("rtsp", "codec", fallback="h264").strip().lower()

    props = [f"location={url}", f"latency={latency_ms}"]
    if transport in {"tcp", "udp", "udp-mcast"}:
        props.append(f"protocols={transport}")

    if codec == "h265":
        depay = "rtph265depay"
        parser = "h265parse"
        default_decoder = "avdec_h265"
    else:
        depay = "rtph264depay"
        parser = "h264parse"
        default_decoder = "avdec_h264"

    parser_tokens = [parser]
    if recording:
        parser_tokens.append("config-interval=1")

    decoder = config.get("rtsp", "decoder", fallback="auto").strip()
    if not decoder or decoder.lower() == "auto":
        decoder = default_decoder
    decoder_tokens = shlex.split(decoder)
    if not decoder_tokens:
        decoder_tokens = [default_decoder]

    output_enabled = get_bool(config, "output", "enabled", fallback=True)
    sink = config.get("output", "sink", fallback="autovideosink sync=false").strip()
    sink_tokens = shlex.split(sink) if sink else ["autovideosink", "sync=false"]
    converter = config.get("output", "converter", fallback="videoconvert").strip()
    converter_tokens = shlex.split(converter) if converter else []
    if converter_tokens and converter_tokens[0].lower() == "none":
        converter_tokens = []

    if not recording and not output_enabled:
        raise ValueError("Both recording and output are disabled")

    pipeline = [
        "rtspsrc",
        *props,
        "!",
        depay,
        "!",
        *parser_tokens,
    ]
    if recording or output_enabled:
        pipeline += ["!", "tee", "name=streamtee"]
    if output_enabled:
        pipeline += ["streamtee.", "!", "queue", "!", *decoder_tokens]
        if converter_tokens:
            pipeline += ["!", *converter_tokens]
        pipeline += ["!", *sink_tokens]
    if recording:
        record_branch = ["streamtee.", "!", "queue"]
        if recording["encoder_tokens"]:
            record_branch += ["!", *decoder_tokens]
            if recording["encoder_converter_tokens"]:
                record_branch += ["!", *recording["encoder_converter_tokens"]]
            record_branch += ["!", *recording["encoder_tokens"]]
            output_codec = recording["output_codec"] or codec
            record_branch += ["!", "h265parse" if output_codec == "h265" else "h264parse"]
        record_branch += [
            "!",
            "splitmuxsink",
            f"location={recording['location']}",
            f"max-size-bytes={recording['max_size_bytes']}",
            f"muxer={recording['muxer']}",
        ]
        pipeline += record_branch
    if not recording and output_enabled:
        # Ensure the pipeline ends at the sink when recording is disabled.
        pass
    return pipeline


def build_command(pipeline):
    return ["gst-launch-1.0", "-e", *pipeline]


def mask_rtsp_url(url):
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    creds, host = rest.split("@", 1)
    if ":" in creds:
        user, _password = creds.split(":", 1)
        masked_creds = f"{user}:***"
    else:
        masked_creds = "***"
    return f"{scheme}://{masked_creds}@{host}"


def mask_command(cmd):
    masked = []
    for token in cmd:
        if token.startswith("location="):
            url = token.split("=", 1)[1]
            masked.append(f"location={mask_rtsp_url(url)}")
        else:
            masked.append(token)
    return masked


def terminate_process(proc, timeout_sec=5):
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def wait_for_process(
    proc,
    poll_interval_sec=WAIT_POLL_INTERVAL_SEC,
    on_tick=None,
    tick_interval_sec=60,
):
    next_tick = None
    if on_tick and tick_interval_sec > 0:
        next_tick = time.monotonic() + tick_interval_sec
    while True:
        if STOP_EVENT:
            terminate_process(proc)
            return proc.poll() if proc.poll() is not None else -1
        if RELOAD_EVENT:
            terminate_process(proc)
            return proc.poll() if proc.poll() is not None else -1
        try:
            return proc.wait(timeout=poll_interval_sec)
        except subprocess.TimeoutExpired:
            pass
        if on_tick and next_tick and time.monotonic() >= next_tick:
            on_tick()
            next_tick = time.monotonic() + tick_interval_sec


def handle_signal(signum, _frame):
    global STOP_EVENT, CURRENT_PROC
    STOP_EVENT = True
    proc = CURRENT_PROC
    if proc and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def handle_reload(signum, _frame):
    global RELOAD_EVENT, CURRENT_PROC
    RELOAD_EVENT = True
    proc = CURRENT_PROC
    if proc and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def load_runtime_state(args, logger):
    config, config_path = config_loader.load_config(args.config, DEFAULT_CONFIG)
    logger.info("Config: %s", config_path)

    recording = resolve_recording_settings(config, args.instance, logger)
    if recording:
        cleanup_recordings(recording, logger)
        process_motion_recordings(recording, logger)
    pipeline = build_pipeline(config, recording)

    cmd = build_command(pipeline)
    safe_cmd = mask_command(cmd)
    logger.info("Command: %s", " ".join(shlex.quote(c) for c in safe_cmd))

    restart_delay = get_int(config, "runtime", "restart_delay_sec", fallback=5)
    restart_backoff_max = get_int(
        config, "runtime", "restart_backoff_max_sec", fallback=60
    )
    stable_reset_sec = get_int(config, "runtime", "stable_reset_sec", fallback=60)

    maintenance = None
    tick_interval_sec = 60
    if recording:
        maintenance = lambda: (
            cleanup_recordings(recording, logger),
            process_motion_recordings(recording, logger),
        )
        tick_interval_sec = recording["cleanup_interval_sec"]

    return {
        "cmd": cmd,
        "maintenance": maintenance,
        "restart_delay": restart_delay,
        "restart_backoff_max": restart_backoff_max,
        "stable_reset_sec": stable_reset_sec,
        "tick_interval_sec": tick_interval_sec,
    }


def main():
    args = parse_args()
    global STOP_EVENT, RELOAD_EVENT, CURRENT_PROC

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    logger = logging.getLogger("rtsp_hdmi")

    if shutil.which("gst-launch-1.0") is None:
        logger.error("gst-launch-1.0 not found. Install GStreamer first.")
        return 2

    if args.instance:
        logger.info("Instance: %s", args.instance)

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGHUP, handle_reload)

    state = None
    backoff = None
    while not STOP_EVENT:
        if state is None or RELOAD_EVENT:
            reloading = RELOAD_EVENT
            RELOAD_EVENT = False
            if reloading:
                logger.info("Reloading config...")
            try:
                state = load_runtime_state(args, logger)
                backoff = max(1, state["restart_delay"])
            except Exception as exc:
                logger.error("Failed to load config/pipeline: %s", exc)
                if state is None:
                    return 2
                RELOAD_EVENT = False
        start_time = time.monotonic()
        logger.info("Starting pipeline...")
        CURRENT_PROC = subprocess.Popen(
            state["cmd"],
            preexec_fn=os.setsid,
        )
        exit_code = None
        should_stop = False
        try:
            exit_code = wait_for_process(
                CURRENT_PROC,
                on_tick=state["maintenance"],
                tick_interval_sec=state["tick_interval_sec"],
            )
        except KeyboardInterrupt:
            STOP_EVENT = True
            terminate_process(CURRENT_PROC)
            should_stop = True
        if STOP_EVENT:
            should_stop = True
        if should_stop:
            break

        if RELOAD_EVENT:
            logger.info("Reload requested. Restarting pipeline.")
            continue

        uptime = time.monotonic() - start_time
        if uptime >= state["stable_reset_sec"]:
            backoff = max(1, state["restart_delay"])
        else:
            backoff = min(backoff * 2, state["restart_backoff_max"])

        logger.warning(
            "Pipeline exited (code=%s, uptime=%.1fs). Restarting in %ss.",
            exit_code,
            uptime,
            backoff,
        )
        time.sleep(backoff)

    logger.info("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
