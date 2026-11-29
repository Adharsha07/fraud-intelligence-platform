# Investigator Data Handling and Privacy Policy

- **Policy ID:** NWB-FRD-009
- **Version:** 2.2
- **Owner:** Data Protection Office and Fraud Operations, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-006 (Escalation and SAR), NWB-FRD-010 (Model Risk Management)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and is not legal advice or a statement of any real data-protection law.

## 1. Purpose and Scope

Fraud investigations use sensitive customer data: transaction history, device identifiers, locations and contact details.
This policy sets the minimum rules for collecting, viewing, storing, sharing and deleting that data during investigations,
including data processed by analytics and AI tools.

## 2. Principles

1. **DH-1 (Purpose limitation):** customer data may be used only to detect, investigate and prevent fraud.
2. **DH-2 (Data minimisation):** view and export only the fields needed for the case.
3. **DH-3 (Need to know):** access is limited to the assigned investigator, their supervisor and compliance.
4. **DH-4 (Accuracy):** decisions must be based on verified facts. Model scores and AI narratives are aids, not facts.

## 3. Access Controls

- **DH-A1:** investigation tools require an authenticated session. Shared credentials must not be used outside a local demo.
- **DH-A2:** every decision records the analyst's name and timestamp in an append-only audit log.
- **DH-A3:** audit log entries must never be edited or deleted.
- **DH-A4:** access to escalated cases is restricted further (NWB-FRD-006).

## 4. Handling Rules

1. **DH-H1:** do not copy customer data into personal email, chat tools, personal devices or public AI services.
2. **DH-H2:** AI models used in investigations must run inside the bank's controlled environment. Customer data must not
   be sent to external AI services without an approved data-processing agreement.
3. **DH-H3:** never log secrets, API keys, full card numbers or authentication codes.
4. **DH-H4:** reports shared outside the case team must mask card numbers (last 4 digits only) and remove contact details.
5. **DH-H5:** printed material is not permitted for investigations.

## 5. Training and Test Data

- **DH-T1:** model training, testing and software demonstrations should use synthetic or properly anonymised data.
- **DH-T2:** fraud labels (ground truth) are for model training and evaluation only and must not be shown to customers.

## 6. Retention

| Record | Retention period |
|---|---|
| Investigation reports and decisions | 7 years after case closure |
| Audit log entries | 7 years |
| Escalation and SAR-related records | As set by compliance for the applicable jurisdiction |
| Temporary exports and working files | Deleted within 30 days |

## 7. Incidents

Suspected data leaks, unauthorised access or misuse of investigation data must be reported to the Data Protection Office
within 24 hours of discovery.

## 8. Customer Rights Requests

Requests from customers to access their data are routed to the Data Protection Office. Investigators must not disclose
investigation details directly, particularly for escalated cases.
