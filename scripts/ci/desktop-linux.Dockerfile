# What the Tauri desktop crate needs to compile on Linux, on the Ubuntu version of the release
# runners. Used by desktop-linux.sh; the source is not part of the image.
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential ca-certificates pkg-config rustup \
        libayatana-appindicator3-dev libdbus-1-dev libgtk-3-dev librsvg2-dev \
        libwebkit2gtk-4.1-dev libxdo-dev && \
    rm -rf /var/lib/apt/lists/* && \
    useradd --create-home builder && \
    install -d -o builder -g builder /home/builder/.cargo /home/builder/target

USER builder
WORKDIR /home/builder

# The pinned toolchain, with its clippy. Ubuntu's rustup is too old for `rustup toolchain install`
# without a name; its cargo installs what the toolchain file asks for on first use.
COPY rust-toolchain.toml ./
RUN cargo clippy --version

ENV CARGO_TARGET_DIR=/home/builder/target
