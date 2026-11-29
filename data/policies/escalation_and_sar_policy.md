# Escalation and Suspicious Activity Reporting (SAR) Policy

- **Policy ID:** NWB-FRD-006
- **Version:** 2.0
- **Owner:** Financial Crime Compliance, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-001 (Account Takeover), NWB-FRD-004 (High-Risk Merchant Categories), NWB-FRD-009 (Data Handling)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It describes a generic
> internal process for a software demonstration. It is not legal advice and does not describe the requirements of any real
> jurisdiction or regulator.

## 1. Purpose and Scope

This policy defines when a fraud investigation must be escalated from Fraud Operations to Financial Crime Compliance, and
how compliance decides whether to prepare a suspicious activity report (SAR) for the relevant authority.

## 2. Mandatory Escalation Triggers

A case must be escalated to compliance (action: escalate to compliance) when the model risk band is **high** (probability
0.70 or above) **and** at least one of the following applies:

1. **ESC-T1 (Amount):** the transaction amount is 10,000 or more (the internal SAR review threshold).
2. **ESC-T2 (High-risk merchant):** the suspected pattern is a high-risk merchant category (crypto, gambling, gift cards,
   money transfer), see NWB-FRD-004.
3. **ESC-T3 (Account takeover):** the suspected pattern is account takeover, see NWB-FRD-001.

Discretionary escalation: an investigator may escalate any case where they suspect money laundering, mule activity,
structuring or insider involvement, even when no mandatory trigger applies.

## 3. Escalation Procedure

1. **ESC-P1:** the investigator completes the investigation report, including transaction facts, model score, SHAP drivers,
   cited policy evidence and the recommended action.
2. **ESC-P2:** the investigator records the decision in the case system. Escalations are never sent by email or chat.
3. **ESC-P3:** compliance acknowledges the escalation within 1 business day.
4. **ESC-P4:** compliance completes its review within 10 business days and records whether a SAR is filed.
5. **ESC-P5:** the card or account remains blocked while the escalation is open, unless compliance instructs otherwise.

## 4. SAR Decision (Compliance Only)

- Only compliance staff decide whether a SAR is filed. Fraud investigators recommend; they do not file.
- The SAR decision, the reasoning and the reviewer name are recorded in the audit trail.
- Filing deadlines and formats depend on the applicable jurisdiction and are set by the compliance team, not by this policy.

## 5. Confidentiality (No Tipping Off)

1. **ESC-C1:** never tell the customer, or anyone outside the case team, that an escalation or SAR is being considered.
2. **ESC-C2:** customer contact scripts for escalated cases must refer only to "a security review of your account".
3. **ESC-C3:** access to escalated case records is restricted to the case team and compliance (NWB-FRD-009).

## 6. Human Approval Requirement

Automated tools, including the model and any AI-generated narrative, may **recommend** escalation but may never finalise
it. Every escalation requires an explicit analyst decision (approve, reject with notes, or override) recorded in the audit
log. AI-generated text is an aid to the investigator, not evidence in itself.

## 7. Record Retention

Escalation records, reports and decisions are kept for the retention period defined in NWB-FRD-009.
