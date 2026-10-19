ARG BACKEND_IMAGE
FROM ${BACKEND_IMAGE}
COPY ci/browser-fixture.py /browser-fixture.py
COPY ci/data-browser-fixture.py /data-browser-fixture.py
COPY ci/claims-browser-fixture.py /claims-browser-fixture.py
COPY ci/device-browser-fixture.py /device-browser-fixture.py
COPY ci/presence-browser-fixture.py /presence-browser-fixture.py
COPY ci/task-browser-fixture.py /task-browser-fixture.py
COPY ci/browser-resource-download.py /browser-resource-download.py
ENTRYPOINT ["python", "/browser-fixture.py"]
CMD ["serve"]
