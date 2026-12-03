"""`opsdesk doctor`: a read-only health check of a deployment, safe to run on real data.

It prints counts, file names, entry numbers and ids, never the contents of any record, and it
writes and creates nothing. Loader errors already name the file, entry and field only. The one
place it names keys it does not know is the unmodeled-field warning: parsed top-level keys shaped
like field names (config.FIELD_NAME), never text scanned from a file; other keys are counted.
"""

from __future__ import annotations

import re
from collections import Counter

import yaml

from opsdesk.adapters.base import DataError
from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.app import build_registry, resolve_policy
from opsdesk.config import FIELD_NAME, Config
from opsdesk.domain.models import Payment, Task
from opsdesk.proposals import ProposalStore, proposal_statuses
from opsdesk.tools.propose import PAYMENTS_FILE, TASKS_FILE
from opsdesk.yaml_edit import supported_ids

_LOADERS = ("clients", "engagements", "payments", "tasks", "hours", "reminders", "leads")
_MAX_IDS = 10


def run_doctor(config: Config) -> tuple[list[str], bool]:
    """The report lines, and whether everything is in order (False if there is any PROBLEM)."""
    lines: list[str] = []
    problems = 0

    def say(text: str) -> None:
        lines.append(text)

    def problem(text: str) -> None:
        nonlocal problems
        problems += 1
        lines.append(f"PROBLEM: {text}")

    data = config.data_dir
    if not data.is_dir():
        problem("the data folder was not found")
        return [*lines, "result: 1 problem"], False
    say("data folder: found")
    say(f"preset: {config.extends.name if config.extends else 'none'}")  # file name, no path

    kb = YamlKb.from_config(config)
    _check_loaders(kb, say, problem)
    warnings = _check_unmodeled(config, kb, say)
    _check_files(data, say)
    _check_policy(config, kb, say, problem)
    _check_proposals(config, say)

    noted = f", {warnings} warning{'s' if warnings != 1 else ''}" if warnings else ""
    say(f"result: OK{noted}" if not problems else f"result: {problems} problem(s){noted}")
    return lines, problems == 0  # warnings ask for a look; only problems fail


def _check_unmodeled(config: Config, kb: YamlKb, say) -> int:
    """Fields the data carries that the engine does not model, as WARNING lines; returns how many.

    Only names shaped like a field (FIELD_NAME) are printed. Any other key, usually note text
    that a broken indent turned into a key, is counted and never named.
    """
    known = config.doctor.known_unmodeled
    warnings = 0
    clean = 0

    def warn(text: str) -> None:
        nonlocal warnings
        warnings += 1
        say(f"WARNING: {text}")

    for name, report in kb.unmodeled_fields().items():
        listed = set(known.get(name, []))
        named = {k: n for k, n in report.unmodeled.items() if FIELD_NAME.fullmatch(k)}
        hidden = len(report.unmodeled) - len(named)

        def counted(keys: list[str], r=report, n=named) -> str:
            return ", ".join(f"{k} ({n[k]} of {r.records} {r.unit})" for k in keys)

        acknowledged = sorted(k for k in named if k in listed)
        new = sorted(k for k in named if k not in listed)
        if acknowledged:
            say(f"known unmodeled: {report.source}: {counted(acknowledged)}")
        if new:
            fields = "field" if len(new) == 1 else "fields"
            warn(f"{report.source}: {len(new)} {fields} the engine does not model: {counted(new)}")
        if hidden:
            keys = (
                "key that does not look like a field name"
                if hidden == 1
                else "keys that do not look like field names"
            )
            warn(f"{report.source}: {hidden} {keys} (not shown); check the file's indentation")
        modeled_now = sorted(listed & report.modeled)
        if modeled_now:
            warn(
                f"{report.source}: listed in doctor.known_unmodeled but the engine models it "
                f"now: {', '.join(modeled_now)}; remove it from the list"
            )
        if not (acknowledged or new or hidden):
            clean += 1
    if clean:
        say(f"unmodeled fields: none in {clean} source{'s' if clean != 1 else ''}")
    return warnings


def _check_loaders(kb: YamlKb, say, problem) -> None:
    counts = []
    for name in _LOADERS:
        try:
            counts.append(f"{len(getattr(kb, name)())} {name}")
        except (DataError, yaml.YAMLError, OSError) as exc:
            # DataError text names the file, entry and field; a YAML parse error would quote the
            # content, so only its kind is shown.
            problem(
                str(exc)
                if isinstance(exc, DataError)
                else f"{name}: unreadable ({type(exc).__name__})"
            )
    if counts:
        say("loads: " + ", ".join(counts))


def _read(path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _entries(text: str | None) -> list:
    try:
        data = yaml.safe_load(text) if text is not None else None
    except yaml.YAMLError:
        return []
    return data if isinstance(data, list) else []


def _check_files(data, say) -> None:
    tasks_text = _read(data / TASKS_FILE)
    if tasks_text is not None:
        editable, other = supported_ids(tasks_text, "id")
        total = len(editable) + len(other)
        say(
            f"{TASKS_FILE}: {total} entries, {len(editable)} editable by proposals, "
            f"{len(other)} not editable"
        )
        if other:
            shown = ", ".join(other[:_MAX_IDS]) + (" ..." if len(other) > _MAX_IDS else "")
            say(f"  not editable (layout the editor cannot change safely): {shown}")
        say(f"  {_layout(tasks_text)}")

    pay_text = _read(data / PAYMENTS_FILE)
    if pay_text is not None:
        entries = _entries(pay_text)
        confirmed = sum(1 for e in entries if isinstance(e, dict) and e.get("confirmed") is True)
        crlf, lf = pay_text.count("\r\n"), pay_text.count("\n") - pay_text.count("\r\n")
        eol = "mixed" if crlf and lf else "CRLF" if crlf else "LF"
        say(
            f"{PAYMENTS_FILE}: {len(entries)} entries ({confirmed} confirmed, "
            f"{len(entries) - confirmed} not), {eol} line endings, "
            f"{'ends' if pay_text.endswith(chr(10)) or not pay_text else 'does not end'} "
            "with a newline"
        )
        say(f"  {_layout(pay_text)}")


_ENTRY_START = re.compile(r"^- ")
_FLOW_ONE_LINE = re.compile(r"^- \{.*\}\s*$")
_FLOW_WITH_COMMENT = re.compile(r"^- \{.*\}\s+#.*$")
_BLOCK_START = re.compile(r"^- ([A-Za-z_][\w-]*):")
_BLOCK_FIELD = re.compile(r"^  ([A-Za-z_][\w-]*):")  # exactly the entry's key indent
_FLOW_FIELD = re.compile(r"[{,]\s*([A-Za-z_][\w-]*):")

# Only names the engine itself defines are ever printed. Anything else found in the file, such as
# text that merely looks like `word:` inside a note, is counted and never named.
_KNOWN_FIELDS = (
    set(Task.model_fields) | set(Payment.model_fields) | {"client_ref", "engagement_id", "currency"}
) - {"owner", "client"}


def _layout(text: str) -> str:
    """How a list file is laid out, by line shape and field names. Never a value."""
    shapes: Counter[str] = Counter()
    seen: set[str] = set()
    comments = blanks = 0
    for line in text.splitlines():
        line = line.rstrip("\r")
        if not line.strip():
            blanks += 1
        elif line.lstrip().startswith("#"):
            comments += 1
        elif _ENTRY_START.match(line):
            if _FLOW_WITH_COMMENT.match(line):
                shapes["one-line flow with trailing comment"] += 1
            elif _FLOW_ONE_LINE.match(line):
                shapes["one-line flow"] += 1
            elif line.startswith("- {"):
                shapes["multi-line flow"] += 1
            elif m := _BLOCK_START.match(line):
                shapes["block-style"] += 1
                seen.add(m[1])
            else:
                shapes["other"] += 1
            if line.startswith("- {"):
                seen.update(_FLOW_FIELD.findall(line))
        elif m := _BLOCK_FIELD.match(line):
            seen.add(m[1])
    parts = ", ".join(f"{n} {shape}" for shape, n in shapes.most_common())
    known, other = sorted(seen & _KNOWN_FIELDS), len(seen - _KNOWN_FIELDS)
    extra = f"; {other} other field name(s) not shown" if other else ""
    return (
        f"layout: {sum(shapes.values())} entries: {parts}; comment lines: {comments}, "
        f"blank lines: {blanks}; fields seen: {', '.join(known)}{extra}"
    )


def _check_policy(config: Config, kb: YamlKb, say, problem) -> None:
    try:
        registry = build_registry(config, kb)
    except ValueError as exc:
        problem(str(exc))
        return
    try:
        policy = resolve_policy(config, registry)
    except ValueError as exc:
        problem(str(exc))
        return

    say("policy: configured" if config.policy else "policy: not configured: read-only default")
    for agent, ap in policy.agents.items():
        proposes = any(getattr(registry.get(t), "risk", None) == "propose" for t in ap.tools)
        say(
            f"  {agent}: ceiling {ap.max_risk}, {len(ap.tools)} tools allowed, "
            f"propose tools allowed: {'yes' if proposes else 'no'}"
        )
    for name, rule in policy.rules.items():
        guarded = ", ".join(
            f"{f}{'' if (config.data_dir / f).is_file() else ' MISSING'}" for f in rule.files
        )
        say(f"  rule {name}: guards {guarded}")
        for f in rule.files:
            if not (config.data_dir / f).is_file():
                problem(f"rule '{name}' guards {f}, which does not exist")


def _check_proposals(config: Config, say) -> None:
    proposals = ProposalStore(config.proposals_dir).list()
    if not proposals:
        say("proposals filed: 0")
        return
    status = proposal_statuses(proposals, config.data_dir)
    counts = Counter(s.split(",")[0] for s in status.values())
    breakdown = ", ".join(f"{n} {s}" for s, n in counts.items())
    say(f"proposals filed: {len(proposals)} ({breakdown})")
