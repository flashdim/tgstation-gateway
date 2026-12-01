# Build from the repository root.
FROM golang:1.26-alpine@sha256:ecb67f987aa1a57794c91d19ade7ae0209f2f0f5496aaef9e6ae85ddf92d02ab AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY auth/*.go ./auth/
COPY auth/*.js ./auth/
WORKDIR /src/auth
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /gateway .
WORKDIR /src
RUN mkdir /data && chown 65534:65534 /data

FROM scratch
COPY --from=build /gateway /gateway
COPY --from=build --chown=65534:65534 /data /data
USER 65534:65534
EXPOSE 8000
ENTRYPOINT ["/gateway"]
