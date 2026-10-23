ARG APP_IMAGE
FROM ${APP_IMAGE}
COPY ci/appliance-fixture.py /checks/appliance-fixture.py
ENTRYPOINT ["python", "/checks/appliance-fixture.py"]
