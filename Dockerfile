# A Dockerfile for running MicrogridUP.
FROM ubuntu:22.04 AS base
LABEL org.opencontainers.image.authors="david.pinney@nreca.coop"
ARG REOPT_DIR=/usr/local/lib/python3.10/dist-packages/omf/solvers/reopt_jl

# Install OS prereqs.
RUN apt-get -y update && apt-get install -y python3 git sudo vim python3-pip python3-setuptools locales wget gcc && rm -rf /var/lib/apt/lists/*

FROM base AS python-deps
# Follow OMF by default. CI passes the current commit so Docker notices upstream changes.
ARG OMF_REV=master
RUN python3 -m pip install --no-cache-dir --upgrade pip && python3 -m pip install --no-cache-dir "git+https://github.com/nreca-bts/omf.git@${OMF_REV}" && rm -rf /root/.cache/pip /root/.cache/pip/http
# Install a compatible version of numpy<2.0.0
RUN python3 -m pip install --no-cache-dir numpy==1.26.4 && rm -rf /root/.cache/pip /root/.cache/pip/http

# Strip pip's timestamped bytecode from the solver build inputs. All other
# OMF and Python files stay in this stage until the Julia image is ready.
RUN find "$REOPT_DIR" -type d -name __pycache__ -prune -exec rm -rf {} +

FROM base
# Cache this expensive layer by the installed solver contents. An unrelated
# OMF commit can change python-deps without invalidating REopt. Build in
# the final installation path because Julia embeds paths in the image.
COPY --from=python-deps ${REOPT_DIR}/ ${REOPT_DIR}/
RUN python3 -c "import sys; from omf.solvers import reopt_jl; sys.exit(reopt_jl.install_reopt_jl() is not True)" \
    && rm -rf /root/.cache/julia /tmp/*

# Merge the complete Python environment and exercise the installed package.
# The second call must reuse the image, including on a cached build.
COPY --from=python-deps /usr/local/ /usr/local/
RUN python3 -c "import omf, sys; sys.exit(omf.solvers.reopt_jl.install_reopt_jl() is not True)" \
    && rm -rf /tmp/*

# Cache the GUI dependencies across source and test changes.
RUN python3 -m pip install --no-cache-dir flask_httpauth markdown

# OpenDSS needs a document directory.
RUN mkdir -p /root/Documents

# Set default locale = UTF-8
ENV PYTHONIOENCODING=UTF-8
ENV LANG=en_US.UTF-8
ENV LC_ALL=en_US.UTF-8

# Record build revisions after the expensive cached layers.
ARG MGU_REV
ARG OMF_REV
ARG MGU_VERSION=development
ENV MGU_VERSION=${MGU_VERSION} MGU_REV=${MGU_REV} OMF_REV=${OMF_REV}
COPY . .

# Run the MGU gui.
WORKDIR .
ENTRYPOINT ["python3"]
CMD ["microgridup_gui.py"]
EXPOSE 5000

# USAGE
# =====
# - Navigate to this directory
# - Build image with command `docker build . -f Dockerfile -t mguim`
# - Run image in background with `docker run -d -p 5000:5000 --name mgucont mguim`
# - View at http://127.0.0.1:5000
# - Stop it with `docker stop mgucont` and remove it with `docker rm mgucont`.
# - Delete the images with `docker rmi mguim`