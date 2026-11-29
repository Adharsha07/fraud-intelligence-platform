# High-Risk Merchant Category Policy

- **Policy ID:** NWB-FRD-004
- **Version:** 3.0
- **Owner:** Fraud Operations and Financial Crime Compliance, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-006 (Escalation and SAR), NWB-FRD-005 (Amount Anomaly)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and is not legal, regulatory or compliance advice.

## 1. Purpose and Scope

Some merchant categories carry a higher risk of fraud and of converting stolen funds into hard-to-trace value. This policy
sets the extra controls that apply to transactions with these merchants.

## 2. High-Risk Categories

| Category | Indicative category risk score | Main concern |
|---|---|---|
| Crypto exchanges and on-ramps | 0.80 | Irreversible transfer of value |
| Gambling | 0.70 | Cash-out of stolen funds |
| Gift cards | 0.75 | Resale of stolen value |
| Money transfer services | 0.70 | Mule accounts, irreversible transfers |
| Digital goods | 0.55 | Instant delivery, resale |

Lower-risk examples for comparison: grocery (0.05), utilities (0.05), fuel (0.10), restaurants (0.10).
The category risk score is a fixed prior set by policy. It is not learned from fraud labels.

## 3. Detection Indicators

1. **HRM-T1 (Amount multiple):** the amount at a high-risk merchant is more than 5 times the customer's typical amount.
2. **HRM-T2 (First use):** the customer has never transacted with this merchant category before.
3. **HRM-T3 (Combined signals):** the transaction also shows a new device, foreign country or night hour.
4. **HRM-T4 (Structuring):** several high-risk transactions just below 10,000 within 7 days.

## 4. Required Actions

| Risk band | Required action |
|---|---|
| Low (below 0.30) | Clear; monitor if this is the customer's first use of the category |
| Medium (0.30 to 0.69) | Step-up authentication before the transaction is honoured |
| High (0.70 or above) | Block card and contact customer, **and escalate to compliance** |

Control HRM-C1: every high-band transaction with a suspected high-risk merchant pattern must be escalated to compliance,
regardless of amount, because value sent to these merchants is usually irrecoverable.

Control HRM-C2: indicators of structuring (HRM-T4) must be escalated under NWB-FRD-006 even if each single transaction is
below the reporting threshold.

## 5. Investigator Checklist

- Record the merchant category and its category risk score.
- Compare the amount with the customer's mean and median from the history summary.
- Check for other high-risk category transactions in the last 30 days.
- Cite this policy and the escalation policy in the report.

## 6. Customer Communication

Investigators must not describe the merchant as criminal to the customer. Use neutral language such as "an unusual
payment to a merchant type you have not used before".
