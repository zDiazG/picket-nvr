/* Live view and PTZ for the emergency page. No libraries, no inline handlers. */
(function () {
  "use strict";
  var body = document.body;
  var prefix = body.dataset.prefix || "/emergency";
  var camera = body.dataset.camera || "";
  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrf = meta ? meta.content : "";

  function post(path, payload, keepalive) {
    return fetch(prefix + path, {
      method: "POST", credentials: "same-origin", keepalive: !!keepalive,
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify(payload || {})
    });
  }

  function setStatus(text, bad) {
    var node = document.getElementById("live-status");
    if (!node) { return; }
    node.textContent = text;
    node.classList.toggle("bad", !!bad);
  }

  function startSegmentLive(video) {
    var current = "";
    function playNext() {
      var url = prefix + "/api/live/" + encodeURIComponent(camera) + "/latest" +
        (current ? "?after=" + encodeURIComponent(current) : "");
      fetch(url, { credentials: "same-origin" }).then(function (r) {
        if (r.status === 401) { window.location.href = prefix + "/signin"; return null; }
        return r.ok ? r.json() : null;
      }).then(function (data) {
        if (data === null) { return; }
        if (!data.segment) {
          setStatus(current ? "Waiting for the next segment." : "No recording yet for this camera.", !current);
          window.setTimeout(playNext, 3000);
          return;
        }
        current = data.segment.segment_id;
        video.src = prefix + "/media/" + current;
        video.play().catch(function () {});
        var late = Math.round(data.segment.age_seconds);
        setStatus("Live from the newest recorded segment, about " + late + " s behind.", late > 180);
      }).catch(function () {
        setStatus("The node did not answer.", true);
        window.setTimeout(playNext, 5000);
      });
    }
    video.addEventListener("ended", playNext);
    video.addEventListener("error", function () { window.setTimeout(playNext, 3000); });
    playNext();
  }

  function startPtz(pad) {
    var TAP_SECONDS = 0.8;   // the move of a short press, which runs to its end
    var TAP_MS = 700;        // a press held longer than this keeps moving until the release
    var HOLD_MS = 1500;
    var holding = null;
    var pressedAt = 0;
    var timer = null;
    function stop() {
      if (timer) { window.clearTimeout(timer); timer = null; }
      if (holding) { holding = null; post("/api/ptz/" + encodeURIComponent(camera) + "/stop", {}, true).catch(function () {}); }
    }
    // A stop right after a tap would drop the steps that take up the slack of a camera's gears, and
    // the picture would not move. The move of a tap is short and ends by itself.
    function release() {
      if (holding && Date.now() - pressedAt < TAP_MS) {
        window.clearTimeout(timer);
        timer = null;
        holding = null;
        return;
      }
      stop();
    }
    function move(button, seconds) {
      return post("/api/ptz/" + encodeURIComponent(camera) + "/move", {
        pan: Number(button.dataset.pan || 0), tilt: Number(button.dataset.tilt || 0),
        zoom: Number(button.dataset.zoom || 0), seconds: seconds
      }).then(function (r) { if (!r.ok) { setStatus("The camera refused the move.", true); stop(); } });
    }
    function hold() {
      if (!holding) { return; }
      move(holding, 2);
      timer = window.setTimeout(hold, HOLD_MS);
    }
    pad.querySelectorAll("button[data-pan]").forEach(function (button) {
      button.addEventListener("pointerdown", function (event) {
        event.preventDefault();
        holding = button;
        pressedAt = Date.now();
        window.clearTimeout(timer);
        move(button, TAP_SECONDS);
        timer = window.setTimeout(hold, TAP_MS);
      });
      ["pointerup", "pointercancel", "pointerleave", "blur"].forEach(function (name) {
        button.addEventListener(name, release);
      });
    });
    window.addEventListener("blur", stop);
    window.addEventListener("pagehide", stop);
    document.addEventListener("visibilitychange", function () { if (document.hidden) { stop(); } });
    var stopButton = document.getElementById("ptz-stop");
    if (stopButton) { stopButton.addEventListener("click", function () { holding = true; stop(); }); }
    var go = document.getElementById("preset-go");
    var select = document.getElementById("preset-select");
    if (go && select) {
      go.addEventListener("click", function () {
        if (!select.value) { return; }
        post("/api/ptz/" + encodeURIComponent(camera) + "/preset", { preset: select.value })
          .then(function (r) { setStatus(r.ok ? "Moving to the preset." : "The camera refused the preset.", !r.ok); });
      });
    }
  }

  var video = document.getElementById("live-video");
  if (video && body.dataset.mode === "segments") { startSegmentLive(video); }
  var pad = document.getElementById("ptz-pad");
  if (pad) { startPtz(pad); }
})();
