# Banking Management System

A multi-threaded client-server banking system in C for Linux, built directly on POSIX sockets, threads and `fcntl` record locks, with no frameworks or database.

- **Concurrent server:** one POSIX thread per client, limited by a semaphore
- **Safe transfers:** per-record file locks taken in a fixed order, so concurrent transfers neither lose money nor deadlock
- **Role-based access:** customer, employee, manager and administrator, checked on the server for every request
- **Process and IPC:** a forked logger process fed through a pipe
- **Salted SHA-512 password hashes** using `crypt_r`
- **Tested:** integration tests that also run under AddressSanitizer, UBSan and ThreadSanitizer

## Architecture

```mermaid
flowchart LR
    C["Clients<br/>client.c"] <-->|TCP| M["Main thread<br/>accept()"]
    M -->|"semaphore, max 10"| T["Client threads<br/>login, role check, operation"]
    T -->|"fcntl record locks"| D[("data/*.txt")]
    T -->|pipe| L["Logger process<br/>fork()"]
    L --> G[("data/server.log")]
```

The detailed diagrams are in [docs/architecture.md](docs/architecture.md).

| Path | Contents |
|---|---|
| `src/server.c` | Server: networking, authentication, storage, locking, logger |
| `src/client.c` | Menu client |
| `tests/test_bank.py` | Integration tests (Python standard library only) |
| `docs/` | Architecture and class diagrams |

## Features

| Role | Can do |
|---|---|
| Customer | View balance, deposit, withdraw, transfer, apply for a loan, view history, send feedback |
| Employee | Add and modify customers, open / modify / close accounts, approve or reject assigned loans, view passbooks |
| Manager | Activate and deactivate accounts, assign loans to employees, review feedback |
| Administrator | Add employees and managers, modify user details, change staff roles, list users |

Every role can also change its own password. A user can be logged in only once at a time.

## Build and run

You need Linux or WSL, `gcc`, `make` and libcrypt (`sudo apt install build-essential libcrypt-dev`).

```bash
make                         # builds ./server and ./client
./server                     # port 8080, creates data/ with demo records
./client                     # in another terminal; connects to 127.0.0.1:8080
```

```text
./server [port] [-d demo_delay_seconds] [-t idle_timeout_seconds]
./client [server_ip] [port]
```

Stop the server with Ctrl+C. `make clean` removes the binaries, and `make reset` deletes all bank data.

### Demo accounts

| Username | Password | Role |
|---|---|---|
| `alice` | `alice123` | Customer, account 1001, Rs 5000 |
| `bob` | `bob123` | Customer, account 1002, Rs 3000 |
| `emp1`, `emp2` | `emp123` | Employee |
| `manager` | `manager123` | Manager |
| `admin` | `admin123` | Administrator |

### Sample session

```text
Choice: 4
Destination account number: 1002
Amount to transfer: 250

[OK] Transferred Rs 250.00 to account 1002
  New balance: Rs 4750.00
```

## Concurrency and locking

**Why open-file-description locks.** Classic `F_SETLKW` locks belong to the process, so two threads of one server would not block each other. `F_OFD_SETLKW` locks belong to the open file, and every operation opens its own descriptor, so they work between threads and between processes.

**Lock types.** Reads take shared locks and writes take exclusive ones. Balance changes lock single records. Adding a user, account or loan locks the whole file, so each new record gets its own number.

**Lock order.** Loans, then accounts, then transactions. A transfer locks the lower account number first, so two opposite transfers cannot deadlock.

**Failure handling.** The balance change and its history entry happen under the same lock. If either cannot be saved, the old balances are restored. A loan is marked as approved before the money is credited and is reopened if the credit fails, so it cannot be credited twice.

**Trade-off.** Customers are looked up by a scan that read-locks the whole accounts file, so a request can briefly wait for another customer's update. Record locks still protect each balance change, but updates are less parallel than record locks alone would allow.

**Shutdown.** The stop signals are blocked everywhere except inside `ppoll()`, so none is missed. The server then stops accepting, lets running requests finish, waits for all client threads and only then closes the log pipe.

### See the locks at work

Start the server with `./server -d 8`, which holds each account lock for 8 seconds. Deposit as `alice`, then transfer to account 1001 as `bob`: Bob's request waits until Alice's is done, and both balances are correct.

## Protocol and storage

A request is one line of up to 1023 characters. The reply starts with `OK` or `ERR` and ends with a line containing `END`.

```text
> TRANSFER|1002|250.00
< OK Transferred Rs 250.00 to account 1002
< New balance: Rs 4750.00
< END
```

Record *i* of a fixed-width file starts at byte *i* × length, which allows updates in place and locks on single records. Money is stored in paise as an integer, so there are no rounding errors. The files are readable only by their owner.

| File | Format |
|---|---|
| `users.txt` | 192-byte records: `username\|role\|name\|phone\|hash\|` |
| `accounts.txt` | 64-byte records: `number\|owner\|type\|balance\|status\|` |
| `loans.txt` | 128-byte records: `id\|customer\|account\|amount\|purpose\|status\|employee\|` |
| `transactions.txt`, `feedback.txt`, `server.log` | Lines appended at the end |

## Testing

```bash
make test       # integration tests
make asan       # same tests with AddressSanitizer and UBSan
make tsan       # same tests with ThreadSanitizer
```

The tests need Python 3. They cover login and roles, input validation, opposite concurrent transfers, loans, recovery from failed writes, long replies, the client limit, timeouts, and repeated shutdowns under load that compare every balance with its history. Each test uses its own temporary directory, so `data/` is never touched. GitHub Actions runs all three targets.

## Limitations

- No TLS: passwords and data cross the network unencrypted. The server listens on all interfaces, so use it only on a trusted network.
- No crash journal: a power failure or `kill -9` between two writes of an operation can leave the files inconsistent.
- `fcntl` locks are advisory. Editing the data files while the server runs bypasses them.
- Linux only, because of open-file-description locks (kernel 3.15 or later).
- Lookups are linear scans, which suits a small data set.
- One open account per customer, and the passbook shows the latest 50 entries.
- Clients are disconnected after 5 minutes without a request (change this with `-t`).
- The client shows passwords while you type them.

## Author

Ronak Soni
