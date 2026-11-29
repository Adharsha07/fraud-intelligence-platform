# Amount Anomaly and Spending Spike Policy

- **Policy ID:** NWB-FRD-005
- **Version:** 1.3
- **Owner:** Fraud Operations, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-006 (Escalation and SAR), NWB-FRD-007 (Customer Contact and Step-Up Authentication)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and is not legal, regulatory or compliance advice.

## 1. Purpose and Scope

An amount anomaly is a transaction whose value is far outside the customer's normal spending, even when the device and
location look familiar. Amount spikes can indicate a compromised account used from a familiar-looking session, insider
misuse, or social-engineering scams in which the genuine customer is manipulated into paying.

## 2. Measures

- **Customer mean and standard deviation:** calculated from the customer's prior transactions only (never including the
  transaction under review).
- **Z-score:** (amount minus customer mean) divided by customer standard deviation. Not used when the customer has fewer
  than 3 prior transactions.
- **Median ratio:** amount divided by the customer's median prior amount.

## 3. Thresholds

1. **AA-T1 (Strong spike):** the amount is 8 times or more the customer's mean amount.
2. **AA-T2 (Statistical outlier):** z-score of 3.0 or above.
3. **AA-T3 (Median ratio):** median ratio of 10 or above.
4. **AA-T4 (Large value):** any single transaction of 10,000 or more, whatever the customer's history.

An amount anomaly on a known device and in the home location is still treated as suspicious. Familiar context lowers the
likelihood of account takeover but does not rule out scams.

## 4. Required Actions

| Risk band | Required action |
|---|---|
| Low (below 0.30) | Clear; monitor if AA-T1 or AA-T2 is present |
| Medium (0.30 to 0.69) | Step-up authentication and confirmation of the payment purpose |
| High (0.70 or above) | Block card and contact customer |

Control AA-C1: a high-band transaction of 10,000 or more must also be escalated to compliance under NWB-FRD-006.

Control AA-C2: when contacting the customer, ask open questions about the payment purpose. Scam victims may have been told
by the fraudster what to say.

## 5. Investigator Checklist

- Record the amount, the customer mean, the z-score and the median ratio.
- Check the SHAP drivers for amount z-score, amount log and median ratio.
- Look for recent large transactions or salary-like credits that might explain the spike.
- Cite this policy in the investigation report.

## 6. Legitimate Large Purchases

Large purchases such as travel bookings, electronics or rent deposits are common. An investigator may reject the
recommendation if the customer confirms the purchase through step-up authentication, and must record the confirmation
method in the decision notes.
