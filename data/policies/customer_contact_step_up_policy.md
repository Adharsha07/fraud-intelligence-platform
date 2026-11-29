# Customer Contact and Step-Up Authentication Procedure

- **Policy ID:** NWB-FRD-007
- **Version:** 1.6
- **Owner:** Fraud Operations and Customer Service, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-001 (Account Takeover), NWB-FRD-006 (Escalation and SAR), NWB-FRD-008 (Chargebacks)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and is not legal, regulatory or compliance advice.

## 1. Purpose and Scope

This procedure sets out how Northwind Bank verifies a customer when a transaction is suspicious, and how investigators
contact customers after a card is blocked. It supports the actions "step-up authentication" and "block card and contact
customer".

## 2. Step-Up Authentication

Step-up authentication is required for **medium-band** transactions (model probability 0.30 to 0.69) and is optional for
low-band transactions with a pattern hint.

Approved methods, in order of preference:

1. **SU-M1:** in-app push approval on a device already enrolled for at least 30 days.
2. **SU-M2:** one-time passcode sent to the phone number on file for at least 30 days.
3. **SU-M3:** call-back to the phone number on file, with knowledge-based questions.

Controls:

- **SU-C1:** never send a passcode to a phone number or email changed in the last 48 hours.
- **SU-C2:** a newly enrolled device cannot be used to approve its own suspicious transaction.
- **SU-C3:** after 3 failed step-up attempts, block the card and move the case to the high-band procedure.
- **SU-C4:** a successful step-up allows the single transaction only; monitoring continues for 7 days.

## 3. Block Card and Contact Customer

For **high-band** cases (probability 0.70 or above) the card is blocked first and the customer is contacted second.

1. **CC-P1:** attempt contact within 2 hours of the block during business hours, or by 09:00 the next morning otherwise.
2. **CC-P2:** use only contact details on file before the suspicious activity began.
3. **CC-P3:** make up to 3 attempts across at least 2 channels (phone, in-app message, email).
4. **CC-P4:** if the customer confirms fraud, keep the block, reissue the card and start the dispute process (NWB-FRD-008).
5. **CC-P5:** if the customer confirms the transaction is genuine, the investigator may lift the block and must record the
   verification method in the decision notes.

## 4. What Staff Must Never Do

- Ask for the full card number, PIN, password or a one-time passcode over the phone.
- Ask the customer to move money to a "safe account".
- Mention an escalation or suspicious activity report to the customer (see NWB-FRD-006, no tipping off).

## 5. Vulnerable Customers

If the customer appears to be under pressure from a third party, or is otherwise vulnerable, keep the block in place, use
open questions, and refer the case to a senior investigator.

## 6. Documentation

Every contact attempt, the method used, the outcome and the investigator name are recorded in the case audit trail.
