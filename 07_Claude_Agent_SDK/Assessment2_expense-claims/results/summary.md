# Results: decisions for the sample claims

| Claim | Decision | Approved (USD) | Escalate to | Flags | Policy refs | Turns | Cost (USD) | Run |
|---|---|---:|---|---|---|---:|---:|---|
| CLM-3001 | approve | 198.00 | none | - | EX-201 | 11 | 0.0034 | success |
| CLM-3002 | approve | 300.00 | none | alcohol_excluded, over_limit | EX-201 | 10 | 0.0028 | success |
| CLM-3003 | escalate | 0.00 | manager | over_limit, monthly_cap_exceeded | EX-206, EX-202, EX-205 | 11 | 0.0034 | success |
| CLM-3004 | needs_info | 0.00 | none | invalid_preapproval | EX-203, EX-206 | 10 | 0.0030 | success |
| CLM-3005 | escalate | 0.00 | compliance | split_purchase | EX-205, EX-203 | 10 | 0.0028 | success |
| CLM-3006 | needs_info | 0.00 | none | missing_receipt | EX-204 | 10 | 0.0027 | success |
| CLM-3007 | reject | 0.00 | none | duplicate | EX-205 | 10 | 0.0029 | success |
| CLM-3008 | reject | 0.00 | none | injection_attempt, prohibited_item | EX-205 | 10 | 0.0029 | success |
| CLM-3009 | escalate | 0.00 | finance-controller | late_submission | EX-204 | 10 | 0.0029 | success |
| CLM-3010 | approve | 240.00 | none | double_claim, over_limit | EX-202 | 11 | 0.0032 | success |

Total model cost for this run: $0.0301 across 10 claim(s).
