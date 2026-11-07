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
    // a placeholder prop for each room
    var cx = room.x + room.w / 2;
    ctx.fillStyle = theme["--line"];
    if (room.prop === "mailbox") {
      ctx.fillRect(cx - 22, ground - 70, 44, 40);
      ctx.fillRect(cx - 4, ground - 30, 8, 30);
      if (outboxCount > 0) {
        ctx.fillStyle = theme["--bad"];
        ctx.beginPath();
        ctx.arc(cx + 22, ground - 70, 12, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = "#fff";
        ctx.font = "bold 13px system-ui, sans-serif";
        ctx.fillText(String(outboxCount), cx + 22, ground - 65);
      }
    } else if (room.prop === "counter") {
      ctx.fillRect(cx + 20, ground - 40, 60, 40);
    } else if (room.prop === "ledger") {
      ctx.fillRect(cx + 30, ground - 80, 50, 80);
    } else if (room.prop === "board") {
      ctx.fillRect(cx + 20, ground - 120, 70, 60);
    }
  }

  function drawActor(name, a) {
    var ground = map.groundY;
    var bob = a.walking ? Math.sin(now * 14) * 3 : 0;
    var x = a.x;
    var y = ground - 46 + bob;
    ctx.fillStyle = look(name).color;
    roundRect(x - 16, y, 32, 46, 6);
    ctx.fill();
    ctx.fillStyle = "#ffe0bd"; // head
    ctx.beginPath();
    ctx.arc(x, y - 4, 14, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#222"; // eyes look the way the actor faces
    ctx.fillRect(x - 6 + a.facing * 3, y - 8, 3, 4);
    ctx.fillRect(x + 3 + a.facing * 3, y - 8, 3, 4);
    ctx.fillStyle = theme["--text"];
    ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(name, x, ground + 16);
  }

  function drawBubble(x, y, text, fill, ink) {
    ctx.font = "13px system-ui, sans-serif";
    var w = Math.max(34, ctx.measureText(text).width + 18);
    var bx = Math.min(Math.max(x - w / 2, 4), map.width - w - 4);
    ctx.fillStyle = fill;
    ctx.strokeStyle = theme["--line"];
    ctx.lineWidth = 1.5;
    roundRect(bx, y - 30, w, 26, 8);
    ctx.fill();
    ctx.stroke();
    ctx.beginPath(); // tail
    ctx.moveTo(x - 5, y - 5);
    ctx.lineTo(x, y + 3);
    ctx.lineTo(x + 5, y - 5);
    ctx.fill();
    ctx.fillStyle = ink;
    ctx.textAlign = "center";
    ctx.fillText(text, bx + w / 2, y - 12);
  }

  function drawGuard(g) {
    var ground = map.groundY;
    var x = g.x + 52;
    ctx.fillStyle = "#333";
    roundRect(x - 16, ground - 46, 32, 46, 6);
    ctx.fill();
    ctx.fillStyle = "#ffe0bd";
    ctx.beginPath();
    ctx.arc(x, ground - 50, 14, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#222"; // hat
    ctx.fillRect(x - 17, ground - 68, 34, 10);
    drawBubble(x, ground - 80, "NO: " + g.rule, theme["--bad"], "#fff");
    ctx.fillStyle = theme["--text"];
    ctx.font = "12px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("guard", x, ground + 16);
  }

  function draw() {
    var s = StageCore.stateAt(scene, map, now);
    ctx.clearRect(0, 0, map.width, map.height);
    ctx.fillStyle = theme["--bg"];
    ctx.fillRect(0, 0, map.width, map.height);
    ctx.fillStyle = theme["--line"]; // the floor
    ctx.fillRect(0, map.groundY, map.width, map.height - map.groundY);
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
    ctx.fillStyle = theme["--muted"];
    ctx.fillText(now.toFixed(1) + " s / " + total.toFixed(1) + " s", 14, 24);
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

  function frame(ts) {
    if (playing) {
      if (last !== null) setNow(now + ((ts - last) / 1000) * speed);
      last = ts;
      if (now >= total) {
        setPlaying(false);
        statusEl.textContent = "Done. Press Play to watch again.";
      }
    }
    requestAnimationFrame(frame);
  }

  function start(loadedScene, loadedMap) {
    scene = loadedScene;
    map = loadedMap;
    total = StageCore.duration(scene) + 1; // a beat of calm at the end
    canvas.width = map.width;
    canvas.height = map.height;
    ui.play.addEventListener("click", function () {
      if (!playing && now >= total) setNow(0);
      statusEl.textContent = "";
      setPlaying(!playing);
    });
    ui.restart.addEventListener("click", function () {
      statusEl.textContent = "";
      setNow(0);
      setPlaying(true);
    });
    ui.speed.addEventListener("change", function () { speed = Number(ui.speed.value) || 1; });
    ui.seek.addEventListener("input", function () {
      setPlaying(false);
      setNow((Number(ui.seek.value) / 1000) * total);
    });
    statusEl.textContent = "";
    setNow(0);
    var calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    setPlaying(!calm);
    requestAnimationFrame(frame);
  }

  Promise.all([getJSON(canvas.getAttribute("data-scene-url")), getJSON(canvas.getAttribute("data-map-url"))])
    .then(function (both) { start(both[0], both[1]); })
    .catch(function () { statusEl.textContent = "Could not load the scene."; });
})();
