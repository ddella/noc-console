# syntax=docker/dockerfile:1
# NOC console. Build it from this folder:  docker build -t noc-console .
# Run the tests in the same environment:   docker build --target test .

ARG PYTHON_VERSION=3.14
FROM python:${PYTHON_VERSION}-slim-trixie AS app

# openssh-client: the ssh and docker drivers run "ssh".
# tini: stops the console cleanly, and cleans up after the ssh connections that stay open for a minute.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends openssh-client tini \
    && rm -rf /var/lib/apt/lists/*

# ssh only uses private keys that belong to its own user, so UID must be the owner of the mounted keys.
ARG UID=1000
RUN useradd --uid "$UID" --user-group --create-home --shell /bin/bash noc \
    && install -d -o noc -g noc -m 700 /home/noc/.ssh

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# The Python package is called noc_console, so its folder must have that name.
WORKDIR /app
COPY requirements.txt noc_console/
RUN pip install --no-cache-dir --root-user-action=ignore -r noc_console/requirements.txt
COPY *.py inventory.example.yaml LICENSE noc_console/
COPY drivers noc_console/drivers
COPY static noc_console/static
RUN install -d -o noc -g noc noc_console/data

USER noc
EXPOSE 8810
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD ["python", "-c", "import os, socket; socket.create_connection(('127.0.0.1', int(os.getenv('NOC_PORT') or 8810)), 3)"]
ENTRYPOINT ["tini", "--", "python", "-m", "noc_console"]
# 0.0.0.0 = reachable from outside the container. "docker run -p" decides who can reach it.
CMD ["--host", "0.0.0.0"]

FROM app AS test
COPY tests noc_console/tests
RUN python -m unittest discover -s noc_console/tests -t .

# The last stage is the default. The labels are last, because they change with every build.
FROM app
ARG IMAGE_VERSION=dev
ARG RFC3339_TIMESTAMP=
LABEL org.opencontainers.image.title="NOC console" \
      org.opencontainers.image.description="Read-only web console to query Arista switches, with an AI agent" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${IMAGE_VERSION}" \
      org.opencontainers.image.created="${RFC3339_TIMESTAMP}"
