---
title: Tariff and Invoicing Rules
doc_type: tariff_rules
audience: staff
version: "1.0"
source: synthetic
---
> SYNTHETIC — fictional content written for the CityCare training project. Not medical advice.

# Tariff and Invoicing Rules

## General
All prices are in fictional **USD**. Each billable item has a tariff code. Every invoice line must reference a tariff code, a quantity and a unit price taken from this tariff on the date of service.

## Consultation Tariffs

### Outpatient consultations by department
| Tariff code | Description | Price (USD) |
|-------------|-------------|-------------|
| CONS-GEN | General Medicine consultation | 60.00 |
| CONS-CARD | Cardiology consultation | 120.00 |
| CONS-DERM | Dermatology consultation | 90.00 |
| CONS-ORTH | Orthopaedics consultation | 110.00 |
| CONS-PED | Paediatrics consultation | 70.00 |
| CONS-ENT | ENT consultation | 85.00 |
| CONS-NEURO | Neurology consultation | 130.00 |
| CONS-EMER | Emergency assessment | 150.00 |
| CONS-FU | Follow-up consultation (any department) | 40.00 |
| ADM-NOSHOW | Missed appointment fee | 25.00 |

## Laboratory Tariffs

### Lab tests by code
| Tariff code | Test | Price (USD) |
|-------------|------|-------------|
| LAB-HB | Haemoglobin | 8.00 |
| LAB-WBC | White blood cell count | 8.00 |
| LAB-PLT | Platelet count | 8.00 |
| LAB-NA | Sodium | 6.00 |
| LAB-K | Potassium | 6.00 |
| LAB-GLU | Glucose | 5.00 |
| LAB-CREAT | Creatinine | 7.00 |
| LAB-TROP | Troponin (high-sensitivity) | 35.00 |
| LAB-ALT | Alanine aminotransferase | 9.00 |
| LAB-TSH | Thyroid stimulating hormone | 18.00 |

## Bed Day Tariffs

### Accommodation
| Tariff code | Description | Price per day (USD) |
|-------------|-------------|---------------------|
| BED-WARD | General ward bed day | 350.00 |
| BED-PRIV | Private room bed day | 550.00 |
| BED-ICU | ICU bed day | 1800.00 |

A bed day is charged for each midnight the patient is in the bed. Same-day admission and discharge is charged as one bed day.

## Pharmacy

### Pharmacy pricing
- Pharmacy items are charged at acquisition cost plus a **20% markup**.
- Tariff code format: `PHARM-<drug name>`, for example `PHARM-amoxicillin`.
- Unit price = cost × 1.20, rounded to 2 decimals.

## Tax

### Tax rule
- Medical services (consultations, lab tests, bed days) are **tax-exempt** (0%).
- Pharmacy items and non-medical items (e.g. private room upgrade extras, parking) carry **5% tax**.
- Tax is calculated per taxable line after discounts and rounded to 2 decimals.

## Invoice Rules

### Line calculation
- Line total = quantity × unit price, rounded to 2 decimals.
- Every line must carry a tariff code; lines without a valid code are rejected.

### Subtotal and totals
- Subtotal = sum of all line totals. **The sum of lines must equal the subtotal exactly.**
- Discount is applied to the subtotal (before tax).
- Tax is computed on taxable lines after their share of discount.
- Total = subtotal − discount + tax.
- All money values are rounded to 2 decimals using round-half-up.

### Discounts
- Self-pay prompt payment (within 14 days): 5% of subtotal.
- Staff discount: 10% of subtotal.
- Only one discount type may be applied per invoice.
- Discounts above 10% require billing officer approval.

### Insurance split
- For insured patients, the invoice shows the insurer share and the patient co-pay separately. Co-pay rules are in the Insurance and Billing Policy; insurer caps are in the Claim Rules.

### Corrections
- Issued invoices are never edited. Corrections are made by a credit note and a new invoice.
