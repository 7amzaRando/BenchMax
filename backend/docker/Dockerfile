# BenchMax combined sandbox — all code-execution runtimes in one image
# HumanEval, BigCodeBench, LiveCodeBench, LiveBench (coding), Aider Polyglot (6 languages)
#
# Build: docker build -t benchmax-sandbox -f backend/docker/Dockerfile .
# Run:   docker run --rm -v /path/to/workspace:/workspace benchmax-sandbox python --version
#
# Supply-chain posture (2026-11-19 hardening):
#   - Base image pinned by digest (linux/amd64, python:3.11-slim)
#   - Node 22 installed from the official tarball, SHA256-verified
#   - Go 1.22.5 installed from go.dev, SHA256-verified
#   - JUnit/AssertJ JARs and the Catch2 single header, SHA256-verified
#   - Rust installed via rustup-init (toolchain pinned to 1.100.1)
#   - Python dependencies pinned to the exact versions present in the proven image
#     (pip freeze of benchmax-sandbox, 2026-11-19) — no resolver drift, no surprise
#     upgrades on rebuild.
# Network artifacts are checksummed or version-pinned where a fixed artifact
# exists; apt-get below tracks the base image's floating distro repositories.

FROM python:3.11-slim@sha256:b701198cb708b68d9413ca67d6311bd97c9389a2c5fe4da0511fc652642366cd

# Avoid interactive prompts during package installation
ENV DEBIAN_FRONTEND=noninteractive

# ─── System deps (shared by multiple runtimes) ──────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
    # GCC / G++ (C/C++ compilation for Aider Polyglot C++)
    g++ gcc make wget curl ca-certificates gnupg \
    # Java (Aider Polyglot Java)
    default-jdk-headless \
    # Tesseract (BigCodeBench Python packages need it)
    tesseract-ocr tesseract-ocr-eng \
    # OpenCV system deps (BigCodeBench)
    libgl1 libglib2.0-0 libsm6 libxext6 libxrender-dev \
    # Utilities
    git unzip xz-utils \
    && rm -rf /var/lib/apt/lists/*

# ─── Node.js 22 LTS — official tarball, SHA256-verified ────────────────────
# (Replaces the NodeSource curl|bash installer; Node 20 went EOL 2026-04-30)
RUN wget -q https://nodejs.org/dist/v22.23.5/node-v22.23.5-linux-x64.tar.xz -O /tmp/node.tar.xz \
    && echo "cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8  /tmp/node.tar.xz" | sha256sum -c - \
    && tar -C /usr/local --strip-components=1 -xf /tmp/node.tar.xz \
    && rm /tmp/node.tar.xz \
    && npm install -g jest@29.7.0 babel-jest@29.7.0 @babel/core@7.29.7 @babel/preset-env@7.29.7 \
    && npm cache clean --force

# ─── Go 1.22.5 — go.dev tarball, SHA256-verified ────────────────────────
RUN wget -q https://go.dev/dl/go1.22.5.linux-amd64.tar.gz -O /tmp/go.tar.gz \
    && echo "904b924d435eaea086515bc63235b192ea441bd8c9b198c507e85009e6e4c7f0  /tmp/go.tar.gz" | sha256sum -c - \
    && tar -C /usr/local -xzf /tmp/go.tar.gz \
    && rm /tmp/go.tar.gz
ENV PATH="/usr/local/go/bin:${PATH}"

# ─── Rust 1.100.1 (Aider Polyglot Rust) ───────────────────────────────────
ENV CARGO_HOME=/opt/cargo
ENV RUSTUP_HOME=/opt/rustup
# rustup-init 1.27.1 (static.rust-lang.org), SHA256-verified; toolchain pinned to 1.100.1.
RUN wget -q https://static.rust-lang.org/rustup/archive/1.27.1/x86_64-unknown-linux-gnu/rustup-init -O /tmp/rustup-init \
    && echo "6aeece6993e902708983b209d04c0d1dbb14ebb405ddb87def578d41f920f56d  /tmp/rustup-init" | sha256sum -c - \
    && chmod +x /tmp/rustup-init \
    && /tmp/rustup-init -y --default-toolchain 1.100.1 --no-modify-path --profile minimal \
    && rm /tmp/rustup-init \
    && chmod -R a+rx /opt/cargo /opt/rustup
ENV PATH="/opt/cargo/bin:${PATH}"

# ─── Python packages (BigCodeBench + LiveCodeBench) ─────────────────────
# Exact pins from the working image (pip freeze, 2026-11-19). Keep layers split
# so the big pip layer stays cached behind the base image.
#
# Prune audit (2026-11-30): all 128 pins were checked against container-side
# evidence — container_runner.py, the vendored EvalPlus grader, the Docker-
# marked tests, and every BigCodeBench prompt/test (including `required_packages`).
# Every pin is either directly imported by a container-side task/executor
# (e.g. django, flask, keras, gensim, sendgrid, folium, wikipedia, wordcloud,
# textblob) or is a required transitive dependency of one of those imports
# (verified via PyPI metadata at the pinned versions). Do not prune further
# without re-running that evidence scan — removing a "suspicious" library
# silently fails the BigCodeBench tasks that import it.
RUN pip install --no-cache-dir \
    absl-py==2.5.0 aniso8601==10.0.1 asgiref==3.12.1 audioread==3.1.0 \
    beautifulsoup4==4.15.0 blake3==1.0.9 blinker==1.9.0 branca==0.8.2 \
    certifi==2026.7.22 cffi==2.1.1 chardet==7.6.0 charset-normalizer==3.5.1 \
    click==8.5.0 cloudpickle==3.1.2 contourpy==1.3.3 cryptography==50.0.1 \
    cssselect==1.5.0 cycler==0.12.1 decorator==5.3.1 defusedxml==0.7.1 \
    Django==5.2.17 et_xmlfile==2.0.0 Faker==40.38.0 Flask==3.1.3 \
    Flask-Login==0.6.3 Flask-Mail==0.10.0 Flask-RESTful==0.3.10 Flask-WTF==1.3.0 \
    folium==0.20.0 fonttools==4.64.0 formulaic==1.2.2 gensim==4.4.0 \
    geographiclib==2.1 geopandas==1.1.4 geopy==2.5.0 holidays==0.103 \
    html5lib==1.1 idna==3.19 ImageIO==2.37.4 interface_meta==2.0.1 \
    itsdangerous==2.2.0 Jinja2==3.1.6 joblib==1.6.0 keras==3.15.1 \
    kiwisolver==1.5.1 lazy-loader==0.5 Levenshtein==0.27.4 librosa==0.11.0 \
    llvmlite==0.49.0 lxml==6.1.3 markdown-it-py==4.2.0 MarkupSafe==3.0.3 \
    matplotlib==3.11.1 mdurl==0.1.2 mechanize==0.4.10 ml_dtypes==0.6.0 \
    mpmath==1.3.0 msgpack==1.2.2 namex==0.1.0 narwhals==2.25.0 \
    natsort==8.4.0 networkx==3.6.1 nltk==3.10.3 numba==0.67.0 \
    numpy==2.4.6 opencv-python==5.0.0.93 openpyxl==3.1.5 optree==0.20.0 \
    packaging==26.3 pandas==3.0.5 patsy==1.0.3 pillow==12.3.0 \
    platformdirs==4.11.7 pooch==1.9.0 prettytable==3.18.0 psutil==7.2.2 \
    pyasn1==0.6.4 pycparser==3.0 pycryptodome==3.23.0 Pygments==2.21.0 \
    pyogrio==0.13.0 pyparsing==3.3.2 pyproj==3.7.2 pyquery==2.1.0 \
    pytesseract==0.3.13 python-dateutil==2.9.0.post0 python-docx==1.2.0 \
    python-http-client==3.3.7 python-Levenshtein==0.27.4 pytz==2026.3.post1 \
    PyYAML==6.0.3 RapidFuzz==3.14.6 regex==2026.9.3 requests==2.34.2 \
    rich==15.0.0 rsa==4.9.1 scikit-image==0.26.0 scikit-learn==1.9.0 \
    scipy==1.17.1 seaborn==0.13.2 sendgrid==6.12.5 shapely==2.1.2 \
    six==1.17.0 smart_open==8.0.1 soundfile==0.14.0 soupsieve==2.9.2 \
    soxr==1.1.0 sqlparse==0.6.0 statsmodels==0.15.0 sympy==1.14.0 \
    textblob==0.20.1 texttable==1.7.0 threadpoolctl==3.6.0 tifffile==2026.3.3 \
    tqdm==4.70.0 typing_extensions==4.16.0 urllib3==2.7.0 wcwidth==0.8.3 \
    webencodings==0.6.1 Werkzeug==3.1.8 wikipedia==1.4.0 wordcloud==1.9.6 \
    wordninja==2.0.0 wrapt==2.4.0 WTForms==3.2.2 xlwt==1.3.0 \
    xmltodict==1.0.4 xyzservices==2026.3.0 \
    && rm -rf /tmp/*

# ─── NLTK data (BigCodeBench exercises use nltk corpora) ────────────────
# Grading is network-isolated, so bake the resources instead of downloading
# them at test time. This is the set the dataset references (stopwords) plus
# the tokenizer/tagger data common nltk helpers need -- deliberately not
# nltk 'all', which is multiple GB.
# nltk.download returns False instead of raising: fail the build loudly if a
# network hiccup would otherwise ship an image missing corpora BigCodeBench
# tasks need at grading time (grading is network-isolated).
RUN python -c "import sys, nltk; pkgs=['stopwords','punkt','punkt_tab','wordnet','omw-1.4','averaged_perceptron_tagger','averaged_perceptron_tagger_eng','words']; missing=[p for p in pkgs if not nltk.download(p, download_dir='/usr/local/share/nltk_data', quiet=True)]; sys.exit(('nltk download failed: %s' % missing) if missing else 0)"

ENV MPLBACKEND=Agg
# Grading containers are read-only outside /workspace and /tmp. Point the
# caches at the writable tmpfs so libraries that lazily download/write (NLTK
# corpora, matplotlib config) behave like the official writable environment.
ENV NLTK_DATA=/tmp/nltk_data
ENV MPLCONFIGDIR=/tmp/matplotlib

# ─── Catch2 single header (Aider Polyglot C++) — pinned to the v2.13.10 commit,
#     SHA256-verified ─────────────────────────────────────────────────────
RUN mkdir -p /usr/local/include/catch2 \
    && wget -q https://raw.githubusercontent.com/catchorg/Catch2/182c910b4b63ff587a3440e08f84f70497e49a81/single_include/catch2/catch.hpp \
       -O /usr/local/include/catch2/catch.hpp \
    && echo "3725c0f0a75f376a5005dde31ead0feb8f7da7507644c201b814443de8355170  /usr/local/include/catch2/catch.hpp" | sha256sum -c -

# ─── JUnit + AssertJ JARs (Aider Polyglot Java) — SHA256-verified ─────────
RUN mkdir -p /opt/jars \
    && wget -q https://repo1.maven.org/maven2/org/junit/platform/junit-platform-console-standalone/1.11.4/junit-platform-console-standalone-1.11.4.jar \
       -O /opt/jars/junit-platform-console-standalone-1.11.4.jar \
    && echo "b016ef6b1c3454d6d7c2c88ce081dabf289699686af6622d6e4e2e1b54b4a2fc  /opt/jars/junit-platform-console-standalone-1.11.4.jar" | sha256sum -c - \
    && wget -q https://repo1.maven.org/maven2/org/assertj/assertj-core/3.27.3/assertj-core-3.27.3.jar \
       -O /opt/jars/assertj-core-3.27.3.jar \
    && echo "5b8a26205f6d5ea60ad9ce65ce4a40a2afe4c48abeec61bd0740a088c24e89f5  /opt/jars/assertj-core-3.27.3.jar" | sha256sum -c -

# ─── Copy container runner script + vendored official EvalPlus grader ───
# HumanEval+ grading uses the official v0.1.10 protocol (4 GB reliability
# guard); numpy/psutil are already pinned in the image above.
COPY backend/sandbox/container_runner.py /opt/benchmax/container_runner.py
COPY backend/sandbox/container_supervisor.py /opt/benchmax/container_supervisor.py
COPY backend/benchmarks/evalplus_official/ /opt/benchmax/evalplus_official/

# ─── Non-root user for sandbox isolation ────────────────────────────────
RUN mkdir -p /workspace && useradd -m -u 1000 appuser && chown -R appuser:appuser /workspace
WORKDIR /workspace
USER appuser

# Default: show versions of all installed runtimes
CMD ["python", "-c", "import sys; print(f'Python {sys.version}'); \
     import subprocess; \
     r = subprocess.run(['node', '--version'], capture_output=True, text=True); print(f'Node {r.stdout.strip()}'); \
     r = subprocess.run(['go', 'version'], capture_output=True, text=True); print(f'{r.stdout.strip()}'); \
     r = subprocess.run(['rustc', '--version'], capture_output=True, text=True); print(f'{r.stdout.strip()}'); \
     r = subprocess.run(['gcc', '--version'], capture_output=True, text=True); print(f'GCC {r.stdout.splitlines()[0]}'); \
     r = subprocess.run(['java', '--version'], capture_output=True, text=True); print(f'{r.stdout.splitlines()[0]}')"]
