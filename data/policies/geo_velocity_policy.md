# Geo-Velocity and Impossible Travel Policy

- **Policy ID:** NWB-FRD-003
- **Version:** 1.2
- **Owner:** Fraud Operations, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-001 (Account Takeover), NWB-FRD-007 (Customer Contact and Step-Up Authentication)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and is not legal, regulatory or compliance advice.

## 1. Purpose and Scope

Geo-velocity (impossible travel) occurs when two transactions on the same customer account take place so far apart, so
quickly, that the customer could not physically have travelled between them. It usually means the card or credentials
are being used in two places at once, for example a cloned card or a compromised online account.

## 2. Definitions

- **Distance from last transaction:** great-circle (haversine) distance in kilometres between the current and the previous
  transaction location.
- **Implied speed:** distance divided by the elapsed time in hours (with a minimum elapsed time of one minute).
- **Distance from home:** distance between the transaction and the customer's most common prior location.

## 3. Detection Indicators and Thresholds

1. **GV-T1 (Impossible travel):** implied speed above 900 km/h, which is faster than a commercial flight including airport time.
2. **GV-T2 (Long-distance jump):** more than 2,000 km from the previous transaction within 1 to 3 hours.
3. **GV-T3 (Foreign jump):** the jump also crosses into a country different from the customer's home country.
4. **GV-T4 (Card-present conflict):** two card-present transactions in different cities within 3 hours.

A single GV-T1 or GV-T2 indicator with a model probability of 0.30 or above is sufficient to open an investigation.

## 4. Required Actions by Risk Band

| Risk band | Required action |
|---|---|
| Low (below 0.30) | Monitor; check whether travel was pre-registered |
| Medium (0.30 to 0.69) | Step-up authentication through the mobile app or a one-time passcode |
| High (0.70 or above) | Block card and contact customer |

Control GV-A1: if a high-band geo-velocity case also shows account takeover indicators (new device, night hour), handle it
under NWB-FRD-001 and escalate to compliance.

## 5. Legitimate Explanations

Investigators must consider legitimate reasons before confirming fraud:

1. Online merchants whose registered location differs from the customer's location.
2. Pre-registered travel notified through the mobile app.
3. Inaccurate geolocation for ATM networks or mobile carriers.
4. Shared family cards used by two cardholders in different places.

If a legitimate explanation is confirmed, the investigator may reject the recommendation and must record the reason in the
decision notes (at least a short sentence).

## 6. Investigator Checklist

- Compare the current location with the previous transaction and with the home location.
- Record the implied speed and the time gap in the report.
- Check whether the SHAP drivers include geo speed or distance from last transaction.
- Cite this policy in the investigation report.
