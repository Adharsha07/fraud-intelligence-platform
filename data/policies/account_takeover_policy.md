# Account Takeover (ATO) Detection and Response Policy

- **Policy ID:** NWB-FRD-001
- **Version:** 2.1
- **Owner:** Fraud Operations, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-006 (Escalation and SAR), NWB-FRD-007 (Customer Contact and Step-Up Authentication)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and is not legal, regulatory or compliance advice.

## 1. Purpose and Scope

This policy defines how Northwind Bank detects and responds to account takeover, where an unauthorised party gains control
of a genuine customer's credentials, device enrolment or card and uses them to make transactions. It applies to all card,
e-commerce, mobile-app, ATM and transfer channels.

## 2. Detection Indicators

An account takeover is suspected when two or more of the following indicators appear on the same transaction or within the
same 24-hour session:

1. **New device:** the transaction originates from a device never previously seen for the customer.
2. **Foreign country:** the transaction country differs from the customer's home country.
3. **Unusual hour:** the transaction occurs at night, between 00:00 and 05:59 in the customer's local time.
4. **Amount deviation:** the amount is 3 times or more the customer's typical (median) transaction amount.
5. **New merchant:** the merchant has never been used by the customer before.
6. **Credential changes:** a password, phone number or email change occurred in the preceding 48 hours.

## 3. Risk Thresholds

| Model risk band | Model probability | Required action |
|---|---|---|
| Low | below 0.30 | Clear; monitor if any ATO indicator is present |
| Medium | 0.30 to 0.69 | Step-up authentication before further spending |
| High | 0.70 or above | Block card and contact customer; escalate to compliance |

Control ATO-T1: a high-band transaction with a suspected account takeover pattern **must always be escalated to compliance**,
regardless of amount, because account takeover frequently precedes larger losses and money-mule activity.

## 4. Required Actions

1. **ATO-A1 (Contain):** block the card or the affected credential immediately for high-band cases.
2. **ATO-A2 (Contact):** contact the customer using contact details on file *before* the suspected change, never details
   supplied in the suspicious session (see NWB-FRD-007).
3. **ATO-A3 (Revoke):** revoke the new device enrolment and force a credential reset after the customer is verified.
4. **ATO-A4 (Review history):** review all transactions in the 72 hours before and after the first suspicious event.
5. **ATO-A5 (Escalate):** open a compliance escalation for high-band cases per NWB-FRD-006.

## 5. Investigator Checklist

- Confirm whether the device, country and hour are new for this customer by comparing with the prior history summary.
- Record which SHAP drivers supported the score (for example new device, foreign country, night hour).
- Cite this policy section in the investigation report.
- Do not clear an ATO case without documented customer confirmation or clear evidence of legitimate travel.

## 6. Exceptions

A customer who has pre-registered travel and confirms the new device through step-up authentication may be cleared by the
investigator. The reason must be written in the decision notes.

## 7. Record Keeping

All ATO investigations, decisions and analyst notes are retained in the audit log in line with NWB-FRD-009 (Investigator
Data Handling and Privacy).
