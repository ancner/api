ARG BACKEND_IMAGE
FROM ${BACKEND_IMAGE}
COPY ci/browser-fixture.py /browser-fixture.py
ENTRYPOINT ["python", "/browser-fixture.py"]
CMD ["serve"]
