#!/usr/bin/env python3
import argparse
from configparser import ConfigParser
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import termios
import tty

import config_loader
from rtsp_hdmi import DEFAULT_CONFIG, mask_rtsp_url


SECTION_RE = re.compile(r"^\s*\[(.+)\]\s*$")


TOGGLE_TARGETS = {
    "c": ("rtsp", "codec", "codec"),
    "d": ("rtsp", "decoder", "decoder"),
    "s": ("output", "sink", "sink"),
    "v": ("output", "converter", "converter"),
}


def parse_args():
    parser = argparse.ArgumentParser(
        description="Interactive hotkeys to update rtsp_hdmi config."
    )
    parser.add_argument("--config", default=None, help="Path to config.ini.")
    parser.add_argument(
        "--instance",
        default=None,
        help="systemd instance name (used to resolve config + reload).",
    )
    parser.add_argument(
        "--reload-cmd",
        default=None,
        help="Command to reload after changes (overrides systemd reload).",
    )
    parser.add_argument(
        "--no-reload",
        action="store_true",
        help="Do not reload the running service after changes.",
    )
    return parser.parse_args()


def read_env_config_path(env_path):
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() != "RTSP_HDMI_CONFIG":
            continue
        value = value.strip().strip("'").strip('"')
        return value or None
    return None


def resolve_config_path(explicit_path=None, instance=None):
    if explicit_path:
        return Path(explicit_path)
    if instance:
        env_path = Path("/etc/rtsp-hdmi") / f"{instance}.env"
        if env_path.exists():
            env_config = read_env_config_path(env_path)
            if env_config:
                return Path(env_config)
        instance_ini = Path("/etc/rtsp-hdmi") / f"{instance}.ini"
        if instance_ini.exists():
            return instance_ini
    path = config_loader.resolve_config_path()
    return Path(path) if path else None


def read_config(path):
    config = ConfigParser()
    config.read_dict(DEFAULT_CONFIG)
    config.read(path, encoding="utf-8")
    return config


def parse_hotkey_options(config, key):
    if not config.has_section("hotkeys"):
        return None
    raw = config.get("hotkeys", key, fallback="").strip()
    if not raw:
        return None
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if len(parts) != 2:
        return None
    return parts


def write_text_atomic(path, text):
    tmp_path = path.with_name(f"{path.name}.tmp")
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        mode = None
    tmp_path.write_text(text, encoding="utf-8")
    if mode is not None:
        os.chmod(tmp_path, mode)
    os.replace(tmp_path, path)


def set_ini_value(path, section, key, value):
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    has_trailing_newline = text.endswith("\n")

    section_lower = section.lower()
    key_lower = key.lower()
    output_lines = []
    in_section = False
    section_found = False
    key_set = False

    for line in lines:
        header_match = SECTION_RE.match(line)
        if header_match:
            if in_section and not key_set:
                output_lines.append(f"{key} = {value}")
                key_set = True
            current_section = header_match.group(1).strip().lower()
            in_section = current_section == section_lower
            if in_section:
                section_found = True
            output_lines.append(line)
            continue

        if in_section:
            stripped = line.strip()
            if stripped and not stripped.startswith(("#", ";")):
                sep_index = None
                if "=" in line:
                    sep_index = line.index("=")
                elif ":" in line:
                    sep_index = line.index(":")
                if sep_index is not None:
                    candidate = line[:sep_index].strip()
                    if candidate.lower() == key_lower:
                        output_lines.append(f"{key} = {value}")
                        key_set = True
                        continue

        output_lines.append(line)

    if not section_found:
        if output_lines and output_lines[-1].strip():
            output_lines.append("")
        output_lines.append(f"[{section}]")
        output_lines.append(f"{key} = {value}")
    elif in_section and not key_set:
        output_lines.append(f"{key} = {value}")

    new_text = "\n".join(output_lines)
    if has_trailing_newline:
        new_text += "\n"
    write_text_atomic(path, new_text)


def read_key():
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        return sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def apply_reload(args):
    if args.no_reload:
        print("Reload skipped (--no-reload).")
        return
    if args.reload_cmd:
        cmd = shlex.split(args.reload_cmd)
        subprocess.run(cmd, check=False)
        return
    if args.instance:
        systemctl = shutil.which("systemctl")
        if systemctl is None:
            print("systemctl not found; reload manually if needed.")
            return
        service = f"rtsp-hdmi@{args.instance}.service"
        result = subprocess.run([systemctl, "reload", service], check=False)
        if result.returncode != 0:
            subprocess.run([systemctl, "kill", "-s", "HUP", service], check=False)
        return
    print("Reload not configured. Restart or send SIGHUP manually.")


def format_options(options):
    if not options:
        return "(set [hotkeys] to enable toggle)"
    return f"{options[0]} <-> {options[1]}"


def print_status(config, config_path):
    url = config.get("rtsp", "url", fallback="").strip()
    codec = config.get("rtsp", "codec", fallback="").strip()
    decoder = config.get("rtsp", "decoder", fallback="").strip()
    sink = config.get("output", "sink", fallback="").strip()
    converter = config.get("output", "converter", fallback="").strip()

    codec_opts = format_options(parse_hotkey_options(config, "codec"))
    decoder_opts = format_options(parse_hotkey_options(config, "decoder"))
    sink_opts = format_options(parse_hotkey_options(config, "sink"))
    converter_opts = format_options(parse_hotkey_options(config, "converter"))

    print("")
    print("RTSP HDMI hotkeys")
    print(f"Config: {config_path}")
    print(f"url: {mask_rtsp_url(url)}")
    print(f"codec: {codec}  ({codec_opts})")
    print(f"decoder: {decoder}  ({decoder_opts})")
    print(f"sink: {sink}  ({sink_opts})")
    print(f"converter: {converter}  ({converter_opts})")
    print("Keys: u=edit url, c=codec, d=decoder, s=sink, v=converter, q=quit")


def toggle_value(config, section, key, options):
    current = config.get(section, key, fallback="").strip()
    if not options:
        return None, "No toggle options configured."
    if current == options[0]:
        return options[1], None
    if current == options[1]:
        return options[0], None
    return options[0], f"Current value not in options; set to {options[0]}"


def main():
    args = parse_args()
    if not sys.stdin.isatty():
        print("This tool requires a TTY for hotkeys.", file=sys.stderr)
        return 2

    config_path = resolve_config_path(args.config, args.instance)
    if not config_path:
        print("Config not found. Use --config or --instance.", file=sys.stderr)
        return 2
    if not config_path.exists():
        print(f"Config not found: {config_path}", file=sys.stderr)
        return 2

    config = read_config(config_path)

    while True:
        print_status(config, config_path)
        key = read_key().lower()
        if key in {"q", "\x03"}:
            print("\nBye.")
            return 0
        if key == "u":
            new_url = input("\nNew RTSP URL (blank to cancel): ").strip()
            if not new_url:
                continue
            set_ini_value(config_path, "rtsp", "url", new_url)
            print("Updated rtsp.url.")
            config = read_config(config_path)
            apply_reload(args)
            continue
        if key in TOGGLE_TARGETS:
            section, conf_key, option_key = TOGGLE_TARGETS[key]
            options = parse_hotkey_options(config, option_key)
            new_value, note = toggle_value(config, section, conf_key, options)
            if new_value is None:
                print(f"No options for {conf_key}. Set [hotkeys] {option_key}.")
                continue
            set_ini_value(config_path, section, conf_key, new_value)
            config = read_config(config_path)
            message = f"Updated {section}.{conf_key} -> {new_value}"
            if note:
                message = f"{message} ({note})"
            print(message)
            apply_reload(args)
            continue
        print("\nUnknown key. Use u/c/d/s/v/q.")


if __name__ == "__main__":
    raise SystemExit(main())
