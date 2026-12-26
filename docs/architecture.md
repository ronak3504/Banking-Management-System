# Architecture

```mermaid
flowchart TB
    subgraph clients["Client side: client.c (one process per user)"]
        direction LR
        CU["<b>Customer</b><br/>balance, deposit, withdraw, transfer<br/>apply for loan, feedback, history"]
        EM["<b>Employee</b><br/>add / modify customers<br/>open / modify / close accounts<br/>decide assigned loans, passbook"]
        MA["<b>Manager</b><br/>activate / deactivate accounts<br/>assign loans to employees<br/>review feedback"]
        AD["<b>Administrator</b><br/>add employees and managers<br/>modify users, change staff roles<br/>list users"]
    end

    subgraph server["Server process: server.c"]
        MAIN["<b>Main thread</b><br/>ppoll() + accept()"]
        SEM{"client_slots<br/>semaphore, max 10"}
        subgraph threads["Client threads (one per connection)"]
            RECV["recv_line()<br/>size limit, idle timeout"] --> AUTH["handle_request()<br/>login and role check"] --> CMD["cmd_*()<br/>banking operation"]
        end
        SESS[("sessions[]<br/>guarded by session_lock mutex")]
        LOCKS["fcntl record locks<br/>F_OFD_SETLKW"]
    end

    subgraph logger["Logger process (fork)"]
        LOG["run_logger()"]
    end

    subgraph storage["data/ (text files)"]
        direction LR
        U[("users.txt")]
        A[("accounts.txt")]
        L[("loans.txt")]
        T[("transactions.txt")]
        F[("feedback.txt")]
        SL[("server.log")]
    end

    clients <-->|"TCP: one request line, reply ends with END"| MAIN
    MAIN --> SEM
    SEM -->|"slot free: pthread_create()"| RECV
    SEM -.->|"full: ERR Server busy"| clients
    AUTH <--> SESS
    CMD --> LOCKS
    LOCKS --> U & A & L & T & F
    CMD -.->|"log_event() through pipe()"| LOG
    LOG --> SL
```

All commands, including those of the administrator, go through the same role
check on the server. The menu shown by the client is only a convenience.

## Transfer: one critical section

```mermaid
sequenceDiagram
    participant A as Thread A (1001 to 1002)
    participant F as accounts.txt
    participant B as Thread B (1002 to 1001)
    A->>F: write lock 1001 (lower number first)
    B->>F: write lock 1001, waits
    A->>F: write lock 1002
    A->>F: save both balances, append both history lines
    A->>F: unlock 1002, unlock 1001
    F-->>B: lock on 1001 granted
    B->>F: write lock 1002, save, unlock
```

Both threads lock the lower account number first, so neither can hold a lock
that the other one needs while waiting for it.

## Data model

![Class diagram of the logical entities](class_diagram.png)

Mermaid source: [class_diagram.mmd](class_diagram.mmd)
