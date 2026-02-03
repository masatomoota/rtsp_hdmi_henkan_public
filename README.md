# RTSP to HDMI (Raspberry Pi / Ubuntu / macOS)

This project runs a GStreamer pipeline to display an RTSP stream on the HDMI output.
It auto-restarts the pipeline and can be periodically restarted via a systemd timer on Linux.

## RTSP URL (TP-Link Tapo)
Per the TP-Link FAQ, the stream URLs are:
- High quality: rtsp://<user>:<pass>@<ip>:554/stream1
- Low quality: rtsp://<user>:<pass>@<ip>:554/stream2

Camera account username/password are created in the Tapo app.
FAQ: https://www.tp-link.com/jp/support/faq/2680/

## Requirements
- Raspberry Pi OS (Bullseye or newer) or Ubuntu 20.04+
- macOS (optional, manual run only)
- GStreamer packages (Linux):
  - sudo apt update
  - sudo apt install -y gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-libav
- GStreamer packages (macOS, Homebrew):
  - brew install gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav
- Motion-only recording requires ffmpeg:
  - Linux: sudo apt install -y ffmpeg
  - macOS: brew install ffmpeg
- Python 3

## Python dependencies
- Runtime (Raspberry Pi): `requirements/rpi.txt`
- Runtime (Ubuntu N100 / macOS): `requirements/base.txt`
- Dev: `requirements/dev.txt`

## Configure
1. Copy the example and edit your local config:
   - cp config/config.ini.example config/config.ini
2. Edit `config/config.ini` and set `rtsp.url`.
3. If your camera uses H.265, set `codec = h265`.
4. If you want hardware decode, set `decoder = v4l2h264dec` (or `v4l2h265dec`).
5. Optional converter override: `converter = videoconvert`.
6. For record-only instances, set `output.enabled = false`.
   - `config/config.ini` is gitignored to keep environment-specific settings local.

## Recording (Ubuntu/macOS)
Enable recording in `config.ini` (or `/etc/rtsp-hdmi/<name>.ini`):

```ini
[record]
enabled = true
directory = ./recordings
camera_name = cam1
container = mp4
max_size_mb = 100
min_free_gb = 5
cleanup_interval_sec = 60
cleanup_min_age_sec = 60
```

- Files are named like `YYYYmmdd_HHMMSS_<camera>_00001.mp4`.
- Segments are split at about `max_size_mb`.
- When free disk space drops below `min_free_gb`, the oldest files are deleted.
- For H.265, you can switch `container = mkv` if MP4 playback is problematic.

## Motion-only recording (N100 recommended)
Motion-only mode keeps only segments with motion by deleting segments with no motion soon after they are written.
This uses a lightweight ffmpeg scan (low FPS + low resolution).

```ini
[output]
enabled = false

[record]
enabled = true
motion_only = true
directory = /data/recordings/cam2
camera_name = cam2
```

Adjust sensitivity (higher threshold = less sensitive):
```ini
[record]
motion_fps = 1
motion_scale = 64x36
motion_threshold = 12
motion_min_frames = 2
```

## GPU encoding (optional)
By default, recordings are stored without re-encoding. If you want H.265 to save space and have a GPU,
set `record.encoder` and `record.codec`.

NVIDIA (GTX 1650+):
```ini
[record]
encoder = nvh265enc bitrate=4000 preset=low-latency-hq
codec = h265
container = mkv
```

AMD (Radeon 6600+, VAAPI):
```ini
[record]
encoder = vaapih265enc bitrate=4000
codec = h265
container = mkv
```

When using GPU encoding, recordings are re-encoded (higher CPU/GPU load).

## Config resolution order
If `--config` is not set, the app searches in order:
1. `RTSP_HDMI_CONFIG` environment variable
2. `/etc/rtsp-hdmi/config.ini`
3. `./config/config.ini`

## Run manually
- python3 src/rtsp_hdmi.py
- python3 src/rtsp_hdmi.py --config /path/to/config.ini

## SSH hotkeys (config toggle)
Use the interactive controller to update settings over SSH and trigger a reload:
- python3 src/rtsp_hdmi_ctl.py --config config/config.ini
- python3 src/rtsp_hdmi_ctl.py --instance cam1

Hotkeys:
- u: edit rtsp.url
- c: toggle rtsp.codec
- d: toggle rtsp.decoder
- s: toggle output.sink
- v: toggle output.converter
- q: quit

Configure two-choice toggles in `config.ini`:
```ini
[hotkeys]
codec = h264,h265
decoder = auto,v4l2h264dec
sink = autovideosink sync=false, kmssink sync=false
converter = videoconvert, none
```

The controller sends SIGHUP (or `systemctl reload`) after changes, so `rtsp_hdmi.py`
reloads the config and restarts the pipeline.

## Raspberry Pi helper script
- `deploy/install_rpi.sh` assumes the repo is in `/opt/rtsp-hdmi` and installs the venv + systemd units.

## systemd service (template)
1. Copy the unit(s):
   - sudo cp deploy/systemd/rtsp-hdmi@.service /etc/systemd/system/
   - Optional daily restart: sudo cp deploy/systemd/rtsp-hdmi-restart@.* /etc/systemd/system/
2. Edit `/etc/systemd/system/rtsp-hdmi@.service`:
   - `User=` / `Group=`
   - `WorkingDirectory=`
   - `ExecStart=`
3. Create instance env and config:
   - sudo install -d -m 0755 /etc/rtsp-hdmi
   - sudo nano /etc/rtsp-hdmi/cam1.env
     Example:
     RTSP_HDMI_CONFIG=/etc/rtsp-hdmi/cam1.ini
   - sudo cp config/config.ini.example /etc/rtsp-hdmi/cam1.ini
4. Enable:
   - sudo systemctl daemon-reload
   - sudo systemctl enable --now rtsp-hdmi@cam1.service
   - Optional daily restart: sudo systemctl enable --now rtsp-hdmi-restart@cam1.timer
5. Reload after config changes:
   - sudo systemctl reload rtsp-hdmi@cam1.service

## Restart schedule
- Default: daily service restart at 04:30.
- Change schedule in `deploy/systemd/rtsp-hdmi-restart@.timer` (`OnCalendar=`).
- For full system reboot instead of service restart, change `ExecStart` in
  `rtsp-hdmi-restart@.service` to `/sbin/shutdown -r now`.

## Logs
- journalctl -u rtsp-hdmi@cam1 -f

## Troubleshooting
- Black screen: try `sink = kmssink sync=false` (Raspberry Pi) or `sink = glimagesink sync=false` (macOS)
- Stutter: increase `latency_ms` (e.g. 300-500)
- TCP vs UDP: `tcp` is more reliable on lossy networks

## Arduino
- Arduino-class microcontrollers cannot run Python/GStreamer; this project requires Linux.
