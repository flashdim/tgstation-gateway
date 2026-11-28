# Build from the repository root.
FROM python:3.12-alpine@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89

COPY auth/service.py /opt/gateway-auth/service.py
RUN mkdir -p /data && chown 65534:65534 /data
USER 65534:65534
EXPOSE 8000
ENTRYPOINT ["python3", "/opt/gateway-auth/service.py"]
