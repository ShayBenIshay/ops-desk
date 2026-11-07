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
    var out = {};
    Object.keys(scene).forEach(function (k) { out[k] = scene[k]; }); // facts, recap... stay
    out.steps = order.map(function (n) { return byIndex[n]; });
    return out;
  }

  // What one agent has done up to `now`, from the scene's facts (made on the server, with the
  // costs as strings). Counting is integer; a cost is only ever picked from the latest fact, never
  // added, so no money is computed in the browser.
  function factsAt(scene, agent, now) {
    var out = {
      model_calls: 0, models: [], own_cost: "0.0000", run_cost: "0.0000", tools: [], asked: [],
      was_asked: 0, denied: { count: 0, rules: [] }, proposals: 0, recent: [],
    };
    var tools = Object.create(null); // names are data: 'constructor' is a valid one
    var asked = Object.create(null); // names are data: 'constructor' is a valid one
    var rules = Object.create(null); // names are data: 'constructor' is a valid one
    var mine = [];
    var models = Object.create(null);
    (scene.facts || []).forEach(function (f) {
      if (f.t > now) return;
      out.run_cost = f.run_cost; // any agent: the whole request so far (facts are in order)
      if (f.agent !== agent) return;
      out.own_cost = f.own_cost;
      mine.push(f);
      if (f.kind === "model_call") { out.model_calls += 1; if (f.name) models[f.name] = true; }
      else if (f.kind === "tool_call") tools[f.name] = (tools[f.name] || 0) + 1;
      else if (f.kind === "asked") asked[f.target] = (asked[f.target] || 0) + 1;
      else if (f.kind === "was_asked") out.was_asked += 1;
      else if (f.kind === "denied") { out.denied.count += 1; rules[f.rule] = true; }
      else if (f.kind === "proposal") out.proposals += 1;
    });
    function ranked(counts, key) { // most first, ties by name
      return Object.keys(counts).sort(function (a, b) {
        return counts[b] - counts[a] || (a < b ? -1 : a > b ? 1 : 0);
      }).map(function (k) { var o = { count: counts[k] }; o[key] = k; return o; });
    }
    out.tools = ranked(tools, "name").map(function (o) { return { name: o.name, count: o.count }; });
    out.asked = ranked(asked, "target").map(function (o) { return { target: o.target, count: o.count }; });
    out.denied.rules = Object.keys(rules).sort();
    out.models = Object.keys(models).sort();
    out.recent = mine.slice(-8);
    return out;
  }

  // The actor whose figure is under the point (x, y) on the canvas, or null. Figures are drawn in
  // the order of state.actors, so when two overlap the one drawn last (in front) wins.
  function actorAt(state, map, x, y) {
    var hw = map.hit.halfWidth * map.unit;
    var top = map.groundY - map.hit.height * map.unit;
    var found = null;
    Object.keys(state.actors).forEach(function (name) {
      var ax = state.actors[name].x;
      if (x >= ax - hw && x <= ax + hw && y >= top && y <= map.groundY) found = name;
    });
    return found;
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

  // Which agent the URL hash selects. The value is only ever compared with the scene's actors; a
  // name that is not one of them (or any markup) is dropped, never kept or shown.
  function selectionFromHash(hash, names) {
    var out = { agent: null, follow: false };
    var seen = Object.create(null);
    var repeated = false;
    String(hash || "").replace(/^#/, "").split("&").forEach(function (p) {
      var i = p.indexOf("=");
      if (i < 0) return;
      var key = p.slice(0, i);
      if (key in seen) repeated = true;
      seen[key] = p.slice(i + 1);
    });
    if (!repeated && typeof seen.agent === "string" && names.indexOf(seen.agent) >= 0) {
      out.agent = seen.agent;
      out.follow = seen.follow === "1";
    }
    return out;
  }

  function hashFor(agent, follow) {
    if (!agent) return "";
    return "#agent=" + agent + (follow ? "&follow=1" : "");
  }

  // One line for a fact: a fixed template with an identifier from the server put in.
  function phrase(f) {
    switch (f.kind) {
      case "model_call": return "thought";
      case "tool_call": return "ran " + f.name;
      case "asked": return "asked " + f.target;
      case "was_asked": return "was asked by " + f.target;
      case "denied": return "blocked by " + f.rule;
      case "proposal": return "filed " + f.name;
      default: return "did something";
    }
  }

  // What a followed agent is doing right now. Never what it says: only the kind of bubble.
  function narrate(agent, a) {
    if (!a || (!a.walking && !a.bubble)) return agent + ": idle";
    if (a.walking) return agent + ": walking";
    switch (a.bubble.kind) {
      case "work": return agent + ": working, " + a.bubble.text;
      case "think": return agent + ": thinking";
      case "emote": return agent + ": stuck";
      default: return agent + ": speaking";
    }
  }

  // The recap card as label/value rows, from the server's numbers and identifiers. If the recap's
  // total and the last running total in the facts are not the same string, no cost is shown
  // (strings are compared; nothing is added).
  function recapRows(recap, facts) {
    if (!recap) return [];
    var last = facts && facts.length ? facts[facts.length - 1].run_cost : "0.0000";
    var agree = recap.cost_usd === last;
    var by = Object.keys(recap.cost_by_agent).map(function (a) {
      return a + " $" + recap.cost_by_agent[a];
    });
    return [
      { label: "Outcome", value: recap.finished ? String(recap.outcome) : "so far" },
      { label: "Real time", value: recap.duration_s ? recap.duration_s + " s" : "-" },
      { label: "Model calls", value: String(recap.model_calls) },
      { label: "Tool calls", value: String(recap.tool_calls) },
      {
        label: "Delegations",
        value: recap.delegations.length ? recap.delegations.map(function (d) {
          return d.from + " → " + d.to + " x" + d.count;
        }).join(", ") : "none",
      },
      { label: "Cost", value: agree ? "$" + recap.cost_usd : "see trace" },
      { label: "Cost by agent", value: by.length && agree ? by.join(", ") : "-" },
      {
        label: "Denied",
        value: recap.denied.count + (recap.denied.rules.length ? " (" + recap.denied.rules.join(", ") + ")" : ""),
      },
      { label: "Proposals filed", value: String(recap.proposals) },
    ];
  }

  var api = {
    placeX: placeX, duration: duration, merge: merge, isOpen: isOpen, stateAt: stateAt,
    factsAt: factsAt, actorAt: actorAt, selectionFromHash: selectionFromHash, hashFor: hashFor,
    phrase: phrase, narrate: narrate, recapRows: recapRows,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.StageCore = api;
})(typeof window !== "undefined" ? window : this);
