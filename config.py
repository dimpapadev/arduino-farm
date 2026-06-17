"""
config.py — Central configuration for Laser Farm.
Edit the values here before deployment.
Import the CFG singleton everywhere:  from config import CFG
"""
from dataclasses import dataclass, field
from pathlib import Path

# Must match MAX_LASER_MS in laser_farm_controller.ino
ARDUINO_MAX_LASER_MS: int = 300


@dataclass
class SerialCfg:
    port: str          = "/dev/ttyUSB0"   # or /dev/ttyACM0 for Uno via USB
    baud: int          = 115200
    timeout: float     = 2.0
    retry_delay: float = 3.0
    max_retries: int   = 5


@dataclass
class WateringCfg:
    dry_pct: float          = 35.0    # pump activates below this moisture %
    wet_pct: float          = 65.0    # pump stops above this moisture %
    min_interval_s: float   = 300.0   # minimum seconds between pump cycles
    max_daily_s: float      = 600.0   # total pump runtime per day (safety cap)
    check_interval_s: float = 10.0    # how often to evaluate moisture level

    def __post_init__(self):
        if not (0 < self.dry_pct < self.wet_pct <= 100):
            raise ValueError(
                f"dry_pct ({self.dry_pct}) must be < wet_pct ({self.wet_pct}), "
                "both in (0, 100]"
            )
        if self.max_daily_s <= 0:
            raise ValueError("max_daily_s must be positive")
        if self.check_interval_s <= 0:
            raise ValueError("check_interval_s must be positive")
        if self.min_interval_s < 0:
            raise ValueError("min_interval_s must be non-negative")


@dataclass
class VisionCfg:
    model_path: str        = "models/best.pt"  # fine-tuned YOLOv8n weights file
    confidence: float      = 0.80               # minimum detection confidence (0–1)
    iou_threshold: float   = 0.45               # non-max suppression threshold
    frame_w: int           = 640
    frame_h: int           = 480
    scan_interval_s: float = 4.0                # seconds between detection runs
    device: str            = "cpu"              # "cpu" or "0" for GPU

    def __post_init__(self):
        if not (0 < self.confidence <= 1.0):
            raise ValueError(f"confidence ({self.confidence}) must be in (0, 1]")
        if not (0 < self.iou_threshold <= 1.0):
            raise ValueError(f"iou_threshold ({self.iou_threshold}) must be in (0, 1]")
        if self.frame_w <= 0 or self.frame_h <= 0:
            raise ValueError("frame_w and frame_h must be positive")
        if self.scan_interval_s <= 0:
            raise ValueError("scan_interval_s must be positive")


@dataclass
class TurretCfg:
    # Camera Module 3 field of view (degrees)
    h_fov: float  = 62.2
    v_fov: float  = 48.8
    # Servo center positions (degrees) — must match SERVO_CENTER in Arduino
    center_pan: float  = 90.0
    center_tilt: float = 90.0
    # Servo travel limits (degrees) — must stay within Arduino's hardware clamps
    pan_min: float  = 40.0
    pan_max: float  = 140.0
    tilt_min: float = 55.0
    tilt_max: float = 125.0
    # Time (ms) to wait after servo move before firing laser
    settle_ms: float = 150.0

    def __post_init__(self):
        if not (self.pan_min < self.center_pan < self.pan_max):
            raise ValueError(
                f"center_pan ({self.center_pan}) must be between "
                f"pan_min ({self.pan_min}) and pan_max ({self.pan_max})"
            )
        if not (self.tilt_min < self.center_tilt < self.tilt_max):
            raise ValueError(
                f"center_tilt ({self.center_tilt}) must be between "
                f"tilt_min ({self.tilt_min}) and tilt_max ({self.tilt_max})"
            )
        if not (0 < self.h_fov < 180):
            raise ValueError(f"h_fov ({self.h_fov}) must be in (0, 180)")
        if not (0 < self.v_fov < 180):
            raise ValueError(f"v_fov ({self.v_fov}) must be in (0, 180)")
        if self.settle_ms <= 0:
            raise ValueError("settle_ms must be positive")


@dataclass
class LaserCfg:
    fire_duration_ms: int = 200     # laser on time per shot (ms); Arduino caps at 300
    cooldown_s: float     = 3.0     # minimum interval between shots
    max_daily_shots: int  = 500     # absolute daily shot limit
    # Offset from camera optical axis to laser spot (degrees) — calibrate empirically
    pan_offset: float  = 0.0
    tilt_offset: float = 0.0

    def __post_init__(self):
        if not (1 <= self.fire_duration_ms <= ARDUINO_MAX_LASER_MS):
            raise ValueError(
                f"fire_duration_ms ({self.fire_duration_ms}) must be "
                f"1–{ARDUINO_MAX_LASER_MS} (Arduino firmware hard cap)"
            )
        if self.cooldown_s < 0:
            raise ValueError("cooldown_s must be non-negative")
        if self.max_daily_shots <= 0:
            raise ValueError("max_daily_shots must be positive")


@dataclass
class MqttCfg:
    enabled: bool      = False        # set True once Mosquitto is running (Phase 8)
    host: str          = "localhost"
    port: int          = 1883
    topic_prefix: str  = "farm"
    qos: int           = 1


@dataclass
class Cfg:
    serial:   SerialCfg    = field(default_factory=SerialCfg)
    watering: WateringCfg  = field(default_factory=WateringCfg)
    vision:   VisionCfg    = field(default_factory=VisionCfg)
    turret:   TurretCfg    = field(default_factory=TurretCfg)
    laser:    LaserCfg     = field(default_factory=LaserCfg)
    mqtt:     MqttCfg      = field(default_factory=MqttCfg)

    log_dir:   Path = Path("logs")
    data_dir:  Path = Path("data")
    log_level: str  = "INFO"


# ── Singleton — import this everywhere ───────────────────────────────────────
CFG = Cfg()
