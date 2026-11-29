# Card Testing Detection and Response Policy

- **Policy ID:** NWB-FRD-002
- **Version:** 1.4
- **Owner:** Fraud Operations, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-004 (High-Risk Merchant Categories), NWB-FRD-007 (Customer Contact and Step-Up Authentication)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and is not legal, regulatory or compliance advice.

## 1. Purpose and Scope

Card testing (also called card enumeration or carding) is the use of stolen card numbers for many small authorisations to
check which cards are live before a larger fraudulent purchase. This policy covers e-commerce and digital-goods activity,
where card testing is most common.

## 2. Detection Indicators

1. **Burst of small transactions:** 5 or more transactions of under 5.00 (in the card currency) within 10 minutes.
2. **Small-transaction velocity:** 3 or more transactions under 5.00 within any 1-hour window.
3. **High transaction count:** more than 8 transactions within 1 hour on a card that normally makes fewer than 3 per day.
4. **New merchants:** most of the burst goes to merchants the customer has never used.
5. **Channel:** the burst is card-not-present (e-commerce) or digital goods.
6. **Follow-on purchase:** a larger transaction follows the burst within 30 minutes.

## 3. Risk Thresholds

| Condition | Treatment |
|---|---|
| Model probability below 0.30, no burst | Clear |
| Model probability below 0.30, burst indicator present | Monitor for 7 days |
| Model probability 0.30 to 0.69 | Step-up authentication on the next card-not-present transaction |
| Model probability 0.70 or above | Block card and contact customer |

Control CT-T1: if the follow-on purchase is 10,000 or more, the case must also be escalated to compliance (NWB-FRD-006).

## 4. Required Actions

1. **CT-A1 (Block):** for high-band cases, block the card and decline all pending card-not-present authorisations.
2. **CT-A2 (Reissue):** reissue the card with a new number after the customer confirms the small transactions are not theirs.
3. **CT-A3 (Merchant intelligence):** record the merchant IDs used in the burst so that merchant-side monitoring can
   identify compromised checkout pages.
4. **CT-A4 (Linked cards):** check whether other customers' cards were tested at the same merchants in the same window.
5. **CT-A5 (No partial clearing):** do not clear the small transactions while the larger follow-on transaction is under review.

## 5. Investigator Checklist

- Count the small transactions in the last hour and the last 24 hours from the history summary.
- Note whether the SHAP drivers include small-transaction count or 1-hour transaction count.
- Confirm the channel and merchant categories of the burst.
- Cite this policy and the customer-contact policy in the report.

## 6. Customer Impact

Card testing victims are usually unaware of the activity. Investigators should explain that small charges were attempted,
that a replacement card will be issued, and that the customer will not be liable for confirmed fraudulent charges.

## 7. Review Cadence

This policy is reviewed every six months, or sooner if the model monitoring report (NWB-FRD-010) shows a drop in recall for
the card testing pattern.
