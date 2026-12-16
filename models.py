#!/usr/bin/env python3

import logging
import math
import os
import time
import requests
import uuid

from dataclasses import dataclass, field

log = logging.getLogger("cc_auto.models")


#***PROPORTIONAL-INTEGRAL-DERIVATIVE CONTROLLER****
#--------------------------------------------------
#--------------------------------------------------
#   CONFIGURATION
#--------------------------------------------------
class PIDConfig:
    _FLOAT_FIELDS = {"target_temp", "deadband", "deadband_offset", "kp", "ki", "kd"}
    _INT_FIELDS = {
        "min_duty", "target_duty", "max_duty",
        "critical_temp", "safety_margin", "d_filter_n",
    }

    def __init__(
        self,
        target_temp: float = 70.0,
        deadband: float = 0,
        deadband_offset: float = 0,
        min_duty: int = 20,
        target_duty: int = 70,
        max_duty: int = 100,
        critical_temp: int = 87,
        safety_margin: int = 5,
        kp: float = 2.0, # duty% per degree of error
        ki: float = 0.05, # duty% per (degree * sec) of accumulated error
        kd: float = 3,
        d_filter_n: int = 3
    ):
        self.update({
            "target_temp": target_temp,
            "deadband": deadband,
            "deadband_offset": deadband_offset,
            "min_duty": min_duty,
            "target_duty": target_duty,
            "max_duty": max_duty,
            "critical_temp": critical_temp,
            "safety_margin": safety_margin,
            "kp": kp,
            "ki": ki,
            "kd": kd,
            "d_filter_n": d_filter_n,
        })

    def __setattr__(self, name, value):
        raise AttributeError(f"PIDConfig.{name} is read-only; use update()")

    def update(self, values: dict) -> None:
        unknown = values.keys() - self._FLOAT_FIELDS - self._INT_FIELDS
        if unknown:
            raise ValueError(f"Unknown PID configuration field(s): {', '.join(sorted(unknown))}")

        candidate = {
            key: getattr(self, key)
            for key in self._FLOAT_FIELDS | self._INT_FIELDS
            if hasattr(self, key)
        }
        candidate.update(values)

        normalized = {}
        for key in self._FLOAT_FIELDS | self._INT_FIELDS:
            value = candidate[key]
            if isinstance(value, bool):
                raise ValueError(f"{key} must be a number, not a boolean")
            try:
                number = float(value)
            except (OverflowError, TypeError, ValueError) as error:
                raise ValueError(f"{key} must be a finite number") from error
            if not math.isfinite(number):
                raise ValueError(f"{key} must be a finite number")

            if key in self._INT_FIELDS:
                if not number.is_integer():
                    raise ValueError(f"{key} must be an integer")
                normalized[key] = int(number)
            else:
                normalized[key] = number

        for key in ("min_duty", "target_duty", "max_duty"):
            if not 0 <= normalized[key] <= 100:
                raise ValueError(f"{key} must be between 0 and 100")
        if not normalized["min_duty"] <= normalized["target_duty"] <= normalized["max_duty"]:
            raise ValueError("Duty values must satisfy min_duty <= target_duty <= max_duty")
        if normalized["deadband"] < 0:
            raise ValueError("deadband must be non-negative")
        if abs(normalized["deadband_offset"]) > normalized["deadband"]:
            raise ValueError("deadband_offset must be within +/- deadband")
        for key in ("kp", "ki", "kd"):
            if normalized[key] < 0:
                raise ValueError(f"{key} must be non-negative")
        if normalized["safety_margin"] < 0:
            raise ValueError("safety_margin must be non-negative")
        if normalized["d_filter_n"] < 1:
            raise ValueError("d_filter_n must be at least 1")

        deadband_high = (
            normalized["target_temp"]
            + normalized["deadband"]
            + normalized["deadband_offset"]
        )
        deadband_low = (
            normalized["target_temp"]
            - normalized["deadband"]
            + normalized["deadband_offset"]
        )
        if not math.isfinite(deadband_high) or not math.isfinite(deadband_low):
            raise ValueError("Deadband boundaries must be finite")
        normalized["deadband_high"] = deadband_high
        normalized["deadband_low"] = deadband_low

        for key, value in normalized.items():
            object.__setattr__(self, key, value)

#--------------------------------------------------
#   PROPORTIONAL-INTEGRAL CALCULATIONS
#--------------------------------------------------
class PIDController:
    def __init__(self, config: PIDConfig):
        self.config = config
        self.integral = 0.0
        self.last_time = None
        self.safety_enabled = False
        self.last_error = None
        self.filtered_deriv = 0.0
        self.uid = field(default_factory=lambda: str(uuid.uuid4()))



    def _error(self, current_temp: float):
        if current_temp > self.config.deadband_high:
            return current_temp - self.config.deadband_high # positive if too hot
        if current_temp < self.config.deadband_low:
            return current_temp - self.config.deadband_low # negative if too cool
        return 0.0

    def update(self, current_temp: float) -> int:
        now = time.monotonic()
        dt = 0.0 if self.last_time is None else (now - self.last_time)
        self.last_time = now

        error = self._error(current_temp)
        p_term = self.config.kp * error
        potential_integral = self.integral + (error * dt)
        i_term = potential_integral * self.config.ki
        raw_deriv = 0.0 if (self.last_error is None or dt == 0.0) else (error - self.last_error) / dt
        self.filtered_deriv += (raw_deriv - self.filtered_deriv) / self.config.d_filter_n
        self.last_error = error
        d_term = self.config.kd * self.filtered_deriv

        duty = self.config.target_duty + p_term + i_term + d_term

        #saturation block
        is_saturated_high = (duty >= self.config.max_duty) and (error > 0)
        is_saturated_low = (duty <= self.config.min_duty) and (error < 0)

        if not (is_saturated_high or is_saturated_low):
            self.integral = potential_integral
        else:
            i_term = self.integral * self.config.ki
            duty = self.config.target_duty + p_term + i_term

        duty = max(self.config.min_duty, min(self.config.max_duty, duty))

        log.debug(f"temp={current_temp} error={error} P={p_term} I={i_term} integral={self.integral} duty={duty}")

        return round(duty)

    def safety_check(self, current_temp: float) -> bool:
        if current_temp >= self.config.critical_temp:
            if not self.safety_enabled:
                log.warning(
                    f"SAFETY OVERRIDE: temp={current_temp}°C >= critical={self.config.critical_temp}°C -- forcing 100%% duty"
                )
            self.safety_enabled = True
        elif self.safety_enabled and current_temp <= (self.config.critical_temp - self.config.safety_margin):
            log.info(f"Safety override released: temp={current_temp}°C")
            self.safety_enabled = False
        return self.safety_enabled


#******************COOLERCONTROL*******************
#--------------------------------------------------
#--------------------------------------------------
#   CONFIGURATION
#--------------------------------------------------
TOKEN_FILE = os.environ.get("CC_PID_TOKEN_FILE", "/etc/cc_pid/token")

@dataclass
class SessionConfig:
    base_url: str = os.environ.get("COOLERCONTROL_URL", "http://localhost:11987").rstrip("/")
    auth_token: str = field(default_factory=lambda: SessionConfig._load_token())

    @staticmethod
    def _load_token() -> str:
        token = os.environ.get("COOLERCONTROL_TOKEN", "").strip()
        if token:
            return token
        try:
            with open(TOKEN_FILE, "r") as f:
                token = f.read().strip()
                log.info(f"Loaded token: {token}")
        except OSError as e:
            log.error(f"Failed to read file {TOKEN_FILE}: {e}")
            return ""
        if not token:
            log.error(f"Token file {TOKEN_FILE} is empty")
        return token

#--------------------------------------------------
#   SESSION CLIENT
#--------------------------------------------------
class CoolerControlSessionClient:
    def __init__(self, config: SessionConfig):
        if not config.auth_token:
            raise RuntimeError("No auth token provided. Set env or use a token file.")

        self.config = config
        self.session = requests.Session()
        if config.auth_token:
            self.session.headers.update({
                "Authorization": f"Bearer {config.auth_token}",
                "Content-Type": "application/json",
                "Accept": "application/json"
            })

    def get_profiles(self):
        url = f"{self.config.base_url}/profiles"
        resp = self.session.get(url, timeout=5)
        resp.raise_for_status()
        return {p["uid"]: p for p in resp.json()["profiles"]}

    def get_temp(self, fan_device_uid: str, temp_sensor_name: str) -> float:
        url = f"{self.config.base_url}/status/{fan_device_uid}/channels/{temp_sensor_name}"
        resp = self.session.get(url, timeout=5)
        resp.raise_for_status()

        data = resp.json()

        try:
            return float(data["status_history"][0]["temps"][0]["temp"])
        except Exception as e:
            raise RuntimeError(f"Could not find temp '{temp_sensor_name}' on device {fan_device_uid}") from e

    def set_duty(self, profile_cache: dict[str, dict], profile_uid: str, duty: int):
        profile = profile_cache.get(profile_uid)
        if profile is None:
            log.error(f"Profile UID {profile_uid} not found in this pass's profile cache")
            return
        
        url = f"{self.config.base_url}/profiles"
        profile["speed_fixed"] = duty

        put_resp = self.session.put(url, json=profile, timeout=5)

        if not put_resp.ok:
            log.error(f"PUT /profiles failed for {profile_uid}: {put_resp.text}")
        put_resp.raise_for_status()


#************PID SUPERVISORY CONTROLLER************
#--------------------------------------------------
#--------------------------------------------------
#   CONFIGURATION
#--------------------------------------------------
@dataclass
class TempSource:
    temp_name: str
    device_uid: str

@dataclass
class PIDSupervisoryController:
    name: str
    temp_source: TempSource
    controller: PIDController
    profile_uid: str
    last_duty: int = None
    uid: str = field(default_factory=lambda: str(uuid.uuid4()))