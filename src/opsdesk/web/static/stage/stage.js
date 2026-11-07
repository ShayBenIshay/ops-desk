// The stage player: loads a scene and the map, then draws StageCore.stateAt(...) every frame.
// Placeholder art (boxes, circles, text) drawn in code; real sprites replace the draw functions.
(function () {
  "use strict";

  var canvas = document.getElementById("stage");
  var statusEl = document.getElementById("stage-status");
  if (!canvas || !statusEl) return;
  var ctx = canvas.getContext("2d");
  var ui = {
    play: document.getElementById("stage-play"),
    restart: document.getElementById("stage-restart"),
    speed: document.getElementById("stage-speed"),
    seek: document.getElementById("stage-seek"),
  };

  var map = null;
  var scene = null;
  var total = 0;
  var now = 0;
  var playing = false;
  var speed = 1;
  var last = null;
  var theme = {};
  var liveMode = false; // watching a run as it happens
  var following = false; // live: the stage clock tracks the run's clock
  var live = null; // live: {trace, after, state, base, at} from the last poll

  function readTheme() {
    var css = getComputedStyle(document.documentElement);
    ["--bg", "--panel", "--text", "--muted", "--line", "--bad", "--accent"].forEach(function (k) {
      theme[k] = css.getPropertyValue(k).trim() || "#888";
    });
  }
  readTheme();
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", readTheme);
  }

  function getJSON(url) {
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    });
  }

  // --- drawing ---------------------------------------------------------------------------------

  function look(name) {
    return map.looks[name] || map.looks["default"];
  }

  function roundRect(x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function drawFloor() { // a brick floor: staggered rows, drawn with the theme's line colour
    var top = map.groundY;
    ctx.fillStyle = theme["--line"];
    ctx.fillRect(0, top, map.width, map.height - top);
    ctx.fillStyle = "rgba(0,0,0,0.14)";
    var row = 0;
    for (var y = top; y < map.height; y += 14, row++) {
      ctx.fillRect(0, y, map.width, 2);
      for (var x = (row % 2) * 24; x < map.width; x += 48) ctx.fillRect(x, y, 2, 14);
    }
  }

  function drawRoom(room, outboxCount) {
    var ground = map.groundY;
    var top = ground - 190;
    ctx.fillStyle = theme["--panel"];
    ctx.strokeStyle = theme["--line"];
    ctx.lineWidth = 2;
    ctx.fillRect(room.x, top, room.w, 190);
    ctx.strokeRect(room.x, top, room.w, 190);
    ctx.fillStyle = theme["--muted"];
    ctx.font = "bold 14px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(room.label, room.x + room.w / 2, top + 22);
    var cx = room.x + room.w / 2;
    var unit = map.unit;
    // props sit to the right of the room's centre (the mailbox is in the middle)
    var propX = room.prop === "mailbox" ? cx : cx + (room.lift ? 60 : 50);
    var lift = (room.lift || 0) * unit; // hung on the wall, above the figures' heads
    StageArt.draw(ctx, StageArt.propParts(room.prop), propX, ground - lift, unit, 0);
    if (room.prop === "mailbox" && outboxCount > 0) {
      ctx.fillStyle = theme["--bad"];
      ctx.beginPath();
      ctx.arc(cx + 22, ground - 68, 12, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#fff";
      ctx.font = "bold 13px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(String(outboxCount), cx + 22, ground - 63);
    }
  }

  // The conversation log under the stage (only when the page has one): every line said up to the
  // playhead, built with textContent so recorded text is never read as markup. Clicking a line
  // jumps the stage to the moment it was said.
  var logEl = document.getElementById("stage-log");
  var logKey = "";

  function renderLog(lines) {
    if (!logEl) return;
    var key = lines.length + ":" + (lines.length ? lines[lines.length - 1].n : "");
    if (key === logKey) return;
    logKey = key;
    while (logEl.firstChild) logEl.removeChild(logEl.firstChild);
    lines.forEach(function (l) {
      var li = document.createElement("li");
      var who = document.createElement("strong");
      who.textContent = l.speaker + " \u2192 " + l.to + ": ";
      li.appendChild(who);
      li.appendChild(document.createTextNode(l.text));
      li.setAttribute("data-t", String(l.t));
      li.style.cursor = "pointer";
      logEl.appendChild(li);
    });
    logEl.scrollTop = logEl.scrollHeight;
  }

  if (logEl) {
    logEl.addEventListener("click", function (ev) {
      var li = ev.target.closest ? ev.target.closest("li") : null;
      if (!li) return;
      following = false;
      setPlaying(false);
      if (liveMode) ui.play.textContent = "Play";
      setNow(Number(li.getAttribute("data-t")) + 0.05);
    });
  }

  function pose(a) {
    if (a.walking) return "walk";
    return a.bubble && a.bubble.kind === "work" ? "work" : "idle";
  }

  function drawFigure(lookName, x, a) {
    var ground = map.groundY;
    ctx.fillStyle = "rgba(0,0,0,0.22)"; // a little shadow under the feet
    ctx.beginPath();
    ctx.ellipse(x, ground + 2, 17, 4, 0, 0, Math.PI * 2);
    ctx.fill();
    StageArt.draw(ctx, StageArt.figureParts(look(lookName), pose(a), a.facing, now),
      x, ground, map.unit, 20);
  }

  function drawActor(name, a) {
    drawFigure(name, a.x, a);
    ctx.fillStyle = theme["--text"];
    ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(name, a.x, map.groundY + 16);
  }

  // Break text into lines no wider than maxW (words are kept whole; an over-long word is cut).
  function wrapLines(text, maxW) {
    var words = String(text).split(" ");
    var lines = [];
    var line = "";
    words.forEach(function (word) {
      var test = line ? line + " " + word : word;
      if (ctx.measureText(test).width <= maxW || !line) {
        line = test;
      } else {
        lines.push(line);
        line = word;
      }
    });
    if (line) lines.push(line);
    return lines.slice(0, 4);
  }

  var placed = []; // bubbles already drawn this frame, so a new one can stack above them

  function drawBubble(x, y, text, fill, ink) {
    ctx.font = "13px system-ui, sans-serif";
    var lines = wrapLines(text, 230);
    var widest = 0;
    lines.forEach(function (l) { widest = Math.max(widest, ctx.measureText(l).width); });
    var w = Math.max(34, widest + 18);
    var h = 10 + lines.length * 16;
    var bx = Math.min(Math.max(x - w / 2, 4), map.width - w - 4);
    var top = y - 4 - h;
    var lifted = false;
    for (var tries = 0; tries < 8; tries++) { // move up past any bubble it would cover
      var hit = null;
      for (var i = 0; i < placed.length && !hit; i++) {
        var r = placed[i];
        if (bx < r.x + r.w && r.x < bx + w && top < r.top + r.h && r.top < top + h) hit = r;
      }
      if (!hit) break;
      top = hit.top - h - 6;
      lifted = true;
    }
    placed.push({ x: bx, w: w, top: top, h: h });
    ctx.fillStyle = fill;
    ctx.strokeStyle = theme["--line"];
    ctx.lineWidth = 1.5;
    roundRect(bx, top, w, h, 8);
    ctx.fill();
    ctx.stroke();
    if (!lifted) { // the tail points at the speaker; a stacked bubble has no tail
      ctx.beginPath();
      ctx.moveTo(x - 5, y - 5);
      ctx.lineTo(x, y + 3);
      ctx.lineTo(x + 5, y - 5);
      ctx.fill();
    }
    ctx.fillStyle = ink;
    ctx.textAlign = "center";
    lines.forEach(function (l, i) { ctx.fillText(l, bx + w / 2, top + 16 + i * 16); });
  }

  function drawGuard(g) {
    var ground = map.groundY;
    var x = g.x + 52;
    drawFigure("guard", x, { facing: -1, walking: false, bubble: null });
    drawBubble(x, ground - 84, "NO: " + g.rule, theme["--bad"], "#fff");
    ctx.fillStyle = theme["--text"];
    ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("guard", x, ground + 16);
  }

  function draw() {
    var s = StageCore.stateAt(scene, map, now);
    placed = [];
    ctx.clearRect(0, 0, map.width, map.height);
    ctx.fillStyle = theme["--bg"];
    ctx.fillRect(0, 0, map.width, map.height);
    drawFloor();
    map.rooms.forEach(function (room) { drawRoom(room, s.outbox); });

    Object.keys(s.actors).forEach(function (name) { drawActor(name, s.actors[name]); });
    Object.keys(s.actors).forEach(function (name) {
      var a = s.actors[name];
      if (!a.bubble) return;
      var bad = a.bubble.kind === "emote";
      drawBubble(a.x, map.groundY - 82, a.bubble.text,
        bad ? theme["--bad"] : theme["--panel"], bad ? "#fff" : theme["--text"]);
    });
    if (s.guard) drawGuard(s.guard);
    renderLog(s.log);

    s.flying.forEach(function (f) { // a paper arcs from the actor to the outbox
      var x = f.fromX + (f.toX - f.fromX) * f.p;
      var y = map.groundY - 70 - Math.sin(f.p * Math.PI) * 90;
      ctx.fillStyle = "#fff";
      ctx.strokeStyle = theme["--muted"];
      ctx.lineWidth = 1.5;
      ctx.fillRect(x - 8, y - 10, 16, 20);
      ctx.strokeRect(x - 8, y - 10, 16, 20);
    });

    ctx.fillStyle = theme["--text"];
    ctx.font = "bold 14px system-ui, sans-serif";
    ctx.textAlign = "right";
    ctx.fillText("Coins: $" + (s.coins || "0.0000"), map.width - 14, 24);
    ctx.textAlign = "left";
    if (liveMode && following && live && live.state === "running") {
      ctx.fillStyle = theme["--bad"];
      ctx.beginPath();
      ctx.arc(20, 19, 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = theme["--text"];
      ctx.fillText("LIVE", 32, 24);
    } else {
      ctx.fillStyle = theme["--muted"];
      ctx.fillText(now.toFixed(1) + " s / " + total.toFixed(1) + " s", 14, 24);
    }
  }

  // --- controls and loop -----------------------------------------------------------------------

  function setPlaying(on) {
    playing = on;
    last = null;
    ui.play.textContent = on ? "Pause" : "Play";
  }

  function setNow(t) {
    now = Math.max(0, Math.min(t, total));
    ui.seek.value = String(Math.round((now / (total || 1)) * 1000));
    draw();
  }

  // Live: where the run is right now, in the run's own seconds. The server says how far along the
  // run was at the last poll; the time since then is added locally (no trust in either clock).
  function liveNow() {
    if (!live) return 0;
    var t = live.base + (performance.now() - live.at) / 1000;
    // Once the run is over the stage keeps playing what is still queued (steps wait their turn),
    // but never runs past the end of the scene.
    if (live.state !== "running") t = Math.min(t, StageCore.duration(scene));
    return t;
  }

  function followLive() {
    following = true;
    setPlaying(false);
    ui.play.textContent = "Pause";
  }

  function frame(ts) {
    if (liveMode && following) {
      total = Math.max(StageCore.duration(scene), liveNow()) + 0.001;
      setNow(liveNow());
    } else if (playing) {
      if (last !== null) setNow(now + ((ts - last) / 1000) * speed);
      last = ts;
      if (now >= total) {
        setPlaying(false);
        statusEl.textContent = liveMode ? "Caught up. Press Go live to follow the run." : "Done. Press Play to watch again.";
      }
    }
    requestAnimationFrame(frame);
  }

  function bindControls() {
    ui.play.addEventListener("click", function () {
      if (liveMode) {
        if (following) { // pause: stop following, hold this moment
          following = false;
          setPlaying(false);
          ui.play.textContent = "Play";
        } else {
          setPlaying(!playing);
        }
        return;
      }
      if (!playing && now >= total) setNow(0);
      statusEl.textContent = "";
      setPlaying(!playing);
    });
    ui.restart.addEventListener("click", function () {
      statusEl.textContent = "";
      if (liveMode) { followLive(); return; }
      setNow(0);
      setPlaying(true);
    });
    ui.speed.addEventListener("change", function () { speed = Number(ui.speed.value) || 1; });
    ui.seek.addEventListener("input", function () {
      following = false;
      setPlaying(false);
      if (liveMode) ui.play.textContent = "Play";
      setNow((Number(ui.seek.value) / 1000) * total);
    });
  }

  function start(loadedScene, loadedMap) {
    scene = loadedScene;
    map = loadedMap;
    total = StageCore.duration(scene) + 1; // a beat of calm at the end
    canvas.width = map.width;
    canvas.height = map.height;
    bindControls();
    statusEl.textContent = "";
    setNow(0);
    var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    setPlaying(!calm);
    requestAnimationFrame(frame);
  }

  // --- live ------------------------------------------------------------------------------------

  var RUN_POLL_MS = 500; // while a run is open
  var IDLE_POLL_MS = 2000; // while waiting for a run to appear

  function startLive(loadedMap) {
    liveMode = true;
    map = loadedMap;
    scene = { steps: [] };
    total = 1;
    canvas.width = map.width;
    canvas.height = map.height;
    bindControls();
    var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    following = !calm;
    statusEl.textContent = calm ? "Reduced motion is on: press Go live to follow." : "";
    setNow(0);
    requestAnimationFrame(frame);
    pollRuns();
  }

  function later(fn, ms) {
    setTimeout(function () {
      if (document.hidden) { later(fn, ms); return; } // a hidden tab asks for nothing
      fn();
    }, ms);
  }

  function pollRuns() {
    getJSON(canvas.getAttribute("data-live-url")).then(function (data) {
      var runs = data.runs || [];
      var pick = runs.filter(function (r) { return r.state === "running"; })[0] || runs[0];
      if (!pick) {
        statusEl.textContent = "Waiting for a request. Start one with opsdesk ask or opsdesk chat.";
        later(pollRuns, IDLE_POLL_MS);
        return;
      }
      if (!live || live.trace !== pick.trace) { // a different run: start its scene afresh
        live = { trace: pick.trace, after: 0, state: pick.state, base: 0, at: performance.now() };
        scene = { steps: [] };
        if (!following && !playing) followLive();
      }
      pollRun();
    }).catch(function () {
      statusEl.textContent = "Could not reach the dashboard. Retrying...";
      later(pollRuns, IDLE_POLL_MS);
    });
  }

  function pollRun() {
    var url = canvas.getAttribute("data-live-run-url") + encodeURIComponent(live.trace) + "?after=" + live.after;
    getJSON(url).then(function (r) {
      scene = StageCore.merge(scene, r.steps);
      live.after = r.next;
      live.state = r.state;
      live.base = r.elapsed_s;
      live.at = performance.now();
      if (r.state === "running") {
        statusEl.textContent = "Live: " + r.trace + (following ? "" : " (paused, press Go live)");
        later(pollRun, RUN_POLL_MS);
      } else {
        statusEl.textContent = (r.state === "finished" ? "Finished: " : "Stopped without finishing: ") + r.trace +
          ". Watching for the next request.";
        later(pollRuns, IDLE_POLL_MS);
      }
    }).catch(function () {
      statusEl.textContent = "Lost the run. Looking again...";
      live = null;
      later(pollRuns, IDLE_POLL_MS);
    });
  }

  var mapUrl = canvas.getAttribute("data-map-url");
  if (canvas.getAttribute("data-live-url")) {
    getJSON(mapUrl).then(startLive).catch(function () { statusEl.textContent = "Could not load the stage."; });
  } else {
    Promise.all([getJSON(canvas.getAttribute("data-scene-url")), getJSON(mapUrl)])
      .then(function (both) { start(both[0], both[1]); })
      .catch(function () { statusEl.textContent = "Could not load the scene."; });
  }
})();
