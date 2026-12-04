# Used only for kubernetes initContainer tasks

FROM quay.io/astronomer/ap-base:2026.11.30

USER 0

# libcurl-minimal (HTTP/HTTPS only, links openssl 4) is installed first so curl does not pull in
# libcurl-openssl4, which depends on libldap and openssl 3.5.
RUN apk add --no-cache libcurl-minimal curl shadow

# update astro user and group
RUN usermod -u 101 astro && groupmod -g 101 astro

# Must always run as non-root
# 101 is astro user, SecurityContextConstraint requires numeric uids
USER 101
