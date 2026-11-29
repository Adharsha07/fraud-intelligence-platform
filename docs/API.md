# REST API Reference

Source of truth: `src/fraudintel/api/routes/*.py`, `src/fraudintel/api/schemas.py` and `src/fraudintel/domain/*.py`. The live OpenAPI schema is at `http://127.0.0.1:8000/openapi.json`, and Swagger UI is at `http://127.0.0.1:8000/docs` when the API is running (`make api`).

- **Base path:** `/api/v1`
- **Bind:** `127.0.0.1:8000` (localhost only, one uvicorn worker)
- **Auth:** header `X-API-Key: <FRAUDINTEL_API_KEY>` on **every endpoint except `GET /health`** (and the OpenAPI docs). Keys are compared in constant time.
- **Body limit:** 10 MiB per request, including chunked bodies (413 above that).
- **Content type:** JSON, except the report download (`text/markdown`).

## Error format

Every error body is `{"detail": "<message>", "code": "<code>"}`. A 409 for an already-active investigation also includes `investigation_id`. A 422 keeps FastAPI's list-shaped `detail`, adds `code: "validation_error"`, and strips echoed input values. 500 responses return a generic message, and the stack trace is only logged.

| Status | `code` | When |
|---|---|---|
| 401 | `missing_api_key` | `X-API-Key` header missing or blank |
| 403 | `invalid_api_key` | Wrong key |
| 404 | `not_found` | Unknown transaction, investigation or model version. Also returned for a report before the investigation is completed |
| 409 | `conflict` | An active investigation already exists for the transaction, the investigation is not awaiting approval, or a different decision was submitted during a finalisation retry |
| 413 | `payload_too_large` | Body over 10 MiB, or more than `ingest_max_records` (5000) records in one ingest request |
| 422 | `validation_error` | Invalid body, query or path parameter (ID regexes, enums, lengths, decision rules) |
| 503 | `model_not_trained` | No promoted model (scoring, metrics, starting an investigation) |
| 503 | `too_many_investigations` | 8 investigations already queued or running. Retry shortly |
| 503 | `finalize_failed` | The decision was recorded but report or audit finalisation failed. Resubmit the **same** decision to retry |
| 503 | `component_unavailable` | A backend component could not be loaded (for example a model file that fails to load) |
| 500 | `internal_error` / `storage_error` | Unexpected error (generic message) |

## ID formats

| ID | Pattern | Example |
|---|---|---|
| Transaction | `^TXN-[0-9]{8}$` | `TXN-00009388` |
| Investigation | `^INV-[0-9a-f]{12}$` | `INV-014784fbbce4` |
| Customer / merchant / device | `^CUST-[0-9]{6}$` / `^MER-[0-9]{5}$` / `^DEV-[0-9a-f]{8}$` | |
| Model version | `^v[0-9]{1,6}$` (query) | `v1` |

## Endpoints

| Method | Path | Auth | Success | Other status codes |
|---|---|---|---|---|
| GET | `/health` | none | 200 | |
| POST | `/transactions/ingest` | key | 200 | 401, 403, 413, 422, 503 |
| GET | `/transactions` | key | 200 | 401, 403, 422 |
| GET | `/transactions/{transaction_id}` | key | 200 | 401, 403, 404, 422 |
| POST | `/transactions/{transaction_id}/score` | key | 200 | 401, 403, 404, 422, 503 |
| POST | `/score` | key | 200 | 401, 403, 422, 503 |
| GET | `/model/metrics` | key | 200 | 401, 403, 404, 422, 503 |
| GET | `/model/versions` | key | 200 | 401, 403 |
| GET | `/policies` | key | 200 | 401, 403 |
| GET | `/policies/search` | key | 200 | 401, 403, 422 |
| POST | `/investigations` | key | **202** | 401, 403, 404, 409, 422, 503 |
| GET | `/investigations` | key | 200 | 401, 403, 422 |
| GET | `/investigations/{investigation_id}` | key | 200 | 401, 403, 404, 422 |
| POST | `/investigations/{investigation_id}/decision` | key | 200 | 401, 403, 404, 409, 422, 503 |
| GET | `/investigations/{investigation_id}/report` | key | 200 | 401, 403, 404, 422 |
| GET | `/audit` | key | 200 | 401, 403, 422 |

---

### GET /health

Liveness and component status. This endpoint is unauthenticated and never exposes secrets.

```json
{
  "status": "ok",
  "version": "<package version>",
  "model_version": "v1",
  "llm": {"provider": "template", "available": true},
  "embedder": {"name": "hashing-512", "available": true},
  "policy_index": {"chunks": 77, "embedder": "hashing-512"}
}
```

`model_version` is `null` until a model is trained. The `llm.provider` value shown here is illustrative (the live run reported `template`). With Ollama it names the Ollama model.

### POST /transactions/ingest

Validates raw records with the `Transaction` model and persists the valid ones. Duplicates (an existing `transaction_id`) are counted, not overwritten.

Request: `{"records": [ {<transaction>}, ... ]}`, with between 1 and 5000 records (`FRAUDINTEL_INGEST_MAX_RECORDS`).

Transaction fields: `transaction_id`, `customer_id`, `merchant_id`, `merchant_category` (`grocery`, `restaurant`, `fuel`, `retail`, `electronics`, `travel`, `utilities`, `digital_goods`, `gift_cards`, `crypto`, `gambling`, `money_transfer`), `amount` (greater than 0, at most 1,000,000, 2 decimal places), `currency` (a supported ISO-4217 code), `timestamp` (timezone-aware, not in the future), `channel` (`card_present`, `ecommerce`, `mobile_app`, `atm`, `transfer`), `device_id`, `country` (ISO-3166 alpha-2), `latitude`, `longitude`. `is_fraud` and `fraud_pattern` are optional, and no other fields are allowed.

Response:

```json
{"received": 2, "accepted": 1, "rejected": 1, "duplicates": 0,
 "errors": [{"row_index": 1, "transaction_id": "TXN-00000002", "errors": ["amount: amount must be > 0"]}]}
```

The error message text above is illustrative.

### GET /transactions

The flagged queue and transaction list, sorted by probability (highest first).

Query parameters: `flagged` (bool, optional), `risk_band` (`low` | `medium` | `high`, optional), `limit` (1–500, default 50), `offset` (≥ 0, default 0).

Response: `{"items": [TransactionSummary], "total": int, "limit": int, "offset": int}`. A `TransactionSummary` is the transaction **without labels** plus `probability`, `risk_band` and `flagged` (each `null` if the transaction is unscored).

### GET /transactions/{transaction_id}

Response: `{"transaction": TransactionOut, "score": ScoreResult | null, "history": HistorySummary, "investigations": [{investigation_id, status, updated_at}]}`.

`HistorySummary` contains `n_prior`, `last_30d_count`, `avg_amount`, `countries`, `devices` and `last_txn_at`, computed from strictly prior transactions.

### POST /transactions/{transaction_id}/score

Scores a stored transaction with the current model and **persists** the result. Returns a `ScoreResult`:

```json
{
  "transaction_id": "TXN-00006066",
  "probability": 0.99881,
  "risk_band": "high",
  "flagged": true,
  "model_version": "v1",
  "base_value": 0.0,
  "top_contributions": [
    {"feature": "is_new_device", "value": 1.0, "contribution": 1.23,
     "description": "Transaction from a device never seen for this customer"}
  ],
  "features": {"amount_log": 5.1, "...": 0.0},
  "scored_at": "2026-11-29T10:00:00Z"
}
```

Values are illustrative except `probability` and `risk_band`, which come from the QA live run. `top_contributions` has `FRAUDINTEL_SHAP_TOP_K` entries (5 by default, at least 3). Returns 503 `model_not_trained` if no model is promoted.

### POST /score

Scores an ad-hoc `Transaction` payload (same fields as ingest). Labels are ignored and the result is **not** persisted. The customer's stored history is used for features if the customer exists. Returns a `ScoreResult`.

### GET /model/metrics

Query parameter: `version` (optional, `vN`). Without it, the current version is used. Returns `ModelMetrics`: `model_version`, `backend` (`sklearn` | `xgboost`), `trained_at`, `n_train`, `n_test`, `fraud_rate_train`, `fraud_rate_test`, `roc_auc`, `pr_auc`, `threshold`, `precision`, `recall`, `f1`, `confusion_matrix`, `feature_importance` and `data_seed`. Returns 503 if no model is trained, and 404 for an unknown version.

### GET /model/versions

Response: `{"current": "v2" | null, "versions": [ModelMetrics]}`.

### GET /policies

Indexed policy documents: `{"documents": [{"source": "account_takeover_policy.md", "title": "...", "n_chunks": 8}]}`. The list is empty until you run `index-policies`.

### GET /policies/search

Query parameters: `q` (3–500 characters, required), `k` (1–10, default 4).

```json
{
  "query": "account takeover",
  "retrieval_mode": "vector",
  "results": [
    {"chunk_id": "...", "source": "account_takeover_policy.md", "title": "...", "section": "...",
     "text": "...", "score": 0.42, "retrieval_mode": "vector"}
  ]
}
```

`retrieval_mode` is `vector` when the query embedder matches the index, `lexical` (BM25) when it cannot be used, and `null` when there are no results (for example when the index is empty).

### POST /investigations

Starts the LangGraph investigation in a background task and returns **202** with the `Investigation` in status `running`. Poll `GET /investigations/{id}` for progress.

Request: `{"transaction_id": "TXN-00009388"}`

| Status | Meaning |
|---|---|
| 202 | Started |
| 404 | Transaction not found |
| 409 | An active (`running` or `awaiting_approval`) investigation already exists for this transaction. The body's `investigation_id` holds the existing one |
| 422 | Invalid `transaction_id` |
| 503 | `model_not_trained`, or `too_many_investigations` (8 already queued or running) |

At most 2 investigations execute at the same time. The others wait for a slot.

### GET /investigations

Query parameters: `status` (`running` | `awaiting_approval` | `completed` | `failed`, optional), `limit` (1–500, default 50), `offset`. Results are ordered by most recently updated. Response: `{"items": [Investigation], "total", "limit", "offset"}`.

### GET /investigations/{investigation_id}

Returns the `Investigation`:

| Field | Notes |
|---|---|
| `investigation_id`, `transaction_id`, `status` | `status` is one of `running`, `awaiting_approval`, `completed`, `failed` |
| `score` | `ScoreResult` with SHAP contributions |
| `history_summary` | Customer history facts |
| `evidence` | List of `Evidence` (`chunk_id`, `source`, `title`, `section`, `text`, `score`, `retrieval_mode`), at most 6 |
| `narrative`, `narrative_source` | `llm` or `template`. The narrative is advisory |
| `recommendation` | `{action, rationale, suspected_patterns, cited_chunk_ids}`. The action is chosen by deterministic rules |
| `decision` | `null` until an analyst decides |
| `final_action` | `null` until completed |
| `report_path`, `error`, `created_at`, `updated_at` | `error` is set on failure, or on a failed finalisation that can be retried |

### POST /investigations/{investigation_id}/decision

Records the analyst decision, resumes the graph, writes the report and audit rows, and returns the `completed` investigation.

Request:

```json
{"decision": "approve", "analyst": "analyst.one", "notes": "Matches ATO policy", "final_action": null}
```

| Field | Rules |
|---|---|
| `decision` | `approve` (final action is the recommended action), `reject` (final action is `clear`), `override` (final action is `final_action`) |
| `analyst` | 1–64 characters, `^[A-Za-z0-9 ._@-]+$` |
| `notes` | Up to 2000 characters. **Required (at least 5 characters) for `reject`** |
| `final_action` | **Required for `override`** and must be omitted otherwise. One of `clear`, `monitor`, `step_up_auth`, `block_card_and_contact_customer`, `escalate_to_compliance` |

| Status | Meaning |
|---|---|
| 200 | Completed (`final_action` and `report_path` set) |
| 404 | Investigation not found |
| 409 | Not awaiting approval (for example already decided, running or failed), or a different decision than one already recorded |
| 422 | Rule violation (see the table above) |
| 503 `finalize_failed` | Finalisation failed. The investigation stays `awaiting_approval` with the decision attached. Resubmit the same decision to retry |

### GET /investigations/{investigation_id}/report

Returns the Markdown report (`text/markdown; charset=utf-8`) with `Content-Disposition: attachment; filename="<id>.md"`. Add `?inline=true` for an inline disposition. Returns 404 until the investigation is `completed`.

Report sections: Decision, Transaction, Model Score and SHAP Drivers, Customer History, Recommendation, Risk Narrative, Policy Evidence (with chunk IDs and sources).

### GET /audit

Query parameters: `investigation_id` (optional), `limit` (1–1000, default 200). Response: `{"items": [{"id", "investigation_id", "transaction_id", "event", "actor", "details", "created_at"}]}`. Entries are in chronological order. Events: `investigation_started`, `awaiting_approval`, `decision_recorded`, `report_generated`, `investigation_failed`. The audit log is append-only.

## Example: missing and wrong key

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/api/v1/transactions                         # 401
curl -s -o /dev/null -w "%{http_code}\n" -H "X-API-Key: wrong" http://127.0.0.1:8000/api/v1/transactions   # 403
```
