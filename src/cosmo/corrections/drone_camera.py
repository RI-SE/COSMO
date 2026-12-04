"""DroneCamera model and helpers for oblique drone footage correction."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime

import numpy as np

log = logging.getLogger(__name__)

KNOWN_CAMERAS: dict[str, dict] = {
    "mavic3pro-standard": {"hfov_deg": 73.0, "image_width": 3840, "image_height": 2160},
    "mavic3pro-tele":     {"hfov_deg": 35.0, "image_width": 3840, "image_height": 2160},
}


@dataclass
class DroneCamera:
    drone_height: float         # AGL meters
    gimbal_pitch_deg: float     # negative = downward, e.g. -83
    camera_azimuth_deg: float   # viewing direction, degrees clockwise from north (DJI gimbal yaw is absolute)
    image_width: int
    image_height: int
    hfov_deg: float
    drone_lat: float | None = None
    drone_lon: float | None = None
    # Flight-record standard deviations over the sequence: drone_height (m), gimbal_pitch_deg, camera_azimuth_deg
    stddev: dict | None = None

    @property
    def K(self) -> np.ndarray:
        """Pinhole intrinsics from HFOV and image dimensions."""
        fx = (self.image_width / 2) / np.tan(np.radians(self.hfov_deg / 2))
        return np.array([
            [fx, 0.0, self.image_width / 2],
            [0.0, fx, self.image_height / 2],
            [0.0, 0.0, 1.0],
        ])

    @property
    def elevation_angle_deg(self) -> float:
        """Angle from nadir in degrees (0 = straight down, 90 = horizontal)."""
        return 90.0 + self.gimbal_pitch_deg

    def camera_world_pos(self, nadir_xy: np.ndarray) -> np.ndarray:
        """Camera 3D world position given H(image_center) as the nadir ground point."""
        el_rad = np.radians(self.elevation_angle_deg)
        horiz_offset = self.drone_height * np.tan(el_rad)
        az = np.radians(self.camera_azimuth_deg)
        return np.array([
            nadir_xy[0] - horiz_offset * np.sin(az),
            nadir_xy[1] - horiz_offset * np.cos(az),
            self.drone_height,
        ])

    def rotation_matrix(self) -> np.ndarray:
        """World-to-camera rotation matrix R so that p_cam = R @ (p_world - cam_pos)."""
        el = np.radians(self.elevation_angle_deg)
        az = np.radians(self.camera_azimuth_deg)
        # Camera Z = viewing direction
        cam_z = np.array([np.sin(el) * np.sin(az), np.sin(el) * np.cos(az), -np.cos(el)])
        # Camera X = image right (horizontal, perpendicular to viewing direction)
        cam_x = np.array([np.cos(az), -np.sin(az), 0.0])
        # Camera Y = image down
        cam_y = np.cross(cam_z, cam_x)
        norm = np.linalg.norm(cam_y)
        if norm < 1e-12:
            cam_y = np.array([0.0, 0.0, 1.0])
        else:
            cam_y /= norm
        return np.stack([cam_x, cam_y, cam_z], axis=0)


# A flight record holds one segment per recording; the video's segment differs from it by less than this
SEGMENT_MATCH_TOLERANCE_S = 5.0


def _segment_duration_s(seq: dict) -> float | None:
    """Length of a video_stats segment from its time_range, or None."""
    tr = seq.get("time_range") or {}
    try:
        start = datetime.fromisoformat(tr["start"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(tr["end"].replace("Z", "+00:00"))
    except (KeyError, AttributeError, ValueError):
        return None
    return (end - start).total_seconds()


def select_flight_record_sequence(path: str, video_duration_s: float | None) -> tuple[int, str]:
    """Pick the video_stats segment whose length matches the video; returns (index, log message).

    Matches by length, not start time, because the drone clock (and so the flight record) can be wrong by hours.
    Falls back to segment 0 when there is one segment or the video length is unknown.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    seqs = data.get("sequences", data if isinstance(data, list) else [data])
    if len(seqs) <= 1:
        return 0, "flight record has one segment"
    if not video_duration_s:
        return 0, f"flight record has {len(seqs)} segments but the video length is unknown; using segment 0"
    durations = [_segment_duration_s(s) for s in seqs]
    candidates = [(abs(d - video_duration_s), i) for i, d in enumerate(durations) if d is not None]
    if not candidates:
        return 0, f"flight record has {len(seqs)} segments without time ranges; using segment 0"
    diff, best = min(candidates)
    lengths = ", ".join("?" if d is None else f"{d:.0f}" for d in durations)
    msg = (f"flight record segment {best} of {len(seqs)} matches the video length {video_duration_s:.1f} s "
           f"(segment lengths {lengths} s)")
    if diff > max(SEGMENT_MATCH_TOLERANCE_S, 0.05 * video_duration_s):
        msg = f"Warning: no flight record segment matches the video length; closest is {msg}"
    return best, msg


def load_camera_from_flight_record(
    path: str,
    sequence_id: int = 0,
    camera_model: str = "mavic3pro-standard",
    hfov_deg: float | None = None,
    image_width: int | None = None,
    image_height: int | None = None,
) -> DroneCamera:
    """Build DroneCamera from a FlightRecord_*.video_stats.json file."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    seqs = data.get("sequences", data if isinstance(data, list) else [data])
    seq = seqs[sequence_id]
    stats = seq["stats"]

    drone_height = float(stats["osd"]["height_agl"]["mean"])
    gimbal_pitch = float(stats["gimbal"]["pitch"]["mean"])
    gimbal_yaw = float(stats["gimbal"]["yaw"]["mean"])
    # DJI flight records log the gimbal yaw as an absolute heading (within ~±20° of the drone yaw in all our
    # campaigns), not relative to the drone; adding the drone yaw doubled the heading
    camera_azimuth = gimbal_yaw

    cam_defaults = KNOWN_CAMERAS.get(camera_model, {})
    resolved_hfov = hfov_deg if hfov_deg is not None else cam_defaults.get("hfov_deg", 73.0)
    resolved_width = image_width if image_width is not None else cam_defaults.get("image_width", 3840)
    resolved_height = image_height if image_height is not None else cam_defaults.get("image_height", 2160)

    try:
        drone_lat = float(stats["osd"]["latitude"]["mean"])
        drone_lon = float(stats["osd"]["longitude"]["mean"])
    except (KeyError, TypeError):
        drone_lat = None
        drone_lon = None

    def _stddev(*keys):
        try:
            values = [float(stats[group][name]["stddev"]) for group, name in keys]
        except (KeyError, TypeError, ValueError):
            return None
        return sum(v * v for v in values) ** 0.5

    cam = DroneCamera(
        stddev={"drone_height": _stddev(("osd", "height_agl")), "gimbal_pitch_deg": _stddev(("gimbal", "pitch")),
                "camera_azimuth_deg": _stddev(("gimbal", "yaw"))},
        drone_height=drone_height,
        gimbal_pitch_deg=gimbal_pitch,
        camera_azimuth_deg=camera_azimuth,
        image_width=resolved_width,
        image_height=resolved_height,
        hfov_deg=resolved_hfov,
        drone_lat=drone_lat,
        drone_lon=drone_lon,
    )
    log.info(
        "DroneCamera: height=%.1fm, el=%.1f° from nadir, az=%.1f°, hfov=%.1f°",
        drone_height, cam.elevation_angle_deg, camera_azimuth, resolved_hfov,
    )
    return cam
