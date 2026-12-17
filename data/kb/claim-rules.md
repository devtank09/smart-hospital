---
title: Insurance Claim Pre-check Rules
doc_type: claim_rules
audience: staff
version: "1.0"
source: synthetic
---
> SYNTHETIC — fictional content written for the CityCare training project. Not medical advice.

# Insurance Claim Pre-check Rules

## Purpose
Before an insurance claim is submitted, it is checked automatically against the rules below. The AI claims assistant reports issues using the rule codes. A claim with any blocking issue cannot be submitted. **Submission always requires billing officer approval (autonomy level L2)**: the AI prepares and checks the claim, and a billing officer approves it before it is sent to the insurer.

## Pre-check Rules

### MISSING_DISCHARGE_SUMMARY
- Description: the claim is for an admission but no signed discharge summary is attached.
- Severity: blocking.
- How to fix: ask the treating doctor to complete and sign the discharge summary, then re-run the pre-check.

### MISSING_DIAGNOSIS_CODE
- Description: the claim or discharge summary has no diagnosis code (for example an ICD-10 code).
- Severity: blocking.
- How to fix: ask the doctor or clinical coder to add at least one primary diagnosis code.

### MISSING_INSURANCE_ID
- Description: the patient record has no insurance ID or the insurer is not recorded.
- Severity: blocking.
- How to fix: contact the patient to obtain the insurance ID and policy card, update the record, then re-run the pre-check. If the patient has no insurance, convert the invoice to self-pay.

### LINE_WITHOUT_CLAIM_CODE
- Description: one or more invoice lines do not have a valid tariff/claim code.
- Severity: blocking.
- How to fix: assign the correct tariff code from the Tariff and Invoicing Rules, or remove the line if it was added in error (via credit note).

### AMOUNT_OVER_CAP
- Description: the claimed amount exceeds the insurer's cap for the plan or category.
- Severity: warning (claim may be submitted for the capped amount).
- How to fix: reduce the claimed amount to the cap and bill the remainder to the patient, or attach pre-authorisation evidence for a higher limit.

## Insurer Caps

### Caps per insurer
| Insurer | Per-admission cap (USD) | Outpatient visit cap (USD) | ICU cap per day (USD) |
|---------|------------------------|---------------------------|----------------------|
| Acme Health | 20,000.00 | 300.00 | 1,500.00 |
| BlueRiver Mutual | 15,000.00 | 250.00 | 1,800.00 |
| Northstar Care | 25,000.00 | 400.00 | 2,000.00 |

Caps apply to the insurer share after patient co-pay.

## Submission Workflow

### Steps
1. Invoice finalised following the tariff rules.
2. Automated pre-check runs and lists any rule codes found.
3. Billing staff fix blocking issues and re-run the pre-check.
4. Billing officer reviews the claim and approves (L2 human approval).
5. Claim is submitted to the insurer; submission is recorded in the audit log with the approving officer.

### Rejections and resubmission
- If an insurer rejects a claim, the reason is recorded and mapped to a rule code where possible.
- Corrected claims follow the same pre-check and approval steps before resubmission.
