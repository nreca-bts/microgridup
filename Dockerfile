# A Dockerfile for running MicrogridUP.
FROM ubuntu:22.04
MAINTAINER <david.pinney@nreca.coop>

# Install OS prereqs.
RUN apt-get -y update && apt-get install -y python3 git sudo vim python3-pip python3-setuptools locales && rm -rf /var/lib/apt/lists/*

# Follow OMF by default. CI passes the current commit so Docker notices upstream changes.
ARG OMF_REV=master
RUN python3 -m pip install --no-cache-dir --upgrade pip && python3 -m pip install --no-cache-dir "git+https://github.com/nreca-bts/omf.git@${OMF_REV}" && rm -rf /root/.cache/pip /root/.cache/pip/http
# Install a compatible version of numpy<2.0.0
RUN python3 -m pip install --no-cache-dir numpy==1.26.4 && rm -rf /root/.cache/pip /root/.cache/pip/http

# Do not cache a failed Julia installation. OMF returns None on failure and
# False for a working installation without a precompiled system image.
RUN python3 -c "import omf, sys; sys.exit(omf.solvers.reopt_jl.install_reopt_jl() is None)" \
    && rm -rf /julia-*.tar.gz /root/.cache/julia /tmp/*

# Cache the GUI dependencies across source and test changes.
RUN python3 -m pip install --no-cache-dir flask_httpauth markdown

# OpenDSS needs a document directory.
RUN mkdir -p /root/Documents

# Set default locale = UTF-8
ENV PYTHONIOENCODING=UTF-8
ENV LANG=en_US.UTF-8
ENV LC_ALL=en_US.UTF-8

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