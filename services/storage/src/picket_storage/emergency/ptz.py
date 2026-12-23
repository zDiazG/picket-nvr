"""PTZ for the emergency page: bounded moves, a stop that always happens, audit on every call.

A target carries a client factory (an `onvif.OnvifClient`-like object per call), the ONVIF
profile token and the probed capabilities. A camera whose probe says it has no PTZ is
refused here, so the page cannot offer or perform what the camera lacks.

A move is sent with the ONVIF timeout set to the requested duration (so the camera also
ends it by itself) and a server-side timer sends an explicit stop at the same time. A new
move, a stop or `close()` replaces or cancels the timer. A failed stop is retried; a stop
that still fails is audited as such.

Some cameras turn one fixed step per move, whatever its speed and duration, and drop commands that
come too soon (``onvif.Quirks.step_seconds``). For those the duration becomes a number of steps: the
first is sent at once and a timer sends the others. A stop or a newer move drops the steps that are
left, and no stop is sent: the camera has stopped by then and would drop the next move for it. After
a change of tilt direction the move gets extra steps, because the gears take up slack first.

One command runs per camera at a time. A caller that waits longer than ``lock_wait``
seconds for the camera (a stop waits ``STOP_WAIT``) is refused with ``ptz-busy`` instead of
queueing behind a camera that does not answer. Targets can be added and removed while the
controller runs, so the node can probe cameras after it started or after a camera change.
"""

from __future__ import annotations

import contextlib
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .. import onvif

DEFAULT_SECONDS = 1.0
MIN_SECONDS = 0.1
MAX_SECONDS = 5.0
STOP_ATTEMPTS = 3
STOP_RETRY_DELAY = 0.3
LOCK_WAIT = 5.0
STOP_WAIT = 15.0
MAX_PRESETS = 256
PRESET_TOKEN = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")

Audit = Callable[[str, str, str, str], None]   # event, username, source, detail
LOG = logging.getLogger("picket_storage.emergency.ptz")


class PtzError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass
class PtzTarget:
    camera_id: str
    client_factory: Callable[[], object]
    profile_token: str
    capabilities: dict = field(default_factory=dict)   # the result of probe_capabilities
    # The longest move the camera honours (its PTZ profile). The camera ends a longer ContinuousMove
    # on its own, so the timer, the audit line and the answer must not claim more than this.
    max_seconds: float | None = None
    quirks: onvif.Quirks = onvif.DEFAULT_QUIRKS


def _take(trace: dict | None, client: object) -> None:
    if trace is not None:
        trace.update(client.take_timing())


class PtzController:
    def __init__(self, targets: dict[str, PtzTarget], audit: Audit, max_seconds: float = MAX_SECONDS,
                 sleep: Callable[[float], None] = time.sleep, lock_wait: float = LOCK_WAIT,
                 stop_wait: float = STOP_WAIT) -> None:
        self.targets = targets
        self.audit = audit
        self.max_seconds = max_seconds
        self.sleep = sleep
        self.lock_wait = lock_wait
        self.stop_wait = stop_wait
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._generation: dict[str, int] = {}
        # camera -> (tilt direction, steps the gears still take up), for cameras that turn in steps.
        # A camera not in here has an unknown last direction and is treated as turning back.
        self._slack: dict[str, tuple[int, int]] = {}
        self._closed = False

    def capabilities(self, camera_id: str) -> dict:
        target = self.targets.get(camera_id)
        found = target.capabilities if target else {}
        return {"ptz": bool(found.get("ptz")), "zoom": bool(found.get("ptz") and found.get("zoom")),
                "presets": bool(found.get("ptz") and found.get("presets"))}

    def add_target(self, target: PtzTarget) -> None:
        """Make a camera drivable (or replace its client after a change)."""
        with self._guard:
            self._lock_of(target.camera_id)
            self.targets[target.camera_id] = target

    def remove_target(self, camera_id: str) -> None:
        """Forget a camera; a move in progress is stopped first."""
        target = self.targets.get(camera_id)
        if target is not None:
            try:
                with self._exclusive(camera_id, self.stop_wait):
                    if camera_id in self._timers:   # only a camera that is moving needs a stop
                        self._cancel(camera_id)
                        self._stop_with_retries(target)
            except PtzError:
                pass   # the camera's own timeout ends the move
        with self._guard:
            self.targets.pop(camera_id, None)
            self._slack.pop(camera_id, None)

    def _lock_of(self, camera_id: str) -> threading.Lock:
        # Callers hold self._guard or call from add_target; creation is cheap and idempotent.
        lock = self._locks.get(camera_id)
        if lock is None:
            lock = self._locks[camera_id] = threading.Lock()
            self._generation.setdefault(camera_id, 0)
        return lock

    @contextlib.contextmanager
    def _exclusive(self, camera_id: str, wait: float):
        with self._guard:
            lock = self._lock_of(camera_id)
        if not lock.acquire(timeout=wait):
            raise PtzError(409, "ptz-busy")
        try:
            yield
        finally:
            lock.release()

    def _target(self, camera_id: str) -> PtzTarget:
        target = self.targets.get(camera_id)
        if target is None or not target.capabilities.get("ptz"):
            raise PtzError(409, "ptz-unavailable")
        return target

    @staticmethod
    def _speed(value: object) -> float:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise PtzError(400, "bad-speed") from None
        if not math.isfinite(number):
            raise PtzError(400, "bad-speed")
        return max(-1.0, min(1.0, number))

    def _cancel(self, camera_id: str) -> None:
        self._generation[camera_id] += 1   # a timer already firing sees a stale generation
        timer = self._timers.pop(camera_id, None)
        if timer:
            timer.cancel()

    def move(self, camera_id: str, username: str, source: str, pan: object = 0, tilt: object = 0,
             zoom: object = 0, seconds: object = DEFAULT_SECONDS, trace: dict | None = None) -> float:
        """Start a move and return the duration used (clamped). ``trace``, when given, receives the
        settle, interval and SOAP seconds of this command's camera calls."""
        target = self._target(camera_id)
        pan_v, tilt_v, zoom_v = self._speed(pan), self._speed(tilt), self._speed(zoom)
        if pan_v == tilt_v == zoom_v == 0.0:
            raise PtzError(400, "no-movement")
        try:
            duration = float(seconds)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise PtzError(400, "bad-duration") from None
        if not math.isfinite(duration):
            raise PtzError(400, "bad-duration")
        limit = self.max_seconds if target.max_seconds is None else min(self.max_seconds, target.max_seconds)
        duration = max(MIN_SECONDS, min(limit, duration))
        detail = f"camera={camera_id} move pan={pan_v:g} tilt={tilt_v:g} zoom={zoom_v:g} seconds={duration:g}"
        with self._exclusive(camera_id, self.lock_wait):
            if self._closed:
                raise PtzError(503, "shutting-down")
            self._cancel(camera_id)
            client = target.client_factory()
            client.take_timing()   # time left by earlier calls on a shared client is not this command's
            speeds, stepped = (pan_v, tilt_v, zoom_v), target.quirks.step_seconds is not None
            steps = self._steps(target, speeds, duration) if stepped else 1
            try:
                self._send(target, client, speeds, duration)
            except onvif.OnvifError as exc:
                _take(trace, client)
                self.audit("ptz", username, source, f"{detail} failed={type(exc).__name__}")
                self._stop_with_retries(target)   # the camera state is unknown after a failed move
                raise PtzError(502, "camera-error") from None
            _take(trace, client)
            who = (camera_id, username, source, self._generation[camera_id])
            if stepped:
                self._later(camera_id, target.quirks.step_seconds, self._step, (*who, speeds, duration, steps - 1))
            else:
                self._later(camera_id, duration, self._expire, who)
        self.audit("ptz", username, source, detail)
        return duration

    def _later(self, camera_id: str, seconds: float, action: Callable[..., None], args: tuple) -> None:
        timer = threading.Timer(seconds, action, args)
        timer.daemon = True
        self._timers[camera_id] = timer
        timer.start()

    def _steps(self, target: PtzTarget, speeds: tuple, duration: float) -> int:
        """How many steps a move takes, with those that the gears take up after a tilt reversal."""
        steps = max(1, round(duration / target.quirks.seconds_per_step))
        pan, tilt, _ = speeds
        if tilt and not pan:   # such a camera ignores the tilt of a move that also pans
            direction, slack = self._slack.get(target.camera_id, (0, 0))
            if direction != (1 if tilt > 0 else -1):
                slack = target.quirks.tilt_slack_steps
                self._slack[target.camera_id] = (1 if tilt > 0 else -1, slack)
            steps += slack
        return steps

    def _send(self, target: PtzTarget, client: object, speeds: tuple, duration: float) -> None:
        if target.quirks.step_seconds is None:
            client.ptz_continuous_move(target.profile_token, *speeds, duration)
            return
        client.ptz_continuous_move(target.profile_token, *speeds, min(duration, target.quirks.seconds_per_step))
        direction, slack = self._slack.get(target.camera_id, (0, 0))
        if slack and speeds[1] and not speeds[0]:
            self._slack[target.camera_id] = (direction, slack - 1)

    def _step(self, camera_id: str, username: str, source: str, generation: int, speeds: tuple, duration: float,
              left: int) -> None:
        """Timer callback for a camera that turns in steps: send the next one, or end the move."""
        target = self.targets.get(camera_id)
        if target is None:
            return
        try:
            with self._exclusive(camera_id, self.lock_wait):
                if generation != self._generation[camera_id]:
                    return   # a stop or a newer move took over
                if left <= 0:
                    self._timers.pop(camera_id, None)
                    return
                self._send(target, target.client_factory(), speeds, duration)
                self._later(camera_id, target.quirks.step_seconds, self._step,
                            (camera_id, username, source, generation, speeds, duration, left - 1))
        except (onvif.OnvifError, PtzError) as exc:
            if generation == self._generation[camera_id]:
                self._timers.pop(camera_id, None)   # the move is over; no step is sent late
            LOG.warning("ptz step failed camera=%r left=%d error=%s", camera_id, left, type(exc).__name__)
            self.audit("ptz", username, source, f"camera={camera_id} step failed={type(exc).__name__}")

    def moving(self, camera_id: str) -> bool:
        """True while a move started here has not run out or been stopped."""
        return camera_id in self._timers

    def stop(self, camera_id: str, username: str, source: str, trace: dict | None = None) -> None:
        target = self._target(camera_id)
        with self._exclusive(camera_id, self.stop_wait):
            self._cancel(camera_id)
            client = target.client_factory()
            client.take_timing()
            ok = self._stop_with_retries(target, client)
            _take(trace, client)
        self.audit("ptz", username, source, f"camera={camera_id} stop" + ("" if ok else " failed"))
        if not ok:
            raise PtzError(502, "camera-error")

    def _stop_with_retries(self, target: PtzTarget, client: object | None = None) -> bool:
        if target.quirks.step_seconds is not None:
            return True   # the camera stopped by itself; the caller has dropped the steps that were left
        for attempt in range(STOP_ATTEMPTS):
            try:
                (client or target.client_factory()).ptz_stop(target.profile_token)
                return True
            except onvif.OnvifError:
                if attempt + 1 < STOP_ATTEMPTS:
                    self.sleep(STOP_RETRY_DELAY)
        return False

    def _expire(self, camera_id: str, username: str, source: str, generation: int) -> None:
        """Timer callback: the move ran out, so stop explicitly."""
        target = self.targets.get(camera_id)
        if target is None:
            return
        try:
            with self._exclusive(camera_id, self.stop_wait):
                if generation != self._generation[camera_id]:
                    return   # a stop or a newer move took over
                self._timers.pop(camera_id, None)
                client = target.client_factory()
                client.take_timing()
                ok = self._stop_with_retries(target, client)
                timing = client.take_timing()
        except PtzError:
            ok = False   # another command held the camera for the whole wait
            timing = {}
        # A failed stop leaves the camera moving until its own timeout: that is worth a warning.
        LOG.log(logging.DEBUG if ok else logging.WARNING, "ptz timer stop camera=%r stop=%s soap_ms=%d",
                camera_id, "ok" if ok else "failed", round(timing.get("soap", 0.0) * 1000))
        self.audit("ptz", username, source, f"camera={camera_id} stop-timeout" + ("" if ok else " failed"))

    def presets(self, camera_id: str) -> list[dict]:
        target = self._target(camera_id)
        try:
            return target.client_factory().ptz_get_presets(target.profile_token)
        except onvif.OnvifUnsupported:
            return []
        except onvif.OnvifError:
            raise PtzError(502, "camera-error") from None

    def goto_preset(self, camera_id: str, username: str, source: str, preset_token: object,
                    trace: dict | None = None) -> None:
        """Recall a preset the camera reports. A camera that does not support preset lists is
        presets-unsupported (409). On a camera that lists presets, an unknown token is refused with 404
        before the recall is sent, and a move in progress is left running. ``trace`` receives the
        waits and SOAP time of the list and the recall."""
        target = self._target(camera_id)
        if not isinstance(preset_token, str) or not PRESET_TOKEN.match(preset_token):
            raise PtzError(400, "bad-preset")
        detail = f"camera={camera_id} preset={preset_token[:64]}"
        client = target.client_factory()
        client.take_timing()   # reset before the list, so soap_ms counts the GetPresets call as well
        try:
            try:
                listed = client.ptz_get_presets(target.profile_token)
            except onvif.OnvifUnsupported:
                self.audit("ptz", username, source, detail + " unsupported")
                raise PtzError(409, "presets-unsupported") from None
            except onvif.OnvifError:
                raise PtzError(502, "camera-error") from None
            if preset_token not in {p["token"] for p in listed}:
                raise PtzError(404, "preset-not-found")
            with self._exclusive(camera_id, self.lock_wait):
                self._cancel(camera_id)
                try:
                    client.ptz_goto_preset(target.profile_token, preset_token)
                except onvif.OnvifUnsupported:
                    self.audit("ptz", username, source, detail + " unsupported")
                    raise PtzError(409, "presets-unsupported") from None
                except onvif.OnvifError as exc:
                    self.audit("ptz", username, source, f"{detail} failed={type(exc).__name__}")
                    raise PtzError(502, "camera-error") from None
        finally:
            _take(trace, client)
        self.audit("ptz", username, source, detail)

    def save_preset(self, camera_id: str, username: str, source: str, name: str,
                    preset_token: str | None = None, max_presets: int = MAX_PRESETS) -> str:
        """Save the current position as a preset and return the camera's token for it.

        A camera that is moving has no position to save, so the call waits for the move to end
        and is refused with ``ptz-busy`` if that does not happen in time. A new preset (one whose
        token the camera does not list yet) is refused once the camera holds ``max_presets``."""
        target = self._target(camera_id)
        detail = f"camera={camera_id} preset-save"
        with self._exclusive(camera_id, self.lock_wait):
            if self._closed:
                raise PtzError(503, "shutting-down")
            if camera_id in self._timers:
                raise PtzError(409, "ptz-busy")
            client = target.client_factory()
            try:
                listed = {p["token"] for p in client.ptz_get_presets(target.profile_token)}
                if preset_token not in listed and len(listed) >= max_presets:
                    raise PtzError(409, "presets-full")
                token = client.ptz_set_preset(target.profile_token, name, preset_token)
            except onvif.OnvifUnsupported:
                self.audit("ptz", username, source, detail + " unsupported")
                raise PtzError(409, "presets-unsupported") from None
            except onvif.OnvifError as exc:
                self.audit("ptz", username, source, f"{detail} failed={type(exc).__name__}")
                raise PtzError(502, "camera-error") from None
        self.audit("ptz", username, source, f"{detail} preset={token[:64]}")
        return token

    def remove_preset(self, camera_id: str, username: str, source: str, preset_token: str) -> None:
        target = self._target(camera_id)
        detail = f"camera={camera_id} preset-remove preset={preset_token[:64]}"
        with self._exclusive(camera_id, self.lock_wait):
            try:
                target.client_factory().ptz_remove_preset(target.profile_token, preset_token)
            except onvif.OnvifUnsupported:
                self.audit("ptz", username, source, detail + " unsupported")
                raise PtzError(409, "presets-unsupported") from None
            except onvif.OnvifError as exc:
                self.audit("ptz", username, source, f"{detail} failed={type(exc).__name__}")
                raise PtzError(502, "camera-error") from None
        self.audit("ptz", username, source, detail)

    def close(self) -> None:
        """Stop every moving camera and refuse further moves (service shutdown)."""
        self._closed = True
        for camera_id, target in list(self.targets.items()):
            try:
                with self._exclusive(camera_id, self.stop_wait):
                    if camera_id in self._timers:
                        self._cancel(camera_id)
                        self._stop_with_retries(target)
            except PtzError:
                continue   # a camera that does not answer cannot be stopped from here; its own timeout ends the move
