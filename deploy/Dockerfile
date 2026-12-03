FROM python:3.12-slim-trixie@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217
# The pinned amd64 base already contains Debian libseccomp2 2.6.0-2.
RUN echo "c851a2378b4ef3a42ada5f8ff1604ad38f6bbcafa2aeea3f6680160d628c2f27  /usr/lib/x86_64-linux-gnu/libseccomp.so.2.6.0" | sha256sum -c - && \
    python3 -c "import ctypes, sqlite3; ctypes.CDLL('libseccomp.so.2')" && openssl version && \
    mkdir -p /var/lib/research /var/lib/research-authority /var/lib/research-worker /var/lib/validation-exchange && \
    chown 10001:10001 /var/lib/research /var/lib/research-authority /var/lib/research-worker /var/lib/validation-exchange && \
    chmod 0700 /var/lib/research /var/lib/research-authority /var/lib/research-worker /var/lib/validation-exchange
WORKDIR /srv/app
COPY LICENSE /srv/app/LICENSE
COPY research /srv/app/research
COPY runner/__init__.py runner/__main__.py /srv/app/runner/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
ENTRYPOINT ["python3", "-m", "research", "--state", "/var/lib/research/state"]
CMD ["serve", "--port", "8741"]
