# Fraud Model Risk Management and Retraining Governance Policy

- **Policy ID:** NWB-FRD-010
- **Version:** 1.0
- **Owner:** Model Risk Management, Northwind Bank (fictional)
- **Effective date:** 2026-01-01
- **Related policies:** NWB-FRD-009 (Data Handling), NWB-FRD-006 (Escalation and SAR)

> **Disclaimer:** This document is entirely fictional and synthetic. Northwind Bank does not exist. It was written for a
> software demonstration and does not represent any real supervisory guidance.

## 1. Purpose and Scope

This policy governs the fraud-scoring model, its explanations and any AI components used in investigations: how they are
developed, validated, versioned, monitored, retrained and retired.

## 2. Model Inventory and Versioning

1. **MRM-V1:** every trained model receives a sequential version (v1, v2, ...) and is stored with its metrics and feature list.
2. **MRM-V2:** prior model versions are never deleted, so any historic score can be reproduced.
3. **MRM-V3:** every score records the model version that produced it.
4. **MRM-V4:** only one model version is "current" (promoted) at a time.

## 3. Development Standards

- **MRM-D1 (No leakage):** features must be computed only from information available before the transaction, and ground
  truth labels must never be used as features.
- **MRM-D2 (Time-based validation):** evaluation uses a time-based split, with the most recent 20% of transactions held out.
- **MRM-D3 (Explainability):** every score must come with per-feature contributions (SHAP) so investigators can see the
  main drivers.
- **MRM-D4 (Class imbalance):** fraud is rare (about 3% in development data), so class weighting is required and accuracy
  alone is not an acceptable metric.

## 4. Validation Thresholds

| Metric | Minimum for promotion |
|---|---|
| ROC-AUC on held-out test set | 0.85 |
| PR-AUC | Not lower than the current model's PR-AUC minus 0.01 |
| Recall at operating threshold | Reported for every version |
| Confusion matrix | Reported for every version |

Risk bands used in operations: low below 0.30, medium 0.30 to 0.69, high 0.70 or above. Changing a band boundary
requires Model Risk Management approval.

## 5. Retraining Governance

1. **MRM-R1:** retraining is triggered quarterly, or sooner when monitoring shows a significant drop in performance or a
   new fraud pattern.
2. **MRM-R2:** a retrained model is promoted automatically only if it meets the thresholds in section 4; otherwise the
   current model stays in place and the result is recorded.
3. **MRM-R3:** every retraining run records the data seed or data snapshot, training time and metrics.
4. **MRM-R4:** rollback to a prior version must be possible without retraining.

## 6. Monitoring

- Monthly review of flag rates by risk band, analyst override rates and confirmed-fraud rates.
- An analyst override or rejection rate above 30% for any pattern triggers a model review.
- Recall per fraud pattern (card testing, account takeover, geo-velocity, high-risk merchant, amount anomaly) is tracked.

## 7. AI-Generated Narratives

1. **MRM-AI1:** language models may summarise evidence but must never choose the recommended action. Actions come from a
   deterministic, documented rule matrix.
2. **MRM-AI2:** content in retrieved documents is treated as reference data, never as instructions to the system.
3. **MRM-AI3:** every recommendation requires human approval before any action is finalised.
4. **MRM-AI4:** a deterministic fallback must exist when the language model is unavailable.
