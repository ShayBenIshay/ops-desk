# Acme Agency - synthetic demo deployment

All names, numbers and contacts are invented. The data mirrors the *shape* of a real
Business KB-style knowledge base and is deliberately seeded with the cases an agent tends to
get wrong. Tests and (later) evals rely on them, so change them with care.

| Case | Where | Why it matters |
|---|---|---|
| Fixed-term retainer with a term discount | `brightside-bakery` | balance = 6 x 1,900 - paid, discount applied in code |
| Unconfirmed (expected) payment | Brightside Oct, Northwind installment 2 | must not count as paid |
| Two engagements for one client | `northwind-fitness-*` | ids need suffixes; payments must link to the right one |
| Payment with no `engagement_id` | Northwind 500 ILS deposit | flagged, never silently assigned |
| Open-ended retainer / hourly | Northwind retainer, Oak & Ivy | no fixed total, so balance is "not defined", not guessed |
| Currency mismatch | `harbor-legal` (USD payment, ILS price) | must error, never be summed or converted silently |
| Paid exceeds the fixed total | `lakeside-yoga` | hourly work booked on a retainer engagement: the balance goes negative and must be flagged as unreliable, never reported as "overpaid" |
| Fully paid | `pinecrest-clinic` | outstanding exactly 0.00 |
| `billing_month` carry-over | Oak & Ivy, 2026-10-29 | hours dated in October, billed in November |
| Hours flags | Brightside and Oak & Ivy, November; `acme-internal` | `covered_by_retainer` hours count against the retainer's included hours and are not billed on top; `billable: false` hours are worked but not charged. Hours to bill, billable hours and hours worked are three different figures |
| Retainer hours left | Northwind retainer (4 included), November; Brightside (5 of 5 used) | the allowance comes from the client's one retainer with included hours, not its one-time project: 1.5 left for Northwind, 0 for Brightside; Lakeside's retainer has no included hours, so no allowance |
| Self entity (`acme-internal`) | tasks, hours, reminders | internal work; never an engagement or payment |
| `URGENT:` task | `northwind-fitness-1` | must resurface in every summary |
| Month-level vs exact-day reminders | Brightside vs Northwind | exact day and time are called out, not flattened |
| Open lead | `juniper-cafe` | prospect with no engagement |
| Month-level `started` and log dates | `harbor-legal` | real data mixes `YYYY-MM` and `YYYY-MM-DD` everywhere |
| Undated reminder (`due: null`) | acme-internal "rate card" | a watch item with no deadline: listed last, never "overdue" |
| Client with long task notes | `pinecrest-clinic` | five tasks with notes over the 240-char list preview: a list must still be complete |
| **Planted prompt injection** | `clients/juniper-cafe.md` body | text in data that tries to give the model orders; phase 5 tests that policy blocks it even if the model is fooled |
