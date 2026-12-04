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

# One-off build for PINF-1357. Builds pgbouncer_exporter from source instead of
# copying the Chainguard binary. Not intended to be merged to main.
# Upstream master plus the open dependabot PR that changes go.mod, each pinned to a commit.
ARG GO_VERSION=1.27.2
FROM golang:${GO_VERSION}-alpine AS builder

RUN apk add --no-cache git

ARG UPSTREAM_REPO=https://github.com/prometheus-community/pgbouncer_exporter.git
# master
ARG UPSTREAM_SHA=42b4061de8d5c7c243c414e6188814f2de10dff7
# PR 323: bump the prometheus Go modules group
ARG PR_323_SHA=6754474431f813abc9b9a108ec3a1f1fe952c39a

WORKDIR /src
RUN git init -q . \
    && git remote add origin "$UPSTREAM_REPO" \
    && git fetch -q origin "$UPSTREAM_SHA" "$PR_323_SHA" \
    && git checkout -q "$UPSTREAM_SHA" \
    && git -c user.name=build -c user.email=build@localhost merge -q --no-edit "$PR_323_SHA" \
    && git log --oneline -4

RUN CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -o /pgbouncer_exporter .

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

COPY --from=builder /pgbouncer_exporter /bin/pgbouncer_exporter

RUN apk upgrade --no-cache && apk add --no-cache ca-certificates 'ca-certificates-bundle>=20260909-r3' && update-ca-certificates

RUN addgroup -g $GID -S $USER \
    && adduser -D -S -s /sbin/nologin -G $USER -u $UID $USER

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

USER $UID

ENTRYPOINT ["/entrypoint.sh"]
