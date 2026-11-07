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

console.log("stage core: ok");
