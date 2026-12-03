"""The specialists a desk can delegate to.

The engine defines who they are and what they are for; a deployment only chooses which ones to run
(the ``agents:`` config), which model each uses, and which tools each may call (the policy). A
deployment cannot write a specialist's prompt: that keeps the safety rules in the engine.
"""

from __future__ import annotations

from dataclasses import dataclass

DESK = "desk"


@dataclass(frozen=True)
class Specialist:
    name: str
    description: str  # shown to the desk as the tool description: what to send here
    focus: str  # added to the specialist's own system prompt


SPECIALISTS: dict[str, Specialist] = {
    s.name: s
    for s in (
        Specialist(
            "finance",
            "Ask the finance specialist about money: what a client has been billed, paid or still "
            "owes, engagements and rates, expected vs received payments, and hours (worked, to "
            "bill, covered by a retainer, or retainer hours left). It can "
            "also propose a correction to the payments record (the owner reviews it). Like the "
            "planner, it can read a client's profile and notes (contact, service, offer and "
            "relationship history). Send one self-contained question and name the client.",
            "You are the finance specialist. Your area is clients' engagements, payments, "
            "balances and hours (to bill, covered by a retainer, or not charged). You may propose "
            "corrections to the payments record with "
            "propose_payment_correction. You can add an expected payment or reverse an entry, but "
            "never record money as received: only the owner does that. If asked about tasks or "
            "reminders, say that is the planner's area and answer nothing else.",
        ),
        Specialist(
            "planner",
            "Ask the planner specialist about work and time: tasks, what is urgent or overdue, "
            "reminders and deadlines. It can also propose changes to tasks (the owner reviews "
            "them). Like the finance specialist, it can read a client's profile and notes "
            "(contact, service, offer and relationship history). Send one self-contained "
            "question and name the client or owner if there is one.",
            "You are the planner. Your area is tasks and reminders. You may propose task changes "
            "with propose_task_update or propose_task_updates (notes are appended, never "
            "rewritten, and done tasks only accept new notes). If asked about money or hours, say "
            "that is the finance specialist's area and answer nothing else.",
        ),
    )
}


def ask_tool_name(specialist: str) -> str:
    return f"ask_{specialist}"
