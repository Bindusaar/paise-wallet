import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path

import wallet


class WalletTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "test.sqlite3"
        self.start()
        self.addCleanup(self.stop)
        self.a = self.account()
        self.b = self.account()
        self.assertEqual(self.deposit(self.a, 100)[0], 200)

    def start(self):
        self.api = wallet.server(self.database, port=0)
        self.thread = threading.Thread(target=self.api.serve_forever, args=(0.01,))
        self.thread.start()

    def stop(self):
        self.api.shutdown()
        self.thread.join()
        self.api.server_close()

    def request(self, path, data=None, key=None):
        client = HTTPConnection(*self.api.server_address, timeout=15)
        try:
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Idempotency-Key"] = key
            if data is None:
                client.request("GET", path)
            else:
                client.request("POST", path, json.dumps(data), headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def account(self):
        status, body = self.request("/accounts", {})
        self.assertEqual(status, 201)
        return body["id"]

    def deposit(self, account, amount):
        return self.request(f"/accounts/{account}/deposits", {"amount_paise": amount})

    def transfer(self, amount, key=None):
        return self.request("/transfers", {"from": self.a, "to": self.b, "amount_paise": amount}, key)

    def balances(self):
        return tuple(self.request(f"/accounts/{a}/balance")[1]["balance_paise"]
                     for a in (self.a, self.b))

    def test_transfer(self):
        self.assertEqual(self.transfer(35)[0], 200)
        self.assertEqual(self.balances(), (65, 35))

    def test_overdraft(self):
        self.assertEqual(self.transfer(101), (409, {"error": "insufficient funds"}))
        self.assertEqual(self.balances(), (100, 0))

    def test_failed_credit_rolls_back_debit(self):
        self.assertEqual(self.deposit(self.b, wallet.MAX_PAISE)[0], 200)
        self.assertEqual(self.transfer(1)[0], 409)
        self.assertEqual(self.balances(), (100, wallet.MAX_PAISE))

    def test_invalid_amounts(self):
        for amount in [True, 0, -1, 1.5, "5", 2**63]:
            self.assertEqual(self.transfer(amount)[0], 400)
        self.assertEqual(self.balances(), (100, 0))

    def test_retry_after_restart(self):
        first = self.transfer(40, "order-1")
        self.assertEqual(first[0], 200)
        self.stop()
        self.start()
        self.assertEqual(self.transfer(40, "order-1"), first)
        self.assertEqual(self.transfer(41, "order-1")[0], 409)
        self.assertEqual(self.balances(), (60, 40))

    def test_concurrent_transfers(self):
        ready = threading.Barrier(5)

        def send(_):
            ready.wait(timeout=5)
            return self.transfer(25)[0]

        with ThreadPoolExecutor(5) as pool:
            self.assertEqual(sorted(pool.map(send, range(5))), [200]*4 + [409])
        self.assertEqual(self.balances(), (0, 100))
