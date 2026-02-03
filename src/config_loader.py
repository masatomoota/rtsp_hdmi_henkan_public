from configparser import ConfigParser
from pathlib import Path
import os


CANDIDATES = [
    lambda: os.environ.get("RTSP_HDMI_CONFIG"),
    lambda: "/etc/rtsp-hdmi/config.ini",
    lambda: str(Path(__file__).resolve().parents[1] / "config" / "config.ini"),
]


def resolve_config_path(explicit_path=None):
    if explicit_path:
        return explicit_path
    for get_path in CANDIDATES:
        path = get_path()
        if path and Path(path).exists():
            return path
    return None


def load_config(explicit_path=None, defaults=None):
    path = resolve_config_path(explicit_path)
    if not path:
        raise FileNotFoundError(
            "config.ini not found (env RTSP_HDMI_CONFIG, /etc/rtsp-hdmi/config.ini, ./config/config.ini)"
        )
    if not Path(path).exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    config = ConfigParser()
    if defaults:
        config.read_dict(defaults)
    config.read(path, encoding="utf-8")
    return config, path
