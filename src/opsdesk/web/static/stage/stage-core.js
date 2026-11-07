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

  function duration(scene) {
    var last = scene.steps[scene.steps.length - 1];
    return last ? last.t + last.dur : 0;
  }

  function stateAt(scene, map, now) {
    var actors = {};
    var state = { actors: actors, outbox: 0, coins: null, flying: [], guard: null };

    function actor(name) {
      if (!actors[name]) {
        actors[name] = { x: placeX(map, name, name), facing: 1, walking: false, bubble: null };
      }
      return actors[name];
    }
    map.cast.forEach(actor);

    scene.steps.forEach(function (s) {
      if (s.t > now) return; // not started yet
      var done = now >= s.t + s.dur;
      var p = done ? 1 : (now - s.t) / s.dur;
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

  var api = { placeX: placeX, duration: duration, stateAt: stateAt };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.StageCore = api;
})(typeof window !== "undefined" ? window : this);
