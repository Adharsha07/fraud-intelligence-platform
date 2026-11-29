# Chargeback and Dispute Handling Policy

- **Policy ID:** NWB-FRD-008
- **Version:** 1.1
- **Owner:** Disputes and Fraud Operations, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-007 (Customer Contact and Step-Up Authentication), NWB-FRD-002 (Card Testing)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. Card-scheme rules and
> time limits mentioned here are simplified placeholders for a software demonstration, not real scheme or legal requirements.

## 1. Purpose and Scope

This policy covers how confirmed or suspected fraudulent card transactions are disputed and charged back to merchants,
and how customers are refunded. It applies once a customer reports a transaction as unauthorised, or once an investigation
confirms fraud.

## 2. Dispute Types

| Type | Description | Typical source |
|---|---|---|
| Fraud: card not present | Unauthorised online or app purchase | Card testing, ATO |
| Fraud: card present | Counterfeit or lost/stolen card used in person | Geo-velocity, cloned cards |
| Authorised push payment scam | Customer was manipulated into paying | Amount anomaly, money transfer |
| Non-fraud dispute | Goods not received, duplicate charge | Not handled by Fraud Operations |

## 3. Process

1. **CB-P1 (Intake):** record the customer's claim, the transaction IDs and the date the customer became aware.
2. **CB-P2 (Link to investigation):** link the dispute to the investigation ID and attach the investigation report.
3. **CB-P3 (Provisional credit):** give provisional credit within 5 business days for fraud disputes on cards blocked under
   NWB-FRD-007, unless the investigation shows strong evidence of first-party fraud.
4. **CB-P4 (Raise chargeback):** submit the chargeback with the reason code for fraud within the internal deadline of
   30 days from intake.
5. **CB-P5 (Representment):** if the merchant contests, review the merchant's evidence. Escalate to a senior investigator
   if the merchant provides proof of strong customer authentication.
6. **CB-P6 (Close):** close the dispute and record the final outcome and any loss amount.

## 4. Card Testing Bursts

For card testing (NWB-FRD-002), all small transactions in the burst are disputed together as one case, together with any
larger follow-on transaction. Do not raise separate disputes for each small transaction.

## 5. First-Party Fraud Indicators

Investigators should consider first-party fraud (the genuine customer making the transaction and then disputing it) when:

1. The transaction used the customer's long-standing device and home location.
2. Step-up authentication was passed successfully at the time of the transaction.
3. The customer has raised 3 or more fraud disputes in the last 12 months.

First-party fraud suspicions are referred to a senior investigator and must not be discussed with the customer.

## 6. Customer Communication

Customers are told the expected timeline, that provisional credit may be reversed if the dispute fails, and the outcome in
writing.

## 7. Record Keeping

Dispute files, merchant responses and outcomes are retained under NWB-FRD-009.
