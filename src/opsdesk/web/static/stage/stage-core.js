// The stage's logic with no drawing: a scene (timed steps) and a moment in time in, what is on
// the stage at that moment out. Pure, so it can be tested under Node and scrubbed freely.
(function (root) {
  "use strict";

  function isRoom(map, place) {
    return Object.prototype.hasOwnProperty.call(map.places, place);
  }

  // Where an actor stands when it is at `place`. Its own place is the centre of its room; another
  // agent's room is entered from the left side so the two do not overlap. A place the map does not
  // know falls back to the desk, shifted so it is still visible.
  function placeX(map, place, actor) {
    if (!isRoom(map, place)) return map.places[map.fallback].x + 60;
    var x = map.places[place].x;
    if (place !== actor && place !== "outbox") x += map.visitorOffset;
    return x;
  }

  // A step whose dur is null is still open (live: the model or tool has not finished yet).
  function isOpen(step) {
    return step.dur === null || step.dur === undefined;
  }

  // The end of the scene so far: the latest end of any step; an open step counts as its start.
  function duration(scene) {
    var end = 0;
    scene.steps.forEach(function (s) {
      end = Math.max(end, isOpen(s) ? s.t : s.t + s.dur);
    });
    return end;
  }

  // Add newly received steps to a scene without changing it. A step with an index already present
  // replaces that one (this is how an open step closes); others are appended in index order.
  function merge(scene, incoming) {
    var byIndex = {};
    var order = [];
    scene.steps.concat(incoming).forEach(function (s) {
      if (!(s.n in byIndex)) order.push(s.n);
      byIndex[s.n] = s;
    });
    order.sort(function (a, b) { return a - b; });
    return { steps: order.map(function (n) { return byIndex[n]; }) };
  }

  function stateAt(scene, map, now) {
    var actors = {};
    var state = { actors: actors, outbox: 0, coins: null, flying: [], guard: null, log: [] };

    function actor(name) {
      if (!actors[name]) {
        actors[name] = { x: placeX(map, name, name), facing: 1, walking: false, bubble: null };
      }
      return actors[name];
    }
    map.cast.forEach(actor);

    scene.steps.forEach(function (s) {
      if (s.t > now) return; // not started yet
      var open = isOpen(s);
      var done = !open && now >= s.t + s.dur;
      var p = done ? 1 : open ? 0 : (now - s.t) / s.dur;
      var a = actor(s.actor);
      switch (s.do) {
        case "walk":
          var to = placeX(map, s.to, s.actor);
          if (to !== a.x) a.facing = to > a.x ? 1 : -1;
          if (done) {
            a.x = to;
          } else {
            a.x = a.x + (to - a.x) * p;
            a.walking = true;
          }
          break;
        case "say":
          if (!done) a.bubble = { kind: "say", text: s.text };
          break;
        case "speak":
          // The bubble is the short text while it is being said; the log keeps every line said so
          // far (the full text), so scrubbing back removes exactly the lines after the playhead.
          if (!done) a.bubble = { kind: "speak", text: s.text };
          state.log.push({ n: s.n, t: s.t, kind: s.kind, speaker: s.speaker, to: s.to, text: s.log });
          break;
        case "think":
          if (!done) a.bubble = { kind: "think", text: "..." };
          break;
        case "work":
          if (!done) a.bubble = { kind: "work", text: s.label };
          break;
        case "emote":
          if (!done) a.bubble = { kind: "emote", text: "T_T" };
          break;
        case "guard":
          if (!done) state.guard = { x: a.x, rule: s.rule };
          break;
        case "paper":
          if (done) state.outbox += 1;
          else state.flying.push({ fromX: a.x, toX: placeX(map, s.to, s.actor), p: p });
          break;
        case "coins":
          state.coins = s.total_usd;
          break;
      }
    });
    return state;
  }

  var api = { placeX: placeX, duration: duration, merge: merge, isOpen: isOpen, stateAt: stateAt };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.StageCore = api;
})(typeof window !== "undefined" ? window : this);
