.PHONY: help test check equiv equiv-defect serve compose-up compose-down verify-img clean

PY ?= python3
PORT ?= 8000

help:
	@echo "Targets:"
	@echo "  make test          Run unit + HTTP contract tests (stdlib only)"
	@echo "  make check         Unit tests + both Verilog<->Python equivalence suites"
	@echo "  make equiv         read_line Verilog<->Python beat-equivalence (needs iverilog)"
	@echo "  make equiv-defect  defect_uart Verilog<->Python 173-vector equivalence"
	@echo "  make serve         Run the HTTP service locally on port $(PORT)"
	@echo "  make compose-up    Build and start via Docker Compose"
	@echo "  make compose-down  Stop Compose stack"
	@echo "  make verify-img    Run equivalence inside the Compose verify profile"
	@echo "  make clean         Remove caches and temp simulation artifacts"

test:
	$(PY) -m unittest discover -s tests -v

# Equivalence scripts exit 2 when iverilog is absent (SKIP); treat that as
# success for `make check` while real mismatches (exit 1) still fail.
check: test
	@$(PY) tests/verify_equiv.py || [ $$? -eq 2 ]
	@$(PY) tests/verify_defect_equiv.py || [ $$? -eq 2 ]

equiv:
	$(PY) tests/verify_equiv.py

equiv-defect:
	$(PY) tests/verify_defect_equiv.py

serve:
	READ_LINE_PORT=$(PORT) $(PY) app.py

compose-up:
	docker compose up --build

compose-down:
	docker compose down

verify-img:
	docker compose --profile verify run --rm verify

clean:
	rm -rf service/__pycache__ tests/__pycache__ __pycache__
	find . -name '*.pyc' -delete
	rm -f *.vvp *.vcd
