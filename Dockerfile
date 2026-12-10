# read-line inspection service
#
# The HTTP service is Python-stdlib only.  Icarus Verilog is installed so the
# /read-line responses are produced by actually simulating rtl/read_line.v
# (the service auto-detects iverilog and falls back to the beat-identical
# Python reference model if it is unavailable).
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    READ_LINE_HOST=0.0.0.0 \
    READ_LINE_PORT=8000

# Install Icarus Verilog.  This is best-effort at image-build time: if the
# package mirror is unreachable, the image still builds and the service runs
# on the Python cycle-accurate engine (proven bit-for-bit equivalent to the
# Verilog by tests/verify_equiv.py).
RUN set -eux; \
    if apt-get update \
       && apt-get install -y --no-install-recommends iverilog; then \
        echo "iverilog installed"; \
    else \
        echo "WARN: iverilog could not be installed; Python reference engine will be used"; \
    fi; \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

# Fail the image build if the delivered RTL/testbenches do not compile when
# iverilog is present; otherwise perform a Python syntax check.
RUN set -eux; \
    if command -v iverilog >/dev/null 2>&1; then \
        iverilog -g2012 -Wall -o /tmp/read_line_build_check.vvp \
            /app/rtl/read_line.v /app/sim/tb_read_line.v; \
        iverilog -g2012 -Wall -o /tmp/defect_uart_build_check.vvp \
            /app/rtl/defect_uart.v /app/sim/tb_defect_uart.v; \
    else \
        python3 -m py_compile /app/app.py /app/service/*.py /app/tests/*.py; \
    fi

EXPOSE 8000

CMD ["python3", "app.py"]
