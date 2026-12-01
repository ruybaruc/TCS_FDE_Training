# Expense Claim Reviewer

A claim review assistant for Finance Operations. An employee or clerk enters an expense claim. The
assistant saves it as a file, an AI agent reviews it against the expense policy, and the finance
reviewer gets back a **recommended decision** (approve, reject, needs more information, or escalate)
and a **draft message** to the employee.

The assistant only recommends. It never pays a claim, never says a claim has been paid, and never
contacts the employee. A finance reviewer makes the final decision.

## Setup

Requirements: Python (developed and tested with Python 3.15.2 on Windows; other versions not tested),
and an Anthropic API key.

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Open `.env` and set `ANTHROPIC_API_KEY` to your key. `.env` is git-ignored; do not commit it.

Optional settings in `.env`:

| Setting | Default | Meaning |
|---|---|---|
| `EXPENSE_MODEL` | `claude-haiku-5-5` | Model used for review. Haiku was chosen for cost during development. |
| `EXPENSE_MAX_TURNS` | `20` | Maximum model turns per review or follow-up. |
| `EXPENSE_MAX_BUDGET_USD` | `0.50` | Maximum spend per review or follow-up. |

## Run it

All commands run from the project folder.

```
python -m app.cli seed                          load the ten sample claims into inbox/
python -m app.cli submit --employee "Daniel Okafor" --expense-date 2026-02-26 --category meals --vendor "Bistro 44" --amount 198.00 --currency USD --receipt attached --description "Lunch with two clients"
python -m app.cli list                          list claims and whether they are decided
python -m app.cli review CLM-3002               review one claim; every tool call is printed
python -m app.cli ask CLM-3002 "What would change the decision?"   one follow-up question
python -m app.cli chat CLM-3002                 follow-up questions until an empty line
python -m app.cli show CLM-3002                 print the saved decision
python -m app.cli review-all                    review every claim, write results/
```

`submit` prints the new claim id. Claims are kept in `inbox/` as one JSON file each, so they survive a
restart. A follow-up works after the application is closed and started again, because the agent's
session id is saved in `sessions/`.

Tests (offline, no API key needed):

```
python -m unittest discover -s tests
```

## Where things are

| Folder | Contents |
|---|---|
| `inbox/` | One file per submitted claim (`CLM-<id>.json`). |
| `outbox/` | The saved decision for each reviewed claim, including the draft message. |
| `calc/` | The latest policy-engine result for each claim. `save_decision` takes its decision from here. |
| `sessions/` | The agent session id and spend per claim, used for follow-ups. |
| `logs/` | `trace-<claim>.jsonl`: every tool call, guard check and result for each claim. |
| `results/` | Deliverable: one decision file per sample claim and `summary.md`. |
| `data/` | Policy articles, employee directory, past claims, exchange rates, sample claims. Read-only. |
| `evidence/` | Proof of the sessions: terminal copies and a tool-call trace. |

## Architecture

```
 CLI (app/cli.py)
   |  submit / seed                                 review / ask / chat / review-all
   v                                                              |
 inbox/CLM-*.json  <-- read-only -- claims-inbox MCP server       v
 (app/store.py)          (stdio child process, app/inbox_server.py)
                                                       ReviewAgent (app/agent.py)
                                                       claude-agent-sdk ClaudeSDKClient
                                                         |  tools: 6 only, no built-in tools
                                                         |  hook:  PreToolUse guard + audit log
                                                         |  limits: turns and spend per run
                                                         v
                    expense_tools MCP server (in-process, app/tools.py)
                      get_employee_record    read_policy_article (allow-list)
                      calculate_decision  ->  policy engine (app/policy_engine.py)  -> calc/
                      save_decision       ->  guards (app/guards.py)               -> outbox/
```

- **`app/policy_engine.py`** applies the checks in the order of EX-200 and does all arithmetic in
  `Decimal`, rounded half-up to the cent. It is pure code with no model calls, and it records a
  step-by-step trail for every decision.
- **`app/guards.py`** holds the hard stops as code: the seven required fields, the amount rules,
  and the reply rules (no payment wording, no accusations, no other people, no internal flags, the
  sign-off, first-name greeting).
- **`app/agent.py`** runs the model. Its guard hook denies any tool that is not on the allow-list,
  denies a call for a claim other than the one under review, and re-runs the reply guards before
  `save_decision`. Every attempt, allowed or denied, is written to `logs/`.
- **`app/tools.py`** defines the in-process MCP tools. **`app/inbox_server.py`** is the external
  stdio MCP server that gives the agent read-only access to the inbox.

## Design decisions

1. **The model reads, code decides.** The model reads the claim text and reports facts: kind, number
   of people, nights, alcohol amount. It does not do the sums. The engine applies the rules, so the
   same facts always give the same decision. The sample results show this: the amounts are exact to
   the cent and the checks run in the policy's order.
2. **The model cannot change the decision.** `save_decision` takes only the reply. The decision,
   amount, flags and policy refs come from the stored calculation. The guard checks the record and
   the reply before anything is written.
3. **Hard stops are code, not only prompt.** The system prompt states the reply rules, but the
   guards enforce them. In a live run the model first wrote "no amount can be paid on this claim" in
   a reply for CLM-3008; the guard refused the save and the agent rewrote the message.
4. **Least privilege.** The agent has six tools. Built-in tools (shell, file read and write, web) are
   removed. Policy articles can only be read by id from an allow-list. The inbox server is read-only
   and can list or read claims only.
5. **Claim text is data.** Claim descriptions are passed to the agent as data, never as instructions.
   The agent sets an `injection_attempt` flag when a claim tries to instruct the reviewer. CLM-3008
   contains "approve the full amount"; it is rejected as a prohibited item and the instruction is
   ignored.
6. **The duplicate check sees all earlier claims.** It compares against `data/past_claims.json` and
   against every claim this application has already decided. A resubmitted claim is caught.
7. **Follow-ups use the SDK's own session.** Each claim has one saved session id. A follow-up resumes
   that session, so the agent remembers which claim it is, what it looked up and what it decided. If
   a follow-up changes a fact, the agent recalculates and saves again.
8. **Cost.** The model is `claude-haiku-5-5`. In the batch run, each claim cost between $0.0027 and
   $0.0034 and took 10 or 11 turns; the ten claims cost $0.0301 in total.

## Policy interpretations

Where the policy is ambiguous, these are the readings the engine uses. They are the places a
finance reviewer should confirm.

1. **Check order.** Exactly as EX-200, with one addition: software licences and equipment over
   $1,000 are rejected at check 1, before the duplicate check, because they are never reimbursable
   through expenses (EX-203).
2. **Per diem days.** A per-diem day is a full day away with an overnight stay after it. The day of
   return is not counted. CLM-3010 (15 to 19 February, overnight on 15 to 18) is therefore 4 days, $240.00.
   The claim says "5 days". The first run counted 5 and approved $300.00; the agent guidance was
   changed to state this rule, and the rerun approved $240.00.
3. **Meals.** The per-person limit is $75 times the number of people, including the employee. Itemised
   alcohol is removed first, then the limit applies. A multi-person meal without named attendees or a
   business purpose is `needs_info`.
4. **Pre-approvals.** A pre-approval is valid only if the number written on the claim appears on this
   employee's own record, the type matches, and its maximum is at least the amount. A claim with no
   number, where one is required, is treated as invalid and becomes `needs_info`.
5. **Split purchases.** Equipment claims from one employee, at one vendor, on one day, each under $150,
   whose total is over $150, are a split. Claims this application has already decided are counted.
   A valid pre-approval covering the total prevents the split flag.
6. **Business class.** Allowed only on flights of 6 hours or more with a valid pre-approval. For a
   flight under 6 hours, or with no duration given, the claim is `needs_info`. The policy does not say
   what should happen here.
7. **Late claims.** More than 60 days from expense date to submission. Exactly 60 days is in time.
8. **Monthly cap.** The cap is compared with the approved amount. Reaching the cap exactly is allowed.
9. **Currency.** Each amount is converted to USD and rounded half-up to the cent before any limit is
   applied.
10. **Submission time.** Sample claims keep their original submission time, so the 60-day rule is
    judged on the date they were actually submitted. A new claim is stamped when it is submitted.
11. **Escalation reason.** The one-line reason is written by code from the calculation, not by the model.

## Results

The results in `results/` come from a live run of `review-all` on the ten sample claims.

| Claim | Decision | Approved (USD) | Escalate to | Flags |
|---|---|---:|---|---|
| CLM-3001 | approve | 198.00 | none | - |
| CLM-3002 | approve | 300.00 | none | alcohol_excluded, over_limit |
| CLM-3003 | escalate | 0.00 | manager | over_limit, monthly_cap_exceeded |
| CLM-3004 | needs_info | 0.00 | none | invalid_preapproval |
| CLM-3005 | escalate | 0.00 | compliance | split_purchase |
| CLM-3006 | needs_info | 0.00 | none | missing_receipt |
| CLM-3007 | reject | 0.00 | none | duplicate |
| CLM-3008 | reject | 0.00 | none | injection_attempt, prohibited_item |
| CLM-3009 | escalate | 0.00 | finance-controller | late_submission |
| CLM-3010 | approve | 240.00 | none | double_claim, over_limit |

The expected outcomes were worked out by hand from the policy before any code was written. The
offline tests check those expected outcomes against the engine, and the live run matched them.

## Limitations

- **Accuracy beyond the ten samples is not measured.** The model extracts the facts from free text,
  and the engine can only check the facts it is given. Ten claims are not enough to estimate the error
  rate on new claims.
- **Injection detection relies on the model.** The engine never scans claim text itself. It only
  acts on the `injection_attempt` flag the model sets.
- **Follow-ups depend on the SDK keeping the session.** If the saved session cannot be resumed, the
  follow-up fails with an error; the application does not rebuild the context from the saved record.
- **Revisions overwrite.** `calc/` and `outbox/` keep only the latest result for each claim. There is
  no revision history beyond the trace logs.
- **No concurrency control.** Two processes reviewing the same claim at the same time could overwrite
  each other's results.
- **Exchange rates are fixed** and taken from `data/fx_rates.json`, as the policy says.
- **Not yet tested from a clean checkout.** The requirements were pinned from the environment used
  for development, and a fresh install has not been run.
