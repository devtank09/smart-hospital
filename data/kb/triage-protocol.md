---
title: Triage Protocol
doc_type: triage_protocol
audience: staff
version: "1.0"
source: synthetic
---
> SYNTHETIC — fictional content written for the CityCare training project. Not medical advice.

# Triage Protocol

## Purpose and Scope
This protocol guides the classification of patients by urgency and the routing of patients to the correct department. It applies to the triage nurse, reception staff and the AI triage assistant. AI suggestions are advisory only (autonomy level L1): the AI proposes an urgency level and department, and the **triage nurse makes the final decision**. The AI never dismisses a patient or delays escalation.

## Urgency Levels

### Emergency
Immediate threat to life or limb. Patient is seen **immediately (0 minutes)** in the Emergency Department (EMER). Any red flag automatically sets urgency to emergency and triggers immediate nurse escalation.

### Urgent
Significant symptoms that could deteriorate but are not immediately life-threatening, for example moderate pain, fever with vomiting, suspected simple fracture. Target time-to-see: **within 60 minutes** (same day).

### Standard
Stable patients with symptoms needing assessment soon, for example persistent cough, new rash without systemic signs, joint pain without injury. Target time-to-see: **within 3 days** (next available outpatient slot).

### Non_urgent
Chronic, mild or administrative needs, for example routine check-up, repeat prescription review, mild long-standing acne. Target time-to-see: **within 14 days**.

### Summary table
| Urgency | Target time-to-see | Typical location |
|---------|-------------------|------------------|
| emergency | Immediate | EMER |
| urgent | ≤ 60 minutes | EMER or same-day clinic |
| standard | ≤ 3 days | Outpatient department |
| non_urgent | ≤ 14 days | Outpatient department |

## Symptom to Department Mapping

### Mapping table
| Presenting symptom | Department | Notes |
|--------------------|-----------|-------|
| Chest pain, palpitations | CARD / EMER | Chest pain with any red flag → EMER |
| Rash, itching, skin lesion, acne, eczema | DERM | Rash with fever, breathing difficulty or facial swelling → EMER |
| Joint pain, back pain, sprain, suspected fracture | ORTH | Open fracture or deformity → EMER |
| Child (under 16) with fever, cough or vomiting | PED | Child with stiff neck, drowsiness or non-blanching rash → EMER |
| Ear pain, hearing loss, sore throat, sinus pain | ENT | Throat swelling with difficulty swallowing or breathing → EMER |
| Headache, numbness, tingling, dizziness | NEURO | Sudden severe headache or FAST signs → EMER |
| General malaise, adult fever, cough, fatigue | GEN | Default department when unclear |

### Rules for unclear cases
- If more than one department fits, choose the department matching the most serious symptom.
- If no department clearly fits, route to GEN.
- Patients under 16 are routed to PED unless the problem is an emergency.

## Red Flags

### Red flag list
Any of the following sets urgency to **emergency** and requires **immediate nurse escalation**:
- Chest pain radiating to arm, jaw or back, or with sweating or breathlessness.
- Severe breathing difficulty, unable to speak in full sentences.
- FAST stroke signs: Face drooping, Arm weakness, Speech difficulty, Time to act.
- Unconscious or unresponsive patient.
- Severe or uncontrolled bleeding.
- Seizure (ongoing or first-ever).
- Anaphylaxis: swelling of lips/tongue/throat, wheeze, collapse after exposure to allergen.
- Suicidal intent or statements of self-harm.
- High fever with stiff neck (possible meningitis).
- Oxygen saturation (SpO2) below 92%.
- Systolic blood pressure below 90 mmHg.

### Escalation procedure
1. The AI or staff member flags the red flag and sets urgency to emergency.
2. The triage nurse is alerted immediately and reviews the patient in person.
3. The patient is moved to EMER without waiting for a booking.
4. The escalation is recorded in the audit log with time and the red flag found.

## AI Assistance Rules

### Role of the AI triage assistant
- Suggests urgency level and department with a short rationale citing this protocol.
- Must always surface red flags and never downgrade a red-flag case.
- Must not give a diagnosis or treatment advice to patients.
- Every suggestion is reviewed by the triage nurse, who may accept or override it.
- Overrides are recorded for quality review.
