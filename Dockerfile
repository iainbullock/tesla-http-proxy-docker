FROM golang:1.25-alpine3.23 AS build
# v0.4.1: pin the source commit as well as the release tag.
ARG VEHICLE_COMMAND_COMMIT=49977a18fd68567501d59e16a6c9e4a8b9348544
RUN apk add --no-cache git ca-certificates
WORKDIR /src
RUN git clone --depth 1 --branch v0.4.1 https://github.com/teslamotors/vehicle-command.git . \
    && test "$(git rev-parse HEAD)" = "$VEHICLE_COMMAND_COMMIT" \
    && go mod download && go mod verify \
    && CGO_ENABLED=0 go build -mod=readonly -trimpath -o /out/tesla-http-proxy ./cmd/tesla-http-proxy \
    && CGO_ENABLED=0 go build -mod=readonly -trimpath -o /out/tesla-keygen ./cmd/tesla-keygen

FROM alpine:3.23
RUN apk add --no-cache ca-certificates python3 py3-flask py3-requests gpg-agent pass openssl
RUN mkdir /data /share
COPY tesla_http_proxy/app /app
RUN chmod 755 /app/run.sh
COPY --from=build /out/tesla-http-proxy /out/tesla-keygen /usr/bin/
ENV GNUPGHOME=/data/gnugpg PASSWORD_STORE_DIR=/data/password-store
WORKDIR /app
ENTRYPOINT ["/app/run.sh"]
