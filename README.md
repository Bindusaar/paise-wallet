# Paise wallet

Run `python3 wallet.py` with Python 3.12 from this directory. No packages needed.
Run `python3 -m unittest -v` for the HTTP tests, which use temporary databases.

The service listens on 127.0.0.1:8000. This local exercise has no authentication.
Anyone with access can deposit or move funds.

## Try a transfer

Run this in another terminal. Amounts are integer paise, so 1250 means ₹12.50.

```sh
url=http://127.0.0.1:8000
account() {
  curl -sS -X POST "$url/accounts" | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])'
}
a=$(account)
b=$(account)
curl -sS "$url/accounts/$a/deposits" -H 'Content-Type: application/json' -d '{"amount_paise":1250}'
curl -sS "$url/transfers" -H 'Content-Type: application/json' -H "Idempotency-Key: payment-$a" \
  -d "{\"from\":\"$a\",\"to\":\"$b\",\"amount_paise\":250}"
curl -sS "$url/accounts/$a/balance"
curl -sS "$url/accounts/$b/balance"
```

Expect 1000 and 250 paise. Repeat the same transfer command to replay its response without moving money twice.

Account creation returns 201 and a zero balance. Deposits and balance reads return 200 with
`id` and `balance_paise`. Transfers return 200 with the accepted transfer details.
Errors include an `error` string. Invalid input returns 400, missing accounts return 404,
and insufficient funds or a balance above 2⁶³ − 1 returns 409.

## Correctness and limits

Each request opens its own connection to `wallet.sqlite3` in the working directory.
SQLite's BEGIN IMMEDIATE serializes writers before they read funds. If the credit fails,
the debit rolls back. The concurrency test races five 25-paise transfers against 100 paise
and checks both the four successes and the exact final balances.

All POSTs accept an optional Idempotency-Key of 1–128 visible ASCII characters without spaces.
Keys are global. A successful write stores the path, parsed JSON and response in the same
transaction. Different input with a used key returns 409. Failed attempts leave the key free.
Receipts persist indefinitely, and writes queue behind each other.

## What I'd change

I'd record immutable debit and credit entries with a shared transfer ID. That would let
an operator reconstruct a balance and investigate a disputed payment even when the caller
omitted an idempotency key.
