// Run by tests/test_stage_core.py (needs Node). Plain asserts, no framework.
const assert = require("assert");
const path = require("path");
const root = path.join(__dirname, "..", "..", "src", "opsdesk", "web", "static", "stage");
const core = require(path.join(root, "stage-core.js"));
const map = require(path.join(root, "stage-map.json"));

const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, `${a} != ${b}`);
const scene = (steps) => ({ steps });
const step = (t, dur, actor, doing, extra) => Object.assign({ t, dur, actor, do: doing }, extra);

// the cast is on stage from the start, at home
{
  const s = core.stateAt(scene([]), map, 0);
  assert.deepStrictEqual(Object.keys(s.actors).sort(), ["desk", "finance", "planner"]);
  near(s.actors.desk.x, map.places.desk.x);
  assert.strictEqual(s.outbox, 0);
  assert.strictEqual(s.coins, null);
}

// duration is the end of the last step; an empty scene has none
assert.strictEqual(core.duration(scene([])), 0);
near(core.duration(scene([step(0, 1, "desk", "say", { text: "x" }), step(1, 2, "desk", "think")])), 3);

// a walk is interpolated while it runs and exact when done; visitors stop beside the room's owner
{
  const sc = scene([step(0, 1, "desk", "walk", { to: "finance" })]);
  const target = map.places.finance.x + map.visitorOffset;
  const start = map.places.desk.x;
  const mid = core.stateAt(sc, map, 0.5).actors.desk;
  near(mid.x, (start + target) / 2);
  assert.ok(mid.walking);
  const end = core.stateAt(sc, map, 1).actors.desk;
  near(end.x, target);
  assert.ok(!end.walking);
  assert.strictEqual(end.facing, 1);
}

// walking left faces left; walking home goes to the centre of the actor's own room
{
  const sc = scene([
    step(0, 1, "desk", "walk", { to: "finance" }),
    step(1, 1, "desk", "walk", { to: "desk" }),
  ]);
  const s = core.stateAt(sc, map, 2).actors.desk;
  near(s.x, map.places.desk.x);
  assert.strictEqual(s.facing, -1);
}

// steps that have not started change nothing
{
  const sc = scene([step(5, 1, "desk", "walk", { to: "finance" })]);
  near(core.stateAt(sc, map, 4.9).actors.desk.x, map.places.desk.x);
}

// bubbles exist only while their step runs
{
  const sc = scene([
    step(0, 1, "desk", "say", { text: "New request" }),
    step(1, 1, "finance", "work", { label: "list_payments" }),
    step(2, 1, "finance", "think"),
    step(3, 1, "finance", "emote", { emote: "sad" }),
  ]);
  assert.deepStrictEqual(core.stateAt(sc, map, 0.5).actors.desk.bubble, { kind: "say", text: "New request" });
  assert.strictEqual(core.stateAt(sc, map, 1).actors.desk.bubble, null);
  assert.deepStrictEqual(core.stateAt(sc, map, 1.5).actors.finance.bubble, { kind: "work", text: "list_payments" });
  assert.strictEqual(core.stateAt(sc, map, 2.5).actors.finance.bubble.kind, "think");
  assert.strictEqual(core.stateAt(sc, map, 3.5).actors.finance.bubble.kind, "emote");
  assert.strictEqual(core.stateAt(sc, map, 4).actors.finance.bubble, null);
}

// a paper flies while its step runs, then counts in the outbox
{
  const sc = scene([step(0, 1, "planner", "paper", { to: "outbox" })]);
  const mid = core.stateAt(sc, map, 0.5);
  assert.strictEqual(mid.flying.length, 1);
  near(mid.flying[0].p, 0.5);
  near(mid.flying[0].toX, map.places.outbox.x);
  assert.strictEqual(mid.outbox, 0);
  const end = core.stateAt(sc, map, 1);
  assert.strictEqual(end.flying.length, 0);
  assert.strictEqual(end.outbox, 1);
}

// the guard shows for its step only, next to the actor, with the rule name
{
  const sc = scene([step(0, 1.5, "finance", "guard", { rule: "no-agent-receipts" })]);
  const g = core.stateAt(sc, map, 1).guard;
  assert.strictEqual(g.rule, "no-agent-receipts");
  near(g.x, map.places.finance.x);
  assert.strictEqual(core.stateAt(sc, map, 1.5).guard, null);
}

// coins show the latest total reached
{
  const sc = scene([
    step(0, 0.5, "desk", "coins", { total_usd: "0.1000" }),
    step(0.5, 0.5, "desk", "coins", { total_usd: "0.1250" }),
  ]);
  assert.strictEqual(core.stateAt(sc, map, 0.2).coins, "0.1000");
  assert.strictEqual(core.stateAt(sc, map, 5).coins, "0.1250");
}

// an agent the map does not know still appears, visibly offset from the desk
{
  const sc = scene([step(0, 1, "comms", "work", { label: "list_things" })]);
  const a = core.stateAt(sc, map, 0.5).actors.comms;
  near(a.x, map.places.desk.x + 60);
  assert.strictEqual(a.bubble.text, "list_things");
}

// scrubbing is stateless: the same time gives the same answer in any order
{
  const sc = scene([
    step(0, 1, "desk", "walk", { to: "finance" }),
    step(1, 1, "finance", "paper", { to: "outbox" }),
  ]);
  const a = JSON.stringify(core.stateAt(sc, map, 1.5));
  core.stateAt(sc, map, 0.2);
  core.stateAt(sc, map, 9);
  assert.strictEqual(JSON.stringify(core.stateAt(sc, map, 1.5)), a);
}

// an open step (dur null) keeps its bubble for as long as the scene is open
{
  const sc = scene([step(1, null, "finance", "work", { label: "list_payments" })]);
  assert.strictEqual(core.stateAt(sc, map, 0.5).actors.finance.bubble, null); // not started
  assert.strictEqual(core.stateAt(sc, map, 1.5).actors.finance.bubble.text, "list_payments");
  assert.strictEqual(core.stateAt(sc, map, 500).actors.finance.bubble.text, "list_payments");
  assert.ok(core.isOpen(sc.steps[0]));
  assert.ok(!core.isOpen(step(0, 1, "desk", "say")));
}

// duration counts an open step as its start, and is the latest end even when steps overlap
{
  near(core.duration(scene([step(2, null, "finance", "think")])), 2);
  const sc = scene([step(0, 5, "finance", "work"), step(1, 1, "planner", "think")]);
  near(core.duration(sc), 5);
}

// merge appends new steps, replaces a step with the same index, and never mutates its input
{
  const a = scene([
    Object.assign(step(0, 1, "desk", "say", { text: "New request" }), { n: 0 }),
    Object.assign(step(1, null, "finance", "think"), { n: 1 }),
  ]);
  const before = JSON.stringify(a);
  const m = core.merge(a, [
    Object.assign(step(1, 3, "finance", "think"), { n: 1 }),
    Object.assign(step(4, 1, "desk", "say", { text: "x" }), { n: 2 }),
  ]);
  assert.strictEqual(JSON.stringify(a), before);
  assert.deepStrictEqual(m.steps.map((s) => s.n), [0, 1, 2]);
  assert.strictEqual(m.steps[1].dur, 3);
  // merging the same steps again changes nothing, and arrival order does not matter
  const again = core.merge(m, m.steps);
  assert.strictEqual(JSON.stringify(again), JSON.stringify(m));
  const reversed = core.merge(scene([]), m.steps.slice().reverse());
  assert.strictEqual(JSON.stringify(reversed), JSON.stringify(m));
}

// joining mid-run: the first batch alone gives the right picture at any later time
{
  const batch = [
    Object.assign(step(0, 1, "desk", "walk", { to: "finance" }), { n: 0 }),
    Object.assign(step(1, 1, "finance", "paper", { to: "outbox" }), { n: 1 }),
    Object.assign(step(2, 0.5, "finance", "coins", { total_usd: "0.0500" }), { n: 2 }),
  ];
  const s = core.stateAt(core.merge(scene([]), batch), map, 10);
  assert.strictEqual(s.outbox, 1);
  assert.strictEqual(s.coins, "0.0500");
  near(s.actors.desk.x, map.places.finance.x + map.visitorOffset);
}

// a speak step is a bubble while it is said, and a line in the log from then on
{
  const speak = (n, t, actor, speaker, to, text, log) =>
    Object.assign(step(t, 1.6, actor, "speak", { kind: "ask", speaker, to, text, log }), { n });
  const sc = scene([
    speak(0, 0, "desk", "you", "desk", "You: How much does Juniper owe?", "How much does Juniper owe for October?"),
    speak(1, 2, "finance", "finance", "desk", "1,500 ILS", "1,500 ILS for invoice 4411."),
  ]);
  const early = core.stateAt(sc, map, 0.5);
  assert.deepStrictEqual(early.actors.desk.bubble, { kind: "speak", text: "You: How much does Juniper owe?" });
  assert.strictEqual(early.log.length, 1);
  assert.strictEqual(early.log[0].text, "How much does Juniper owe for October?");
  assert.strictEqual(core.stateAt(sc, map, 1.7).actors.desk.bubble, null); // done talking...
  assert.strictEqual(core.stateAt(sc, map, 1.7).log.length, 1); // ...but the line stays in the log
  const later = core.stateAt(sc, map, 2.5);
  assert.strictEqual(later.actors.finance.bubble.text, "1,500 ILS");
  assert.deepStrictEqual(later.log.map((l) => l.speaker), ["you", "finance"]);
  assert.strictEqual(later.log[1].text, "1,500 ILS for invoice 4411.");
  // scrubbing back drops the later lines again
  assert.strictEqual(core.stateAt(sc, map, 0.1).log.length, 1);
  assert.strictEqual(core.stateAt(sc, map, -1).log.length, 0);
}

// a scene with no speak steps has an empty log
assert.deepStrictEqual(core.stateAt(scene([]), map, 5).log, []);

// --- facts for the inspector ---------------------------------------------------------------

const fact = (n, t, agent, kind, extra) =>
  Object.assign({ n, i: n, t, agent, kind, own_cost: "0.0000", run_cost: "0.0000" }, extra);
const factScene = (facts) => ({ steps: [], facts });

// before the first fact everything is zero or empty, and a scene with no facts key is fine
{
  const f = core.factsAt(factScene([fact(0, 1, "desk", "model_call")]), "desk", 0.5);
  assert.deepStrictEqual(f, {
    model_calls: 0, models: [], own_cost: "0.0000", run_cost: "0.0000", tools: [], asked: [],
    was_asked: 0, denied: { count: 0, rules: [] }, proposals: 0, recent: [],
  });
  assert.strictEqual(core.factsAt({ steps: [] }, "desk", 5).model_calls, 0);
}

// counts are per agent; the cost strings are picked, never added
{
  const facts = [
    fact(0, 1, "desk", "model_call", { own_cost: "0.1000", run_cost: "0.1000" }),
    fact(1, 2, "finance", "model_call", { own_cost: "0.0500", run_cost: "0.1500" }),
    fact(2, 3, "desk", "model_call", { own_cost: "0.1200", run_cost: "0.1700" }),
  ];
  const sc = factScene(facts);
  const desk = core.factsAt(sc, "desk", 10);
  assert.strictEqual(desk.model_calls, 2);
  assert.strictEqual(desk.own_cost, "0.1200");
  assert.strictEqual(desk.run_cost, "0.1700"); // the whole request, whoever spent it
  const fin = core.factsAt(sc, "finance", 10);
  assert.strictEqual(fin.model_calls, 1);
  assert.strictEqual(fin.own_cost, "0.0500");
  assert.strictEqual(fin.run_cost, "0.1700");
  // mid-scrub: the second fact only
  const mid = core.factsAt(sc, "desk", 2.5);
  assert.strictEqual(mid.own_cost, "0.1000");
  assert.strictEqual(mid.run_cost, "0.1500");
  // a fact exactly at `now` counts
  assert.strictEqual(core.factsAt(sc, "desk", 3).model_calls, 2);
}

// tools: counted by name, most used first, ties by name; asked by target; was_asked as a number
{
  const sc = factScene([
    fact(0, 1, "finance", "tool_call", { name: "list_payments" }),
    fact(1, 2, "finance", "tool_call", { name: "list_clients" }),
    fact(2, 3, "finance", "tool_call", { name: "list_payments" }),
    fact(3, 4, "desk", "asked", { target: "finance" }),
    fact(4, 4, "finance", "was_asked", { target: "desk" }),
    fact(5, 5, "desk", "asked", { target: "planner" }),
    fact(6, 5, "desk", "asked", { target: "finance" }),
  ]);
  const fin = core.factsAt(sc, "finance", 9);
  assert.deepStrictEqual(fin.tools, [{ name: "list_payments", count: 2 }, { name: "list_clients", count: 1 }]);
  assert.strictEqual(fin.was_asked, 1);
  assert.deepStrictEqual(core.factsAt(sc, "desk", 9).asked,
    [{ target: "finance", count: 2 }, { target: "planner", count: 1 }]);
}

// denials give a count and each rule once, sorted; proposals a count
{
  const sc = factScene([
    fact(0, 1, "desk", "denied", { rule: "no-agent-receipts" }),
    fact(1, 2, "desk", "denied", { rule: "closed-tasks-append-only" }),
    fact(2, 3, "desk", "denied", { rule: "no-agent-receipts" }),
    fact(3, 4, "desk", "proposal", { name: "propose_task_update" }),
  ]);
  const d = core.factsAt(sc, "desk", 9);
  assert.deepStrictEqual(d.denied, { count: 3, rules: ["closed-tasks-append-only", "no-agent-receipts"] });
  assert.strictEqual(d.proposals, 1);
}

// models: the distinct model ids this agent ran, sorted (from the model_call facts)
{
  const sc = factScene([
    fact(0, 1, "desk", "model_call", { name: "claude-sonnet-5-5" }),
    fact(1, 2, "desk", "model_call", { name: "claude-haiku-4-5" }),
    fact(2, 3, "desk", "model_call", { name: "claude-sonnet-5-5" }),
    fact(3, 4, "finance", "model_call", { name: "claude-opus-4.5" }),
  ]);
  assert.deepStrictEqual(core.factsAt(sc, "desk", 9).models, ["claude-haiku-4-5", "claude-sonnet-5-5"]);
  assert.deepStrictEqual(core.factsAt(sc, "desk", 1.5).models, ["claude-sonnet-5-5"]);
  assert.deepStrictEqual(core.factsAt(sc, "finance", 9).models, ["claude-opus-4.5"]);
}

// a tool named like an Object method is just a name
{
  const sc = factScene([fact(0, 1, "desk", "tool_call", { name: "constructor" })]);
  assert.deepStrictEqual(core.factsAt(sc, "desk", 9).tools, [{ name: "constructor", count: 1 }]);
}

// recent: the agent's last 8 facts, oldest first
{
  const facts = [];
  for (let k = 0; k < 12; k++) facts.push(fact(k, k + 1, "desk", "model_call"));
  facts.push(fact(12, 20, "finance", "model_call"));
  const r = core.factsAt(factScene(facts), "desk", 99).recent;
  assert.strictEqual(r.length, 8);
  assert.deepStrictEqual(r.map((x) => x.n), [4, 5, 6, 7, 8, 9, 10, 11]);
}

// scrub consistency: numbers depend only on `now`, never decrease, and match a plain recount
{
  const facts = [];
  const agents = ["desk", "finance", "planner"];
  for (let k = 0; k < 40; k++) {
    facts.push(fact(k, k * 0.37, agents[k % 3], k % 4 === 0 ? "tool_call" : "model_call",
      { name: "list_payments" }));
  }
  const sc = factScene(facts);
  agents.forEach((a) => {
    let prev = -1;
    for (let now = -1; now < 16; now += 0.11) {
      const f = core.factsAt(sc, a, now);
      const tools = f.tools.reduce((n, x) => n + x.count, 0);
      const expected = facts.filter((x) => x.agent === a && x.t <= now);
      assert.strictEqual(f.model_calls, expected.filter((x) => x.kind === "model_call").length);
      assert.strictEqual(tools, expected.filter((x) => x.kind === "tool_call").length);
      const total = f.model_calls + tools;
      assert.ok(total >= prev);
      prev = total;
    }
  });
}

// merge keeps the facts (and anything else) the scene already carries
{
  const sc = { steps: [step(0, 1, "desk", "say", { n: 0, text: "x" })], facts: [fact(0, 0, "desk", "model_call")] };
  const merged = core.merge(sc, [step(1, 1, "desk", "think", { n: 1 })]);
  assert.strictEqual(merged.steps.length, 2);
  assert.strictEqual(merged.facts.length, 1);
}

// --- hit-testing figures ---------------------------------------------------------------------

{
  const hw = map.hit.halfWidth * map.unit;
  const hh = map.hit.height * map.unit;
  const g = map.groundY;
  const st = core.stateAt(scene([]), map, 0);
  const dx = st.actors.desk.x;
  assert.strictEqual(core.actorAt(st, map, dx, g - 20), "desk");
  assert.strictEqual(core.actorAt(st, map, dx - hw, g - hh), "desk"); // exactly on the corner
  assert.strictEqual(core.actorAt(st, map, dx + hw, g), "desk");
  assert.strictEqual(core.actorAt(st, map, dx + hw + 1, g - 20), null);
  assert.strictEqual(core.actorAt(st, map, dx, g - hh - 1), null);
  assert.strictEqual(core.actorAt(st, map, 5, 5), null); // empty space selects nothing
  assert.strictEqual(core.actorAt(st, map, map.places.finance.x, g - 20), "finance");
}
// two figures on top of each other: the one drawn last (in front) wins
{
  const st = core.stateAt(scene([step(0, 1, "desk", "walk", { to: "finance" })]), map, 1);
  st.actors.finance.x = st.actors.desk.x; // stack them on purpose
  const order = Object.keys(st.actors);
  assert.strictEqual(core.actorAt(st, map, st.actors.desk.x, map.groundY - 20), order.filter((n) => st.actors[n].x === st.actors.desk.x).pop());
}

// --- selection from the URL hash -----------------------------------------------------------

{
  const names = ["desk", "finance", "planner"];
  assert.deepStrictEqual(core.selectionFromHash("#agent=finance", names), { agent: "finance", follow: false });
  assert.deepStrictEqual(core.selectionFromHash("#agent=finance&follow=1", names), { agent: "finance", follow: true });
  // anything that is not one of the scene's actors is ignored, never kept or shown
  for (const bad of ["", "#", "#agent=", "#agent=nobody", "#agent=<b>x</b>", "#agent=finance%20", "#follow=1",
    "#agent=__proto__", "#agent=constructor", "#agent=finance&agent=desk"]) {
    assert.deepStrictEqual(core.selectionFromHash(bad, names), { agent: null, follow: false }, bad);
  }
  assert.strictEqual(core.hashFor("finance", true), "#agent=finance&follow=1");
  assert.strictEqual(core.hashFor("finance", false), "#agent=finance");
  assert.strictEqual(core.hashFor(null, true), "");
}

// --- fixed phrases ---------------------------------------------------------------------------

{
  assert.strictEqual(core.phrase({ kind: "model_call" }), "thought");
  assert.strictEqual(core.phrase({ kind: "tool_call", name: "list_payments" }), "ran list_payments");
  assert.strictEqual(core.phrase({ kind: "asked", target: "planner" }), "asked planner");
  assert.strictEqual(core.phrase({ kind: "was_asked", target: "desk" }), "was asked by desk");
  assert.strictEqual(core.phrase({ kind: "denied", rule: "no-agent-receipts" }), "blocked by no-agent-receipts");
  assert.strictEqual(core.phrase({ kind: "proposal", name: "propose_task_update" }), "filed propose_task_update");
  assert.strictEqual(core.phrase({ kind: "surprise" }), "did something");
}

// narration of a followed agent says what it is doing, never what it said
{
  assert.strictEqual(core.narrate("finance", { bubble: null, walking: false }), "finance: idle");
  assert.strictEqual(core.narrate("finance", { bubble: null, walking: true }), "finance: walking");
  assert.strictEqual(core.narrate("finance", { bubble: { kind: "work", text: "list_payments" } }), "finance: working, list_payments");
  assert.strictEqual(core.narrate("finance", { bubble: { kind: "think", text: "..." } }), "finance: thinking");
  assert.strictEqual(core.narrate("desk", { bubble: { kind: "speak", text: "Juniper owes 1,500" } }), "desk: speaking");
  assert.strictEqual(core.narrate("desk", { bubble: { kind: "say", text: "Asking finance" } }), "desk: speaking");
  assert.strictEqual(core.narrate("desk", { bubble: { kind: "emote", text: "T_T" } }), "desk: stuck");
  assert.strictEqual(core.narrate("ghost", undefined), "ghost: idle");
}

// --- recap card rows -------------------------------------------------------------------------

{
  const recap = {
    outcome: "ok", finished: true, duration_s: "9.0", model_calls: 3, tool_calls: 2,
    delegations: [{ from: "desk", to: "finance", count: 2 }, { from: "desk", to: "planner", count: 1 }],
    cost_usd: "0.1500", cost_by_agent: { desk: "0.1000", finance: "0.0500" },
    denied: { count: 1, rules: ["no-agent-receipts"] }, proposals: 0,
  };
  const facts = [fact(0, 1, "desk", "model_call", { run_cost: "0.1500" })];
  const rowsOf = (r, f) => Object.fromEntries(core.recapRows(r, f).map((x) => [x.label, x.value]));
  const rows = rowsOf(recap, facts);
  assert.strictEqual(rows["Outcome"], "ok");
  assert.strictEqual(rows["Real time"], "9.0 s");
  assert.strictEqual(rows["Model calls"], "3");
  assert.strictEqual(rows["Tool calls"], "2");
  assert.strictEqual(rows["Delegations"], "desk → finance x2, desk → planner x1");
  assert.strictEqual(rows["Cost"], "$0.1500");
  assert.strictEqual(rows["Cost by agent"], "desk $0.1000, finance $0.0500");
  assert.strictEqual(rows["Denied"], "1 (no-agent-receipts)");
  assert.strictEqual(rows["Proposals filed"], "0");
  // totals that disagree show no number at all
  const wrong = rowsOf(recap, [fact(0, 1, "desk", "model_call", { run_cost: "0.2000" })]);
  assert.strictEqual(wrong["Cost"], "see trace");
  assert.strictEqual(wrong["Cost by agent"], "-");
  // an unfinished run is marked so far, and has no real time yet
  const open = rowsOf(Object.assign({}, recap, { finished: false, outcome: null, duration_s: null }), facts);
  assert.strictEqual(open["Outcome"], "so far");
  assert.strictEqual(open["Real time"], "-");
  // nothing delegated, nothing denied
  const empty = rowsOf(Object.assign({}, recap, { delegations: [], denied: { count: 0, rules: [] }, cost_by_agent: {} }), facts);
  assert.strictEqual(empty["Delegations"], "none");
  assert.strictEqual(empty["Denied"], "0");
  assert.strictEqual(empty["Cost by agent"], "-");
  assert.deepStrictEqual(core.recapRows(null, []), []);
}

console.log("stage core: ok");
