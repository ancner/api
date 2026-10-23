ARG APP_IMAGE
FROM ${APP_IMAGE}
COPY ci/appliance-fixture.py /checks/appliance-fixture.py
COPY ci/appliance-package.py ci/test_image_delivery.py ci/test_appliance_package.py /checks/
ENTRYPOINT ["python", "/checks/appliance-fixture.py"]
