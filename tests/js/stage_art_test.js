// Run by tests/test_stage_core.py (needs Node). Checks the shapes the art module produces.
const assert = require("assert");
const path = require("path");
const root = path.join(__dirname, "..", "..", "src", "opsdesk", "web", "static", "stage");
const art = require(path.join(root, "stage-art.js"));
const map = require(path.join(root, "stage-map.json"));

const HEX = /^#[0-9a-f]{6}$/i;
const key = (parts) => JSON.stringify(parts);

function checkParts(parts, bounds, label) {
  assert.ok(parts.length > 0, label);
  parts.forEach((p) => {
    assert.ok(HEX.test(p.color), `${label}: bad colour ${p.color}`);
    [p.x, p.y, p.w, p.h].forEach((n) => assert.ok(Number.isInteger(n), `${label}: not whole units`));
    assert.ok(p.w > 0 && p.h > 0, `${label}: empty rect`);
    assert.ok(p.x >= bounds.x0 && p.x + p.w <= bounds.x1, `${label}: x out of bounds`);
    assert.ok(p.y >= bounds.y0 && p.y + p.h <= bounds.y1, `${label}: y out of bounds`);
  });
}

// every look in the map draws, in every pose and both directions, inside the figure's box
const looks = Object.assign({ missing: undefined }, map.looks);
Object.keys(looks).forEach((name) => {
  ["idle", "walk", "work"].forEach((pose) => {
    [1, -1].forEach((facing) => {
      [0, 0.07, 0.13, 0.7].forEach((t) => {
        checkParts(art.figureParts(looks[name], pose, facing, t),
          { x0: -8, x1: 8, y0: -4, y1: 21 }, `${name}/${pose}/${facing}/${t}`);
      });
    });
  });
});

// every look in the map names real colours, and a missing look falls back to a default
Object.keys(map.looks).forEach((name) => {
  const l = map.looks[name];
  ["hair", "shirt", "accent", "pants"].forEach((k) => assert.ok(HEX.test(l[k]), `${name}.${k}`));
});
assert.ok(art.figureParts(undefined, "idle", 1, 0).length > 0);

// the walk cycle has two different frames, and the feet stay on the ground line
{
  const a = art.figureParts(map.looks.desk, "walk", 1, 0.0);
  const b = art.figureParts(map.looks.desk, "walk", 1, 0.13);
  assert.notStrictEqual(key(a), key(b));
  assert.strictEqual(key(a), key(art.figureParts(map.looks.desk, "walk", 1, 0.25))); // it repeats
  [a, b].forEach((parts) => {
    const bottom = Math.max(...parts.map((p) => p.y + p.h));
    assert.ok(bottom >= 20 && bottom <= 21, `feet at ${bottom}`);
  });
}

// work raises the near arm; idle does not
{
  const idle = art.figureParts(map.looks.finance, "idle", 1, 0);
  const work = art.figureParts(map.looks.finance, "work", 1, 0);
  assert.notStrictEqual(key(idle), key(work));
  assert.ok(Math.min(...work.map((p) => p.y)) <= Math.min(...idle.map((p) => p.y)));
}

// facing the other way changes the picture (eyes and arms swap sides)
assert.notStrictEqual(
  key(art.figureParts(map.looks.planner, "idle", 1, 0)),
  key(art.figureParts(map.looks.planner, "idle", -1, 0)));

// an unknown accessory is ignored, not an error
assert.ok(art.figureParts({ acc: "jetpack" }, "idle", 1, 0).length > 0);

// every prop named in the map draws, and an unknown prop draws nothing
map.rooms.forEach((room) => {
  checkParts(art.propParts(room.prop), { x0: -14, x1: 14, y0: -28, y1: 0 }, `prop ${room.prop}`);
});
assert.deepStrictEqual(art.propParts("nothing"), []);

// draw() puts the art's origin at (cx, ground): a figure's feet touch the ground
{
  const calls = [];
  const ctx = { fillRect: (...a) => calls.push(a), set fillStyle(v) {} };
  art.draw(ctx, [{ x: 0, y: 19, w: 1, h: 1, color: "#000000" }], 100, 300, 3, 20);
  assert.deepStrictEqual(calls[0], [100, 297, 3, 3]); // the unit just above the ground line
  calls.length = 0;
  art.draw(ctx, [{ x: -1, y: -8, w: 2, h: 8, color: "#000000" }], 100, 300, 3, 0);
  assert.deepStrictEqual(calls[0], [97, 276, 6, 24]); // a prop stands on the ground
}

console.log("stage art: ok");
