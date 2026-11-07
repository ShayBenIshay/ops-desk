// The stage's pixel art, made of small blocks so there are no image files and nothing to license.
// Each function returns a list of rectangles {x, y, w, h, color} in art units (one unit is a few
// screen pixels); drawing them is a separate, trivial step. Pure, so it can be tested under Node.
(function (root) {
  "use strict";

  var INK = "#1d1d1b";
  var SKIN = "#ffd9b3";
  var DEFAULT_LOOK = {
    hair: "#4a3424", shirt: "#7a7a74", accent: "#d9d9d2", pants: "#3b3f58", acc: "none"
  };

  function rect(x, y, w, h, color) {
    return { x: x, y: y, w: w, h: h, color: color };
  }

  function lookOf(look) {
    var out = {};
    Object.keys(DEFAULT_LOOK).forEach(function (k) {
      out[k] = look && look[k] ? look[k] : DEFAULT_LOOK[k];
    });
    return out;
  }

  // A person, 20 units tall with the feet at y = 20 and the centre at x = 0. `pose` is "idle",
  // "walk" or "work"; `t` is the stage clock in seconds (it drives the walk cycle and breathing).
  function figureParts(look, pose, facing, t) {
    var L = lookOf(look);
    var f = facing >= 0 ? 1 : -1;
    var step = Math.floor(t * 8) % 2;
    var ub = pose === "walk" ? step : Math.floor(t * 1.6) % 2; // upper body moves down a unit
    var parts = [];

    // far arm, legs, torso, head, face, near arm, accessory: back to front
    var farX = f > 0 ? -6 : 4;
    parts.push(rect(farX, 9 + ub, 2, 5, L.shirt), rect(farX, 14 + ub, 2, 1, SKIN));

    var shift = pose === "walk" ? (step ? 1 : -1) : 0;
    var hA = pose === "walk" ? (step ? 4 : 5) : 5;
    var hB = pose === "walk" ? (step ? 5 : 4) : 5;
    parts.push(
      rect(-4 + shift, 15, 3, hA - 1, L.pants), rect(-4 + shift, 14 + hA, 3, 1, INK),
      rect(1 - shift, 15, 3, hB - 1, L.pants), rect(1 - shift, 14 + hB, 3, 1, INK)
    );

    parts.push(rect(-4, 9 + ub, 8, 6, L.shirt));
    parts.push(rect(f > 0 ? 1 : -2, 9 + ub, 1, 5, L.accent)); // a stripe down the front

    parts.push(rect(-4, 3 + ub, 8, 6, SKIN)); // face
    parts.push(rect(-5, 0 + ub, 10, 4, L.hair)); // hair
    parts.push(rect(f > 0 ? -5 : 3, 4 + ub, 2, 3, L.hair)); // hair at the back
    var ex = f > 0 ? 0 : -3;
    parts.push(rect(ex, 5 + ub, 1, 2, INK), rect(ex + 3, 5 + ub, 1, 2, INK));

    var nearX = f > 0 ? 4 : -6;
    if (pose === "work") {
      parts.push(rect(nearX, 6 + ub, 2, 5, L.shirt), rect(nearX, 5 + ub, 2, 1, SKIN));
    } else {
      parts.push(rect(nearX, 9 + ub, 2, 5, L.shirt), rect(nearX, 14 + ub, 2, 1, SKIN));
    }

    if (L.acc === "headset") {
      parts.push(rect(-5, 4 + ub, 1, 3, INK), rect(f > 0 ? 2 : -5, 8 + ub, 3, 1, INK));
    } else if (L.acc === "glasses") {
      parts.push(rect(ex - 1, 4 + ub, 6, 1, INK));
    } else if (L.acc === "cap") {
      parts.push(rect(f > 0 ? 1 : -6, 3 + ub, 5, 1, L.accent), rect(-5, -1 + ub, 10, 1, L.accent));
    } else if (L.acc === "hat") { // the guard's peaked hat with a badge
      parts.push(rect(-6, -1 + ub, 12, 2, "#4b5280"), rect(-4, -3 + ub, 8, 2, "#4b5280"),
        rect(f > 0 ? 0 : -1, -3 + ub, 1, 1, "#e0b100"));
    }

    // a one-unit outline around the whole figure, drawn first so it sits behind
    var outline = parts.map(function (p) { return rect(p.x - 1, p.y - 1, p.w + 2, p.h + 2, INK); });
    return outline.concat(parts);
  }

  // y is measured up from the ground (negative), x from the prop's centre. A prop can be hung on
  // the wall by drawing it `lift` units higher (see the map).
  function propParts(kind) {
    var p = [];
    if (kind === "mailbox") {
      p.push(rect(-1, -8, 2, 8, "#6b4a2b"), rect(-7, -18, 14, 10, "#2457c5"),
        rect(-5, -15, 10, 1, "#12307a"), rect(7, -21, 2, 7, "#c62828"), rect(7, -21, 4, 2, "#c62828"));
    } else if (kind === "counter") {
      p.push(rect(-10, -12, 20, 2, "#a06a35"), rect(-9, -10, 18, 10, "#6b4423"),
        rect(-2, -15, 4, 3, "#e0b100"), rect(-1, -16, 2, 1, "#e0b100"));
    } else if (kind === "ledger") { // a bookshelf
      p.push(rect(-9, -26, 18, 26, "#5a3d1e"));
      var colors = ["#c62828", "#2457c5", "#1f7a3d", "#e0b100"];
      [-24, -16, -8].forEach(function (y, row) {
        p.push(rect(-8, y + 6, 16, 1, "#3d2912"));
        for (var i = 0; i < 6; i++) {
          p.push(rect(-8 + i * 3, y + 1, 2, 5, colors[(i + row) % colors.length]));
        }
      });
    } else if (kind === "board") { // a corkboard with notes
      p.push(rect(-12, -26, 24, 18, "#8b5a2b"), rect(-11, -25, 22, 16, "#c9a06a"),
        rect(-9, -23, 6, 5, "#fff3b0"), rect(-1, -22, 6, 5, "#bfe3ff"),
        rect(6, -23, 4, 6, "#ffc9d6"), rect(-8, -16, 7, 5, "#d6f5c2"),
        rect(-6, -23, 1, 1, "#c62828"), rect(2, -22, 1, 1, "#c62828"));
    }
    return p;
  }

  var api = {
    figureParts: figureParts, propParts: propParts, INK: INK, SKIN: SKIN,
    // Draw rectangles with the art's origin at (cx, groundY), `top` units above the ground.
    draw: function (ctx, parts, cx, groundY, unit, top) {
      parts.forEach(function (p) {
        ctx.fillStyle = p.color;
        ctx.fillRect(Math.round(cx + p.x * unit), Math.round(groundY - (top - p.y) * unit),
          p.w * unit, p.h * unit);
      });
    }
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.StageArt = api;
})(typeof window !== "undefined" ? window : this);
