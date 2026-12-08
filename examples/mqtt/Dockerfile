# pydmp-mqtt: the MQTT bridge, run as an unprivileged user (uid 10001: the owner of the secret files).
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN pip install --no-cache-dir "pydmp[mqtt]==2.0.0" \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin pydmp

USER pydmp
ENTRYPOINT ["pydmp-mqtt"]
CMD ["--config", "/config/config.yaml"]
