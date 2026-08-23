# Fully headless Blender - runs the RipperCLI whitelist-only bridge inside a
# container with no window at all. Blender + the addon logic never touch the
# host directly; the only thing that leaves the container is what the /data
# volume and the published port explicitly allow.
FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        blender \
        xvfb \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 rippercli \
    && mkdir -p /data/outputs \
    && chown -R rippercli:rippercli /data

COPY --chown=rippercli:rippercli headless_bridge.py /home/rippercli/headless_bridge.py

USER rippercli
WORKDIR /home/rippercli

# Give Blender's own config/cache dirs somewhere writable that isn't /data,
# so /data can stay scoped to just the scene file and rendered outputs.
ENV HOME=/home/rippercli

VOLUME ["/data"]
EXPOSE 9876

ENTRYPOINT ["xvfb-run", "-a", "blender", "--background", "--python", "/home/rippercli/headless_bridge.py"]
