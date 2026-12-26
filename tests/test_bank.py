#!/usr/bin/env python3
"""Integration tests for the banking server and client (standard library only).

Usage: python3 tests/test_bank.py [server_binary] [client_binary]

Every test starts a fresh server on a free port inside its own temporary
directory, so the project's data/ folder is never touched. After each test the
server must stop cleanly on SIGINT and print nothing to stderr, which also
makes AddressSanitizer / ThreadSanitizer reports fail the test.
"""
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

SERVER = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "server")
CLIENT = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else "client")
SHUTDOWN_ROUNDS = 25


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Conn:
    """One protocol connection."""

    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=15)
        self.file = self.sock.makefile("rb")

    def ask(self, request):
        self.sock.sendall(request.encode() + b"\n")
        return self.read_reply()

    def read_reply(self):
        lines = []
        while True:
            line = self.file.readline()
            if not line:
                raise EOFError("server closed the connection")
            line = line.decode().rstrip("\n")
            if line == "END":
                return lines
            lines.append(line)

    def close(self):
        self.file.close()
        self.sock.close()


class ServerCase(unittest.TestCase):
    server_args = ()

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bank-test-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.conns = []
        self.server = None
        self.start()

    def tearDown(self):
        for c in self.conns:
            c.close()
        if self.server:
            self.stop()

    def start(self):
        started = self.starts_logged()
        self.port = free_port()
        self.err = open(self.path("stderr"), "w+")
        self.server = subprocess.Popen(
            [SERVER, str(self.port), *self.server_args], cwd=self.dir,
            stdout=subprocess.DEVNULL, stderr=self.err)
        for _ in range(200):
            if self.starts_logged() > started:     # logged once the port is open
                return
            if self.server.poll() is not None:
                break
            time.sleep(0.05)
        self.server.kill()
        self.server.wait()
        self.fail("server did not start")

    def starts_logged(self):
        if not os.path.exists(self.path("data/server.log")):
            return 0
        return self.read("server.log").count("Server started")

    def stop(self, sig=signal.SIGINT):
        server, self.server = self.server, None
        server.send_signal(sig)
        try:
            code = server.wait(30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
            self.fail("server did not stop")
        self.err.seek(0)
        errors = self.err.read()
        self.err.close()
        self.assertEqual(errors, "")
        self.assertEqual(code, 0)

    def path(self, name):
        return os.path.join(self.dir, name)

    def read(self, name):
        with open(self.path("data/" + name)) as f:
            return f.read()

    def connect(self):
        c = Conn(self.port)
        self.conns.append(c)
        return c

    def login(self, user, password):
        c = self.connect()
        self.assertOK(c.ask(f"LOGIN|{user}|{password}"))
        return c

    def assertOK(self, reply):
        self.assertTrue(reply[0].startswith("OK"), reply)

    def assertERR(self, reply, text=""):
        self.assertTrue(reply[0].startswith("ERR"), reply)
        self.assertIn(text, reply[0])

    def balance(self, conn):
        return conn.ask("BALANCE")[1]

    def accounts(self):
        """Parses accounts.txt strictly: {acc_no: balance_in_paise}."""
        raw = self.read("accounts.txt")
        self.assertEqual(len(raw) % 64, 0, raw)
        result = {}
        for i in range(len(raw) // 64):
            f = [x.strip() for x in raw[i * 64:(i + 1) * 64].split("|")]
            self.assertEqual(int(f[0]), 1001 + i, raw)
            result[int(f[0])] = int(f[3])
        return result

    def break_history(self):
        """Makes transactions.txt impossible to open (works for root too)."""
        os.rename(self.path("data/transactions.txt"), self.path("saved"))
        os.mkdir(self.path("data/transactions.txt"))

    def repair_history(self):
        os.rmdir(self.path("data/transactions.txt"))
        os.rename(self.path("saved"), self.path("data/transactions.txt"))


class AuthTests(ServerCase):
    def test_login_and_sessions(self):
        c = self.connect()
        self.assertERR(c.ask("BALANCE"), "Please login first")
        self.assertERR(c.ask("LOGIN|alice|wrong"), "Invalid username or password")
        self.assertERR(c.ask("LOGIN|nobody|alice123"), "Invalid username or password")
        self.assertERR(c.ask("LOGIN|alice|alice123|ADMIN"), "not registered")
        self.assertEqual(c.ask("LOGIN|alice|alice123")[0], "OK CUSTOMER")
        self.assertERR(self.connect().ask("LOGIN|alice|alice123"), "already logged in")
        self.assertOK(c.ask("LOGOUT"))
        self.login("alice", "alice123")

    def test_session_freed_on_disconnect(self):
        self.login("alice", "alice123").close()
        time.sleep(0.5)
        self.login("alice", "alice123")

    def test_roles_are_enforced(self):
        allowed = {
            "alice": ("alice123", {"BALANCE"}),
            "emp1": ("emp123", {"LIST_ACCOUNTS", "MY_LOANS"}),
            "manager": ("manager123", {"LIST_ACCOUNTS", "ALL_LOANS", "VIEW_FEEDBACK"}),
            "admin": ("admin123", {"LIST_USERS"}),
        }
        every = set().union(*(cmds for _, cmds in allowed.values()))
        for user, (password, cmds) in allowed.items():
            c = self.login(user, password)
            for cmd in every:
                with self.subTest(user=user, cmd=cmd):
                    if cmd in cmds:
                        self.assertOK(c.ask(cmd))
                    else:
                        self.assertERR(c.ask(cmd), "Permission denied")

    def test_role_change_applies_to_open_session(self):
        emp, admin = self.login("emp1", "emp123"), self.login("admin", "admin123")
        self.assertOK(admin.ask("SET_ROLE|emp1|MANAGER"))
        self.assertERR(emp.ask("MY_LOANS"), "Permission denied")
        self.assertOK(emp.ask("ALL_LOANS"))
        self.assertERR(admin.ask("SET_ROLE|alice|MANAGER"), "Only EMPLOYEE/MANAGER")

    def test_change_password(self):
        c = self.login("alice", "alice123")
        self.assertERR(c.ask("PASSWD|wrong|newpass1"), "incorrect")
        self.assertERR(c.ask("PASSWD|alice123|abc"), "4-30")
        self.assertOK(c.ask("PASSWD|alice123|newpass1"))
        c.ask("LOGOUT")
        self.assertERR(c.ask("LOGIN|alice|alice123"))
        self.assertOK(c.ask("LOGIN|alice|newpass1"))

    def test_files_are_private_and_hold_no_plain_passwords(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.path("data")).st_mode), 0o700)
        for name in os.listdir(self.path("data")):
            mode = stat.S_IMODE(os.stat(self.path("data/" + name)).st_mode)
            self.assertEqual(mode, 0o600, name)
        users = self.read("users.txt")
        self.assertNotIn("alice123", users)
        self.assertEqual(users.count("|$6$"), 6)


class MoneyTests(ServerCase):
    def test_deposit_withdraw_transfer(self):
        a, b = self.login("alice", "alice123"), self.login("bob", "bob123")
        self.assertOK(a.ask("DEPOSIT|100.5"))
        self.assertOK(a.ask("WITHDRAW|0.25"))
        self.assertOK(a.ask("TRANSFER|1002|1000"))
        self.assertEqual(self.balance(a), "Balance: Rs 4100.25")
        self.assertEqual(self.balance(b), "Balance: Rs 4000.00")
        history = "\n".join(a.ask("HISTORY"))
        for word in ("OPENING", "DEPOSIT", "WITHDRAW", "TRANSFER_OUT", "To acc 1002"):
            self.assertIn(word, history)
        self.assertIn("From acc 1001", "\n".join(b.ask("HISTORY")))

    def test_invalid_requests_change_nothing(self):
        a = self.login("alice", "alice123")
        for req in ("DEPOSIT|0", "DEPOSIT|-5", "DEPOSIT|1.234", "DEPOSIT|1e3", "DEPOSIT|",
                    "DEPOSIT|10000000.01", "DEPOSIT|99999999999999999999", "DEPOSIT|1|2",
                    "WITHDRAW|5000.01", "TRANSFER|1001|5", "TRANSFER|1999|5",
                    "TRANSFER|1000|5", "TRANSFER|1002|5000.01", "NOSUCH", ""):
            with self.subTest(req=req):
                self.assertERR(a.ask(req))
        self.assertEqual(self.accounts(), {1001: 500000, 1002: 300000})

    def test_opposite_transfers_do_not_deadlock_or_lose_money(self):
        failed = []

        def run(conn, to):
            for _ in range(40):
                if not conn.ask(f"TRANSFER|{to}|1")[0].startswith("OK"):
                    failed.append(to)

        a, b = self.login("alice", "alice123"), self.login("bob", "bob123")
        threads = [threading.Thread(target=run, args=args) for args in ((a, 1002), (b, 1001))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
            self.assertFalse(t.is_alive(), "deadlock")
        self.assertEqual(failed, [])
        self.assertEqual(self.accounts(), {1001: 500000, 1002: 300000})
        self.assertEqual(self.read("transactions.txt").count("TRANSFER_"), 160)

    def test_failed_history_write_restores_balances(self):
        a = self.login("alice", "alice123")
        self.break_history()
        for req in ("DEPOSIT|10", "WITHDRAW|10", "TRANSFER|1002|10"):
            self.assertERR(a.ask(req), "Could not record transaction")
        self.repair_history()
        self.assertEqual(self.accounts(), {1001: 500000, 1002: 300000})
        self.assertOK(a.ask("DEPOSIT|10"))


class StaffTests(ServerCase):
    def test_customer_lifecycle(self):
        emp, mgr = self.login("emp1", "emp123"), self.login("manager", "manager123")
        self.assertOK(emp.ask("ADD_CUSTOMER|carol|carol123|Carol Test|9000000007|SAVINGS"))
        self.assertERR(emp.ask("ADD_CUSTOMER|carol|carol123|Carol Test|9000000007|SAVINGS"),
                       "already exists")
        self.assertERR(emp.ask("ADD_CUSTOMER|x|carol123|Carol|9000000007|SAVINGS"), "Invalid input")
        self.assertERR(emp.ask("OPEN_ACCOUNT|carol|CURRENT"), "already has an open account")
        c = self.login("carol", "carol123")
        self.assertOK(c.ask("DEPOSIT|10"))
        self.assertERR(emp.ask("CLOSE_ACCOUNT|1003"), "Balance must be zero")
        self.assertOK(mgr.ask("SET_STATUS|1003|INACTIVE"))
        self.assertERR(c.ask("WITHDRAW|10"), "not active")
        c.ask("LOGOUT")
        self.assertERR(c.ask("LOGIN|carol|carol123"), "deactivated")
        self.assertOK(mgr.ask("SET_STATUS|1003|ACTIVE"))
        self.assertOK(c.ask("LOGIN|carol|carol123"))
        self.assertOK(c.ask("WITHDRAW|10"))
        self.assertOK(emp.ask("CLOSE_ACCOUNT|1003"))
        self.assertERR(c.ask("BALANCE"), "do not have an open account")
        self.assertOK(emp.ask("OPEN_ACCOUNT|carol|CURRENT"))
        self.assertIn("1004", c.ask("BALANCE")[0])

    def test_loan_is_credited_exactly_once(self):
        a, mgr = self.login("alice", "alice123"), self.login("manager", "manager123")
        e1, e2 = self.login("emp1", "emp123"), self.login("emp2", "emp123")
        self.assertOK(a.ask("APPLY_LOAN|1000|Home"))
        self.assertERR(e1.ask("DECIDE_LOAN|1|APPROVE"), "not assigned")
        self.assertOK(mgr.ask("ASSIGN_LOAN|1|emp1"))
        self.assertERR(e2.ask("DECIDE_LOAN|1|APPROVE"), "not assigned")
        # A failed credit must leave the loan open and the balance unchanged.
        self.break_history()
        self.assertERR(e1.ask("DECIDE_LOAN|1|APPROVE"), "Could not record transaction")
        self.repair_history()
        self.assertIn("ASSIGNED", mgr.ask("ALL_LOANS")[2])
        self.assertEqual(self.accounts()[1001], 500000)
        self.assertOK(e1.ask("DECIDE_LOAN|1|APPROVE"))
        self.assertERR(e1.ask("DECIDE_LOAN|1|APPROVE"))
        self.assertERR(mgr.ask("ASSIGN_LOAN|1|emp2"), "already been decided")
        self.assertEqual(self.accounts()[1001], 600000)

    def test_rejected_loan_is_not_credited(self):
        a, mgr = self.login("alice", "alice123"), self.login("manager", "manager123")
        emp = self.login("emp1", "emp123")
        a.ask("APPLY_LOAN|1000|Car")
        mgr.ask("ASSIGN_LOAN|1|emp1")
        self.assertOK(emp.ask("DECIDE_LOAN|1|REJECT"))
        self.assertEqual(self.accounts()[1001], 500000)


class ProtocolTests(ServerCase):
    def test_long_listing_arrives_complete(self):
        a, mgr = self.login("alice", "alice123"), self.login("manager", "manager123")
        for i in range(120):
            self.assertOK(a.ask(f"FEEDBACK|{i:03d}" + "x" * 197))
        reply = mgr.ask("VIEW_FEEDBACK")          # about 28 KB
        self.assertEqual(len(reply), 121)
        self.assertTrue(reply[-1].endswith("119" + "x" * 197))
        self.assertOK(mgr.ask("LIST_ACCOUNTS"))    # connection is still in step

    def test_oversized_request_is_rejected(self):
        c = self.connect()
        self.assertERR(c.ask("LOGIN|alice|alice123" + " " * 5000), "Request too long")
        self.assertERR(c.ask("BALANCE"), "Please login first")
        self.assertERR(c.ask("X" * 1023), "Unknown command")
        self.assertERR(c.ask("X" * 1024), "Request too long")

    def test_control_characters_are_not_logged(self):
        self.connect().ask("LOGIN|\x1b[31mevil\x07|x")
        time.sleep(0.3)
        log = self.read("server.log")
        self.assertIn("?[31mevil?", log)
        self.assertNotIn("\x1b", log)

    def test_client_limit(self):
        for _ in range(10):
            self.connect()
        extra = self.connect()
        self.assertERR(extra.read_reply(), "Server busy")
        self.conns.pop(0).close()
        time.sleep(0.5)
        self.assertERR(self.connect().ask("BALANCE"), "Please login first")


class IdleTimeoutTests(ServerCase):
    server_args = ("-t", "1")

    def test_idle_and_trickling_clients_are_dropped(self):
        idle, slow = self.login("alice", "alice123"), self.connect()
        start = time.time()
        try:
            while time.time() - start < 5:
                slow.sock.sendall(b"x")            # never completes a line
                time.sleep(0.2)
            self.fail("trickling client was not dropped")
        except OSError:
            pass
        self.assertEqual(idle.file.read(), b"")
        self.login("alice", "alice123")            # session was released


class ShutdownTests(ServerCase):
    def load(self, user, to):
        """Keeps many requests queued, so the server is busy when it is stopped."""
        batch = f"TRANSFER|{to}|1\n".encode() * 500
        c = Conn(self.port)
        try:
            c.ask(f"LOGIN|{user}|{user}123")
            while True:
                c.sock.sendall(batch)
                for _ in range(500):
                    if c.read_reply()[0].startswith("OK"):
                        self.transfers += 1
        except (EOFError, OSError):
            pass
        finally:
            c.close()

    def test_shutdown_under_load_keeps_data_intact(self):
        """Regression: log lines used to be written into accounts.txt."""
        for i in range(SHUTDOWN_ROUNDS):
            if self.server is None:
                self.start()
            self.transfers = 0
            threads = [threading.Thread(target=self.load, args=args)
                       for args in (("alice", 1002), ("bob", 1001))]
            for t in threads:
                t.start()
            time.sleep(0.2 + 0.003 * (i % 17))
            self.stop()
            for t in threads:
                t.join(20)
            self.assertGreater(self.transfers, 0, "no load was generated")
            balances = self.accounts()
            self.assertEqual(sum(balances.values()), 800000)
            last = {}                              # history must match the balances
            for line in self.read("transactions.txt").splitlines():
                f = line.split("|")
                self.assertEqual(len(f), 6, line)
                last[int(f[1])] = round(float(f[4]) * 100)
            self.assertEqual(last, balances)
            self.assertIn("Server shutting down", self.read("server.log"))

    def test_queued_requests_do_not_delay_shutdown(self):
        a = self.login("alice", "alice123")
        a.sock.sendall(b"PASSWD|alice123|alice123\n" * 4000)   # hashing makes these slow
        time.sleep(0.2)
        start = time.time()
        self.stop()
        self.assertLess(time.time() - start, 5)

    def test_idle_connection_does_not_block_shutdown(self):
        self.login("alice", "alice123")
        start = time.time()
        self.stop(signal.SIGTERM)
        self.assertLess(time.time() - start, 5)

    def test_logger_survives_group_sigterm(self):
        logger = int(self.read("server.log").split("logger pid ")[1].split(",")[0])
        os.kill(logger, signal.SIGTERM)
        time.sleep(0.2)
        self.stop(signal.SIGTERM)
        self.assertIn("Server shutting down", self.read("server.log"))


class StartupTests(ServerCase):
    def run_server(self, *args, cwd=None):
        return subprocess.run([SERVER, *args], cwd=cwd or self.dir, timeout=20,
                              capture_output=True, text=True)

    def test_busy_port_fails(self):
        r = self.run_server(str(self.port))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("bind", r.stderr)

    def test_bad_arguments_fail(self):
        for args in (["0"], ["65536"], ["abc"], ["-d"], ["-d", "x"], ["-t", "0"]):
            with self.subTest(args=args):
                r = self.run_server(*args)
                self.assertEqual(r.returncode, 1)
                self.assertIn("Usage", r.stderr)

    def test_unusable_data_directory_fails(self):
        other = tempfile.mkdtemp(prefix="bank-test-")
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        open(os.path.join(other, "data"), "w").close()   # a file, not a directory
        r = self.run_server(str(free_port()), cwd=other)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Created demo data", r.stdout)


class ClientTests(ServerCase):
    def client(self, text):
        return subprocess.run([CLIENT, "127.0.0.1", str(self.port)], input=text,
                              capture_output=True, text=True, timeout=30)

    def test_menu_session(self):
        r = self.client("1\nalice\nalice123\n2\n250.50\n1\n4\n1002\n100\n8\n10\n")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertIn("[OK] CUSTOMER", r.stdout)
        self.assertIn("Balance: Rs 5250.50", r.stdout)
        self.assertIn("Transferred Rs 100.00", r.stdout)
        self.assertIn("Goodbye!", r.stdout)

    def test_oversized_input_is_rejected(self):
        long = "f" * 300
        r = self.client(f"1\nalice\nalice123\n7\n{long}\nshort feedback\n10\n")
        self.assertIn("Input is too long", r.stdout)
        self.assertIn("|alice|short feedback\n", self.read("feedback.txt"))
        big = "n" * 218
        r = self.client(f"2\nemp1\nemp123\n1\n{big}\n{big}\n{big}\n{'1' * 218}\nSAVINGS\n"
                        f"{big}\n12\n")
        self.assertEqual(r.returncode, 0)
        self.assertIn("Invalid input", r.stdout)


if __name__ == "__main__":
    unittest.main(argv=sys.argv[:1], verbosity=2)
