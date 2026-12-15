# ---- CalculiX (finite-element solver) -------------------------------------------------------------------------
# Debian 13 (trixie) no longer ships calculix-ccx ("has no installation candidate"), but Debian 12 (bookworm) does.
# So the solver is taken from a bookworm build stage: the ccx binary plus the few shared libraries it needs
# (arpack, spooles, lapack, gfortran...). Bookworm binaries run fine on trixie's newer glibc.
FROM debian:bookworm-slim AS ccx-build
RUN apt-get update \
    && apt-get install -y --no-install-recommends calculix-ccx \
    && mkdir -p /out/lib \
    && cp "$(readlink -f /usr/bin/ccx)" /out/ccx \
    && ldd /out/ccx | awk '/=> \//{print $3}' \
       | grep -v -E '/(libc|libm|libdl|libpthread|librt|libutil)\.so|/ld-linux' \
       | xargs -r -I{} cp -L {} /out/lib/ \
    && ls -la /out /out/lib

# Pinned Python 3.11 - OCP's pip wheels only cover 3.9-3.12 (confirmed
# against PyPI/CadQuery docs as of 2026-07-31), and Railway's Nixpacks
# builder has repeatedly failed to honor .python-version/runtime.txt
# pins in practice (multiple open reports on Railway's own help forum),
# defaulting to whatever its current Nix snapshot ships. A Dockerfile
# sidesteps that guesswork entirely - this is the fix for the
# Railway/Vercel deployment crashes you were hitting before.
# slim-trixie (Debian 13), not plain slim: the PCB pack needs `kicad-cli`, which
# only exists in KiCad 7+, and Debian 12 (bookworm) ships KiCad 6.
# ---- main image -----------------------------------------------------------------------------------------------
FROM python:3.11-slim-trixie

WORKDIR /app

# libGL.so.1 and friends: OCP's wheel links against OpenGL/X11 libraries
# that python:3.11-slim doesn't ship. Without these, `import cadquery`
# fails at import time with "ImportError: libGL.so.1: cannot open shared
# object file" - a known, repeatedly-reported CadQuery/Docker issue.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    libxrender1 \
    libsm6 \
    libxext6 \
    && rm -rf /var/lib/apt/lists/*

# Finite-element analysis (fea/): gmsh is the pip module (requirements.txt); CalculiX comes from the ccx-build stage.
# ccx is installed at /opt/ccx with its own libraries, behind a small wrapper on PATH, so the bookworm libraries never
# touch the rest of the app. The build FAILS if ccx cannot start (missing library) - a swallowed failure used to get
# cached by Railway and ship without the solver.
COPY --from=ccx-build /out/ccx /opt/ccx/ccx_real
COPY --from=ccx-build /out/lib/ /opt/ccx/lib/
RUN printf '#!/bin/sh\nLD_LIBRARY_PATH=/opt/ccx/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH} exec /opt/ccx/ccx_real "$@"\n' > /usr/local/bin/ccx \
    && chmod +x /usr/local/bin/ccx /opt/ccx/ccx_real \
    && ! (LD_LIBRARY_PATH=/opt/ccx/lib ldd /opt/ccx/ccx_real | grep "not found") \
    && command -v ccx \
    && (ccx -v 2>&1 | head -3)
# Libraries the gmsh wheel loads at import time (libgomp1 is the OpenMP runtime: the Railway build log showed `libgomp.so.1: cannot open shared object file`).
# REQUIRED: without them the wheel installs fine and then `import gmsh` fails with an OSError,
# and the stress analysis page reports the tools as missing. (The import check after pip install below is what proves this layer worked.)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libglu1-mesa libgomp1 libxcursor1 libxft2 libxinerama1 libxrender1 libxext6 libfontconfig1 \
    && rm -rf /var/lib/apt/lists/*

# KiCad (PCB pack): kicad-cli runs the REAL design-rule check and exports Gerbers /
# drill / position / STEP; kicad-footprints is the official footprint library the
# blocks resolve real parts from (USB-C, TQFP-32, ...); python3-kicad gives the
# system python a `pcbnew` module so copper-pour zones can be filled before DRC.
# This layer is large (~1-2 GB). If any KiCad package fails to install the build
# continues and the PCB pack degrades gracefully: boards are still produced but
# the report says "not_checked_by_kicad" and no Gerbers are offered.
# Footprint library only (data files, no GUI): REQUIRED. The free preview and the
# USB-C / TQFP blocks resolve real parts from it. The build fails here if it is
# missing, so a broken PCB image can never ship silently again.
RUN apt-get update \
    && apt-get install -y --no-install-recommends kicad-footprints \
    && test -d /usr/share/kicad/footprints/Connector_USB.pretty \
    && rm -rf /var/lib/apt/lists/*

# Full KiCad (kicad-cli real DRC, Gerber / drill / STEP export, pcbnew python):
# large (~1-2 GB) and OPTIONAL. Set the build arg INSTALL_KICAD=0 on Railway for a
# lighter image; the free preview still works, only Gerbers / the KiCad DRC are off.
ARG INSTALL_KICAD=1
RUN if [ "$INSTALL_KICAD" = "1" ]; then \
      apt-get update \
      && (apt-get install -y --no-install-recommends kicad \
          || echo "WARNING: KiCad install failed - PCB pack will run without KiCad") \
      && (apt-get install -y --no-install-recommends python3-kicad \
          || echo "WARNING: python3-kicad not available - copper pours will be routed as traces") \
      && rm -rf /var/lib/apt/lists/* \
      && (kicad-cli --version || echo "WARNING: kicad-cli not on PATH"); \
    else echo "INSTALL_KICAD=0 - skipping full KiCad"; fi

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# gmsh must actually import, not just be installed: a build that cannot run the stress analysis must not ship.
RUN python -c "import gmsh; print('gmsh', gmsh.__version__)"

COPY . .

# Build gate: every footprint any PCB block uses must resolve, or the image does not ship.
RUN python -m pcb --check-footprints

# Runs as a dedicated, unprivileged user rather than root - CadQuery/OCCT
# don't need root, and running as root in a container is a needless
# privilege-escalation surface if the process is ever compromised via a
# dependency vuln. Output dir is created and owned by that user up front
# so /generate's first write doesn't hit a permissions error.
#
# /data is pre-created and chowned here too, not just /app/output: when
# docker-compose.yml mounts a *named* volume at /data on a fresh volume,
# Docker seeds it from whatever already exists at that path in the image
# layer (including ownership) - so if this directory didn't exist yet, or
# was still root-owned, the app's first write to the mounted volume would
# fail with a permissions error despite USER nitocad below being correct
# for everywhere else in the image.
RUN useradd --create-home --uid 1000 nitocad \
    && mkdir -p /app/output /data \
    && chown -R nitocad:nitocad /app /data
USER nitocad

# Railway's ephemeral filesystem wipes ./output and the sqlite file on
# every redeploy/restart - see storage.py and db.py's DB_PATH note.
# Mount a persistent volume at /data and set DB_PATH=/data/nl_to_cad.db
# (and configure R2 for generated files) before relying on this in
# production.
ENV PORT=8000
ENV ENVIRONMENT=production
ENV LOG_FORMAT=json

# Without this, Python fully buffers stdout when it isn't attached to a
# real terminal - which is exactly what Railway's log capture looks like
# to the process. uvicorn's own INFO lines still show up because its
# logging handlers flush explicitly, but any plain print() (e.g. the
# startup diagnostics in a2mcp/x402.py's build_paid_app()) can sit in the
# buffer indefinitely on a long-running server that never exits, so it
# never reaches the Railway deploy log even though the code ran. This is
# the fix for that, not a code change to build_paid_app() itself.
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

# Container-level liveness check hitting the same /healthz route the
# orchestrator's own probe would use - lets `docker ps` and
# `docker inspect --format='{{.State.Health.Status}}'` show a failing
# instance locally, before it ever reaches Railway's own health checking.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",8000)}/healthz', timeout=3)" || exit 1

# --proxy-headers + --forwarded-allow-ips="*": Railway terminates TLS at
# its edge (railway-hikari) and forwards plain HTTP to this container.
# Without these flags uvicorn takes the raw connection's scheme (http) as
# truth instead of reading X-Forwarded-Proto, so any URL it builds itself -
# e.g. Starlette's trailing-slash redirect on POST /mcp -> /mcp/ - comes
# back as an http:// Location header even though the deploy is https-only.
# "*" is safe here specifically because Railway's own edge is the only
# thing that can reach this container's PORT (see .dockerignore/network
# posture in README) - it is not exposed directly to the open internet.
CMD ["sh", "-c", "uvicorn web_app:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips=*"]
