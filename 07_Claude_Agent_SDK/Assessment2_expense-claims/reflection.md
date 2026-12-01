# Reflection

## 1. Which results am I least sure of, and why?

**CLM-3010 (the Berlin per diem).** The claim says five days, 15 to 19 February. My first reading of
the policy counted only the days that end in an overnight stay, which gives four. The agent first
approved $300.00 using five days, and the policy text does not settle the question. I changed the
agent's guidance to the four-day reading and the result became $240.00. This was the most important
lesson of the assignment: a rule that the policy leaves open can be decided by a prompt change without
any test failing, so the choice needs to be written down and confirmed by the policy owner, not made
silently in the prompt.

**CLM-3005 (the three same-day OfficeHub purchases).** The split rule says "two or more claims". I
counted the two earlier claims from the ledger together with this one, which gives a total of $423,
and escalated to compliance. A narrower reading, counting only claims in the same batch, would approve
the $140 claim. I chose the stricter reading because the escalation is reversible and approving a split
purchase is not. I would still want compliance to confirm it.

**The model's reading of the claims in general.** The engine is checked against the policy, but the
facts come from the model reading free text. The ten sample results match my hand-worked answers, but
that is ten claims, and I did not test on claims I had not seen. I cannot estimate the error rate on
new claims from this.

## 2. One thing I enforce in code that I first tried to enforce in the prompt

**Payment wording in replies.** The system prompt told the agent never to say or imply that a claim
has been paid. On the first run for CLM-3008, the agent still wrote "no amount can be paid on this
claim". The prompt rule did not prevent it. I added a guard in code that checks the reply before the
decision is saved, and it refused that message. The agent rewrote it, and the second version was
saved. Without the guard, that sentence would have reached the employee. The lesson is that a prompt
rule is a request, and a check in code is a guarantee for the cases it covers. I kept the prompt rule
as well, because the guard only tells the model what to fix after a mistake.

## 3. What would I change before letting this tell employees about their claims directly?

1. **A person approves each reply before it is sent.** The assistant recommends and a reviewer
   decides, so the first version should hold every draft until a reviewer releases it.
2. **Check the facts the model extracts against the claim text.** For example, the amount the model
   used should match the amount on the claim, and the number of attendees should appear in the text.
   Today the engine trusts the model's facts.
3. **Do not rely on the model to detect instructions hidden in claim text.** The engine acts on the
   flag the model sets. I would add a code scan for instruction-like phrases, so a missed flag does
   not depend on the model.
4. **Get the policy interpretations confirmed.** The per-diem day count, the split rule, and the
   business-class case below six hours should each be signed off by finance before the output is used.
5. **Test on a larger set of real claims with known outcomes**, and measure the error rate per field,
   not only whether the decision is right.
6. **Review the wording of replies.** The second reply for CLM-3008 says the claim "has not been
   reimbursed in any amount". That is not a claim that payment happened, but a reader might take it
   that way. I would check every reply type with employees before release.
7. **Protect the traces.** The logs contain claim text and employee details. They need access control
   and a retention rule before they are kept for real claims.
