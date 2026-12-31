FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
RUN python -m pip install --no-cache-dir --only-binary=:all: \
    pytest==8.4.2 pytest-asyncio==1.2.0 respx==0.22.0 httpx==0.28.1 PyYAML==6.0.3
COPY driver.py /opt/envcert/driver.py
# The image handles the same JSON requests as the stdlib sandbox driver.
ENTRYPOINT ["python3", "-I", "-B", "/opt/envcert/driver.py"]
