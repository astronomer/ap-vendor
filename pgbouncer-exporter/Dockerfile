#
# Copyright 2016 Astronomer Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

ARG GO_VERSION=1.27.4
FROM golang:${GO_VERSION}-alpine3.23 AS build

# The v0.12.1 release pins golang.org/x/net v0.55.0 (CVE-2026-39821 and others),
# so build it from source with patched golang.org/x modules.
ARG EXPORTER_VERSION=0.12.1
ARG EXPORTER_REVISION=2a70ffdb35b6fbd3413ac5abf07c4ddf6dde3067

RUN apk add --no-cache git

WORKDIR /src

RUN git clone https://github.com/prometheus-community/pgbouncer_exporter.git . \
    && git checkout $EXPORTER_REVISION

RUN go get golang.org/x/net@v0.62.0 golang.org/x/crypto@v0.59.0 golang.org/x/text@v0.44.0 \
    && go mod tidy

RUN CGO_ENABLED=0 go build -trimpath -o /out/pgbouncer_exporter \
    -ldflags "-w \
      -X github.com/prometheus/common/version.Version=${EXPORTER_VERSION} \
      -X github.com/prometheus/common/version.Revision=${EXPORTER_REVISION} \
      -X github.com/prometheus/common/version.Branch=v${EXPORTER_VERSION}" \
    .

FROM quay.io/astronomer/ap-base:2026.11.23

LABEL maintainer="Astronomer <humans@astronomer.io>"

# Make it possible to override the UID/GID/username of the user running
ARG UID=1000
ARG GID=1001
ARG BUILD_NUMBER=-1
ARG USER=pgexporter
LABEL io.astronomer.docker=true
LABEL io.astronomer.docker.build.number=$BUILD_NUMBER

USER root

COPY --from=build /out/pgbouncer_exporter /bin/pgbouncer_exporter

RUN apk upgrade --no-cache && apk add --no-cache ca-certificates 'ca-certificates-bundle>=20260909-r3' && update-ca-certificates

RUN addgroup -g $GID -S $USER \
    && adduser -D -S -s /sbin/nologin -G $USER -u $UID $USER

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

USER $UID

ENTRYPOINT ["/entrypoint.sh"]
