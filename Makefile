CC     ?= gcc
CFLAGS ?= -O2 -g
WARN    = -Wall -Wextra -Wpedantic -Wshadow
FLAGS   = -std=gnu11 $(WARN) $(CFLAGS) -pthread
LDLIBS  = -lcrypt
PYTHON ?= python3

all: server client

server: src/server.c
	$(CC) $(FLAGS) $(LDFLAGS) -o $@ $< $(LDLIBS)

client: src/client.c
	$(CC) $(FLAGS) $(LDFLAGS) -o $@ $<

# Integration tests: each test starts its own server in a temporary directory.
test: all
	$(PYTHON) tests/test_bank.py ./server ./client

# The same tests against sanitizer builds (memory errors / data races).
asan: SAN = -fsanitize=address,undefined -fno-sanitize-recover=undefined
tsan: SAN = -fsanitize=thread
asan tsan: src/server.c src/client.c
	mkdir -p build/$@
	$(CC) $(FLAGS) -O1 $(SAN) -o build/$@/server src/server.c $(LDLIBS)
	$(CC) $(FLAGS) -O1 $(SAN) -o build/$@/client src/client.c
	$(PYTHON) tests/test_bank.py build/$@/server build/$@/client

clean:
	rm -rf server client build

# Deletes all bank data; the server recreates the demo data on next start.
reset:
	rm -rf data

.PHONY: all test asan tsan clean reset
