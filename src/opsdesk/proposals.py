"""Proposals: how an agent "writes". It never edits the data; it files a diff for the user to apply.

``ProposalService`` reads the current file, checks the proposed new content against the
deployment's rules, and saves the diff to a proposals folder that is kept outside the data folder.
Nothing here opens a data file for writing, applies a patch, or runs git.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from opsdesk.policy import Policy
from opsdesk.rules import check_rules

_ID = re.compile(r"^[0-9a-f]{12}$")


class ProposalError(ValueError):
    """A proposal that cannot be filed. The message names rules and fields, never data values."""


class Proposal(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    tool: str
    file: str  # relative to the data folder
    rationale: str
    diff: str  # unified diff with a/ b/ prefixes: apply from the data folder with `git apply`
    rules_checked: list[str]
    created: str
    # SHA-256 of the file's text before the change and after it. They let a later review tell
    # whether the proposal still applies ("pending"), was applied, or went stale.
    base_sha256: str = ""
    result_sha256: str = ""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ProposalStore:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)

    def save(self, proposal: Proposal) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / f"{proposal.id}.json").write_text(
            proposal.model_dump_json(indent=2), encoding="utf-8"
        )
        # bytes, not text: keep the diff's line endings exactly as they are in the data file
        (self.dir / f"{proposal.id}.patch").write_bytes(proposal.diff.encode("utf-8"))

    def get(self, proposal_id: str) -> Proposal | None:
        if not _ID.match(proposal_id):  # the id becomes a filename: never accept a path
            return None
        path = self.dir / f"{proposal_id}.json"
        if not path.is_file():
            return None
        return Proposal.model_validate_json(path.read_text(encoding="utf-8"))

    def discard(self, proposal_id: str) -> bool:
        """Delete one proposal's two files from the proposals folder (never anything else).
        Returns False if there is no such proposal."""
        if not _ID.match(proposal_id):
            return False
        record = self.dir / f"{proposal_id}.json"
        if not record.is_file():
            return False
        record.unlink()
        (self.dir / f"{proposal_id}.patch").unlink(missing_ok=True)
        return True

    def list(self) -> list[Proposal]:
        if not self.dir.is_dir():
            return []
        found = [
            Proposal.model_validate_json(p.read_text(encoding="utf-8"))
            for p in self.dir.glob("*.json")
        ]
        return sorted(found, key=lambda p: (p.created, p.id))


class ProposalService:
    def __init__(
        self,
        data_dir: Path,
        store: ProposalStore,
        policy: Policy,
        editable: set[str],
        now: Callable[[], datetime] | None = None,
        exclusive: bool = True,
    ) -> None:
        """``exclusive``: refuse a new proposal for a file while another is still pending (the
        two would conflict). Always on in the app; tests of conflict reporting turn it off."""
        data, out = Path(data_dir).resolve(), store.dir.resolve()
        if out == data or data in out.parents:
            raise ValueError("the proposals folder must not be inside the data folder")
        self._exclusive = exclusive
        self._lock = threading.Lock()
        self._data_dir = data
        self.store = store
        self._policy = policy
        self._editable = set(editable)
        self._now = now or (lambda: datetime.now(UTC))

    def propose(self, tool: str, file: str, new_text: str, rationale: str) -> Proposal:
        if not file or file.startswith(".") or any(c in file for c in "/\\:"):
            raise ProposalError("file must be a plain file name inside the data folder")
        if file not in self._editable:
            raise ProposalError(f"file '{file}' is not editable by this tool")
        path = self._data_dir / file
        if not path.is_file():
            raise ProposalError(f"file '{file}' does not exist")
        old_text = path.read_bytes().decode("utf-8")  # bytes: keep line endings untranslated

        if new_text == old_text:
            raise ProposalError("the proposal makes no change")
        _require_yaml_list(new_text)
        violations = check_rules(self._policy, file, old_text, new_text)
        if violations:
            raise ProposalError("; ".join(f"[{v.rule}] {v.file}: {v.reason}" for v in violations))

        diff = _unified_diff(file, old_text, new_text)
        proposal_id = _sha(f"{file}\0{diff}")[:12]
        proposal = Proposal(
            id=proposal_id,
            tool=tool,
            file=file,
            rationale=rationale,
            diff=diff,
            rules_checked=sorted(n for n, r in self._policy.rules.items() if file in r.files),
            created=self._now().isoformat(timespec="seconds"),
            base_sha256=_sha(old_text),
            result_sha256=_sha(new_text),
        )
        # Tool calls from one assistant turn run on several threads: the check and the save must
        # be one step, or two proposals could both pass the check and then conflict.
        with self._lock:
            if (existing := self.store.get(proposal_id)) is not None:
                return existing  # the same change again: keep the first filing as it was
            if self._exclusive and (blockers := self._pending_for(file)):
                raise ProposalError(
                    f"{file} already has a pending proposal ({', '.join(blockers)}). Ask the user "
                    "to apply it with the commands `opsdesk proposals show` prints, or to discard "
                    f"it with `opsdesk proposals discard {blockers[0]}`, before proposing another "
                    "change to this file."
                )
            self.store.save(proposal)
        return proposal

    def _pending_for(self, file: str) -> list[str]:
        """Ids of proposals for ``file`` that would still apply (so a new one would conflict)."""
        mine = [p for p in self.store.list() if p.file == file]
        status = proposal_statuses(mine, self._data_dir)
        return [p.id for p in mine if status[p.id].startswith("pending")]


def proposal_statuses(proposals: list[Proposal], data_dir: Path | None) -> dict[str, str]:
    """Where each proposal stands against the data as it is now (read-only).

    ``applied``  the file already holds the proposal's result.
    ``pending``  the file is unchanged since filing, so the patch should apply. If other pending
                 proposals target the same file, they are named: applying one makes the rest stale.
    ``stale``    the file changed some other way; the patch may no longer apply.
    ``unknown``  no data folder given, the file is missing, or the proposal predates the hashes.
    """
    current: dict[str, str | None] = {}
    for p in proposals:
        if p.file not in current:
            path = Path(data_dir) / p.file if data_dir is not None else None
            current[p.file] = (
                _sha(path.read_bytes().decode("utf-8")) if path and path.is_file() else None
            )

    status: dict[str, str] = {}
    for p in proposals:
        now = current[p.file]
        if now is None or not p.base_sha256:
            status[p.id] = "unknown"
        elif now == p.result_sha256:
            status[p.id] = "applied"
        elif now == p.base_sha256:
            status[p.id] = "pending"
        else:
            status[p.id] = "stale"

    pending = [p for p in proposals if status[p.id] == "pending"]  # fixed before relabelling
    for p in pending:
        rivals = [q.id for q in pending if q.id != p.id and q.file == p.file]
        if rivals:
            status[p.id] = f"pending, conflicts with {', '.join(rivals)}"
    return status


def _require_yaml_list(text: str) -> None:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ProposalError("the new content is not valid YAML") from exc
    if data is not None and not isinstance(data, list):
        raise ProposalError("the new content must be a YAML list of entries")


def _hunk_range(start: int, stop: int) -> str:
    """The ``-a,b`` / ``+a,b`` range text of a unified-diff hunk header."""
    length = stop - start
    if length == 1:
        return f"{start + 1}"
    return f"{start + (1 if length else 0)},{length}"


def _unified_diff(file: str, old: str, new: str) -> str:
    """A unified diff that git can apply. Written out by hand because ``difflib.unified_diff``
    cannot turn off SequenceMatcher's "autojunk": in a file over 200 lines it ignores any line
    that repeats a lot (``amount: ...``, ``confirmed: false``), then reports unchanged copies of
    such lines as removed and re-added, which makes a reviewer think they changed."""
    a, b = old.splitlines(keepends=True), new.splitlines(keepends=True)
    lines = [f"--- a/{file}\n", f"+++ b/{file}\n"]
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for group in matcher.get_grouped_opcodes(3):
        first, last = group[0], group[-1]
        lines.append(f"@@ -{_hunk_range(first[1], last[2])} +{_hunk_range(first[3], last[4])} @@\n")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines.extend(" " + ln for ln in a[i1:i2])
                continue
            if tag in ("replace", "delete"):
                lines.extend("-" + ln for ln in a[i1:i2])
            if tag in ("replace", "insert"):
                lines.extend("+" + ln for ln in b[j1:j2])
    out = []
    for line in lines:
        out.append(line)
        if not line.endswith("\n"):  # git needs an explicit marker for a missing final newline
            out.append("\n\\ No newline at end of file\n")
    return "".join(out)
