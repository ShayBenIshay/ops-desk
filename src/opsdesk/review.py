"""Reading proposals back for the user: list, find, show. Nothing here changes any file.

Shared by `opsdesk proposals ...` and the `/list` and `/show` commands of `opsdesk chat`.
"""

from __future__ import annotations

from pathlib import Path

from opsdesk.proposals import Proposal, ProposalStore, proposal_statuses


def find_proposal(store: ProposalStore, wanted: str) -> tuple[Proposal | None, str | None]:
    """The one proposal whose id starts with ``wanted``, or None and the reason."""
    matches = [p for p in store.list() if p.id.startswith(wanted)]
    if not matches:
        return None, f"no proposal matches '{wanted}'"
    if len(matches) > 1:
        return None, f"'{wanted}' is ambiguous ({len(matches)} matches)"
    return matches[0], None


def list_lines(store: ProposalStore, data_dir: Path | None) -> list[str]:
    proposals = store.list()
    status = proposal_statuses(proposals, data_dir)
    return [
        f"{p.id}  {p.created[:19]}  {p.file:<14}  {status[p.id]:<34}  {p.tool}  {p.rationale[:50]}"
        for p in proposals
    ]


def show_text(store: ProposalStore, p: Proposal, data_dir: Path | None) -> str:
    """The whole review: header, rationale, diff and the safe commands. This holds record text."""
    status = proposal_statuses(store.list(), data_dir)[p.id]
    patch = store.dir / f"{p.id}.patch"
    # core.autocrlf=false: with it on (the Windows default), a plain `git apply` rewrites the
    # whole file's line endings, so apply and undo would not give back the original bytes.
    git = (
        f'git -C "{data_dir}" -c core.autocrlf=false apply'
        if data_dir
        else "git -c core.autocrlf=false apply"
    )
    where = "" if data_dir else " (run it from the data folder)"
    return "\n".join(
        [
            f"proposal {p.id}  ({p.created})\nfile:      {p.file}\nvia:       {p.tool}",
            f"status:    {status}",
            f"checked:   {', '.join(p.rules_checked) or 'no rules configured for this file'}",
            f"rationale: {p.rationale}\n",
            p.diff,
            "NOT applied. The agent cannot change your data; this is a diff for you to review.\n"
            f'Check it first (changes nothing){where}:\n  {git} --check "{patch}"\n'
            f'Apply it:\n  {git} "{patch}"\n'
            f'Undo it:\n  {git} -R "{patch}"',
        ]
    )
