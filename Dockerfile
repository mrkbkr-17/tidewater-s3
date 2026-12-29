# The Tidewater S3 release image (install contract v1 of the free console's Install button).
# Built by scripts/build-image.sh from wheels (this package and the shared kit at the commit in uv.lock)
# and the locked, hash-checked dependencies; nothing is fetched from a git host inside the build.
#   setup plan | setup apply   the tool's setup, admin credentials on standard input (src/tidewater_s3/image.py)
#   serve                      the /v1/ service on port 8080
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG VERSION=dev
LABEL org.opencontainers.image.title="Tidewater S3" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.licenses="FSL-1.1-ALv2"
COPY requirements.txt /tmp/build/requirements.txt
COPY wheels/ /tmp/build/wheels/
RUN pip install --no-cache-dir --no-compile --require-hashes -r /tmp/build/requirements.txt \
 && pip install --no-cache-dir --no-compile --no-deps /tmp/build/wheels/*.whl \
 && rm -rf /tmp/build
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TW_S3_DATA=/data
EXPOSE 8080
# Starts as root only to switch to the owner of /data (the person whose helper made it); see image.py.
ENTRYPOINT ["tw-s3-image"]
CMD ["serve"]
