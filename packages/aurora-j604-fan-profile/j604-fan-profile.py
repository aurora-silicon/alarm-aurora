#!/usr/bin/python
# SPDX-License-Identifier: MIT
"""Opt-in gradual fan control for the guarded j604 device tree."""

import errno
import json
import os
import signal
import struct
import sys
import time
from pathlib import Path

DT = Path("/proc/device-tree")
HWMON_DT = DT / "soc/smc@38c600000/hwmon"
LEASE = Path("/sys/module/macsmc_hwmon/parameters/fan_lease_s")
START_MC = 63_000
RELEASE_MC = 60_000
HIGH_MC = 80_000
HIGH_TARGET_RPM = 4_500
HOT_MC = 88_000
MAX_TARGET_RPM = 5_500
MAX_RPM_STEP = 250
RPM_DEADBAND = 50
COOLDOWN_HOLD_SECONDS = 30
LEASE_SECONDS = 15
REFRESH_SECONDS = 5
CAP_START_MC = 95_000
CAP_RELEASE_MC = 90_000
CAP_RELEASE_SECONDS = 30
CPUFREQ = Path("/sys/devices/system/cpu/cpufreq")
CAP_STATE = Path("/run/j604-fan-profile/cpu-caps.json")
CPU_CAPS = {"policy0": (4_464_000, 3_096_000), "policy1": (2_892_000, 2_496_000)}
GUARD_BUSY_ERRNOS = (errno.EBUSY, errno.EAGAIN)


def read_int(path):
    return int(path.read_text())


def write_int(path, value):
    descriptor = os.open(path, os.O_WRONLY)
    try:
        value_bytes = f"{value}\n".encode("ascii")
        if os.write(descriptor, value_bytes) != len(value_bytes):
            raise OSError(errno.EIO, f"Short write to {path}")
    finally:
        os.close(descriptor)


def target_for_temperature(temperature, minimum):
    if temperature <= HIGH_MC:
        temperature = max(START_MC, temperature)
        return minimum + (temperature - START_MC) * (HIGH_TARGET_RPM - minimum) // (HIGH_MC - START_MC)
    temperature = min(HOT_MC, temperature)
    return HIGH_TARGET_RPM + (temperature - HIGH_MC) * (MAX_TARGET_RPM - HIGH_TARGET_RPM) // (HOT_MC - HIGH_MC)


def limit_step(previous, target):
    return max(previous - MAX_RPM_STEP, min(previous + MAX_RPM_STEP, target))


def cooldown_target(speed, desired, now, hold_until):
    if desired >= speed + RPM_DEADBAND:
        return limit_step(speed, desired), None
    if hold_until is None and desired <= speed - RPM_DEADBAND:
        hold_until = now + COOLDOWN_HOLD_SECONDS
    if hold_until is not None and now < hold_until:
        return speed, hold_until
    return limit_step(speed, desired), hold_until


def release(target):
    try:
        write_int(target, 0)
    except OSError as error:
        if error.errno not in GUARD_BUSY_ERRNOS:
            raise
        # A hot guard owns the fan and will return it directly to firmware.


def read_guard_property(name):
    return struct.unpack(">I", (HWMON_DT / name).read_bytes())[0]


def read_cpu_limits():
    limits = {}
    for name, (maximum, _) in CPU_CAPS.items():
        policy = CPUFREQ / name
        if ((policy / "scaling_driver").read_text().strip() != "apple-cpufreq"
                or read_int(policy / "cpuinfo_max_freq") != maximum):
            raise RuntimeError(f"Unexpected CPU cluster at {policy}.")
        limits[name] = read_int(policy / "scaling_max_freq")
    return limits


def apply_cpu_caps(baseline):
    originals = {}
    for name, (_, cap) in CPU_CAPS.items():
        policy = CPUFREQ / name
        effective = read_int(policy / "scaling_max_freq")
        if effective <= cap or baseline[name] <= cap:
            continue
        if read_int(policy / "scaling_min_freq") > cap:
            raise RuntimeError(f"The configured CPU minimum exceeds the thermal cap for {name}.")
        # scaling_max_freq reports the effective QoS ceiling. The current value
        # can already reflect a temporary Aurora thermal restriction.
        originals[name] = baseline[name]

    # Record every prior limit before changing either cluster so the stop hook
    # can restore them even if the service is killed during the writes.
    temporary = CAP_STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(originals))
    temporary.replace(CAP_STATE)
    for name in originals:
        target = CPUFREQ / name / "scaling_max_freq"
        cap = CPU_CAPS[name][1]
        write_int(target, cap)
        if read_int(target) > cap:
            raise RuntimeError(f"Could not verify the thermal cap for {name}.")


def restore_cpu_caps():
    if not CAP_STATE.exists():
        return
    originals = json.loads(CAP_STATE.read_text())
    for name, previous in originals.items():
        target = CPUFREQ / name / "scaling_max_freq"
        if read_int(target) <= CPU_CAPS[name][1]:
            write_int(target, previous)
            # Another kernel QoS request may still impose a lower effective cap.
            if read_int(target) > previous:
                raise RuntimeError(f"Could not restore the CPU limit for {name}.")
    CAP_STATE.unlink()


def update_cpu_caps(temperature, now, cool_since, baseline):
    if not CAP_STATE.exists():
        if temperature >= CAP_START_MC:
            apply_cpu_caps(baseline)
            print("Applied CPU frequency caps at the 95 C cutoff.", flush=True)
        return None
    if temperature >= CAP_RELEASE_MC:
        return None
    if cool_since is None:
        return now
    if now - cool_since >= CAP_RELEASE_SECONDS:
        restore_cpu_caps()
        print("Restored CPU frequency limits after 30 seconds below 90 C.", flush=True)
        return None
    return cool_since


def run():
    if b"apple,j604" not in (DT / "compatible").read_bytes().split(b"\0"):
        raise RuntimeError("The gradual profile requires a j604.")
    if not (HWMON_DT / "fan-f0ac/apple,fan-manual-control").exists():
        raise RuntimeError("The guarded fan DTB is not active.")
    guard_keys = (HWMON_DT / "apple,fan-guard-keys").read_bytes().rstrip(b"\0").split(b"\0")
    soc_keys = (HWMON_DT / "apple,soc-die-keys").read_bytes().rstrip(b"\0").split(b"\0")
    if (len(guard_keys) != 15 or guard_keys != soc_keys or
            read_guard_property("apple,fan-guard-millicelsius") != 100_000 or
            read_guard_property("apple,fan-guard-hysteresis-millicelsius") != 10_000):
        raise RuntimeError("The validated j604 thermal guard is required.")

    hwmon = next(path.parent for path in Path("/sys/class/hwmon").glob("hwmon*/name")
                 if path.read_text().strip() == "macsmc_hwmon")
    temperature_path = next(path.with_name("temp") for path in
                            Path("/sys/class/thermal").glob("thermal_zone*/type")
                            if path.read_text().strip() == "macsmc_soc_die")
    target_path = hwmon / "fan1_target"
    minimum = read_int(hwmon / "fan1_min")
    maximum = read_int(hwmon / "fan1_max")
    if not 0 < minimum < HIGH_TARGET_RPM < MAX_TARGET_RPM <= maximum:
        raise RuntimeError("The firmware fan range does not support the profile.")

    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    original_lease = read_int(LEASE)
    speed = None
    hold_until = None
    cpu_cool_since = None
    next_refresh = 0
    suspend_offset = time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()
    try:
        restore_cpu_caps()
        baseline_cpu_limits = read_cpu_limits()
        write_int(LEASE, LEASE_SECONDS)
        print("Gradual j604 fan profile running.", flush=True)
        while not stopping:
            now = time.clock_gettime(time.CLOCK_BOOTTIME)
            new_suspend_offset = now - time.monotonic()
            temperature = read_int(temperature_path)
            current = read_int(target_path)

            # The driver drops its lease on suspend. The difference between the
            # two clocks changes across suspend, but not during a slow SMC write.
            if new_suspend_offset - suspend_offset > 0.5 or current > MAX_TARGET_RPM:
                speed = None
            if new_suspend_offset - suspend_offset > 0.5:
                cpu_cool_since = None
            suspend_offset = new_suspend_offset
            cpu_cool_since = update_cpu_caps(temperature, now, cpu_cool_since, baseline_cpu_limits)

            if speed is None:
                hold_until = None
            if (speed == minimum and temperature <= RELEASE_MC
                    and (hold_until is None or now >= hold_until)):
                release(target_path)
                speed = None
            elif speed is not None or temperature >= START_MC:
                desired = target_for_temperature(temperature, minimum)
                if speed is not None or current < desired:
                    if speed is None:
                        target = max(current, minimum)
                    else:
                        previous_hold = hold_until
                        target, hold_until = cooldown_target(speed, desired, now, hold_until)
                        if previous_hold is None and hold_until is not None:
                            print(f"Holding {speed} RPM for {COOLDOWN_HOLD_SECONDS} seconds before cooldown.",
                                  flush=True)
                    if speed is None or abs(target - speed) >= RPM_DEADBAND or now >= next_refresh:
                        try:
                            write_int(target_path, target)
                        except OSError as error:
                            if error.errno not in GUARD_BUSY_ERRNOS:
                                raise
                            speed = None
                        else:
                            speed = target
                            next_refresh = time.clock_gettime(time.CLOCK_BOOTTIME) + REFRESH_SECONDS
            time.sleep(1)
    finally:
        try:
            restore_cpu_caps()
        finally:
            try:
                if speed is not None:
                    release(target_path)
            finally:
                write_int(LEASE, original_lease)


if __name__ == "__main__":
    if sys.argv[1:] == ["--restore-cpu-caps"]:
        restore_cpu_caps()
    else:
        run()
